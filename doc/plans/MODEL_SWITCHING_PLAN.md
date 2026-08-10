# DocFlow 多模型切换 — 执行计划

日期：2026-06-11
状态：✅ **全部 Phase 已完成**（2026-06-11）。E4 SSE delta 流式体验为后续增强项。GLM-5.1 已接入。

> 对照 `../requirements/MODEL_SWITCHING_REQUIREMENT.md`（10 个子需求），
> 本文档给出从当前代码到全部需求完成的**分步实施方案**。
> 每一节对应一个可独立提交的变更单元。

---

## 已接入模型

| 模型名称 | Provider | model_id | cost_ratio | capabilities | context_window（兼容字段 `max_tokens`） | api_type |
|----------|----------|----------|------------|-------------|-----------------------------------------|----------|
| deepseek-v4-flash | deepseek | deepseek-v4-flash | 0.06 | chat | 4,096 | openai |
| deepseek-v4-pro | deepseek | deepseek-v4-pro | 0.16 | chat | 32,000 | openai |
| **glm-5.1** | **glm** | **glm-5.1** | **0.08** | **chat, function_calling** | **131,072** | openai |
| **cjb_v1** | **anthropic** | **sonnet** | **1.0** | **chat** | **131,072** | **anthropic** |

GLM-5.1 通过 `default_params` 机制自动注入 `thinking={"type":"enabled"}` 启用思考模式，其他 provider 不受影响。
cjb_v1 通过 `AnthropicMessagesAdapter`（`core/anthropic_adapter.py`）将 Anthropic 原生 Messages API 协议转换为 OpenAI 兼容格式，对上游完全透明。

---

## 总览

```text
Phase A (P0 — 基础设施, 2 个任务)       预计 2-3 天
  A1  多模型配置模块 ModelRegistry
  A2  lifespan 集成 + _llm_cfg() 过渡

Phase B (P0 — 核心链路, 3 个任务)       预计 2.5 天
  B1  API 层模型参数 + Request 基类扩展
  B2  Agent 池二维改造 (orchestrator.py)
  B3  GET /models + POST /models/reload

Phase C (P1 — 前端对接 + 自动模式, 4 个任务)  预计 2-3 天
  C1  ModelSelector 动态加载 + 自动模式 Toggle   ✅ 已完成
  C2  价格系数与角标渲染                         ✅ 已完成
  C3  消息气泡模型名标注                         ✅ 已完成
  C4  自定义模型配置表单                         ✅ 已完成

Phase D (P2 — 可靠性 + 增强, 3 个任务)  预计 2 天
  D1  AutoRouter 智能决策引擎              ✅ P0 已完成
  D2  模型降级链 + 熔断感知                ✅ P0 已完成
  D3  自定义模型后端校验                  ✅ 已完成

Phase E (P1 — 回答完整性 + 输出预算, 4 个任务)  预计 1.5-2 天
  E1  统一 answer_mode 输出预算             ✅ 已完成
  E2  直接/工具路径 length 恢复复用          ✅ 已完成
  E3  生成 trace 暴露 finish_reason/usage    ✅ 已完成
  E4  文档聊天 SSE delta 流式体验            📋 后续增强
```

依赖关系：

```mermaid
flowchart TB
    subgraph Phase_A[Phase A: 基础设施]
        A1["A1: ModelRegistry"]
        A2["A2: lifespan + _llm_cfg 过渡"]
    end
    subgraph Phase_B[Phase B: 核心链路]
        B1["B1: API 层模型参数 + Request 扩展"]
        B2["B2: Agent 池改造 (orchestrator.py)"]
        B3["B3: GET/POST /models API"]
    end
    subgraph Phase_C[Phase C: 前端 + 自动模式]
        C1["C1: ModelSelector 改造"]
        C2["C2: 价格/角标渲染"]
        C3["C3: 消息气泡模型名"]
        C4["C4: 自定义模型表单"]
    end
    subgraph Phase_D[Phase D: 可靠性 + 增强]
        D1["D1: AutoRouter"]
        D2["D2: 模型降级链 + 熔断感知"]
        D3["D3: 自定义模型校验"]
    end
    subgraph Phase_E[Phase E: 回答完整性 + 输出预算]
        E1["E1: 输出预算"]
        E2["E2: length 恢复"]
        E3["E3: 生成 trace"]
        E4["E4: SSE delta"]
    end

    A1 --> A2
    A2 --> B1
    A2 --> B2
    B1 --> C1
    B2 --> C1
    B3 --> C1
    C1 --> C2
    B1 --> D1
    B2 --> D2
    C4 --> D3
    D1 --> E1
    D2 --> E2
    E1 --> E2
    E2 --> E3
    E3 --> E4
```

---

## Phase A-1：多模型配置模块 `ModelRegistry`

> 状态：✅ 已完成
> 目标：从 `.env` 解析多模型配置，提供查询/校验/默认模型 API。
> 关联需求：R-MOD-01

### 新建文件

**`core/model_registry.py`**

```python
from dataclasses import dataclass, field
from typing import Dict, List, Optional
import os
import logging
import time  # Phase D-2 熔断计时需要

logger = logging.getLogger(__name__)

@dataclass
class ModelConfig:
    name: str
    provider: str
    model_id: str
    cost_ratio: float = 1.0
    capabilities: List[str] = field(default_factory=lambda: ["chat"])
    max_tokens: int = 4096  # 兼容字段：当前表示 context_window，不代表单次最大输出
    max_output_tokens: int | None = None  # R-MOD-10 待落地
    base_url: str = ""
    api_key: str = ""      # 从 {PROVIDER}_API_KEY 环境变量读取
    enabled: bool = True
    tags: List[str] = field(default_factory=list)

class ModelRegistry:
    """多模型注册表。
    
    从环境变量 MODELS 加载配置，未设置时降级为单模型模式。
    """
    
    def __init__(self):
        self._models: Dict[str, ModelConfig] = {}
        self._default: Optional[str] = None
        self._load()
    
    def _load(self):
        models_env = os.getenv("MODELS", "").strip()
        if models_env:
            self._parse_models(models_env)
        else:
            self._load_single_model()  # 向后兼容
        
        if not self._models:
            raise RuntimeError("未配置任何模型，请设置 MODELS 或 DEEPSEEK_MODEL 环境变量")
        
        self._default = os.getenv("DEFAULT_MODEL", list(self._models.keys())[0])
        logger.info("ModelRegistry: %d 个模型已加载，默认: %s", len(self._models), self._default)
    
    def _parse_models(self, raw: str):
        """解析 MODELS=name:provider:model_id:cost:cap1,cap2:tokens,..."""
        for entry in raw.split(","):
            parts = entry.strip().split(":")
            if len(parts) < 3:
                continue
            name, provider, model_id = parts[0], parts[1], parts[2]
            cost = float(parts[3]) if len(parts) > 3 and parts[3] else 1.0
            caps = parts[4].split(";") if len(parts) > 4 and parts[4] else ["chat"]
            max_tok = int(parts[5]) if len(parts) > 5 and parts[5] else 4096
            
            # 从环境变量获取 API Key
            key_env = f"{provider.upper()}_API_KEY"
            api_key = os.getenv(key_env, "")
            base_url = os.getenv(f"{provider.upper()}_BASE_URL", "")
            
            if not api_key:
                logger.warning("模型 %s 缺少 API Key（%s），已禁用", name, key_env)
                continue
            
            self._models[name] = ModelConfig(
                name=name, provider=provider, model_id=model_id,
                cost_ratio=cost, capabilities=caps, max_tokens=max_tok,
                base_url=base_url, api_key=api_key,
            )
    
    def _load_single_model(self):
        """向后兼容：从 DEEPSEEK_MODEL 构建单模型。"""
        model = os.getenv("DEEPSEEK_MODEL", "") or os.getenv("LLM_MODEL", "")
        key = os.getenv("DEEPSEEK_API_KEY", "") or os.getenv("OPENAI_API_KEY", "")
        base = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
        if model and key:
            self._models[model] = ModelConfig(
                name=model, provider="deepseek", model_id=model,
                base_url=base, api_key=key,
            )
    
    def get(self, name: str) -> Optional[ModelConfig]:
        return self._models.get(name)
    
    def get_default(self) -> ModelConfig:
        return self._models[self._default]
    
    def list_all(self, enabled_only: bool = True) -> List[ModelConfig]:
        models = list(self._models.values())
        if enabled_only:
            models = [m for m in models if m.enabled]
        return sorted(models, key=lambda m: m.cost_ratio)
    
    def list_names(self) -> List[str]:
        return [m.name for m in self.list_all()]
    
    def validate(self, name: str) -> bool:
        m = self._models.get(name)
        return m is not None and m.enabled
    
    def reload(self):
        """热加载模型配置（无需重启）。"""
        self._models.clear()
        self._load()
```

**`.env.example` 追加**：
```bash
# ── 多模型配置 ────────────────────────────────────────────────────────────────
# 格式：name:provider:model_id:cost_ratio:capabilities:max_tokens
# 注意：当前兼容字段 max_tokens 表示 context_window，不代表单次最大输出。
# capabilities: chat | vision | function_calling（分号分隔）
# cost_ratio: 相对于基准模型的价格系数
MODELS=deepseek-v4-flash:deepseek:deepseek-v4-flash:0.06:chat:4096,deepseek-v4-pro:deepseek:deepseek-v4-pro:0.16:chat:32000
# 不设置 MODELS 时自动降级为单模型模式（读 DEEPSEEK_MODEL）
DEFAULT_MODEL=deepseek-v4-flash
```

### 测试

**`tests/test_model_registry.py`**（约 12 条）

| # | 测试用例 |
|---|---------|
| 1 | 解析标准 MODELS 配置 |
| 2 | 解析带可选字段（cost/caps/tokens）的配置 |
| 3 | 未设置 MODELS 时降级单模型模式 |
| 4 | 缺少 API Key 的模型自动禁用 |
| 5 | `get()` 存在/不存在 |
| 6 | `get_default()` 返回默认模型 |
| 7 | `list_all()` 按价格升序排列 |
| 8 | `list_names()` 返回名称列表 |
| 9 | `validate()` 有效/无效/禁用 |
| 10 | 零模型时抛 RuntimeError |
| 11 | `reload()` 热加载 |
| 12 | 向后兼容：DEEPSEEK_MODEL 无 MODELS 时工作 |
| 13 | 向后兼容：MODELS 未设置 + DEEPSEEK_MODEL 空字符串 → RuntimeError |

**`tests/test_orchestrator_model_switching.py`**（Phase B-2 完成后，约 8 条）

| # | 测试用例 |
|---|---------|
| 1 | model_registry=None 时走旧路径（_best_agent + 一维池） |
| 2 | model_registry 有值时走 _get_or_create_agent |
| 3 | 同一 (type, model) 复用 Agent 实例 |
| 4 | 不同 model 创建不同 Agent 实例 |
| 5 | 请求级 model 切换生效（req.model="A" vs "B"） |
| 6 | _execute 中专属 Agent 失败时降级到 GeneralAgent（同模型） |
| 7 | 无效 model_name 时回退到默认模型 |
| 8 | 无 model 字段的请求使用默认模型 |

---

## Phase A-2：lifespan 集成 + `_llm_cfg()` 过渡

> 状态：✅ 已完成
> 目标：启动时初始化 ModelRegistry，传入 Orchestrator；`_llm_cfg()` 改为从 ModelRegistry 读取。
> 依赖：A1

### `api/main.py` 改动

```python
# lifespan
from core.model_registry import ModelRegistry

_model_registry = ModelRegistry()
logger.info("已加载 %d 个模型: %s", len(_model_registry.list_all()), _model_registry.list_names())

# ── _llm_cfg() 过渡：从 ModelRegistry 读默认模型，保持向后兼容 ──
def _llm_cfg() -> Dict[str, Any]:
    """从 ModelRegistry 获取默认模型配置。
    
    向后兼容：返回格式与旧版 _llm_cfg() 完全一致。
    后续 Phase 完成后可逐步移除直接调用，改为从 ModelRegistry 读取。
    """
    default = _model_registry.get_default()
    return {
        "api_key": default.api_key,
        "key_source": f"{default.provider.upper()}_API_KEY",
        "model": default.model_id,
        "base_url": default.base_url,
        "provider": default.provider,
    }

# ── Orchestrator 初始化：传入 ModelRegistry ──
_orchestrator = AgentOrchestrator(
    api_key=cfg["api_key"],
    base_url=cfg.get("base_url"),
    model=cfg["model"],
    model_registry=_model_registry,  # ← 新增
)

# IntentRecognizer 和 ToolManager 继续用 _llm_cfg()（从 ModelRegistry 间接读取）
recognizer = IntentRecognizer(
    api_key=cfg["api_key"],
    base_url=cfg.get("base_url"),
    model=cfg["model"],
)
_tool_manager = MCPToolManager(
    api_key=cfg["api_key"],
    base_url=cfg.get("base_url"),
    model=cfg["model"],
)
```

**`.env.example` 追加**：`DEFAULT_MODEL=deepseek-v4-flash`

### 改动文件
- `api/main.py`（`_llm_cfg()` 改写 + lifespan 中初始化 ModelRegistry，~15 行改动）

---

## Phase B-1：API 层模型参数 + 请求基类扩展

> 状态：✅ P0 已完成（2026-06-11）
> 目标：`POST /documents/chat` 接受 `model`/`auto_mode`；`Request` 基类增加 `model` 字段。
> 关联需求：R-MOD-02
> 依赖：A2

### `api/main.py` 改动 — DocumentChatRequest

```python
class DocumentChatRequest(BaseModel):
    # ... 现有字段 ...
    model: Optional[str] = None     # 用户指定模型名（"auto" 等同 None）
    auto_mode: bool = True           # 自动模式（默认开启）
    auto_policy: Optional[str] = None # balanced | fast | cheap | quality

    @field_validator("model")
    @classmethod
    def _check_model(cls, v: Optional[str]) -> Optional[str]:
        if v and v != "auto" and not _model_registry.validate(v):
            available = _model_registry.list_names()
            raise ValueError(f"不支持的模型: {v}，可用: {', '.join(available)}")
        return v
```

### `api/main.py` 改动 — document_chat 模型路由

```python
# 模型选择（D1 已实现：自动模式会返回可解释 route decision）
if req.auto_mode and _auto_router is not None:
    decision = _auto_router.select(
        orch_req,
        _model_registry.list_all(),
        policy=req.auto_policy,
    )
    model_name = decision.model_name
    orch_req.route_trace["model_route"] = decision.to_public_dict()
elif req.auto_mode:
    model_name = _model_registry.get_default().name  # AutoRouter 初始化失败时兜底
else:
    model_name = req.model or _model_registry.get_default().name

# 防御：model_name 可能因并发 reload 等原因失效
model_cfg = _model_registry.get(model_name)
if model_cfg is None:
    logger.warning("模型 %s 不存在，降级到默认模型", model_name)
    model_cfg = _model_registry.get_default()
    model_name = model_cfg.name

orch_req.model = model_name
orch_req.model_config = model_cfg       # ← 传给 Orchestrator 的额外字段

# 响应
response_body["model_used"] = model_name
response_body["model_auto"] = req.auto_mode
response_body["model_route"] = orch_req.route_trace.get("model_route")
response_body["model_fallback"] = bool(orch_req.route_trace.get("model_fallback"))
```

### `agents/base.py` 改动 — Request 基类

```python
@dataclass
class Request:
    message:     str
    user_id:     str
    conv_id:     str
    context:     str = ""
    history:     Optional[List[Dict[str, str]]] = None
    intent:      Optional[IntentCategory] = None
    urgency:     Optional[UrgencyLevel]   = None
    request_id:  str = field(default_factory=lambda: str(uuid.uuid4())[:8])
    answer_mode: str = "standard"
    model:       Optional[str] = None       # ← 新增：请求级模型覆盖
    model_config: Optional[Any] = None       # ← 新增：ModelConfig 透传
```

### 改动文件
- `api/main.py` (+25/-5 行)
- `agents/base.py` (+2 行)

---

## Phase B-2：Agent 池二维改造（orchestrator.py）

> 状态：✅ 已完成
> 目标：`agents/orchestrator.py`（api/main.py 实际使用的编排器）的 Agent 池从 (AgentType → [Agent]) 改为 (AgentType, ModelName) → Agent。
> 关联需求：R-MOD-03
> 依赖：A2
> 
> ⚠️ `api/main.py` 导入的是 `from agents.orchestrator import AgentOrchestrator`（高级编排器），不是 `agents/agent_orchestrator.py`。
> 
> ⚠️ 实际 `orchestrator.py` 有 575+ 行，含 Critic/Supervisor/Synthesis/Router/Pipeline 等高级功能。改造需谨慎处理 _best_agent / _review_and_revise / run_parallel / run 等多个调用链路。

### `agents/orchestrator.py` 改动 — 构造函数

```python
def __init__(
    self,
    api_key: str,
    base_url: Optional[str] = None,
    model: str = "deepseek-v4-flash",
    model_registry: Optional[ModelRegistry] = None,  # ← 新增
):
    # ... 现有参数解析代码不变 ...
    kwargs: Dict[str, Any] = {"api_key": api_key}
    if base_url:
        kwargs["base_url"] = base_url
    client = AsyncLLMClient(**kwargs)

    self._intent_recognizer = IntentRecognizer(api_key=api_key, base_url=base_url, model=model)
    self._model = model
    self._client = client
    self._model_registry = model_registry  # ← 新增

    # Agent 池改造：从 Dict[AgentType, List[BaseAgent]] 改为二维
    # 向后兼容：model_registry 为 None 时行为与旧版一致
    if model_registry is not None:
        self._pool: Dict[tuple[AgentType, str], BaseAgent] = {}
        self._agent_classes = {
            AgentType.GENERAL: GeneralAgent,
            AgentType.TECHNICAL: TechnicalAgent,
            AgentType.REVIEW: ReviewAgent,
        }
    else:
        # 旧版行为：一维池，所有 Agent 用同一个 model
        self._pool: Dict[AgentType, List[BaseAgent]] = {
            AgentType.GENERAL:   [GeneralAgent(client, model)],
            AgentType.TECHNICAL: [TechnicalAgent(client, model)],
            AgentType.REVIEW:    [ReviewAgent(client, model)],
        }

    # ...  其余 Phase 1/2/R-SYN/R-MA05 初始化代码不变 ...
```

### `agents/orchestrator.py` 改动 — Agent 获取/创建方法

```python
def _get_or_create_agent(self, agent_type: AgentType, model_name: str) -> BaseAgent:
    """按 (type, model) 获取或创建 Agent。
    
    向后兼容：model_registry 为 None 时回退到 _best_agent() 旧逻辑。
    """
    if self._model_registry is None:
        return self._best_agent(agent_type)  # ← 旧版路径
    
    key = (agent_type, model_name)
    if key not in self._pool:
        model_cfg = self._model_registry.get(model_name)
        if not model_cfg:
            model_cfg = self._model_registry.get_default()
        client = AsyncLLMClient(api_key=model_cfg.api_key, base_url=model_cfg.base_url)
        agent_cls = self._agent_classes.get(agent_type, GeneralAgent)
        self._pool[key] = agent_cls(client, model_cfg.model_id)
    return self._pool[key]

def _best_agent(self, agent_type: AgentType) -> Optional[BaseAgent]:
    """旧版性能路由（model_registry 为 None 时使用）。
    
    新路径下不应被直接调用——应走 _get_or_create_agent()。
    """
    if self._model_registry is not None:
        logger.warning("_best_agent 在新模型池下不支持，请用 _get_or_create_agent")
        return None
    agents = self._pool.get(agent_type, [])  # type: ignore
    if not agents:
        return None
    return max(agents, key=lambda a: a.stats.routing_score())
```

### `agents/orchestrator.py` 改动 — 所有直接访问 `self._pool` 的方法

二维池下 `self._pool` 的 key 改为 `tuple[AgentType, str]`，value 改为 `BaseAgent`（不再是 `List[BaseAgent]`）。以下方法需要全部修改：

#### 1. `inject_tool_manager()` — 遍历 Agent 改为遍历二维池

```python
def inject_tool_manager(self, tool_manager: Any) -> None:
    """注入 MCPToolManager，并传递给池中所有 Agent。"""
    self._tool_manager = tool_manager
    if self._model_registry is not None:
        # 新池：value 直接是 BaseAgent
        for agent in self._pool.values():
            if hasattr(agent, 'inject_tool_manager'):
                agent.inject_tool_manager(tool_manager)
    else:
        # 旧池：value 是 List[BaseAgent]
        for agents in self._pool.values():
            for agent in agents:
                if hasattr(agent, 'inject_tool_manager'):
                    agent.inject_tool_manager(tool_manager)
```

#### 2. `enable_agent_tools()` — 遍历 Agent 创建 AgentTool

```python
def enable_agent_tools(self) -> None:
    self._agent_tools_enabled = True
    if self._model_registry is not None:
        # 新池：value 直接是 BaseAgent
        for (agent_type, model_name), agent in self._pool.items():
            name = f"agent_{agent_type.value}"
            if name not in self._registered_agent_tools:
                tool = AgentTool(agent=agent, ...)
                self._registered_agent_tools[name] = tool
                if not hasattr(agent, '_agent_tools'):
                    agent._agent_tools = {}
                agent._agent_tools[name] = tool
    else:
        # 旧池
        for agent_type, agents in self._pool.items():
            for agent in agents:
                name = f"agent_{agent_type.value}"
                # ... 同原逻辑 ...
```

#### 3. `collect_cards()` — 遍历 Agent 收集卡片

```python
def collect_cards(self) -> Dict[str, dict]:
    cards = {}
    if self._model_registry is not None:
        for (agent_type, model_name), agent in self._pool.items():
            key = agent_type.value
            if agent.card:
                cards[f"{key}:{model_name}"] = agent.card.to_dict()
    else:
        for agent_type, agents in self._pool.items():
            for agent in agents:
                key = agent_type.value
                if agent.card:
                    cards[key] = agent.card.to_dict()
    # ... 补充 Orchestrator 信息 ...
    return cards
```

#### 4. `_route()` — AgentType 存在性检查

```python
def _route(self, intent, urgency) -> AgentType:
    if urgency == UrgencyLevel.CRITICAL:
        return AgentType.ESCALATION
    if intent and intent in self._INTENT_ROUTING:
        target = self._INTENT_ROUTING[intent]
        if self._model_registry is not None:
            # 新池：检查是否有任意 key 的 agent_type 匹配 target
            if any(at == target for (at, _) in self._pool.keys()):
                return target
        else:
            if target in self._pool and self._pool[target]:
                return target
    return AgentType.GENERAL
```

#### 5. `_collaboration_targets()` — 过滤有实例的 AgentType

```python
def _collaboration_targets(self, req: Request) -> List[AgentType]:
    msg = req.message.lower()
    targets: List[AgentType] = []
    # ... 关键词匹配逻辑不变 ...
    deduped = list(dict.fromkeys(targets))
    
    if self._model_registry is not None:
        # 新池：检查是否有对应 agent_type 的 Agent
        existing_types = {at for (at, _) in self._pool.keys()}
        return [at for at in deduped if at in existing_types]
    else:
        return [at for at in deduped if self._pool.get(at)]
```

#### 6. `_best_agent()` — 新池下不可用，返回 None + 警告

已在原方案中处理——见「Agent 获取/创建方法」中的 `_best_agent` 修改。

### 其余方法影响分析（修订版）

| 方法 | 是否需改 | 说明 |
|------|---------|------|
| `inject_tool_manager()` | ✅ **需要改** | `self._pool.values()` 返回类型变化 |
| `enable_agent_tools()` | ✅ **需要改** | 同上 |
| `collect_cards()` | ✅ **需要改** | 同上 |
| `_route()` | ✅ **需要改** | `target in self._pool` 的 key 类型变化 |
| `_collaboration_targets()` | ✅ **需要改** | `self._pool.get(agent_type)` 的 key 类型变化 |
| `_best_agent()` | ✅ **需要改** | 已在方案中处理 |
| `_execute()` | ✅ **需要改** | 已在方案中处理 |
| `_review_and_revise()` | ❌ 无须改 | 内部调用 `_execute()`，间接兼容 |
| `run_parallel()` | ❌ 无须改 | 调用 `_execute(req, at)`，间接兼容 |
| `run()` | ❌ 无须改 | 调用 `_review_and_revise()`，间接兼容 |
| `enable_critic/supervisor/synthesis()` | ⚠️ 注意 | 用 `self._model` 创建，多模型下仍用默认模型（Phase D 改进） |

### 改动文件
- `agents/orchestrator.py` (+80/-15 行，涉及 7 个方法)
- `api/main.py`（lifespan 中传入 `model_registry=_model_registry`）

---

## Phase B-3：模型 API 端点

> 状态：✅ 已完成
> 目标：前端可获取模型列表。
> 关联需求：R-MOD-04
> 依赖：A2

### `api/main.py` 新增端点

```python
@app.get("/models", tags=["模型"])
async def list_models():
    """返回可用模型列表（不含 API Key）。"""
    return {
        "models": [
            {
                "name": m.name,
                "provider": m.provider,
                "cost_ratio": m.cost_ratio,
                "capabilities": m.capabilities,
                "max_tokens": m.max_tokens,
                "tags": m.tags,
            }
            for m in _model_registry.list_all()
        ],
        "default": _model_registry.get_default().name,
    }

@app.post("/models/reload", tags=["模型"])
async def reload_models():
    """热加载模型配置（无需重启）。"""
    _model_registry.reload()
    return {"models": len(_model_registry.list_all()), "default": _model_registry.get_default().name}
```

### 改动文件
- `api/main.py` (+20 行)

---

## Phase C-1：ModelSelector 动态加载 + 自动模式 Toggle

> 状态：✅ 已完成（2026-06-11）
> 目标：前端从 API 加载模型列表，展示自动模式 Toggle。
> 关联需求：R-MOD-04、R-MOD-06
> 依赖：B3

### 当前实现

```typescript
export type ModelType = string // 'auto' | model name

interface ModelSelectorProps {
  value: ModelType
  onChange: (model: ModelType) => void
  disabled?: boolean
  models: ModelInfo[] // 由 App.tsx 调用 GET /models 后传入
}
```

当前 `ModelSelector` 已支持：

- `value === "auto"` 代表自动模式，切换开关会调用 `onChange("auto")`。
- 模型列表来自 `GET /models` 的 `models` 数组，由 `App.tsx` 加载后传入组件。
- 手动选择模型时，前端请求会发送 `model=<name>`、`auto_mode=false`。

当前未完成：

- Auto 策略选择控件（`balanced/fast/cheap/quality`）尚未展示。
- 回复气泡尚未展示实际 `model_used`、降级状态和 Auto reason。
- 自定义模型配置按钮仍是占位。

### 改动文件
- `frontend/src/components/controls/ModelSelector.tsx`
- `frontend/src/App.tsx`
- `frontend/src/api/docflow.ts`

---

## Phase C-2：价格系数与角标渲染

> 状态：⚠️ 部分完成（2026-06-11）
> 目标：模型列表展示 cost_ratio（颜色区分）和角标。
> 关联需求：R-MOD-07、R-MOD-08
> 依赖：C1

当前只完成了基础模型列表展示和基于 cost_ratio 的速度/价格感知标签；完整 `cost_ratio` 数值展示、`promo/new/recommended` 角标和“热门 Top 3”动态角标仍未完全实现。

**价格系数颜色规则**：
- `≤ 0.10x` → 翠绿色 `text-emerald-600`（极低成本）
- `0.10x ~ 0.30x` → 绿色 `text-green-600`（低成本）
- `0.30x ~ 1.00x` → 灰色 `text-zinc-500`（标准）
- `≥ 1.00x` → 橙色 `text-amber-600`（高成本）

**角标渲染目标**：
- `promo` / `beta` / `preview` → 红色「限时折扣」
- `new` → 蓝色「NEW」
- `recommended` → 绿色「推荐」
- 使用量 Top 3 → 橙色「热门」（动态）

---

## Phase C-3：消息气泡模型名标注

> 状态：✅ 已完成（2026-06-11）
> 目标：助手消息气泡旁显示使用的模型名。
> 关联需求：R-MOD-04
> 依赖：B1

当前 `MessageBubble` 已展示：

```typescript
// Message 类型扩展
type Message = {
  id: string
  role: 'user' | 'assistant'
  content: string
  traceSummary?: TraceSummary
  modelUsed?: string      // ← 新增
  modelAuto?: boolean      // ← 新增
}

// MessageBubble 渲染
{!user && message.modelUsed && (
  <span className="mt-1 text-[10px] text-zinc-400">
    {message.modelUsed}
    {message.modelAuto && ' (自动)'}
  </span>
)}
```

```typescript
// handleChatSubmit 中
const response: ChatResponse = await chatWithDocument({...})
setMessages((items) => [
  ...items,
  {
    id: crypto.randomUUID(),
    role: 'assistant',
    content: response.response,
    modelUsed: response.model_used,    // ← 新增
    modelAuto: response.model_auto,     // ← 新增
  },
])
```

### 改动文件
- `frontend/src/App.tsx` (+5 行)
- `frontend/src/api/docflow.ts`（`ChatResponse` 增加 `model_used`/`model_auto` 字段）

---

## Phase C-4：自定义模型配置表单

> 状态：✅ 已完成（2026-06-11）
> 目标：用户可输入自己的 API Key 注册自定义模型。
> 关联需求：R-MOD-09
> 依赖：C1

`CustomModelForm` 组件已实现并通过 `POST /models/custom` API 对接后端。

**`frontend/src/components/controls/CustomModelForm.tsx`**

```typescript
interface CustomModel {
  id: string
  name: string
  provider: 'openai-compatible' | 'anthropic-compatible'
  apiKey: string
  baseUrl: string
  modelId: string
}

// localStorage key: 'docflow_custom_models'
// 加载 → 展示在模型列表中（标注「自定义」）
// 请求时作为 model 参数发送自定义配置
```

### API 请求扩展

```typescript
// docflow.ts
interface ChatWithDocumentArgs {
  // ... existing ...
  customModel?: {
    name: string
    provider: string
    apiKey: string
    baseUrl: string
    modelId: string
  }
}
```

### 后端校验（api/main.py）

```python
if req.custom_model:
    # 校验：base_url 不能是内网地址
    if _is_private_url(req.custom_model.base_url):
        raise HTTPException(400, "自定义模型不允许使用内网地址")
    # 临时注册
    _model_registry.register_temporary(req.custom_model)
```

---

## Phase D-1：AutoRouter 智能决策引擎

> 状态：✅ P0 已完成（2026-06-11）
> 目标：自动模式时根据请求特征智能选模型。
> 关联需求：R-MOD-06
> 依赖：A2、现有 `IntentRecognizer`
> 详细设计：`../requirements/AUTO_MODEL_ROUTING_REQUIREMENT.md`、`AUTO_MODEL_ROUTING_PLAN.md`

### 当前实现

| 文件 | 当前状态 |
|------|---------|
| `core/auto_router.py` | 已实现确定性 AutoRouter：提取请求特征、硬过滤能力/上下文/熔断、按 `auto_policy` 评分，并返回 `AutoRouteDecision`。 |
| `api/main.py` | lifespan 初始化 `_auto_router`；`DocumentChatRequest` 支持 `auto_policy`；`/documents/chat` 写入 `Request.route_trace["model_route"]` 并返回 `model_route`。 |
| `agents/base.py` | `Request` 增加 `route_trace`，用于在 API、Router、Orchestrator 之间传递路由原因。 |
| `frontend/src/api/docflow.ts` | API 类型透传 `auto_policy`，为前端策略控件和可解释展示预留字段。 |
| `tests/test_auto_router.py` | 覆盖简单问候、质量策略、长上下文、function calling、熔断、预算不足等核心路由场景。 |

```python
decision = _auto_router.select(
    orch_req,
    _model_registry.list_all(),
    policy=req.auto_policy,
)
orch_req.model = decision.model_name
orch_req.route_trace["model_route"] = decision.to_public_dict()
```

### 已完成能力

- `auto_mode=true` 不再等价于默认模型，而是执行确定性路由。
- 支持 `balanced`、`fast`、`cheap`、`quality` 四种策略。
- 长上下文、function calling、vision 需求、预算不足、熔断状态会影响候选过滤。
- 响应返回 `model_route`，包含选择模型、fallback chain、reason codes、估算 token/cost 和 confidence。

### 后续增强

- 接入每日/会话预算状态，而不是只在 Router 层支持 `budget_remaining` 参数。
- 前端增加策略控件和回复气泡的可解释展示。
- 建立 eval cases，用稳定样例验证路由质量和成本变化。

---

## Phase D-2：模型降级链

> 状态：✅ P0 已完成（2026-06-11）
> 目标：指定模型失败时自动降级，感知熔断状态。
> 关联需求：R-MOD-05
> 依赖：B2、现有 `LLMProviderRouter`

### 当前实现

| 文件 | 当前状态 |
|------|---------|
| `agents/orchestrator.py` | 已实现 `_execute_with_fallback()`；按 route decision / registry 构造 fallback chain；可重试错误自动切换模型。 |
| `core/model_registry.py` | 已实现 `is_circuit_open()`、`record_success()`、`record_failure()`、`get_health_snapshot()` 等健康状态能力。 |
| `agents/base.py` | `AgentResponse` / `Request.route_trace` 承载实际使用模型和降级原因。 |
| `api/main.py` | 响应返回 `model_fallback`、`model_fallback_from`、`model_fallback_reason`、实际 `model_used`。 |
| `tests/test_model_fallback.py` | 覆盖降级链成功、不可重试错误不降级、全部失败返回错误、熔断跳过等场景。 |

```python
response = await self._execute_with_fallback(req, agent_type, model_name)
if response.success:
    req.route_trace["model_used"] = candidate_model
    req.route_trace["model_fallback"] = {
        "from": original_model,
        "to": candidate_model,
        "reason": req.route_trace.get("last_model_error_type", "unknown"),
    }
```

### 已完成能力

- `timeout`、`rate_limit`、`provider_5xx`、`context_length_exceeded` 等可重试失败会走 fallback。
- `auth`、`quota`、`bad_request`、`content_filter` 等不可重试失败不会盲目换模型。
- fallback 优先 route decision 的候选链，其次使用 registry 构造同 provider / 跨 provider / 默认模型兜底。
- 熔断中的模型会被跳过，并通过 health snapshot 暴露给路由层。

---

## Phase D-3：自定义模型后端校验

> 状态：✅ 已完成（2026-06-11）
> 目标：校验自定义模型的安全性和连通性。
> 关联需求：R-MOD-09
> 依赖：C4

已实现 `_validate_custom_model()` + `_is_private_url()`：

```python
def _validate_custom_model(model: CustomModelInput) -> None:
    """校验自定义模型配置。"""
    # 1. 禁止内网地址
    if _is_private_url(model.base_url):
        raise HTTPException(400, "不允许使用内网地址")
    
    # 2. 禁止已知危险域名
    blocked = ["localhost", "127.0.0.1", "0.0.0.0", "internal"]
    if any(b in model.base_url.lower() for b in blocked):
        raise HTTPException(400, "不允许使用本地或内网地址")
    
    # 3. URL 必须是 https
    if not model.base_url.startswith("https://"):
        raise HTTPException(400, "自定义模型必须使用 HTTPS")

def _is_private_url(url: str) -> bool:
    """检查 URL 是否指向内网/私有地址。"""
    from urllib.parse import urlparse
    hostname = urlparse(url).hostname or ""
    return (
        hostname.startswith("10.") or
        hostname.startswith("192.168.") or
        hostname.startswith("172.16.") and 16 <= int(hostname.split(".")[1]) <= 31
    )
```

### `core/model_registry.py` 新增方法（配合 C4）

```python
def register_temporary(self, custom_model: dict) -> ModelConfig:
    """临时注册自定义模型（不持久化，服务重启后消失）。"""
    name = custom_model.get("name", "custom-model")
    config = ModelConfig(
        name=name,
        provider=custom_model.get("provider", "custom"),
        model_id=custom_model.get("model_id", ""),
        base_url=custom_model.get("base_url", ""),
        api_key=custom_model.get("api_key", ""),
        tags=["custom"],
    )
    self._models[name] = config
    logger.info("临时注册自定义模型: %s", name)
    return config
```

---

## Phase E：回答完整性与输出预算控制

> 状态：📋 待实施
> 目标：解决“DocFlow 回答像没回答完”的体验问题，让输出预算、截断恢复和前端展示形成闭环。
> 关联需求：R-MOD-10
> 依赖：D1/D2 的模型路由和降级 trace；AutoRouter 的 `expected_output_tokens` 需同步更新。

### 当前问题快照

| 代码位置 | 当前行为 | 处理方向 |
|---|---|---|
| `agents/base.py::_MODE_MAX_TOKENS` | `standard=1500`、`detailed=2800` | 提升默认预算，并允许通过环境变量覆盖 |
| `agents/base.py::_handle_react()` | `_call_llm_with_tools()` 默认 `max_tokens=1024` | 按 `answer_mode` 计算最终回答预算 |
| `agents/base.py::_call_llm()` | 直接路径不检查 `finish_reason` | 复用统一 length recovery |
| `api/main.py::_build_trace_summary()` | 只展示工具数量和耗时 | 增加生成诊断字段 |
| `frontend/src/App.tsx` | `/documents/chat` 一次性 JSON 返回 | 后续接入 SSE `delta`，至少先展示截断状态 |

### E1：统一 answer_mode 输出预算

建议先将预算集中为一个函数，避免 ReAct、direct、planner 各自硬编码：

```python
ANSWER_MODE_OUTPUT_TOKENS = {
    "brief": int(os.getenv("ANSWER_MAX_TOKENS_BRIEF", "1200")),
    "standard": int(os.getenv("ANSWER_MAX_TOKENS_STANDARD", "4096")),
    "detailed": int(os.getenv("ANSWER_MAX_TOKENS_DETAILED", "8192")),
}

def _effective_output_budget(req: Request, default: int = 4096) -> int:
    mode_budget = ANSWER_MODE_OUTPUT_TOKENS.get(req.answer_mode or "standard", default)
    model_limit = getattr(getattr(req, "model_config", None), "max_output_tokens", None)
    provider_limit = int(os.getenv("LLM_PROVIDER_MAX_OUTPUT_TOKENS", "8192"))
    limits = [mode_budget, provider_limit]
    if model_limit:
        limits.append(int(model_limit))
    return max(1, min(limits))
```

首期如果 `ModelConfig` 还没有 `max_output_tokens`，只能使用 provider 安全上限，不能把 `context_window` 直接当输出上限。

### E2：直接/工具路径共享 length recovery

抽出统一 helper，供 `_call_llm()`、`_call_llm_with_tools()`、planner 降级路径使用：

```text
first call
  -> finish_reason != length: return
  -> finish_reason == length:
       if not escalated: retry with larger max_tokens, do not append truncated output
       else: append partial + continuation prompt
       if still length after recovery limit: return content + truncated=true
```

实现注意：

- 续写提示必须要求“从中断处继续，不要重复已输出内容”。
- 对 function calling 响应，如果仍包含 `tool_calls`，不要把 partial 文本当最终答案拼接。
- 所有恢复行为写入 generation trace，便于判断回答是否完整。

### E3：生成 trace 与 API 返回

`/documents/chat` 建议新增内部字段或 trace summary 扩展：

```json
{
  "generation": {
    "finish_reason": "stop",
    "output_tokens": 3890,
    "requested_max_tokens": 4096,
    "effective_max_tokens": 4096,
    "length_recovery_attempts": 1,
    "truncated": false
  }
}
```

前端只需要展示异常状态：`回答曾被截断，已自动续写恢复` 或 `回答达到输出上限，可能不完整`。正常完成时不增加视觉噪音。

### E4：文档聊天 SSE delta

当前 `/documents/chat/stream` 只返回 progress/done，不是 token 级输出。后续可分两步：

1. 先让前端使用现有 SSE 展示阶段进度和最终生成诊断，避免长时间无反馈。
2. 再在 `AsyncLLMClient` 增加 provider streaming，后端转发 `delta` 事件，前端边接收边追加助手消息。

### 测试

| 测试 | 断言 |
|---|---|
| `test_direct_llm_length_recovery` | 直接路径遇到 `finish_reason=length` 会扩容重试 |
| `test_react_final_answer_uses_answer_mode_budget` | ReAct 最终回答不再固定 1024 |
| `test_continuation_concatenates_without_losing_partial` | 二次续写会拼接 partial + continuation |
| `test_generation_trace_exposes_length_state` | API trace 返回 finish_reason/output_tokens/truncated |
| `frontend` 渲染测试 | 截断提示只在异常状态展示 |

---

## 验收清单

| Phase | 任务 | 需求 | 状态 |
|-------|------|------|------|
| A1 | ModelRegistry | R-MOD-01 | ✅ |
| A2 | lifespan 集成 | R-MOD-01 | ✅ |
| B1 | API 层模型参数 | R-MOD-02 | ✅ |
| B2 | Agent 池改造 | R-MOD-03 | ✅ |
| B3 | GET /models | R-MOD-04 | ✅ |
| C1 | ModelSelector 改造 | R-MOD-04/06 | ✅ |
| C2 | 价格/角标渲染 | R-MOD-07/08 | ✅ |
| C3 | 消息气泡模型名 | R-MOD-04 | ✅ |
| C4 | 自定义模型表单 | R-MOD-09 | ✅ |
| D1 | AutoRouter | R-MOD-06 | ✅ |
| D2 | 模型降级链 | R-MOD-05 | ✅ |
| D3 | 自定义模型校验 | R-MOD-09 | ✅ |
| E1 | 统一输出预算 | R-MOD-10 | ✅ |
| E2 | length 恢复复用 | R-MOD-10 | ✅ |
| E3 | 生成 trace | R-MOD-10 | ✅ |
| E4 | SSE delta 流式体验 | R-MOD-10 | 📋 |

### 最终验收

- [x] `.env` 不设 `MODELS` 时单模型模式正常工作（向后兼容）
- [x] `.env` 设 3+ 模型时，`GET /models` 返回完整列表
- [x] 自动模式默认开启，简单问答选低成本模型
- [x] Toggle 关闭后，手动选模型生效
- [x] 指定模型不可用时自动降级
- [x] 响应返回 `model_used` + `model_auto`
- [ ] 回答生成返回 `finish_reason`、`output_tokens`、`truncated`
- [ ] 标准/详细模式的长回答不再被 1024/1500 token 预算过早限制
- [ ] 前端消息气泡显示模型名
- [ ] 前端能提示“回答达到输出上限/已续写恢复”
- [ ] 自定义模型可添加/删除/切换
- [x] `npm run build` 通过
- [x] 全量 Python 测试通过

---

## 风险与缓解

| 风险 | 概率 | 缓解 |
|------|------|------|
| 多 Provider API 差异 | 中 | 统一 OpenAI-compatible 协议，非兼容 Provider 需 adapter |
| Agent 池内存膨胀 | 低 | 限制最大 Agent 实例数，LRU 淘汰 |
| 自定义模型安全风险 | 中 | 禁止内网地址 + HTTPS 强制 + API Key 仅存前端 |
| 自动模式决策不准 | 中 | 用户可随时关闭自动模式手动选择 |
| 输出预算提高导致延迟/成本上升 | 中 | 按 `answer_mode` 分级；AutoRouter 使用 `expected_output_tokens` 估算成本；详细模式才使用高预算 |
| 续写拼接重复或断裂 | 中 | continuation prompt + 单元测试覆盖 partial/continued 拼接 |
| 向后兼容破坏 | 低 | 单模型模式走独立代码路径，A1 已验证 |

---

## 经验沉淀（待补充）

- 待 Phase A 完成后补充
- 待 Phase B 完成后补充
