# DocFlow 决策可解释性与可审计性 — 实施方案

日期：2026-07-08　|　**实施状态**：Phase 1 ✅ (R-AUD01/R-AUD02/R-AUD08, 26 tests)　|　HITL 专项审计接线完成　|　Phase 2-4 🔴

> 2026-07-28 存储更新：审计关系表当前运行于 MySQL 8.4；旧 SQLite DDL/路径仅保留为实施历史，后续迁移不得恢复文件库。

> **2026-07-14 后续方案调整：** 本文保留已经落地的审计实现记录，但后续不再按“完整 CoT + 多套审计存储”路线继续建设。统一 Trace、结构化决策摘要、一次性迁移和生产直接切换按 [STRUCTURED_AGENT_TRACE_PLAN.md](STRUCTURED_AGENT_TRACE_PLAN.md) 执行；原始 reasoning/CoT 不进入新存储、迁移、API 或 SSE。

> 2026-07-14 接线：`agents/hitl/sqlite_store.py` 已持久化版本化事件、人工决策、反馈、Grant/Revocation 和 tool execution ledger；API 只暴露脱敏 public payload。后续仍需按本计划把这些记录映射进统一 DecisionRecord、访问控制、归档与 retention 体系。

> 文档定位：P0 决策可解释性与可审计性的技术实施方案、改动清单、测试策略和状态追踪。
> 何时阅读：开始编码前阅读，了解具体怎么改、改哪些文件。
> 不负责：不展开需求背景和验收标准；需求定义看 `DECISION_AUDIT_REQUIREMENT.md`。
> 前置依赖：现有 ReAct 追踪（`ToolTrace`/`react_tool_traces`）、审计日志（`ActionAuditLogger`）、护栏框架（`Guardrail`）、模型注册表（`ModelRegistry`）均已就绪。

---

## 1. 实施总览

```text
Phase 1（P0，4-5 天）: R-AUD01 + R-AUD02 + R-AUD08 — DecisionRecord 数据模型 + CoT 注入
  ├─ 1.1 实现 DecisionRecord / DecisionStep / GuardrailCheckResult dataclass
  ├─ 1.2 实现 decision_records SQLite 表 + DocumentStore 方法
  ├─ 1.3 在 ReAct 循环结束时自动构建 DecisionRecord
  ├─ 1.4 实现 CoTInjectionPolicy + system prompt 注入
  ├─ 1.5 实现 GET /audit/records API（按 trace_id / user_id / date_range 查询）
  └─ 1.6 编写 35 条单元测试

Phase 2（P0，3-5 天）: R-AUD05 + R-AUD03 — 不可篡改 + 护栏内嵌
  ├─ 2.1 实现 content_hash + prev_record_hash 链式计算
  ├─ 2.2 实现 finalized 状态守卫（禁止 UPDATE/DELETE）
  ├─ 2.3 实现 GET /audit/verify-chain API
  ├─ 2.4 GuardrailResult 序列化 + 写入 DecisionRecord
  └─ 2.5 编写 25 条单元测试

Phase 3（P1，5-7 天）: R-AUD04 + R-AUD06 — 分级存储 + 访问控制
  ├─ 3.1 实现 AuditStorageManager（热/温/冷三级存储）
  ├─ 3.2 实现热→温定时迁移任务
  ├─ 3.3 实现温→冷定时迁移任务
  ├─ 3.4 实现 AuditAccessControl 三角色权限模型
  ├─ 3.5 实现 _redact_pii() 脱敏函数
  └─ 3.6 编写 20 条单元测试

Phase 4（P2，后续）: R-AUD07 — 合规标记与导出
  ├─ 4.1 实现 compliance_flags 标签体系
  ├─ 4.2 实现 JSON/PDF/CSV 导出
  └─ 4.3 编写 10 条单元测试
```

---

## 2. 状态口径

| 状态 | 含义 |
|---|---|
| 🔴 未开始 | 尚未实施 |
| 🟡 进行中 | 代码编写中 |
| 🟢 已完成 | 代码+测试+文档到位，通过验收 |
| ⚪ 阻塞 | 依赖未满足 |
| ⏸️ 暂缓 | 主动推迟 |

## 2.1 当前状态（2026-07-08）

| Phase | 编号 | 需求 | 状态 | 测试 |
|-------|------|------|------|------|
| Phase 1 | R-AUD01 | 统一 DecisionRecord 数据模型 | � 已完成 | 26 条测试 PASS |
| Phase 1 | R-AUD02 | CoT 推理显式记录 | 🟢 已完成 | 同上 |
| Phase 1 | R-AUD08 | Prompt 层 CoT 注入 | 🟢 已完成 | 同上 |
| Phase 2 | R-AUD05 | 不可篡改存储 | 🔴 未开始 | — |
| Phase 2 | R-AUD03 | 护栏结果内嵌 | 🔴 未开始 | — |
| Phase 3 | R-AUD04 | 分级存储 | 🔴 未开始 | — |
| Phase 3 | R-AUD06 | 审计访问控制与脱敏 | 🔴 未开始 | — |
| Phase 4 | R-AUD07 | 合规标记与导出 | ⏸️ 暂缓（P2） | — |

---

## 3. Phase 1（P0）：DecisionRecord 数据模型 + CoT 注入

### 3.1 文件结构

```text
agents/
  ├── decision_record.py          # 新增：DecisionRecord / DecisionStep / GuardrailCheckResult dataclass
  ├── cot_policy.py               # 新增：CoTInjectionPolicy（三种策略）
  ├── base.py                     # 修改：ReAct 循环结束时构建 DecisionRecord；_build_system_prompt 注入 CoT
  └── react_executor.py           # 修改：ToolTrace 中新增 guardrail_results 字段（Phase 2 使用）

storage/
  └── document_store.py           # 修改：新增 decision_records 表 + CRUD 方法

api/
  └── main.py                     # 修改：新增 /audit/records API；注入 AuditService 到 lifespan

mcp/
  └── audit_service.py            # 新增：AuditService（统一审计入口，含哈希计算）

core/
  └── (无需修改)
```

### 3.2 DecisionRecord 数据模型（`agents/decision_record.py`）

```python
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class GuardrailCheckResult:
    """单次护栏检查的结果。"""
    check_name: str            # 护栏名称，如 "write_document_path_safety"
    check_type: str            # "input" | "output" | "tool"
    passed: bool               # 是否通过
    tripwire_triggered: bool   # 是否触发阻断
    reason: str = ""           # 未通过原因

    def to_dict(self) -> Dict[str, Any]:
        return {
            "check_name": self.check_name,
            "check_type": self.check_type,
            "passed": self.passed,
            "tripwire_triggered": self.tripwire_triggered,
            "reason": self.reason,
        }


@dataclass
class DecisionStep:
    """决策链路中的一个步骤。"""
    step_id: int
    step_type: str            # "llm_inference" | "tool_call" | "user_input" | "system_check" | "final_answer"
    input: str = ""           # 脱敏后，截断到 2000 字符
    reasoning: str = ""       # CoT 推理，截断到 3000 字符
    output: str = ""          # 脱敏后，截断到 2000 字符
    tool_name: str = ""
    tool_params: str = ""     # 脱敏后 JSON，截断到 1000 字符
    tool_result: str = ""     # 截断到 2000 字符
    duration_ms: float = 0.0
    model_version: str = ""
    success: bool = True
    error: str = ""
    cached: bool = False
    guardrail_checks: List[GuardrailCheckResult] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "step_id": self.step_id,
            "step_type": self.step_type,
            "input": self.input,
            "reasoning": self.reasoning,
            "output": self.output,
            "tool_name": self.tool_name,
            "tool_params": self.tool_params,
            "tool_result": self.tool_result,
            "duration_ms": self.duration_ms,
            "model_version": self.model_version,
            "success": self.success,
            "error": self.error,
            "cached": self.cached,
            "guardrail_checks": [g.to_dict() for g in self.guardrail_checks],
        }


@dataclass
class DecisionRecord:
    """一次 Agent 交互的完整决策记录。"""
    trace_id: str
    session_id: str
    user_id: str              # 原始值（脱敏在 AuditAccessControl.filter_record() 访问时执行）
    tenant_id: str = "default"
    timestamp: str = ""       # ISO 8601
    total_duration_ms: float = 0.0
    steps: List[DecisionStep] = field(default_factory=list)
    final_output: str = ""
    confidence_score: float = 0.0
    human_review_triggered: bool = False
    model_version: str = ""
    agent_type: str = ""
    guardrail_checks: List[GuardrailCheckResult] = field(default_factory=list)
    compliance_flags: List[str] = field(default_factory=list)
    content_hash: str = ""
    prev_record_hash: str = ""
    signature: str = ""

    def compute_hash(self) -> str:
        """计算本记录的 SHA256 哈希（不含 hash 和 signature 字段自身）。"""
        payload = {
            "trace_id": self.trace_id,
            "session_id": self.session_id,
            "user_id": self.user_id,
            "tenant_id": self.tenant_id,
            "timestamp": self.timestamp,
            "total_duration_ms": self.total_duration_ms,
            "steps": [s.to_dict() for s in self.steps],
            "final_output": self.final_output,
            "confidence_score": self.confidence_score,
            "human_review_triggered": self.human_review_triggered,
            "model_version": self.model_version,
            "agent_type": self.agent_type,
            "guardrail_checks": [g.to_dict() for g in self.guardrail_checks],
            "compliance_flags": self.compliance_flags,
            "prev_record_hash": self.prev_record_hash,
        }
        canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "trace_id": self.trace_id,
            "session_id": self.session_id,
            "user_id": self.user_id,
            "tenant_id": self.tenant_id,
            "timestamp": self.timestamp,
            "total_duration_ms": self.total_duration_ms,
            "steps": [s.to_dict() for s in self.steps],
            "final_output": self.final_output,
            "confidence_score": self.confidence_score,
            "human_review_triggered": self.human_review_triggered,
            "model_version": self.model_version,
            "agent_type": self.agent_type,
            "guardrail_checks": [g.to_dict() for g in self.guardrail_checks],
            "compliance_flags": self.compliance_flags,
            "content_hash": self.content_hash,
            "prev_record_hash": self.prev_record_hash,
            "signature": self.signature,
        }
```

### 3.3 decision_records 表（`storage/document_store.py` 新增）

```sql
CREATE TABLE IF NOT EXISTS decision_records (
    trace_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    timestamp TEXT NOT NULL,
    total_duration_ms REAL NOT NULL DEFAULT 0,
    steps_json TEXT NOT NULL,            -- JSON array of DecisionStep
    final_output TEXT NOT NULL DEFAULT '',
    confidence_score REAL NOT NULL DEFAULT 0,
    human_review_triggered INTEGER NOT NULL DEFAULT 0,
    model_version TEXT NOT NULL DEFAULT '',
    agent_type TEXT NOT NULL DEFAULT '',
    guardrail_checks_json TEXT NOT NULL DEFAULT '[]',
    compliance_flags_json TEXT NOT NULL DEFAULT '[]',
    content_hash TEXT NOT NULL DEFAULT '',
    prev_record_hash TEXT NOT NULL DEFAULT '',
    signature TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'finalized',  -- 'recording' | 'finalized'
    created_at TEXT NOT NULL,
    tier TEXT NOT NULL DEFAULT 'hot'           -- 'hot' | 'warm' | 'cold'
);

CREATE INDEX IF NOT EXISTS idx_decision_records_session
    ON decision_records(session_id, created_at);
CREATE INDEX IF NOT EXISTS idx_decision_records_user
    ON decision_records(user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_decision_records_tier
    ON decision_records(tier, created_at);
CREATE INDEX IF NOT EXISTS idx_decision_records_hash
    ON decision_records(content_hash);
```

**关键设计决策**：
- `steps_json` 存 JSON 而非子表：避免 JOIN，单次查询即可获取完整记录
- `trace_id` 作为主键：与 `react_tool_traces.request_id` 对应，但不要求外键约束（解耦）
- `status` 字段：`recording`（构建中）→ `finalized`（已完成且不可修改）
- `tier` 字段：支持分级存储查询

### 3.4 DocumentStore 新增方法（`storage/document_store.py`）

```python
def insert_decision_record(self, record: DecisionRecord) -> None:
    """写入一条已 finalize 的决策记录。
    
    自动计算 content_hash，通过 prev_record_hash 链接到上一条记录。
    status 固定为 'finalized'，不支持 UPDATE。
    """

def get_decision_record(self, trace_id: str) -> Optional[Dict[str, Any]]:
    """按 trace_id 查询单条决策记录。"""

def list_decision_records(
    self,
    *,
    user_id: Optional[str] = None,
    session_id: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    tier: str = "hot",
    limit: int = 50,
    offset: int = 0,
) -> List[Dict[str, Any]]:
    """按条件查询决策记录列表。"""

def get_prev_record_hash(self, before_trace_id: str) -> str:
    """获取指定 trace_id 之前的最新一条 finalized 记录的 content_hash。
    用于构建哈希链。返回 "" 如果是第一条记录。
    """

def verify_hash_chain(self, from_trace_id: str, to_trace_id: str) -> Dict[str, Any]:
    """验证从 from 到 to 的哈希链完整性。
    
    Returns:
        {"valid": True} 或 {"valid": False, "broken_at": "trace_id_xxx", "expected": "...", "actual": "..."}
    """

def is_record_finalized(self, trace_id: str) -> bool:
    """检查记录是否已 finalized。"""
```

### 3.5 ReAct 循环结束时构建 DecisionRecord（`agents/base.py` 修改）

**插入点**（在 `_handle_react()` 方法末尾，`return agent_response` 之前，约 L2225 处）：

```python
# ── R-AUD01: 构建 DecisionRecord（在 _handle_react() 末尾，return agent_response 之前）──
# 延迟导入避免循环依赖
from agents.decision_record import DecisionRecord, DecisionStep
from datetime import datetime, timezone

try:
    steps = []
    for i, trace in enumerate(self._react_traces):
        step_type = _infer_step_type(trace)
        steps.append(DecisionStep(
            step_id=i + 1,
            step_type=step_type,
            input="",  # Phase 1 先留空（需从 messages 提取），Phase 2 补全
            reasoning=(trace.reasoning_content or trace.thought or "")[:3000],
            output=(trace.observation or "")[:2000],
            tool_name=trace.tool_name or "",
            tool_params=json.dumps(trace.params, ensure_ascii=False, default=str)[:1000],
            tool_result=(json.dumps(trace.result_data, ensure_ascii=False, default=str) if trace.result_data else "")[:2000],
            duration_ms=trace.latency_ms,
            model_version=getattr(req, "model", self._model),
            success=trace.success,
            error=trace.error or "",
            cached=trace.cached,
            guardrail_checks=[
                GuardrailCheckResult(**gr) for gr in getattr(trace, 'guardrail_results', [])
            ],  # Phase 1 为空列表，Phase 2 护栏内嵌后自动填充
        ))

    record = DecisionRecord(
        trace_id=req.request_id,
        session_id=req.conv_id,
        user_id=req.user_id,  # 存储原始 user_id，脱敏在 AuditAccessControl 访问时进行
        tenant_id=getattr(req, "tenant_id", "default"),
        timestamp=datetime.now(timezone.utc).isoformat(),
        total_duration_ms=ms,
        steps=steps,
        final_output=final_answer or "",
        confidence_score=0.0,  # Phase 1 默认 0.0
        model_version=getattr(req, "model", self._model),
        agent_type=self.agent_type.value,
    )

    # 通过注入的 _audit_service 持久化（不阻塞响应）
    audit_svc = getattr(self, '_audit_service', None)
    if audit_svc is not None:
        try:
            audit_svc.finalize_record(record)
        except Exception as ex:
            logger.warning("DecisionRecord 持久化失败（非致命）: %s", ex)
except Exception as ex:
    logger.warning("DecisionRecord 构建失败（非致命）: %s", ex)
```

**关键设计决策**：
- **延迟导入**：`from agents.decision_record import ...` 放在方法内部而非模块顶部，避免循环导入（`agents/base.py` → `agents/decision_record.py` → `agents/base.py`）
- **try/except 包裹**：DecisionRecord 构建失败不应影响正常响应（fail-open 策略）
- **`thought` 截断从 500 → 3000 字符**：在 `_handle_react()` 中构建 `ToolTrace` 时，`thought=response["content"][:3000]`（原为 `[:500]`）
- **`_redact_user_id()` 函数**：在 `core/audit_access.py`（Phase 3）中定义。Phase 1 中 DecisionRecord 存储原始 `user_id`，脱敏由 Phase 3 的 `AuditAccessControl.filter_record()` 在 API 访问时统一执行，避免双重脱敏

**`_infer_step_type()` 辅助函数**：

```python
def _infer_step_type(trace: ToolTrace) -> str:
    if not trace.tool_name and trace.decision_reason == "final_answer":
        return "final_answer"
    if not trace.tool_name and trace.thought:
        return "llm_inference"
    if trace.tool_name:
        return "tool_call"
    return "llm_inference"
```

### 3.6 CoT 注入策略（`agents/cot_policy.py` 新增）

```python
from __future__ import annotations

import re
from typing import Optional


class CoTInjectionPolicy:
    """根据模型类型注入不同的 CoT 推理要求到 system prompt。"""

    # 模型 → 策略映射
    _NATIVE_REASONING_MODELS = {
        # 这些模型原生支持 reasoning_content
        "deepseek-reasoner", "deepseek-r1",
        "claude-3-opus", "claude-3-5-sonnet",
    }
    _HIDDEN_REASONING_MODELS = {
        # 这些模型有内部隐式推理，API 不返回
        "o1", "o1-mini", "o1-preview", "o3", "o3-mini",
        "o4-mini",
    }

    COT_TAG_INSTRUCTION = """
## 推理透明度要求

在给出最终回答前，你必须先输出你的推理过程，用以下格式包裹：

⟨thinking⟩
（你的逐步推理过程：你是如何分析这个问题的、考虑了哪些因素、为什么选择这个工具或方法、你对检索结果的分析等）
⟨/thinking⟩

注意：⟨thinking⟩ 标签内的内容不会被展示给最终用户，仅用于系统内部审计。请在其中包含尽可能详细的推理步骤。
"""

    SUMMARY_INSTRUCTION = """
## 推理摘要要求

你的模型使用了内部隐式推理机制，API 不会返回中间推理步骤。请在回答末尾附加 "## 推理摘要" 段落，总结你的关键推理步骤和决策依据。格式如下：

## 推理摘要
1. [你的第一步推理]
2. [你的第二步推理]
...
"""

    @classmethod
    def get_cot_instruction(cls, model_id: str, has_reasoning_content: bool = False) -> str:
        """返回应注入到 system prompt 的 CoT 要求文本。
        
        Args:
            model_id: 模型 ID（如 "deepseek-v4-flash"）
            has_reasoning_content: 该模型在上一次调用中是否返回了 reasoning_content
        
        Returns:
            应追加到 system prompt 的指令文本，或空字符串（无需注入）
        """
        model_lower = model_id.lower()

        # 策略 1：原生 reasoning_content → 无需注入
        if has_reasoning_content:
            return ""
        if any(native in model_lower for native in cls._NATIVE_REASONING_MODELS):
            return ""  # 等第一次调用确认后再决定

        # 策略 2：隐式推理模型 → 要求输出推理摘要
        if any(hidden in model_lower for hidden in cls._HIDDEN_REASONING_MODELS):
            return cls.SUMMARY_INSTRUCTION

        # 策略 3：普通模型 → 要求 ⟨thinking⟩ 标签
        return cls.COT_TAG_INSTRUCTION

    @classmethod
    def strip_cot_tags(cls, text: str) -> str:
        """从输出中移除 ⟨thinking⟩...⟨/thinking⟩ 标签及其内容。
        
        用于在返回给用户前清理 CoT 内容。
        """
        return re.sub(r'⟨thinking⟩.*?⟨/thinking⟩', '', text, flags=re.DOTALL).strip()

    @classmethod
    def extract_cot_from_tags(cls, text: str) -> str:
        """从输出中提取 ⟨thinking⟩...⟨/thinking⟩ 内容。"""
        match = re.search(r'⟨thinking⟩(.*?)⟨/thinking⟩', text, flags=re.DOTALL)
        return match.group(1).strip() if match else ""

    @classmethod
    def extract_summary_reasoning(cls, text: str) -> str:
        """从输出中提取 "## 推理摘要" 段落。"""
        match = re.search(r'## 推理摘要\n(.*?)(?=\n## |\Z)', text, flags=re.DOTALL)
        return match.group(1).strip() if match else ""
```

### 3.7 system prompt 注入（`agents/base.py` 修改）

在 `BaseAgent._build_system_prompt()` 方法末尾（L2634 附近），在 `SKILL_PRIORITY_DECLARATION` 等静态规则之后，追加 CoT 指令：

```python
def _build_system_prompt(
    self,
    mode: str,
    available_tools: Optional[List[str]] = None,
    skill_paths: Optional[List[str]] = None,
    *,
    req: Optional[Request] = None,
) -> str:
    # ... 现有逻辑（stable prompt + 动态内容）...

    # ── R-AUD08: CoT 推理透明度要求（追加到 system prompt 末尾）──
    # 延迟导入避免循环依赖
    from agents.cot_policy import CoTInjectionPolicy
    model_id = getattr(req, "model", self._model) if req else self._model
    has_rc = getattr(self, "_last_had_reasoning_content", False)
    cot_instruction = CoTInjectionPolicy.get_cot_instruction(model_id, has_rc)
    if cot_instruction:
        # 追加到 system prompt 末尾（动态内容区，不影响缓存前缀）
        result_prompt += "\n\n" + cot_instruction

    return result_prompt
```

在 LLM 调用后更新标记（在 `_handle_react()` 中的 `_call_llm_with_tools()` 返回后）：

```python
# 现有代码（约 L1451）
if response.get("reasoning_content"):
    reasoning_parts.append(response["reasoning_content"])
    self._last_had_reasoning_content = True  # ← 新增这一行
```

### 3.8 AuditService 注入（`agents/base.py` + `agents/orchestrator.py` 修改）

**遵循现有 `inject_tool_manager` 模式**（`BaseAgent.inject_tool_manager()` at L467, `AgentOrchestrator.inject_tool_manager()` at L236）：

```python
# agents/base.py 新增方法
def inject_audit_service(self, audit_service: Any) -> None:
    """注入 AuditService，用于 DecisionRecord 持久化。"""
    self._audit_service = audit_service
```

```python
# agents/orchestrator.py 新增方法（参照 inject_tool_manager at L236，使用 _iter_agents()）
def inject_audit_service(self, audit_service: Any) -> None:
    """注入 AuditService 到所有 Agent。"""
    for agent in self._iter_agents():
        if hasattr(agent, 'inject_audit_service'):
            agent.inject_audit_service(audit_service)
```

**在 `api/main.py` lifespan 中初始化**（约 L1591 `_orchestrator.inject_tool_manager(_tool_manager)` 之后）：

```python
from mcp.audit_service import AuditService
_audit_service = AuditService(document_store=_document_store)
_orchestrator.inject_audit_service(_audit_service)
```

### 3.9 AuditService 实现（`mcp/audit_service.py` 新增）

```python
from __future__ import annotations

import hashlib
import hmac
import logging
import os
from typing import Any, Dict, Optional

from agents.decision_record import DecisionRecord

logger = logging.getLogger(__name__)


class AuditService:
    """统一审计服务：DecisionRecord 持久化 + 哈希链管理 + 脱敏。"""

    def __init__(self, document_store: Any):
        self._store = document_store
        self._hmac_secret = os.getenv("AUDIT_HMAC_SECRET", "").encode("utf-8")

    def finalize_record(self, record: DecisionRecord) -> None:
        """最终化一条决策记录：计算哈希、设置链式引用、持久化。"""
        # 1. 获取上一条记录的哈希
        prev_hash = ""
        if hasattr(self._store, "get_prev_record_hash"):
            prev_hash = self._store.get_prev_record_hash(record.trace_id)
        record.prev_record_hash = prev_hash

        # 2. 计算本记录哈希
        record.content_hash = record.compute_hash()

        # 3. 可选 HMAC 签名
        if self._hmac_secret:
            record.signature = hmac.new(
                self._hmac_secret,
                record.content_hash.encode("utf-8"),
                hashlib.sha256,
            ).hexdigest()

        # 4. 持久化
        if hasattr(self._store, "insert_decision_record"):
            self._store.insert_decision_record(record)
        else:
            logger.warning("DocumentStore 不支持 insert_decision_record，DecisionRecord 未持久化")
```

### 3.10 API 端点（`api/main.py` 新增）

> **Phase 分阶段说明**：`_apply_audit_access_control()` 在 Phase 1 中为透传桩函数（直接返回 record），Phase 3 接入 `AuditAccessControl.filter_record()` 后启用完整的三角色脱敏+字段过滤。

```python
# ── 审计 API ─────────────────────────────────────────────────────────────

@app.get("/audit/records", tags=["审计"], dependencies=[Depends(require_user)])
async def list_audit_records(
    trace_id: Optional[str] = None,
    user_id: Optional[str] = None,
    session_id: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    tier: str = "hot",
    limit: int = 50,
    offset: int = 0,
    principal: Principal = Depends(require_user),
):
    """查询决策审计记录。
    
    普通用户只能查询自己的记录。
    审计员和管理员可查询全部。
    """
    if _document_store is None:
        raise HTTPException(503, "审计服务未初始化")

    # 访问控制：普通用户只能查自己的
    target_user_id = user_id
    if principal.is_admin or "auditor" in getattr(principal, "roles", ()):
        target_user_id = user_id  # 管理员/审计员可指定 user_id
    else:
        target_user_id = principal.user_id  # 普通用户强制查自己

    if trace_id:
        record = _document_store.get_decision_record(trace_id)
        if record is None:
            raise HTTPException(404, "决策记录不存在")
        # 脱敏 + 访问控制
        return _apply_audit_access_control(record, principal)

    records = _document_store.list_decision_records(
        user_id=target_user_id,
        session_id=session_id,
        date_from=date_from,
        date_to=date_to,
        tier=tier,
        limit=limit,
        offset=offset,
    )
    # 脱敏 + 访问控制
    return {
        "records": [_apply_audit_access_control(r, principal) for r in records],
        "total": len(records),
    }


@app.get("/audit/verify-chain", tags=["审计"], dependencies=[Depends(require_admin)])
async def verify_audit_chain(
    from_trace_id: str,
    to_trace_id: str = "",
):
    """验证审计记录的哈希链完整性（管理员专用）。"""
    if _document_store is None:
        raise HTTPException(503, "审计服务未初始化")
    result = _document_store.verify_hash_chain(from_trace_id, to_trace_id or from_trace_id)
    return result
```

### 3.11 测试策略

```text
tests/
  test_decision_record.py        # 新增：35 条测试
    ├─ test_decision_step_serialization          # 5 条
    ├─ test_decision_record_hash_computation     # 5 条
    ├─ test_decision_record_from_react_traces    # 3 条
    ├─ test_decision_record_persistence          # 5 条
    ├─ test_audit_api_query_by_trace_id          # 3 条
    ├─ test_audit_api_query_by_user_id           # 3 条
    ├─ test_audit_api_query_by_date_range        # 3 条
    ├─ test_cot_policy_native_reasoning          # 2 条
    ├─ test_cot_policy_tag_based                 # 2 条
    ├─ test_cot_policy_summary_based             # 2 条
    └─ test_cot_tag_stripping                    # 2 条
```

---

## 4. Phase 2（P0）：不可篡改 + 护栏内嵌

### 4.1 文件结构

```text
mcp/
  └── audit_service.py           # 修改（从 Phase 1）：增加 finalized 守卫

storage/
  └── document_store.py          # 修改：增加 verify_hash_chain / is_record_finalized / 防篡改守卫

agents/
  ├── guardrails.py              # 修改：GuardrailResult 增加 to_dict()
  └── base.py                    # 修改：ReAct 循环中收集护栏结果

api/
  └── main.py                    # 修改：PUT/DELETE /audit/records/{trace_id} 返回 403
```

### 4.2 防篡改守卫（`storage/document_store.py`）

```python
def insert_decision_record(self, record: DecisionRecord) -> None:
    """写入一条已 finalize 的决策记录。不可 UPDATE，不可 DELETE。"""
    with self._connect() as conn:
        # 检查是否已存在（幂等写入保护）
        existing = conn.execute(
            "SELECT status FROM decision_records WHERE trace_id = ?",
            (record.trace_id,),
        ).fetchone()
        if existing:
            if existing["status"] == "finalized":
                raise ValueError(f"DecisionRecord {record.trace_id} 已 finalize，不可覆盖")
            # 如果状态是 'recording'，允许更新为 finalized
            conn.execute("DELETE FROM decision_records WHERE trace_id = ?", (record.trace_id,))

        conn.execute(
            """INSERT INTO decision_records (...) VALUES (...)""",
            (...),
        )


def is_record_finalized(self, trace_id: str) -> bool:
    """检查记录是否已 finalized。"""
    with self._connect() as conn:
        row = conn.execute(
            "SELECT status FROM decision_records WHERE trace_id = ?",
            (trace_id,),
        ).fetchone()
        return row is not None and row["status"] == "finalized"


def verify_hash_chain(self, from_trace_id: str, to_trace_id: str = "") -> Dict[str, Any]:
    """验证哈希链完整性。"""
    target = to_trace_id or from_trace_id
    with self._connect() as conn:
        # 从 from 开始按时间顺序遍历
        rows = conn.execute(
            """SELECT trace_id, content_hash, prev_record_hash
               FROM decision_records
               WHERE created_at >= (SELECT created_at FROM decision_records WHERE trace_id = ?)
                 AND created_at <= (SELECT created_at FROM decision_records WHERE trace_id = ?)
               ORDER BY created_at ASC""",
            (from_trace_id, target),
        ).fetchall()

    for i in range(1, len(rows)):
        current = rows[i]
        previous = rows[i - 1]
        if current["prev_record_hash"] != previous["content_hash"]:
            return {
                "valid": False,
                "broken_at": current["trace_id"],
                "expected": previous["content_hash"],
                "actual": current["prev_record_hash"],
                "message": f"哈希链在 {current['trace_id']} 处断裂",
            }

    return {"valid": True, "chain_length": len(rows)}
```

### 4.3 护栏结果收集

**分两步实现**：

**Step 1 — 扩展 `PreExecDecision`**（`agents/pre_execution_pipeline.py` 修改）：

在 `PreExecDecision` dataclass 中新增 `guardrail_checks` 字段，并在 `evaluate()` 方法的第1层（护栏层）收集结果：

```python
@dataclass
class PreExecDecision:
    # ... 现有字段 ...
    guardrail_checks: List[Dict[str, Any]] = field(default_factory=list)
    # 格式: [{"check_name": "write_document_path_safety", "check_type": "tool",
    #          "passed": True, "tripwire_triggered": False, "reason": ""}]
```

在 `PreExecutionPipeline.evaluate()` 的护栏检查循环中（约 L130）：

```python
# 现有代码：
# for guardrail in get_guardrails_for_tool(tool_name):
#     result = guardrail.check(params, context)

guardrail_checks = []
for guardrail in get_guardrails_for_tool(tool_name):
    result = guardrail.check(params, context)
    guardrail_checks.append({
        "check_name": guardrail.name,
        "check_type": guardrail.type.value,
        "passed": result.allowed,
        "tripwire_triggered": result.tripwire_triggered,
        "reason": result.reason,
    })
    if not result.allowed:
        # ... 现有阻断逻辑 ...
        decision.guardrail_checks = guardrail_checks  # 阻断时也要记录已执行的护栏
        return decision

# 通过时附加护栏结果
decision.guardrail_checks = guardrail_checks
```

**Step 2 — 在 `_handle_react()` 中传递护栏结果到 `ToolTrace`**（`agents/base.py` 修改）：

`PreExecutionPipeline` 由 `MCPToolManager.call()` 内部调用。为将护栏结果传递到 `_handle_react()` 层，采用**最简单方案**：在 `ToolTrace` 中新增 `guardrail_results` 字段，由 `MCPToolManager.call()` 在返回前写入。

```python
# agents/react_executor.py: ToolTrace 新增字段
@dataclass
class ToolTrace:
    # ... 现有字段 ...
    guardrail_results: List[Dict[str, Any]] = field(default_factory=list)
    # 格式同 GuardrailCheckResult.to_dict()
```

```python
# mcp/tool_manager.py: 在 call() 方法中，pipeline 评估后写入 trace
# （伪代码，具体位置取决于 tool_manager 内部实现）
if pipeline_decision:
    trace.guardrail_results = pipeline_decision.guardrail_checks
```

在 `_handle_react()` 构建 `DecisionStep` 时（Phase 1 中已添加的逻辑），自动从 `ToolTrace.guardrail_results` 读取并写入 `DecisionStep.guardrail_checks`。

**降级方案**（如果 `MCPToolManager` 改动范围太大）：
- 在 `BaseAgent._handle_react()` 中直接调用 `get_guardrails_for_tool(tool_name)` 获取护栏结果（会有一次重复检查，但开销可忽略）
- 护栏框架已设计为幂等（纯函数 check），重复调用不影响系统行为

### 4.4 API 防篡改保护（`api/main.py`）

```python
@app.put("/audit/records/{trace_id}", tags=["审计"], dependencies=[Depends(require_admin)])
async def update_audit_record(trace_id: str):
    """禁止修改已 finalize 的审计记录。"""
    if _document_store is None:
        raise HTTPException(503, "审计服务未初始化")
    if _document_store.is_record_finalized(trace_id):
        raise HTTPException(403, "审计记录已 finalize，不可修改")
    raise HTTPException(404, "审计记录不存在或未 finalize")


@app.delete("/audit/records/{trace_id}", tags=["审计"], dependencies=[Depends(require_admin)])
async def delete_audit_record(trace_id: str):
    """禁止删除已 finalize 的审计记录。"""
    if _document_store is None:
        raise HTTPException(503, "审计服务未初始化")
    if _document_store.is_record_finalized(trace_id):
        raise HTTPException(403, "审计记录已 finalize，不可删除")
    raise HTTPException(404, "审计记录不存在或未 finalize")
```

### 4.5 测试策略

```text
tests/
  test_decision_audit.py         # 新增：25 条测试
    ├─ test_hash_chain_integrity               # 5 条
    ├─ test_hash_chain_break_detection          # 3 条
    ├─ test_finalized_record_reject_update      # 3 条
    ├─ test_finalized_record_reject_delete      # 3 条
    ├─ test_guardrail_result_serialization      # 3 条
    ├─ test_guardrail_in_decision_record        # 3 条
    └─ test_verify_chain_api                   # 5 条
```

---

## 5. Phase 3（P1）：分级存储 + 访问控制

### 5.1 文件结构

```text
mcp/
  └── audit_storage.py           # 新增：AuditStorageManager（热/温/冷三级存储）
  └── audit_service.py           # 修改：接入 AuditStorageManager 和 AuditAccessControl

core/
  └── audit_access.py            # 新增：AuditAccessControl（三角色权限模型 + 脱敏）

api/
  └── main.py                    # 修改：lifespan 中启动 AuditStorageManager 后台任务
```

### 5.2 AuditStorageManager（`mcp/audit_storage.py`）

```python
class AuditStorageManager:
    """决策记录分级存储管理器。

    热存储：SQLite（30 天内）
    温存储：JSONL.gz 压缩归档（30 天 - 2 年）
    冷存储：S3/MinIO + Object Lock（2 年以上）
    """

    HOT_RETENTION_DAYS = int(os.getenv("AUDIT_HOT_RETENTION_DAYS", "30"))
    WARM_RETENTION_DAYS = int(os.getenv("AUDIT_WARM_RETENTION_DAYS", "730"))  # 2 年
    MIGRATION_INTERVAL_HOURS = int(os.getenv("AUDIT_MIGRATION_INTERVAL_HOURS", "6"))

    def __init__(self, document_store: Any):
        self._store = document_store
        self._warm_dir = Path(os.getenv("AUDIT_WARM_DIR", "./data/audit/warm"))
        self._cold_bucket = os.getenv("AUDIT_COLD_S3_BUCKET", "")

    async def start(self) -> None:
        """启动后台迁移任务。"""
        asyncio.create_task(self._migration_loop())

    async def _migration_loop(self) -> None:
        while True:
            await self._migrate_hot_to_warm()
            await self._migrate_warm_to_cold()
            await asyncio.sleep(self.MIGRATION_INTERVAL_HOURS * 3600)

    async def _migrate_hot_to_warm(self) -> int:
        """将超过 HOT_RETENTION_DAYS 的记录从 SQLite 迁移到 JSONL.gz。"""
        ...

    async def _migrate_warm_to_cold(self) -> int:
        """将超过 WARM_RETENTION_DAYS 的记录从 JSONL.gz 迁移到 S3/MinIO。"""
        ...

    async def query(self, trace_id: str, tier: str = "auto") -> Optional[Dict]:
        """跨三级存储查询单条记录。"""
        ...
```

### 5.3 AuditAccessControl（`core/audit_access.py`）

```python
class AuditAccessControl:
    """审计访问控制：三角色权限模型 + 字段级脱敏。"""

    # 按角色定义可见字段（include 白名单优先；exclude 为文档化参考，非运行时使用）
    _ROLE_FIELDS = {
        "user": {  # 普通用户
            "include": {"trace_id", "session_id", "timestamp", "total_duration_ms",
                         "final_output", "confidence_score", "model_version", "agent_type",
                         "compliance_flags"},
        },
        "auditor": {  # 审计员
            "include": set(),  # 空 = 全部
            "exclude": set(),  # 空 = 不排除
            "redact": True,    # 但需要脱敏
        },
        "admin": {  # 管理员
            "include": set(),
            "exclude": set(),
            "redact": False,   # 不脱敏
        },
    }

    _SENSITIVE_PARAM_KEYS = {
        "api_key", "token", "password", "secret", "credential",
        "authorization", "access_key", "private_key",
    }

    @classmethod
    def filter_record(cls, record: Dict[str, Any], principal: Principal) -> Dict[str, Any]:
        """根据调用者角色过滤和脱敏记录。"""
        role = cls._get_role(principal)
        config = cls._ROLE_FIELDS[role]

        if config["include"]:
            record = {k: v for k, v in record.items() if k in config["include"]}

        if config.get("redact", True):
            record = cls._redact(record)

        # 步骤级脱敏
        if "steps" in record:
            record["steps"] = [
                cls._redact_step(s, role) for s in record["steps"]
            ]

        # 普通用户看不到顶层的 reasoning/guardrail_checks（steps 中已处理）
        if role == "user":
            record.pop("guardrail_checks", None)
            record.pop("content_hash", None)
            record.pop("prev_record_hash", None)
            record.pop("signature", None)

        return record

    @classmethod
    def _redact_step(cls, step: Dict[str, Any], role: str) -> Dict[str, Any]:
        """对单个步骤进行脱敏。普通用户看不到 reasoning/tool_params/guardrail_checks。"""
        if role == "user":
            step.pop("reasoning", None)
            step.pop("tool_params", None)
            step.pop("guardrail_checks", None)
        if "tool_params" in step and role != "admin":
            step["tool_params"] = cls._redact_params(step["tool_params"])
        return step

    @classmethod
    def _redact(cls, record: Dict[str, Any]) -> Dict[str, Any]:
        """脱敏处理。"""
        if "user_id" in record:
            record["user_id"] = cls._redact_user_id(record["user_id"])
        if "tool_params" in record:
            record["tool_params"] = cls._redact_params(record["tool_params"])
        return record

    @staticmethod
    def _redact_user_id(user_id: str) -> str:
        if len(user_id) <= 4:
            return user_id[:2] + "****"
        return user_id[:4] + "****" + hashlib.sha256(user_id.encode()).hexdigest()[:4]

    @classmethod
    def _redact_params(cls, params_str: str) -> str:
        try:
            params = json.loads(params_str)
        except json.JSONDecodeError:
            return params_str
        for key in params:
            if key.lower() in cls._SENSITIVE_PARAM_KEYS:
                params[key] = "***REDACTED***"
        return json.dumps(params, ensure_ascii=False)

    @staticmethod
    def _get_role(principal: Principal) -> str:
        if principal.is_admin:
            return "admin"
        # Principal 使用 roles tuple，审计员通过 "auditor" in roles 判断
        if "auditor" in getattr(principal, "roles", ()):
            return "auditor"
        return "user"
```

### 5.4 测试策略

```text
tests/
  test_audit_storage.py          # 新增：10 条测试
  test_audit_access.py           # 新增：10 条测试
    ├─ test_user_role_field_visibility        # 3 条
    ├─ test_auditor_role_field_visibility     # 3 条
    ├─ test_admin_role_field_visibility       # 2 条
    ├─ test_user_id_redaction                 # 3 条
    └─ test_sensitive_param_redaction         # 2 条
```

---

## 6. 风险与缓解

| 风险 | 影响 | 概率 | 缓解措施 |
|------|------|------|---------|
| `DecisionRecord` 构建增加请求延迟 | 用户体验下降 | 中 | 哈希计算 < 1ms；JSON 序列化异步执行；不阻塞 API 响应 |
| `decision_records` 表数据量增长过快 | 存储压力 | 中 | 分级存储自动迁移；JSONL.gz 压缩比 > 5:1 |
| 哈希链断裂（并发写入导致 prev_record_hash 不一致） | 合规审计失败 | 低 | 写入时使用 SQLite 事务 + `ORDER BY created_at` 确定顺序 |
| 冷存储 S3/MinIO 不可用 | 历史记录无法查询 | 低 | 降级为本地压缩归档；查询时检查多级存储 |
| CoT 注入导致 prompt 过长 | 超出 context window | 低 | CoT 指令约 200 tokens，可配置开关 |

---

## 7. 后续工作（本文档范围外）

- **R-AUD07 合规标记与导出**（Phase 4 / P2）：PDF 审计报告生成、合规标签自动标记
- **与外部 SIEM 集成**：将 DecisionRecord 推送到 Splunk/ELK 等外部审计平台
- **实时审计告警**：护栏阻断时触发飞书/钉钉通知审计员
- **审计数据保留策略自动化**：基于 compliance_flags 自动调整保留期限（GDPR 3 年 vs SOX 7 年）
