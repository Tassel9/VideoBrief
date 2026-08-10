# DocFlow 上下文压缩补强 — 文本压缩、原文回读、自适应学习 执行计划

版本：v0.1
日期：2026-06-23
状态：已完成，943 passed 全量验证通过
对应需求：`doc/requirements/COMPACTION_TEXT_READBACK_LEARN_REQUIREMENT.md`

> 文档定位：定义 R-CT01（轻量文本压缩）、R-CT02（压缩原文存储回读）、R-CT03（自适应学习器）的实现步骤、文件变更和测试策略。
> 前置：`CONTEXT_COMPACTION_UPGRADE_PLAN.md`（四层压缩管线已落地）、`HEADROOM_CONTEXT_OPTIMIZATION_PLAN.md`（Headroom L2.5 已落地）。

---

## 0. 总体方案

```text
Phase A (P0 — 压缩能力补全)
  A1  新增 LightweightTextCompressor（core/lightweight_text_compressor.py）
  A2  集成到 ContextOptimizer._compress_messages()（Headroom noop 时统一兜底）
  A3  新增 CompressedOriginStore（core/compressed_origin_store.py）
  A4  注册 read_compressed_content 工具 + manifest

Phase B (P1 — 自适应控制)
  B1  新增 CompactionLearner（core/compaction_learner.py，含持久化/重置机制）
  B2  在 ContextCompactor 和 BaseAgent 中埋点

Phase C (P2 — 文档与验证)
  C1  更新 .env.example 配置
  C2  全量测试 + compileall 验证
  C3  更新 PROJECT_CHANGELOG 和 IMPLEMENTATION_TRACKER
```

---

## 1. Phase A1 — 新增 LightweightTextCompressor

### 1.1 文件

新增：`core/lightweight_text_compressor.py`

### 1.2 数据结构

```python
from dataclasses import dataclass, field

@dataclass
class LightweightCompressResult:
    text: str                          # 压缩后文本
    original_chars: int                # 原始字符数
    compressed_chars: int              # 压缩后字符数
    strategies_applied: list[str]      # ["line_dedup", "stacktrace_trim", ...]
    detail: str = ""                   # 人类可读的压缩描述
```

### 1.3 核心类

```python
class LightweightTextCompressor:
    def __init__(
        self,
        *,
        enabled: bool = True,
        dedup_lines: bool = True,
        dedup_threshold: int = 3,
        trim_stacktrace: bool = True,
        stacktrace_head: int = 3,
        stacktrace_tail: int = 3,
        collapse_blank_lines: bool = True,
        max_blank_lines: int = 2,
        truncate_long_lines: bool = True,
        long_line_chars: int = 2000,
        long_line_head: int = 500,
        long_line_tail: int = 500,
        fold_repeated_blocks: bool = True,
        fold_min_repeats: int = 3,
    ):
        ...

    def compress(self, text: str) -> LightweightCompressResult:
        """主入口，按优先级依次尝试五种策略。"""
        ...
```

### 1.4 五种策略实现要点

**策略 1 — 逐行去重**：
- 按行分割，检测连续重复（同一行出现 ≥ `dedup_threshold` 次）
- 保留首次出现行 + 插入 `[以上行重复 M 次]` 占位
- 也检测非连续重复（同一行在文本中出现 ≥ `dedup_threshold` 次），但只在间隔行 ≤ 5 时合并

**策略 2 — 堆栈截断**：
- 检测模式：`File "...", line N, in <name>` / `at <class>.<method>(<file>:<line>)` / `Caused by:` 等
- 保留前 `stacktrace_head` 帧和后 `stacktrace_tail` 帧
- 中间插入 `[... N frames omitted]`

**策略 3 — 空白压缩**：
- 连续空行 ≥ `max_blank_lines + 1` 时，压缩到 `max_blank_lines` 个空行

**策略 4 — 长行截断**：
- 单行长度 > `long_line_chars` 时，保留首尾各 `long_line_head`/`long_line_tail` 字符
- 插入 `...[截断 N 字符]...`

**策略 5 — 重复结构折叠**：
- 检测 JSON 数组中的重复元素（字段结构相同、仅值不同）
- 折叠为 `[元素1, 元素2, ...${N-2} more items...]`

### 1.5 关键约束

- **fail-open**：任何异常都返回原文，不抛异常
- **不膨胀**：压缩后字符数 ≥ 原始字符数时，返回原文
- **不修改结构化字段**：不触碰 role、tool_call_id、tool_calls
- **保护 system/developer**：调用方负责跳过，压缩器内部也做二次检查

### 1.6 测试

新增：`tests/test_lightweight_text_compressor.py`

测试用例（≥ 12 个）：

| 编号 | 场景 | 预期 |
|---|---|---|
| T-LW01 | 5 行相同日志 | 压缩到 1 行 + 重复提示 |
| T-LW02 | 2 行相同日志（低于阈值） | 原样保留 |
| T-LW03 | Python traceback（30 帧） | 保留前 3 + 后 3 帧 |
| T-LW04 | Java 异常堆栈 | 保留前 3 + 后 3 帧 |
| T-LW05 | 5 个连续空行 | 压缩到 2 个空行 |
| T-LW06 | 单行 5000 字符 | 截断为首尾各 500 字符 |
| T-LW07 | JSON 数组 10 个重复元素 | 折叠为前 2 个 + 计数 |
| T-LW08 | 混合场景（日志 + 空行 + 长行） | 三种策略均命中 |
| T-LW09 | 空字符串 | 原样返回 |
| T-LW10 | disabled | 原样返回 |
| T-LW11 | 压缩后比原文长 | 返回原文 |
| T-LW12 | 内部异常 | 返回原文（fail-open） |

### 1.7 配置入口

`core/lightweight_text_compressor.py` 底部提供工厂函数：

```python
def lightweight_compress_enabled() -> bool:
    return os.getenv("HEADROOM_LIGHTWEIGHT_COMPRESS_ENABLED", "0").lower() in ("1", "true", "yes")

def create_lightweight_compressor() -> LightweightTextCompressor:
    return LightweightTextCompressor(
        enabled=lightweight_compress_enabled(),
        dedup_lines=os.getenv("LW_DEDUP_LINES", "1").lower() not in ("0", "false"),
        dedup_threshold=int(os.getenv("LW_DEDUP_THRESHOLD", "3")),
        trim_stacktrace=os.getenv("LW_TRIM_STACKTRACE", "1").lower() not in ("0", "false"),
        stacktrace_head=int(os.getenv("LW_STACKTRACE_HEAD", "3")),
        stacktrace_tail=int(os.getenv("LW_STACKTRACE_TAIL", "3")),
        collapse_blank_lines=os.getenv("LW_COLLAPSE_BLANK_LINES", "1").lower() not in ("0", "false"),
        max_blank_lines=int(os.getenv("LW_MAX_BLANK_LINES", "2")),
        truncate_long_lines=os.getenv("LW_TRUNCATE_LONG_LINES", "1").lower() not in ("0", "false"),
        long_line_chars=int(os.getenv("LW_LONG_LINE_CHARS", "2000")),
        long_line_head=int(os.getenv("LW_LONG_LINE_HEAD", "500")),
        long_line_tail=int(os.getenv("LW_LONG_LINE_TAIL", "500")),
        fold_repeated_blocks=os.getenv("LW_FOLD_REPEATED", "1").lower() not in ("0", "false"),
        fold_min_repeats=int(os.getenv("LW_FOLD_MIN_REPEATS", "3")),
    )
```

---

## 2. Phase A2 — 集成到 ContextOptimizer（统一兜底）

### 2.1 设计决策：单一集成点

轻量压缩**仅在 `ContextOptimizer._compress_messages()` 一处集成**，不在 ContextCompactor 中新增独立 L2.6 步骤。理由：

- ContextCompactor 的 `headroom_optimize_messages()` → `ContextOptimizer.optimize_messages()` → `_compress_messages()`
- 工具输出的 `_maybe_optimize_tool_prompt()` → `ContextOptimizer.optimize_text()` → `_compress_messages()`
- RAG 的 `trim_rag_context()` 和对话历史的 `MemoryManager._compress()` 同样经过 `ContextOptimizer`

所有 Headroom 调用路径最终都汇聚到 `_compress_messages()`。在此一处加兜底即可覆盖所有场景，避免不同调用方各自加轻量压缩导致双重压缩。

轻量压缩的指标合并到 Headroom 的 `ContextOptimizationResult` 中（`transforms` 列表追加 `lw:line_dedup` 等标记），不引入新的 CompactEvent stage。

### 2.2 修改 ContextOptimizer

文件：`core/context_optimizer.py`

在 `_compress_messages()` 中，Headroom 压缩返回后、构造最终 result 前，增加轻量压缩兜底：

```python
def _compress_messages(self, messages, ...):
    # ... 现有 Headroom 压缩逻辑 ...
    result = self._from_headroom_result(...)

    # 新增：Headroom 未实际压缩时，轻量压缩兜底
    if (not result.used_compressed
        and result.reason in ("no_savings", "audit", "simulate", "optimized")
        and lightweight_compress_enabled()):
        lw = create_lightweight_compressor()
        any_compressed = False
        for msg in messages:
            if msg.get("role") in ("system", "developer"):
                continue
            content = str(msg.get("content") or "")
            lw_result = lw.compress(content)
            if lw_result.strategies_applied:
                msg["content"] = lw_result.text
                any_compressed = True
                result.transforms.append(f"lw:{','.join(lw_result.strategies_applied)}")
        if any_compressed:
            # 更新 saved_tokens / savings_ratio 等指标
            ...

    return result
```

### 2.3 ContextCompactor 和工具输出路径无需额外修改

`headroom_optimize_messages()` 内部调用 `optimizer.optimize_messages(messages, ...)` 时，`_compress_messages()` 中的轻量压缩兜底自动生效。`headroom_optimize_messages()` 返回的 `CompactEvent` 的 `detail` 字段中会自然包含轻量压缩的策略标记（如 `headroom_optimized;lw=line_dedup,stacktrace_trim`）。

同样，`_maybe_optimize_tool_prompt()` → `optimizer.optimize_text()` 路径中的工具输出也会自动获得轻量压缩兜底。

**不需要**在 ContextCompactor 中新增 `_lightweight_compress_messages()` 方法或独立的 L2.6 管线步骤。

---

## 3. Phase A3 — 新增 CompressedOriginStore

### 3.1 文件

新增：`core/compressed_origin_store.py`

### 3.2 数据结构

```python
@dataclass
class CompressedOrigin:
    ref: str                           # compressed://<category>/<sha[:16]>
    category: str                      # "message_window" | "rag" | "history"
    content_json: str                  # 原文 JSON 序列化
    size_chars: int
    size_bytes: int
    content_sha256: str
    created_at: float
    request_id: str
    user_id: str
    conv_id: str
```

### 3.3 核心 API

```python
def compressed_origin_enabled() -> bool:
    """总开关，默认关闭。"""
    return os.getenv("COMPRESSED_ORIGIN_ENABLED", "0").lower() in ("1", "true", "yes")

def compressed_origin_store_dir() -> Path:
    return Path(os.getenv("COMPRESSED_ORIGIN_STORE_DIR", "data/compressed_origins"))

def store_compressed_origin(
    content: Any,                      # dict/list/str，内部 json.dumps
    *,
    category: str,
    request_id: str = "",
    user_id: str = "",
    conv_id: str = "",
) -> Optional[CompressedOrigin]:
    """存储压缩前原文。成功返回 CompressedOrigin，失败返回 None。"""
    ...

def read_compressed_origin(
    ref: str,
    *,
    offset: int = 0,
    limit: int = 6000,
    user_id: str = "",
    conv_id: str = "",
    session_key: str = "",
) -> Dict[str, Any]:
    """按 ref 分页读回原文。"""
    ...
```

### 3.4 关键设计

- **sha256 内容去重**：与 `tool_result_store` 相同，相同内容只存一份，通过 content_sha256 索引
- **atomic write**：临时文件 + rename
- **授权校验**：`_authorized(metadata, user_id, conv_id, session_key)`
- **TTL 清理**：读取时检查 `created_at + TTL < now`，过期返回 error
- **LRU 淘汰**：存储前检查总容量，超限时按 `created_at` 删除最旧文件

### 3.5 集成到压缩管线

**ContextCompactor.headroom_optimize_messages()** 中：

```python
def headroom_optimize_messages(self, messages, ...):
    # 新增：压缩前存档
    if compressed_origin_enabled() and request_context:
        store_compressed_origin(
            copy.deepcopy(messages),
            category="message_window",
            request_id=str(request_context.get("request_id") or ""),
            user_id=str(request_context.get("user_id") or ""),
            conv_id=str(request_context.get("conv_id") or ""),
        )
    # ... 现有 Headroom 压缩逻辑 ...
```

**trim_rag_context()** 中同理（category="rag"），**MemoryManager._compress()** 中同理（category="history"）。

### 3.6 测试

新增：`tests/test_compressed_origin_store.py`

测试用例（≥ 8 个）：

| 编号 | 场景 | 预期 |
|---|---|---|
| T-COS01 | 存储消息窗口原文 | ref 可读回，内容一致 |
| T-COS02 | 存储 RAG chunk 原文 | ref 可读回，内容一致 |
| T-COS03 | 相同内容两次存储 | sha256 去重，只存一份 |
| T-COS04 | 跨会话读取 | 授权失败，抛出 PermissionError |
| T-COS05 | TTL 过期 | 返回 expired 错误 |
| T-COS06 | 分页读取（offset + limit） | 正确分页，next_offset 准确 |
| T-COS07 | 存储满触发 LRU 淘汰 | 最旧文件被删除 |
| T-COS08 | 存储失败不阻塞压缩 | store 返回 None，压缩继续 |
| T-COS09 | disabled 状态下 | store 返回 None，read 返回 error |

---

## 4. Phase A4 — 注册 read_compressed_content 工具

### 4.1 修改 api/main.py

注册 `read_compressed_content` 工具，handler 调用 `read_compressed_origin()`：

```python
async def _read_compressed_content_handler(params, tool_context):
    ref = str(params.get("ref") or "")
    offset = int(params.get("offset") or 0)
    limit = int(params.get("limit") or read_compressed_content_default_chars())
    # ... 从 tool_context 提取 user_id, conv_id, session_key ...
    return read_compressed_origin(
        ref, offset=offset, limit=limit,
        user_id=..., conv_id=..., session_key=...,
    )

_tool_manager.register(Tool(
    name="read_compressed_content",
    description="Read the original content that was compressed by the context compaction pipeline. Use this when you need to see the exact original text of compressed conversation history, RAG results, or other non-tool content.",
    category="system",
    tags=["system", "read", "compressed"],
    handler=_read_compressed_content_handler,
    schema={
        "type": "object",
        "properties": {
            "ref": {"type": "string", "description": "Compressed content reference, e.g. compressed://message_window/a1b2c3d4"},
            "offset": {"type": "integer", "description": "Character offset for pagination"},
            "limit": {"type": "integer", "description": "Max characters to read"},
        },
        "required": ["ref"],
    },
    output_schema={"type": "object"},
    cache_ttl=0.0,
))
```

### 4.2 修改 mcp/tool_manifest.py

添加 manifest 条目：

```python
"read_compressed_content": ToolManifest(
    tool_name="read_compressed_content",
    category="system",
    read_write="read",
    risk_level="low",
    requires_approval=False,
    concurrency_safe=True,
    allowed_agents=["general", "technical", "review", "code"],
    allowed_channels=["webchat"],
    allowed_permission_levels=["default", "admin", "readonly"],
    gateway_exposed=True,
),
```

### 4.3 修改 mcp/tool_manager.py

在各 Agent 类型的工具白名单中添加 `"read_compressed_content"`：

```python
"general":    {..., "read_compressed_content"},
"technical":  {..., "read_compressed_content"},
"review":     {..., "read_compressed_content"},
"code":       {..., "read_compressed_content"},
```

### 4.4 修改 agents/base.py

在 `CONCURRENCY_SAFE_TOOLS` 中添加 `"read_compressed_content"`。

---

## 5. Phase B1 — 新增 CompactionLearner

### 5.1 文件

新增：`core/compaction_learner.py`

### 5.2 数据结构

```python
@dataclass
class CompactionSessionMetrics:
    session_id: str
    model: str
    snip_count: int = 0
    micro_count: int = 0
    headroom_count: int = 0
    headroom_noop_count: int = 0
    summary_count: int = 0
    budget_count: int = 0
    lightweight_count: int = 0
    reactive_count: int = 0
    context_length_exceeded: bool = False
    total_steps: int = 0
    completed: bool = False
```

### 5.3 核心类

```python
class CompactionLearner:
    def __init__(self, *, history_size: int = 20, state_path: Optional[Path] = None):
        self._recent: List[CompactionSessionMetrics] = []
        self._history_size = history_size
        self._state_path = state_path or Path("data/compaction_learner.json")
        self._adjustments: Dict[str, float] = {}
        self._load_state()

    # ── 记录 ──
    def record_session(self, metrics: CompactionSessionMetrics) -> None: ...
    def track_step(self, *, snip: bool = False, micro: bool = False,
                   headroom: bool = False, headroom_noop: bool = False,
                   summary: bool = False, budget: bool = False,
                   lightweight: bool = False,
                   reactive: bool = False,
                   context_length_exceeded: bool = False) -> None:
        """记录当前步骤触发了哪些压缩阶段（增量更新当前会话指标）。""" ...

    # ── 查询 ──
    def get_effective_threshold(self, base: int) -> int: ...
    def get_effective_snip_max(self, base: int) -> int: ...
    def get_suggestions(self) -> List[str]: ...

    # ── 内部 ──
    def _recompute_adjustments(self) -> None: ...
    def _save_state(self) -> None: ...
    def _load_state(self) -> None: ...
    def reset(self) -> None: ...
```

### 5.4 调整规则（_recompute_adjustments）

```python
def _recompute_adjustments(self) -> None:
    if len(self._recent) < 5:
        return  # 阶段 1：只观测

    avg_reactive = sum(s.reactive_count for s in self._recent) / len(self._recent)
    avg_summary = sum(s.summary_count for s in self._recent) / len(self._recent)
    noop_ratio = sum(s.headroom_noop_count for s in self._recent) / max(1, sum(s.headroom_count + s.headroom_noop_count for s in self._recent))
    exceeded_any = any(s.context_length_exceeded for s in self._recent)
    n = len(self._recent)

    if n < 20:  # 阶段 2：保守调整
        max_adjust = 0.15
        if avg_reactive > 1:
            self._adjustments["token_threshold"] = max(1.0 - max_adjust, self._adjustments.get("token_threshold", 1.0) - 0.05)
        if avg_summary > 3:
            self._adjustments["snip_max"] = max(1.0 - max_adjust, self._adjustments.get("snip_max", 1.0) - 0.05)
    else:  # 阶段 3：成熟调整
        max_adjust = 0.30
        if avg_reactive > 2:
            self._adjustments["snip_max"] = max(0.5, self._adjustments.get("snip_max", 1.0) - 0.15)
        if exceeded_any:
            self._adjustments["token_threshold"] = max(0.5, self._adjustments.get("token_threshold", 1.0) - 0.2)
            self._adjustments["snip_max"] = max(0.4, self._adjustments.get("snip_max", 1.0) - 0.25)
```

### 5.5 全局单例

```python
_learner: Optional[CompactionLearner] = None

def get_compaction_learner() -> CompactionLearner:
    global _learner
    if _learner is None:
        if os.getenv("COMPACTION_LEARNER_ENABLED", "1").lower() in ("0", "false", "no"):
            _learner = CompactionLearner(history_size=0)  # 禁用
        else:
            _learner = CompactionLearner()
    return _learner

def reset_compaction_learner() -> None:
    global _learner
    _learner = None
```

### 5.6 测试

新增：`tests/test_compaction_learner.py`

测试用例（≥ 8 个）：

| 编号 | 场景 | 预期 |
|---|---|---|
| T-CL01 | 前 3 个会话（< 5） | 不调整参数 |
| T-CL02 | 5 个会话，avg_reactive=2 | token_threshold 降低 |
| T-CL03 | 25 个会话，context_length_exceeded | token_threshold + snip_max 大幅降低 |
| T-CL04 | 学习状态持久化后重启 | 恢复上次调整值 |
| T-CL05 | COMPACTION_LEARNER_RESET=1 | 重置为空状态 |
| T-CL06 | COMPACTION_LEARNER_ENABLED=0 | 所有查询返回原始值 |
| T-CL07 | 调整后不低于硬下限 | token_threshold ≥ 5000, snip_max ≥ 6 |
| T-CL08 | 30 个会话，avg_reactive=0.1 | 逐步恢复默认值 |

---

## 6. Phase B2 — 埋点集成

### 6.1 ContextCompactor.compact_message_window()

在每个压缩阶段产生 CompactEvent 后，同步通知 CompactionLearner：

```python
async def compact_message_window(self, messages, ...):
    learner = get_compaction_learner()
    effective_threshold = learner.get_effective_threshold(
        token_threshold or self._default_token_threshold()
    )
    effective_snip_max = learner.get_effective_snip_max(snip_max_messages)

    # ... 各压缩阶段 ...
    snip_event = self.snip_compact(messages, max_messages=effective_snip_max)
    if snip_event: learner.track_step(snip=True)
    # ...
    if lightweight_event: learner.track_step(lightweight=True)
    # ...
```

### 6.2 BaseAgent._call_llm_with_tools()

记录 reactive_compact 和 ContextLengthExceededError：

```python
except Exception as ex:
    if self._is_context_length_error(ex):
        learner = get_compaction_learner()
        if reactive_retries >= max_reactive_retries:
            learner.track_step(context_length_exceeded=True)
            raise ContextLengthExceededError(...)
        # reactive_compact
        learner.track_step(reactive=True)
        ...
```

### 6.3 BaseAgent._handle_react()

在 ReAct 循环结束时，提交会话指标：

```python
# 在 _handle_react() 的 finally 或循环结束后
learner = get_compaction_learner()
learner.record_session(CompactionSessionMetrics(
    session_id=req.request_id,
    model=self._model,
    ...
))
```

---

## 7. Phase C1 — 配置同步

### 7.1 .env.example 新增配置块

```bash
# ── Lightweight Text Compressor ──────────────────────────────────────────
HEADROOM_LIGHTWEIGHT_COMPRESS_ENABLED=0
LW_DEDUP_LINES=1
LW_DEDUP_THRESHOLD=3
LW_TRIM_STACKTRACE=1
LW_STACKTRACE_HEAD=3
LW_STACKTRACE_TAIL=3
LW_COLLAPSE_BLANK_LINES=1
LW_MAX_BLANK_LINES=2
LW_TRUNCATE_LONG_LINES=1
LW_LONG_LINE_CHARS=2000
LW_LONG_LINE_HEAD=500
LW_LONG_LINE_TAIL=500
LW_FOLD_REPEATED=1
LW_FOLD_MIN_REPEATS=3

# ── Compressed Origin Store ─────────────────────────────────────────────
COMPRESSED_ORIGIN_ENABLED=0
COMPRESSED_ORIGIN_TTL_SEC=3600
COMPRESSED_ORIGIN_MAX_TOTAL_MB=500
COMPRESSED_ORIGIN_DEFAULT_CHARS=6000
COMPRESSED_ORIGIN_MAX_CHARS=8000
COMPRESSED_ORIGIN_STORE_DIR=data/compressed_origins

# ── Compaction Learner ──────────────────────────────────────────────────
COMPACTION_LEARNER_ENABLED=1
COMPACTION_LEARNER_RESET=0
```

---

## 8. Phase C2 — 回归验证

### 8.1 专项测试

```powershell
# 新增测试
python -m pytest tests/test_lightweight_text_compressor.py tests/test_compressed_origin_store.py tests/test_compaction_learner.py -q

# 与现有压缩测试一起跑
python -m pytest tests/test_context_optimizer.py tests/test_tool_result_store.py tests/test_context_compactor.py tests/test_lightweight_text_compressor.py tests/test_compressed_origin_store.py tests/test_compaction_learner.py -q
```

### 8.2 全量回归

```powershell
python -m pytest -q
python -m compileall core agents memory mcp tests
```

---

## 9. 文件变更清单

```
新增文件:
  core/lightweight_text_compressor.py
  core/compressed_origin_store.py
  core/compaction_learner.py
  tests/test_lightweight_text_compressor.py
  tests/test_compressed_origin_store.py
  tests/test_compaction_learner.py

修改文件:
  core/context_optimizer.py              # _compress_messages() 增加轻量压缩兜底
  agents/context_compactor.py            # 集成 CompressedOriginStore 存档 + CompactionLearner 埋点
  agents/base.py                         # CONCURRENCY_SAFE_TOOLS + reactive 埋点 + 会话指标提交
  mcp/tool_manifest.py                   # read_compressed_content manifest
  mcp/tool_manager.py                    # read_compressed_content 加入白名单
  api/main.py                            # 注册 read_compressed_content Tool
  .env.example                           # 新增 3 个配置块
  doc/IMPLEMENTATION_TRACKER.md          # 同步状态
  doc/PROJECT_CHANGELOG.md               # 记录变更
```

---

## 10. 工时估算

| Phase | 内容 | 预估 |
|---|---|---|
| A1 | LightweightTextCompressor | 2h |
| A2 | 集成到 ContextOptimizer + ContextCompactor | 1h |
| A3 | CompressedOriginStore | 1.5h |
| A4 | read_compressed_content 工具注册 | 0.5h |
| B1 | CompactionLearner | 1.5h |
| B2 | 埋点集成 | 1h |
| C1 | .env.example 同步 | 0.25h |
| C2 | 全量测试 + compileall | 0.5h |
| C3 | 文档同步 | 0.25h |
| **合计** | | **~8.5h** |

---

## 11. 风险与缓解

| 风险 | 缓解 |
|---|---|
| LightweightTextCompressor 误压缩关键信息 | 策略保守：去重阈值 ≥ 3、堆栈保留前后各 3 帧、长行保留首尾 500 字符；fail-open |
| CompressedOriginStore 磁盘写满 | 容量上限 + LRU 淘汰 + 存储失败不阻塞压缩 |
| CompactionLearner 过度调整导致压缩过激 | 三阶段渐进 + 调整幅度上限 + 硬下限（token_threshold ≥ 5000, snip_max ≥ 6）+ 可一键 RESET |
| 轻量压缩兜底增加延迟 | 纯规则引擎，单次压缩 < 5ms；仅在 Headroom noop 时触发；集成在 `_compress_messages()` 内部，不作为独立管线步骤 |
