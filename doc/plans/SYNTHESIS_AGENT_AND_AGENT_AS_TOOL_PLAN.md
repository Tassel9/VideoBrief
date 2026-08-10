# DocFlow — 并行结果 LLM 综合 + Agent-as-Tool 需求分解与实施计划

日期：2026-06-11（2026-06-10 修订：R-MA05 状态更正、计划瘦身）

> 文档定位：R-SYN（并行结果 LLM 综合）的完整需求分解、技术方案、改动清单和测试策略；
> R-MA05（Agent-as-Tool）的代码现状说明和待补充集成工作。
> 前置依赖：Phase 1-4 代码均已落地，全量 395 条测试 PASS。
> 关联文档：`MULTI_AGENT_COLLABORATION_REQUIREMENT.md`（需求定义）、`CHAT_RESPONSE_TRACE_REQUIREMENT.md`（综合报告可作为 trace step）、`MA_IMPLEMENTATION_TRACKER.md`（实施进度）。

---

## 一、需求总览

| 编号 | 需求 | 来源 | 当前状态 |
|------|------|------|----------|
| **R-SYN** (即 R-MA09) | 并行结果 LLM 综合（SynthesisAgent） | 第 3 章对照分析发现缺口 | � 已完成（2026-06-10） |
| **R-MA05** | Agent-as-Tool 互调机制 | `MULTI_AGENT_COLLABORATION_REQUIREMENT.md` §R-MA05 | 🟢 已完成（`agents/agent_tool.py` ✅；Orchestrator 集成 ✅；function calling 链路 ✅） |

---

## 二、R-SYN：并行结果 LLM 综合（SynthesisAgent）

### 2.1 问题诊断

当前代码中并行 Agent 执行后的结果合并是**纯字符串拼接**：

```python
# orchestrator.py — run_parallel() 当前实现
combined = "\n\n".join(parts) if parts else "抱歉，所有 Agent 均处理失败。"
```

```python
# orchestrator.py — _run_with_supervisor() 当前实现
combined = "\n\n".join(parts) if parts else "抱歉，所有子任务均处理失败。"
```

**问题**：
1. 各 Agent 输出可能矛盾（如 TechnicalAgent 说"接口正常"，ReviewAgent 说"存在风险"），拼接不做冲突消解
2. 没有统一的报告结构和归属标注
3. 直接暴露 `[technical]\n...` `[review]\n...` 标签给最终用户，体验差
4. 不符合第 3 章 Google ADK 最佳实践：`SynthesisAgent` 做结构化综合报告

### 2.2 解决方案

新增 `SynthesisAgent`，在并行/ DAG 执行完成后、返回用户前，用一次 LLM 调用将多 Agent 输出综合为**单一结构化报告**。

```
当前流程:
  run_parallel() → asyncio.gather → "\n\n".join(parts) → 返回

新流程:
  run_parallel() → asyncio.gather → SynthesisAgent.synthesize() → 返回结构化报告
```

### 2.3 SynthesisAgent 设计

```python
# agents/synthesis_agent.py — 新增

@dataclass
class SynthesisInput:
    """综合输入：原始问题 + 多个 Agent 的输出。"""
    question: str
    agent_outputs: List[AgentOutput]   # 每个 Agent 的输出

@dataclass
class AgentOutput:
    agent_type: str          # "technical" | "review" | "general"
    agent_name: str          # 人类可读名称，如 "文档分析专家"
    content: str             # Agent 原始输出
    success: bool
    confidence: float = 1.0

@dataclass
class SynthesisResult:
    content: str             # 综合后的最终回答
    source_map: Dict[str, str]  # {结论片段 → 来源 Agent}
    conflicts: List[str]     # 检测到的矛盾点（如有）


class SynthesisAgent:
    """LLM 驱动的并行结果综合器。
    
    职责：将多个 Agent 的独立输出综合为单一、连贯、有归属标注的结构化报告。
    不生成新内容，只做"综合"——所有事实必须追溯到源 Agent 输出。
    检测矛盾时不自行裁决，而是标注双方观点供用户判断。
    """

    SYNTHESIS_PROMPT = """你是文档处理结果综合专家。你的任务是将多个专家的独立分析结果综合为一份统一的结构化报告。

**核心原则**：
1. 所有事实必须来自下面提供的专家输出，不得添加任何外部知识
2. 当专家意见一致时，合并表述，标注"据 [专家名] 分析"
3. 当专家意见矛盾时，不做裁决，并列呈现双方观点并标注"⚠️ 观点分歧"
4. 每个专家都有独特的分析视角，不要丢弃任何一方的有效信息
5. 使用清晰的标题层级组织报告结构

**输入**：
- 用户原始问题：{question}
- 各专家分析结果：
{agent_outputs}

**输出格式**（仅输出以下格式的报告，不要添加任何前言后语）：

## 综合报告

### 概述
[2-3 句话概括各专家分析的主要结论，标注来源]

### 详细分析
[按主题组织，融合各专家观点]

### ⚠️ 观点分歧（如有）
[列出矛盾点，标注双方观点和来源]

### 关键发现
[用列表列出最重要的 3-5 个发现，每条标注来源专家]

### 建议（如有）
[综合各专家建议，标注来源]
"""

    def __init__(self, client: AsyncLLMClient, model: str = "deepseek-v4-flash"):
        self._client = client
        self._model = model

    async def synthesize(self, inputs: SynthesisInput) -> SynthesisResult:
        """综合多个 Agent 输出为单一报告。"""
        # 构建 agent_outputs 文本
        outputs_text = ""
        for i, ao in enumerate(inputs.agent_outputs):
            status = "✅" if ao.success else "❌ 失败"
            outputs_text += (
                f"\n--- 专家 {i+1}: {ao.agent_name} ({ao.agent_type}) {status} ---\n"
                f"{ao.content}\n"
            )

        prompt = self.SYNTHESIS_PROMPT.format(
            question=inputs.question,
            agent_outputs=outputs_text,
        )

        # 调用 LLM
        resp = await self._client.messages.create(
            model=self._model,
            max_tokens=4096,  # 3+ Agent 综合时 3072 可能不足，上调至 4096
            system="你是 DocFlow 文档处理结果综合专家。只做综合，不生成新事实。",
            messages=[{"role": "user", "content": prompt}],
        )
        
        content = resp.content[0].text
        
        # 检测矛盾（简单关键词检测，后续可升级为 LLM 判定）
        conflicts = self._detect_conflicts(inputs.agent_outputs)
        
        return SynthesisResult(
            content=content,
            source_map={},  # TODO: Phase 2 用结构化输出追踪来源
            conflicts=conflicts,
        )

    def _detect_conflicts(self, outputs: List[AgentOutput]) -> List[str]:
        """检测 Agent 输出间的潜在矛盾。简单关键词方法。"""
        # TODO Phase 2: 用轻量 LLM 调用做矛盾检测
        conflicts = []
        # 目前返回空，等有真实 case 后再设计检测规则
        return conflicts
```

### 2.4 集成点改动

> **注意**：`synthesize` 参数默认值设为 `False`，与 §7 环境变量 `SYNTHESIS_ENABLED=false` 保持一致。
> 用户通过 `enable_synthesis()` 显式启用后，该参数才生效。

#### 辅助方法

```python
# orchestrator.py — 新增辅助方法

@staticmethod
def _agent_display_name(agent_type: AgentType) -> str:
    """AgentType → 人类可读名称映射。"""
    _NAMES = {
        AgentType.GENERAL:   "文档问答专家",
        AgentType.TECHNICAL: "文档分析专家",
        AgentType.REVIEW:    "文档审校专家",
        AgentType.ESCALATION: "人工复核",
    }
    return _NAMES.get(agent_type, agent_type.value)

def _fallback_combine(self, agent_outputs: List[AgentResponse]) -> str:
    """降级拼接：当 SynthesisAgent 不可用或失败时使用。
    保留现有 `[agent_type]\ncontent` 格式作为降级输出。
    """
    parts = []
    for r in agent_outputs:
        if isinstance(r, AgentResponse) and r.success:
            parts.append(f"[{r.agent_type.value}]\n{r.content}")
    return "\n\n".join(parts) if parts else "抱歉，所有 Agent 均处理失败。"
```

#### 改动 1：`run_parallel()` 增加综合步骤

```python
# orchestrator.py — run_parallel() 修改后

async def run_parallel(
    self, req: Request, agent_types: List[AgentType],
    synthesize: bool = False,  # 新增参数，默认不启用（需先 enable_synthesis()）
) -> OrchestratorResult:
    t0 = time.monotonic()
    tasks = [self._execute(req, at) for at in agent_types]
    responses = await asyncio.gather(*tasks, return_exceptions=True)

    # 收集结果
    agent_outputs = []
    agent_outputs_structured = []
    for r in responses:
        if isinstance(r, AgentResponse):
            agent_outputs.append(r)
            if r.success:
                agent_outputs_structured.append(AgentOutput(
                    agent_type=r.agent_type.value,
                    agent_name=self._agent_display_name(r.agent_type),
                    content=r.content,
                    success=True,
                ))

    # ★ 新逻辑：LLM 综合
    if synthesize and self._synthesis_agent and len(agent_outputs_structured) > 1:
        try:
            synth_input = SynthesisInput(
                question=req.message,
                agent_outputs=agent_outputs_structured,
            )
            synth_result = await self._synthesis_agent.synthesize(synth_input)
            combined = synth_result.content
        except Exception as ex:
            logger.error(f"SynthesisAgent 综合失败: {ex}，降级为拼接")
            combined = self._fallback_combine(agent_outputs)
    else:
        combined = self._fallback_combine(agent_outputs)

    # ... 其余不变
```

#### 改动 2：`_run_with_supervisor()` 增加综合步骤

DAG 执行结果同样经过 SynthesisAgent 综合。与 `run_parallel()` 的区别在于：
- DAG 结果来自 `dag_result.results: List[TaskResult]`，每个 `TaskResult` 包含 `response: AgentResponse`
- 需要先将 `TaskResult` 转为 `AgentOutput` 再送入 SynthesisAgent
- DAG 任务可能有依赖关系（非完全并行），SynthesisAgent 不需要感知拓扑，只综合最终输出

```python
# orchestrator.py — _run_with_supervisor() 修改后的合并部分

# 收集 AgentOutput（替代原有的 parts 拼接）
agent_outputs = []
agent_outputs_structured = []
for tr in dag_result.results:
    if tr.response:
        agent_outputs.append(tr.response)
        if tr.success and tr.response.success:
            agent_outputs_structured.append(AgentOutput(
                agent_type=tr.response.agent_type.value,
                agent_name=self._agent_display_name(tr.response.agent_type),
                content=tr.response.content,
                success=True,
            ))

if self._synthesis_agent and len(agent_outputs_structured) > 1:
    try:
        synth_input = SynthesisInput(
            question=req.message,
            agent_outputs=agent_outputs_structured,
        )
        synth_result = await self._synthesis_agent.synthesize(synth_input)
        combined = synth_result.content
    except Exception as ex:
        logger.error(f"SynthesisAgent 综合失败: {ex}，降级为拼接")
        combined = self._fallback_combine(agent_outputs)
else:
    combined = self._fallback_combine(agent_outputs)
```

#### 改动 3：新增 `enable_synthesis()` 方法

```python
# orchestrator.py — 新增方法

def enable_synthesis(self, synthesis_model: Optional[str] = None) -> None:
    """启用并行结果 LLM 综合。"""
    from agents.synthesis_agent import SynthesisAgent
    self._synthesis_agent = SynthesisAgent(self._client, model=synthesis_model or self._model)
    self._synthesis_enabled = True
    logger.info(f"SynthesisAgent 已启用 (model={synthesis_model or self._model})")
```

### 2.5 改动文件清单

| 文件 | 改动 | 说明 |
|------|------|------|
| `agents/synthesis_agent.py` | **新增** | SynthesisAgent 类 + AgentOutput/SynthesisInput/SynthesisResult 数据结构 |
| `agents/orchestrator.py` | 修改 | `run_parallel()` 和 `_run_with_supervisor()` 增加综合步骤；新增 `enable_synthesis()`、`_fallback_combine()`、`_agent_display_name()`；`__init__` 补充 `_synthesis_agent` / `_synthesis_enabled` |
| `api/main.py` | 修改 | lifespan 中可选调用 `_orchestrator.enable_synthesis()` |
| `tests/test_synthesis_agent.py` | **新增** | 综合质量测试 + mock LLM 测试 |

### 2.6 测试策略

| Case ID | 场景 | Mock | 预期行为 |
|---------|------|------|---------|
| SYN01 | 两个 Agent 输出一致 | mock LLM 返回综合报告 | 合并表述，标注来源 |
| SYN02 | Agent 输出矛盾（A 说正常，B 说有问题） | mock LLM | 并列呈现，标注"⚠️ 观点分歧" |
| SYN03a | 只派发了 1 个 Agent | 直接穿透 | 不调综合（优化），直接返回 |
| SYN03b | 派发多个 Agent 但仅 1 个成功 | 降级拼接 | 不调综合（`>1` 条件不满足），走 `_fallback_combine` |
| SYN04 | SynthesisAgent LLM 调用失败 | 抛异常 | 降级为 `_fallback_combine()` 拼接 |
| SYN05 | 三个以上 Agent 输出 | mock LLM | 综合报告覆盖所有来源 |
| SYN06 | 综合不引入幻觉 | 验证 | 综合报告中每条事实可追溯到源 Agent 输出 |
| SYN07 | SynthesisAgent 与 Orchestrator 端到端集成 | 真实（或集成 mock）LLM | `run_parallel()` → SynthesisAgent → `OrchestratorResult.response` 为综合报告 |

### 2.7 与 Critic 的执行顺序

当 Critic 和 SynthesisAgent 同时启用时，执行顺序为：

```
并行 Agent 执行 → (可选) Critic 审查-修订各 Agent 输出 → SynthesisAgent 综合 → 返回
```

即 **SynthesisAgent 在 Critic 之后**执行：综合的输入是 Critic 修订后的最终输出，而非原始输出。
若 Critic 未启用，则综合各 Agent 原始输出。

### 2.8 性能考量

| 项目 | 估值 |
|------|------|
| SynthesisAgent 单次调用延迟 | ~1-2s（取决于模型） |
| 端到端延迟增加 | +1-2s（在并行执行之后，顺序追加） |
| Token 消耗增加 | ~500-1500 tokens/次（输入多 Agent 输出 + 输出综合报告） |
| `max_tokens` 建议 | **4096**（3+ Agent 综合时确保不截断） |
| 优化方向 | 单 Agent 时不调综合；综合模型可设更便宜的轻量模型 |

---

## 三、R-MA05：Agent-as-Tool 互调机制 — 代码现状与待补充工作

> **2026-06-10 修订**：本章替代原计划的完整实施方案。`agents/agent_tool.py` 代码已完成（200 行），
> `tests/test_phase3_4.py` 中 8 个 AgentTool 测试全部通过。以下记录当前代码现实和仍需补充的集成工作。

### 3.1 已完成的代码

| 文件 | 状态 | 内容 |
|------|------|------|
| `agents/agent_tool.py` | ✅ 已完成 | `AgentTool` 类、`AgentToolResult`、`call()`、`to_tool()`、`_mcp_handler()`、`to_dict()` |
| `tests/test_phase3_4.py` | ✅ 已完成 | 8 个 AgentTool 测试用例（创建、成功调用、缺参数、深度超限、深度合法、异常、to_tool 转换、序列化） |

**现有 `AgentTool` 关键特性**：
- 深度保护：`MAX_AGENT_TOOL_DEPTH = 2`，通过 `context["depth"]` 传递
- MCP 兼容：`to_tool()` 返回标准 `Tool` dataclass，已解决类型兼容问题（原计划 §3.3 中担心的方案 A/B 已落实为方案 A）
- 上下文隔离：使用独立 `Request(conv_id="agent_tool")` 调用 `agent.handle()`
- 不依赖 Orchestrator：直接调用 Agent 的 `handle()` 方法
- 无调用历史追踪（与计划中设想的 `AgentToolCall` 不同，实际使用 `AgentToolResult`）

### 3.2 待补充的集成工作

| # | 缺失项 | 影响 | 优先级 |
|---|--------|------|--------|
| 1 | **`orchestrator.enable_agent_tools()` 不存在** | AgentTool 无法通过 Orchestrator 统一管理和启用 | 🟡 P2 |
| 2 | **`BaseAgent._agent_tools` 字典不存在** | Agent 无法声明自己可调用哪些 AgentTool | 🟡 P2 |
| 3 | **`BaseAgent._call_llm()` 不支持 `tools` 参数** | LLM 无法自主通过 function calling 触发 AgentTool；只能程序化调用 | 🟡 P2 |
| 4 | **AgentTool 绕过 Critic**（调用 `agent.handle()` 而非 `_review_and_revise()`） | 被 AgentTool 调用的 Agent 输出不经 Critic 审查 | 🟢 有意设计，需在注释中说明 |
| 5 | **缺少端到端集成测试** | 现有测试仅覆盖 AgentTool 单元，未覆盖 Orchestrator → AgentTool 完整链路 | 🟡 P2 |

**建议**：以上 5 项作为 R-MA05 的 Phase 2 补充，在 R-SYN 完成后启动。预估工作量 2-3 小时。

### 3.3 现有 AgentTool 使用示例

```python
# AgentTool 已可独立使用（无需 Orchestrator 集成）
from agents.agent_tool import AgentTool
from agents.review_agent import ReviewAgent

review_agent = ReviewAgent(client, model)
tool = AgentTool(
    agent=review_agent,
    description="文档审校：检查错别字、病句、格式问题",
)

# 程序化调用
result = await tool.call({"input": "请审校这段文本..."})
print(result.content)

# 注册到 MCPToolManager
mcp_tool = tool.to_tool()
tool_manager.register(mcp_tool)
```

---

## 四、实施顺序与依赖关系

```
                       ┌─────────────────────────┐
                       │   Phase 1-4 已完成       │
                       │ (R-MA01 ~ R-MA06)        │
                       │ 全量 152 测试 PASS        │
                       └───────────┬─────────────┘
                                   │
                ┌──────────────────┼──────────────────┐
                ▼                                     ▼
     ┌─────────────────────┐              ┌─────────────────────┐
     │  R-SYN (R-MA09)     │              │  R-MA05 补充集成     │
     │  SynthesisAgent     │              │  enable_agent_tools  │
     │  🔴 新需求，本文档   │              │  BaseAgent._agent_   │
     │     为实施计划       │              │  tools + function    │
     │                      │              │  calling 链路        │
     │  改动小、独立性强     │              │  🟡 P2，等 R-SYN    │
     │  建议优先实施         │              │     完成后启动      │
     └─────────────────────┘              └─────────────────────┘
```

**建议实施顺序**：R-SYN 先做（改动小、风险低、独立性强），R-MA05 补充集成后做。

---

## 五、步骤分解

### 5.1 R-SYN 实施步骤（预估 4-6 小时）

| 步骤 | 内容 | 产出 |
|------|------|------|
| **Step 1** | 新建 `agents/synthesis_agent.py` | SynthesisAgent + AgentOutput/SynthesisInput/SynthesisResult |
| **Step 2** | 修改 `orchestrator.py`：`run_parallel()` 增加综合步骤 | 向后兼容，默认不启用 |
| **Step 3** | 修改 `orchestrator.py`：`_run_with_supervisor()` 增加综合步骤 | DAG 结果综合 |
| **Step 4** | 新增 `enable_synthesis()` + `_fallback_combine()` + `_agent_display_name()` | 可选启用 + 降级保护 + 名称映射 |
| **Step 5** | 修改 `api/main.py`：lifespan 中可选启用 | `SYNTHESIS_ENABLED=true` 环境变量控制 |
| **Step 6** | 编写 `tests/test_synthesis_agent.py`（7 case：SYN01-SYN07） | 覆盖综合质量 + 降级 + Critic 协作 |
| **Step 7** | 运行全量回归测试 | `python -m pytest tests/ -v` |

### 5.2 R-MA05 补充集成步骤（预估 2-3 小时，P2，R-SYN 之后）

| 步骤 | 内容 | 产出 |
|------|------|------|
| **Step 1** | `orchestrator.py` 新增 `enable_agent_tools()` | AgentTool 统一注册入口 |
| **Step 2** | `base.py` 新增 `_agent_tools` + `register_agent_tool()` | Agent 可声明依赖 |
| **Step 3** | `base.py` `_call_llm()` 增加 `tools` 参数支持 | LLM function calling 触发链路 |
| **Step 4** | 编写端到端集成测试 | Orchestrator → AgentTool 完整链路验证 |

---

## 六、风险与缓解

| 风险 | 影响 | 缓解 |
|------|------|------|
| SynthesisAgent 引入幻觉 | 综合报告中添加了源 Agent 没有的事实 | Prompt 强调"不得添加外部知识"；测试 SYN06 验证 |
| 综合增加延迟 | 端到端延迟 +1-2s | 单 Agent 不调综合；可选轻量模型；环境变量控制开关 |
| 综合与 Critic 顺序冲突 | Critic 修订后的输出再综合 vs 综合后再 Critic，结果不同 | 明确顺序：Critic 先于 Synthesis（§2.7） |
| `max_tokens` 不足 | 3+ Agent 综合时输出截断 | 设为 4096；或动态根据 Agent 数量调整 |
| ~~AgentTool 递归失控~~ | ~~无限嵌套调用~~ | ✅ 已在 `agent_tool.py` 中实现 MAX_DEPTH=2 |
| ~~AgentTool 上下文污染~~ | ~~被调用 Agent 上下文泄漏~~ | ✅ 已使用独立 `conv_id` 隔离 |
| ~~AgentTool 与 Tool 类型不兼容~~ | ~~`list_skills()` 中 AttributeError~~ | ✅ `to_tool()` 返回标准 `Tool` dataclass，已解决 |
| AgentTool 绕过 Critic | 被调 Agent 输出未经 Critic 审查 | 🟢 有意设计（避免递归 Critic），在注释中说明 |
| AgentTool 缺少 function calling 触发链路 | LLM 无法自主调用 AgentTool | P2 补充：`BaseAgent._call_llm()` 增加 `tools` 参数 |
| AgentTool 缺少 Orchestrator 集成 | 无法统一管理和启用 | P2 补充：`enable_agent_tools()` |

---

## 七、环境变量

```bash
# R-SYN: SynthesisAgent
SYNTHESIS_ENABLED=false            # 是否启用 LLM 综合（默认 false）
SYNTHESIS_MODEL=deepseek-v4-flash # 综合使用的模型（默认同主模型）
SYNTHESIS_MAX_TOKENS=4096         # 综合 LLM 调用的 max_tokens（默认 4096）

# R-MA05: Agent-as-Tool（Phase 2 补充集成时使用）
AGENT_TOOLS_ENABLED=false         # 是否启用 Agent 互调（默认 false）
AGENT_TOOL_MAX_DEPTH=2            # 最大调用深度（默认 2，已在 agent_tool.py 中硬编码）
```

---

## 八、审查发现的问题与当前状态（2026-06-10 修订）

### ✅ 已解决

| # | 问题 | 解决方式 |
|---|------|---------|
| 1 | AgentTool 与 `Tool` 类型不兼容 | `to_tool()` 已实现标准 `Tool` 适配 |
| 3 | Phase 2 状态声明错误 | 已修正为 "Phase 1-4 代码均已落地" |
| 4 | `synthesize` 默认值矛盾 | 已统一为 `False` |
| 5 | Critic → Synthesis 顺序 | 已明确 |
| 6 | `_run_with_supervisor()` 集成过于简略 | 已补充详细代码 |
| 7 | `_agent_display_name()` 未定义 | 已补充 |
| 8 | `_fallback_combine()` 未定义 | 已补充 |
| 11 | `max_tokens=2048` 不足 | 已上调至 4096 |

### 🟡 待实施时解决

| # | 问题 | 状态 |
|---|------|------|
| 2 | 缺少 function calling 触发链路 | P2 补充，R-SYN 不依赖 |
| 9 | AgentTool 绕过 Critic | 有意设计，需在注释中说明 |
| 10 | 深度参数传播（function calling 递归场景） | P2 补充时约束 |
| 12 | 缺少端到端集成测试 | SYN07 已覆盖 R-SYN 端到端；R-MA05 端到端待 P2 补充 |

### 交叉引用

- `CHAT_RESPONSE_TRACE_REQUIREMENT.md`：SynthesisAgent 的综合报告可作为执行轨迹中的 "LLM 综合" trace step。
- `MULTI_AGENT_COLLABORATION_REQUIREMENT.md`：R-MA05 和 R-MA09 的需求定义来源。
- `IMPLEMENTATION_TRACKER.md`：总实施进度，R-SYN 完成后需更新。
- `MA_IMPLEMENTATION_TRACKER.md`：多智能体实施跟踪，R-SYN 步骤已补充。
