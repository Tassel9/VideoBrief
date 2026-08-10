# DocFlow 工具调用排序与调度 — 实施方案

日期：2026-07-03（Phase 1 完成：2026-07-03）

> 文档定位：工具调用排序与调度增强（R-TCO01~R-TCO06）的技术实施方案、改动清单、架构设计和测试策略。
> 何时阅读：开始编码前阅读，了解具体怎么改、改哪些文件。
> 不负责：不展开需求背景和验收标准；需求定义看 `TOOL_CALL_ORDERING_REQUIREMENT.md`。
> 前置依赖：R-TP01/02/03（Function Calling + ReAct 循环）已落地；R-TRS01（两阶段工具路由）已落地；R-TRS02（工具超时重试）已落地。
> Phase 1 交付（2026-07-03）：新增 `agents/tool_dependency.py`、`agents/tool_scheduler.py`；修改 `agents/base.py`、`mcp/tool_manifest.py`、`mcp/tool_manager.py`、`agents/__init__.py`；新增 31 条单元测试全部通过；现有 126 条回归测试无破坏。

---

## 1. 实施总览

```text
Phase 1（P0，4-6d）: R-TCO01 + R-TCO02 — 依赖感知排序 + 先读后写
  ├─ 1.1 新增 agents/tool_dependency.py（依赖图构建 + 拓扑排序）
  ├─ 1.2 增强 partition_tool_calls() → 接入依赖分析和重排序
  ├─ 1.3 工具 I/O schema 标准化（声明 inputs/outputs）
  └─ 1.4 "先读后写"强制执行 + 配置开关

Phase 2（P1，3-5d）: R-TCO03 + R-TCO04 — 风险排序 + 成本感知调度
  ├─ 2.1 风险等级接入排序（同层工具按风险升序排列）
  ├─ 2.2 工具成本元数据注册 + CostTracker 集成
  ├─ 2.3 低成本优先 + 预算驱动的 low_cost_mode
  └─ 2.4 高风险前置校验失败 → 自动跳过后序高风险工具

Phase 3（P2，5-7d）: R-TCO05 + R-TCO06 — 可靠性评分 + 推断式并行
  ├─ 3.1 工具级滑动窗口统计（成功率 / P50-P95 延迟 / 超时率）
  ├─ 3.2 可靠性加权的同层排序
  ├─ 3.3 低可靠性工具自动预检查 + 降级
  └─ 3.4 跨步骤推断式预取（SpeculativePreFetcher）
```

---

## 2. 状态口径

| 状态 | 含义 |
|------|------|
| 🔴 未开始 | 尚未实施 |
| 🟡 进行中 | 代码编写中 |
| 🟢 已完成 | 代码+测试+文档到位，通过验收 |
| ⚪ 阻塞 | 依赖未满足 |
| ⏸️ 暂缓 | 主动推迟 |

## 2.1 当前状态（2026-07-03）

| Phase | 编号 | 需求 | 状态 |
|-------|------|------|------|
| Phase 1 (P0) | R-TCO01 | 依赖图构建与拓扑排序 | � 已完成 |
| Phase 1 (P0) | R-TCO02 | "先读后写"强制执行 | 🟢 已完成 |
| Phase 2 (P1) | R-TCO03 | 基于风险等级的排序 | 🔴 未开始 |
| Phase 2 (P1) | R-TCO04 | 成本元数据与成本感知调度 | 🔴 未开始 |
| Phase 3 (P2) | R-TCO05 | 工具可靠性评分与调度加权 | 🔴 未开始 |
| Phase 3 (P2) | R-TCO06 | 跨步骤推断式并行 | 🔴 未开始 |

---

## 3. 核心架构变更

### 3.1 当前工具调用流程

```text
LLM 输出 tool_calls（顺序由 LLM 决定）
  ↓
partition_tool_calls(tool_calls)
  ├─ 遍历 tool_calls，按 CONCURRENCY_SAFE_TOOLS 分组
  ├─ 连续安全工具 → 同一 batch
  └─ 遇到不安全工具 → 新 batch（屏障）
  ↓
for batch in batches:
    if all safe: await asyncio.gather(*batch)
    else:        for call in batch: await execute(call)
  ↓
结果返回 LLM → 下一轮 ReAct
```

### 3.2 目标架构（Phase 1+2 完成后）

```text
LLM 输出 tool_calls（顺序由 LLM 建议，但系统会重排）
  ↓
┌─────────────────────────────────────────────────────┐
│ ToolCallScheduler（新增：agents/tool_scheduler.py） │
│                                                      │
│  Stage 1: partition_tool_calls(tool_calls)           │
│    → 按并发安全/不安全分批（保留现有逻辑）             │
│                                                      │
│  Stage 2: ToolDependencyGraph.build(tool_calls)      │
│    → 分析原始 tool_calls 的 I/O 依赖，构建有向无环图   │
│    → 检测循环依赖并报错                               │
│                                                      │
│  Stage 3: topological_sort(dag)                      │
│    → Kahn 算法 → 分层执行计划（每层内无依赖）          │
│                                                      │
│  Stage 4: 策略排序器（按优先级依次应用）               │
│    ├─ RiskOrdering:     同层按风险升序（low→critical）│
│    ├─ CostOrdering:     同层按成本升序（便宜→贵）      │
│    ├─ ReliabilityOrdering: 同层按可靠性降序（高→低）   │
│    └─ WriteAfterRead:   写入工具绝对后置               │
│                                                      │
│  Stage 5: 生成 ExecutionPlan                         │
│    → [Layer_0: [tool_a, tool_b],  ← 可并行           │
│    →  Layer_1: [tool_c],                             │
│    →  Layer_2: [tool_d, tool_e], ← 可并行，含写入屏障  │
│    →  ...]                                           │
└─────────────────────────────────────────────────────┘
  ↓
for layer in execution_plan:
    if layer.layer_type == LayerType.READ_ONLY: await asyncio.gather(*layer.tool_calls)
    else:    await sequential_execute(layer.tool_calls)  # WRITE_BARRIER 层串行
  ↓
结果返回 LLM → 下一轮 ReAct
```

### 3.3 关键设计决策

| 决策点 | 选择 | 理由 |
|--------|------|------|
| 排序时机 | `partition_tool_calls` 之后、执行之前 | 不改变 LLM 的工具选择权，只优化执行顺序 |
| LLM 顺序 vs 系统顺序 | 系统排序优先生效，LLM 顺序作为 tie-breaker | 系统保证正确性（依赖+安全），LLM 提供意图顺序 |
| 排序失败降级 | 退回 LLM 原始顺序 + 告警日志 | 不阻塞用户请求 |
| 依赖推断 vs 显式声明 | 自动推断为主、显式声明为辅 | 降低开发者负担，关键依赖可显式覆盖 |
| 并行度上限 | 复用现有逻辑（无硬上限，`asyncio.gather` 自然并发） | 不引入新的并行度控制 |

---

## 4. Phase 1（P0）：依赖感知排序 + 先读后写

### 4.1 新增文件

#### 4.1.1 `agents/tool_dependency.py` — 工具依赖图

```text
class ToolDependencyGraph:
    """从 tool_calls 列表构建 I/O 依赖 DAG"""
    
    nodes: Dict[str, ToolCallNode]     # tool_call_id → node
    edges: List[Tuple[str, str]]       # (from_id, to_id)
    
    def build(self, tool_calls: list, tool_registry: ToolRegistry) -> DependencyGraph
        """分析 tool_calls 的 I/O 关系，构建依赖图"""
        # 1. 为每个 tool_call 创建节点
        # 2. 对每对 (call_a, call_b):
        #    a. 获取 call_a 的 output_schema 和 call_b 的 input_schema
        #    b. 如果 call_b 的某个参数值引用了 call_a 的输出（如 "${prev.doc_id}"）
        #       或 call_b 的某个必填参数与 call_a 的输出字段重叠 → 建立依赖边
        #    c. 如果 call_b 的显式 depends_on 包含 call_a → 建立依赖边
        # 3. has_cycle() → 报错
        # 4. 返回 DAG
    
    def has_cycle(self) -> bool
        """DFS 三色标记法环检测"""
    
    def topological_sort(self) -> List[List[str]]
        """Kahn 算法 → 分层执行计划"""
        # 返回: [[call_id_1, call_id_2], [call_id_3], ...]
        # 每层内无相互依赖，可并行执行
    
    def validate_params(self, ordered_layers) -> List[str]
        """验证排序后每层的参数是否都能从前层获取"""
```

#### 4.1.2 `agents/tool_scheduler.py` — 工具调度器（主编排入口）

```text
class ToolCallScheduler:
    """工具调用调度器：依赖分析 → 策略排序 → 生成执行计划"""
    
    def __init__(
        self,
        scheduling_enabled: bool = True,   # 全局开关，关闭时降级为原始 partition_tool_calls
        risk_ordering: bool = True,
        cost_ordering: bool = True,
        reliability_weighting: bool = False,  # Phase 3
        write_after_read: bool = True,
        allow_write_before_read: bool = False,
    )
    
    def schedule(self, tool_calls: list, context: SchedulingContext) -> ExecutionPlan
        """主编排入口"""
        # 1. partition_tool_calls(tool_calls) → batches（保留现有并发安全分批）
        # 2. ToolDependencyGraph.build(tool_calls) → DAG（基于原始 tool_calls 分析 I/O 依赖）
        # 3. topological_sort(DAG) → layers（拓扑分层，覆盖原始分批）
        # 4. 依次应用策略排序器（Risk → Cost → Reliability → WriteAfterRead）
        # 5. 返回 ExecutionPlan(layers, metadata)
    
    def apply_ordering_strategies(self, layers, strategies) -> layers
        """按优先级依次应用排序策略"""
    
    def to_execution_plan(self, layers) -> ExecutionPlan
        """将分层计划转换为可执行计划"""

class ExecutionPlan:
    """分层执行计划"""
    layers: List[ExecutionLayer]  # 有序列表
    metadata: SchedulingMetadata  # 排序决策记录（用于 trace）
    total_layers: int
    
class ExecutionLayer:
    """单层执行单元"""
    tool_calls: List[ToolCall]    # 本层可并行执行
    has_write_barrier: bool       # 是否含写入操作（影响下层启动条件）
    layer_type: LayerType         # READ_ONLY | MIXED | WRITE_BARRIER
    
class LayerType(Enum):
    """执行层类型"""
    READ_ONLY = "read_only"        # 全只读工具，可安全并行
    MIXED = "mixed"                 # 混合（不应出现，已有 WriteAfterRead 保证分离）
    WRITE_BARRIER = "write_barrier" # 含写入操作，需等待前层完成后串行执行

class SchedulingContext:
    """调度上下文（传递请求级信息，不参与排序决策）"""
    request_id: str
    user_id: str
    conv_id: str
    available_tools: List[ToolDefinition]
    cost_tracker: Optional[CostTracker] = None
    reliability_tracker: Optional[ToolReliabilityTracker] = None

class SchedulingMetadata:
    """排序元数据（写入 trace）"""
    original_order: List[str]     # LLM 原始顺序
    reordered_order: List[str]    # 系统重排后顺序
    reorder_reasons: List[str]    # 重排原因列表
    skip_reasons: List[str] = []  # 跳过高风险层的原因（如 "low_risk_failure"）
    dependency_edges: List[Tuple] # 发现的依赖边
    risk_reorders: int            # 风险重排次数
    cost_reorders: int            # 成本重排次数
    low_cost_mode: bool = False   # 是否启用了低成本模式
```

### 4.2 修改文件

#### 4.2.1 `agents/base.py` — ReAct 循环中接入调度器

**改动位置**：`_handle_react()` 中 `partition_tool_calls()` 之后、`asyncio.gather()` 之前（约第 1584-1620 行）

```text
当前代码（简化）：
  batches = partition_tool_calls(tool_calls)
  for batch in batches:
      if all_safe: results = await asyncio.gather(...)
      else:        results = [await execute(c) for c in batch]

改为：
  # 注意：cost_tracker 需从 Agent/Orchestrator 层注入到 BaseAgent
  scheduler = ToolCallScheduler(write_after_read=True)
  plan = scheduler.schedule(tool_calls, context=SchedulingContext(
      request_id=req.request_id,
      user_id=req.user_id,
      conv_id=req.conv_id,
      available_tools=self.tools,
      cost_tracker=getattr(self, 'cost_tracker', None),
  ))
  
  for layer in plan.layers:
      if layer.layer_type == LayerType.READ_ONLY:
          results = await asyncio.gather(*layer.tool_calls)
      elif layer.layer_type == LayerType.WRITE_BARRIER:
          # 等待前层所有只读操作完成
          await self._wait_previous_layers_complete()
          results = [await self._execute_single_tool(tc) for tc in layer.tool_calls]
      
      # 记录 trace
      trace.add_scheduling_metadata(plan.metadata)
```

**改动原则**：
- 不改变 LLM 的工具选择权（LLM 仍然决定调用哪些工具）
- 排序逻辑作为执行前的"后处理器"
- 排序失败时降级到 LLM 原始顺序（`fallback_to_original_order`）
- 通过 `scheduling_enabled: bool = True` 配置开关控制

#### 4.2.2 `mcp/tool_manager.py` — 工具 I/O schema 标准化

**改动位置**：`Tool` 数据类 / `ToolManifest` 增加字段

> 注意：`risk_level`（`low`/`medium`/`high`/`critical`）已存在于 `ToolManifest`（`mcp/tool_manifest.py:12`），无需新增，Phase 2 直接复用。

```text
@dataclass
class ToolManifest:
    # ... 现有字段（name, description, risk_level, parameters, ...）...
    
    # 新增：I/O schema（用于依赖推断）
    input_schema: Optional[Dict[str, Any]] = None
        # {"doc_id": {"type": "string", "required": True, "description": "文档ID"}}
    output_schema: Optional[Dict[str, Any]] = None  
        # {"doc_id": {"type": "string", "description": "创建的文档ID"},
        #  "content": {"type": "string", "description": "文档内容"}}
    
    # 新增：显式依赖声明
    depends_on: Optional[List[str]] = None
        # ["doc_search"]  ← 本工具依赖 doc_search 的输出
    
    # 新增：成本元数据（Phase 2）
    cost_estimate: Optional[ToolCostEstimate] = None

@dataclass  
class ToolCostEstimate:
    avg_tokens: int = 0           # 平均 token 消耗
    api_call_cost: float = 0.0    # 单次 API 调用费用（美元）
    avg_latency_ms: int = 0       # 平均延迟（毫秒）
    is_expensive: bool = False    # 是否为高成本工具
```

#### 4.2.3 `agents/pre_execution_pipeline.py` — 与调度器协同

**改动**：调度器生成执行计划后，高风险工具仍需走执行前管道（人机协同确认）。调度器的"重排到末尾"和管道的"审批门控"是互补关系。

```text
流程变更：
  调度器.schedule() → ExecutionPlan
    ↓
  for layer in plan.layers:
      for tool_call in layer:
          if tool_call.risk_level in ('high', 'critical') and _is_last_layer(layer, plan):
              # 高风险且已排到末尾 → 走审批管道
              pre_execution_pipeline.check(tool_call) → await human_confirm()
      execute_layer(layer)
```

---

## 5. Phase 2（P1）：风险排序 + 成本感知调度

### 5.1 风险排序实现

#### 5.1.1 新增 `agents/tool_scheduler.py` 中的 `RiskOrderingStrategy`

```text
class RiskOrderingStrategy:
    """同层工具按风险升序排列（low → medium → high → critical）"""
    
    RISK_WEIGHTS = {
        "low": 0,
        "medium": 1,
        "high": 2,
        "critical": 3,
    }
    
    def apply(self, layer: ExecutionLayer) -> ExecutionLayer:
        """对同层工具按 risk_level 升序排列"""
        layer.tool_calls.sort(key=lambda tc: self.RISK_WEIGHTS.get(tc.risk_level, 0))
        return layer
    
    def should_skip_high_risk(self, layer_results: dict, next_layer: ExecutionLayer) -> bool:
        """如果低风险工具失败，是否跳过后续高风险工具"""
        if any(r.is_error for r in layer_results.values()):
            if any(tc.risk_level in ('high', 'critical') for tc in next_layer.tool_calls):
                return True  # 低风险失败 → 跳过高风险
        return False
```

#### 5.1.2 高风险前置校验失败的处理

```text
在 ExecutionPlan 执行循环中：
  for i, layer in enumerate(plan.layers):
      results = await execute_layer(layer)
      
      if any_error(results) and i < len(plan.layers) - 1:
          next_layer = plan.layers[i + 1]
          if has_high_risk_tools(next_layer):
              log.warning("Low-risk tools failed, skipping high-risk layer")
              plan.metadata.skip_reasons.append("low_risk_failure")
              break  # 停止执行后续高风险层
```

### 5.2 成本感知调度实现

#### 5.2.1 工具成本元数据注册

> 以下示例为示意性代码，实际注册方式以当前 `MCPToolManager` 的工具注册机制为准。

```text
# 示意：工具注册时声明 cost_estimate（具体字段位置见 §4.2.2 ToolManifest）

# doc_search（低成本本地工具）
ToolManifest(
    name="doc_search",
    risk_level="low",
    cost_estimate=ToolCostEstimate(
        avg_tokens=500,
        api_call_cost=0.0,      # 本地检索无 API 费用
        avg_latency_ms=200,
        is_expensive=False,
    ),
)

# doc_embedding_search（高成本 API 工具）
ToolManifest(
    name="doc_embedding_search", 
    risk_level="low",
    cost_estimate=ToolCostEstimate(
        avg_tokens=2000,
        api_call_cost=0.002,     # embedding API 调用费用
        avg_latency_ms=800,
        is_expensive=True,       # 标记为高成本工具
    ),
)
```

#### 5.2.2 新增 `agents/tool_scheduler.py` 中的 `CostOrderingStrategy`

```text
class CostOrderingStrategy:
    """同层工具按成本升序排列（便宜的先执行）"""
    
    def apply(self, layer: ExecutionLayer) -> ExecutionLayer:
        layer.tool_calls.sort(key=lambda tc: (
            tc.cost_estimate.api_call_cost if tc.cost_estimate else 0,
            tc.cost_estimate.avg_latency_ms if tc.cost_estimate else 0,
        ))
        return layer

class BudgetAwareMode:
    """预算驱动的低成本模式"""
    
    def __init__(self, cost_tracker: CostTracker):
        self.cost_tracker = cost_tracker
    
    def should_enable_low_cost_mode(self) -> bool:
        """日预算使用超过 80% 时启用"""
        daily_usage = self.cost_tracker.get_daily_usage()
        daily_budget = self.cost_tracker.daily_budget
        return (daily_usage / daily_budget) > 0.8
    
    def apply_low_cost_replacements(self, tool_calls: list) -> list:
        """高成本工具降级为低成本替代"""
        replacements = {
            "doc_embedding_search": "doc_search",        # embedding → BM25
            "doc_summarize_gpt4": "doc_summarize_flash", # 贵模型 → 便宜模型
        }
        return [
            self._replace_if_expensive(tc, replacements)
            for tc in tool_calls
        ]
```

#### 5.2.3 与 `CostTracker` 集成

```text
# 在 ToolCallScheduler.schedule() 中
def schedule(self, tool_calls, context):
    # ...
    # 注：cost_tracker 从 context 传入，不在 scheduler 构造参数中
    low_cost = False
    cost_tracker = context.cost_tracker
    if cost_tracker:
        budget_mode = BudgetAwareMode(cost_tracker)
        if budget_mode.should_enable_low_cost_mode():
            tool_calls = budget_mode.apply_low_cost_replacements(tool_calls)
            low_cost = True
    
    # ... 依赖分析 + 拓扑排序 + 策略排序 ...
    
    plan = self.to_execution_plan(layers)
    if low_cost:
        plan.metadata.low_cost_mode = True
    
    # 成本排序（同层工具）
    if self.cost_ordering:
        cost_strategy = CostOrderingStrategy()
        for layer in layers:
            layer = cost_strategy.apply(layer)
    # ...
```

---

## 6. Phase 3（P2）：可靠性评分 + 推断式并行

### 6.1 工具可靠性评分

#### 6.1.1 新增 `agents/tool_reliability.py`

```text
@dataclass
class ToolReliabilityStats:
    """工具可靠性滑动窗口统计"""
    tool_name: str
    window_size: int = 100           # 滑动窗口大小
    total_calls: int = 0
    success_count: int = 0
    timeout_count: int = 0
    error_count: int = 0
    latencies_ms: List[float] = []   # 最近 N 次延迟记录
    
    @property
    def success_rate(self) -> float:
        if self.total_calls == 0:
            return 1.0  # 新工具默认乐观
        return self.success_count / self.total_calls
    
    @property
    def p50_latency_ms(self) -> float:
        return percentile(self.latencies_ms, 50)
    
    @property
    def p95_latency_ms(self) -> float:
        return percentile(self.latencies_ms, 95)
    
    @property
    def timeout_rate(self) -> float:
        if self.total_calls == 0:
            return 0.0
        return self.timeout_count / self.total_calls
    
    @property
    def reliability_score(self) -> float:
        """综合可靠性评分（0-1），仿照 AgentStats.routing_score()"""
        return (
            0.7 * self.success_rate +
            0.3 * (1.0 - min(self.timeout_rate, 1.0))
        )
    
    def record(self, success: bool, latency_ms: float, is_timeout: bool):
        """记录一次调用结果"""
        self.total_calls += 1
        if success:
            self.success_count += 1
        if is_timeout:
            self.timeout_count += 1
        self.latencies_ms.append(latency_ms)
        if len(self.latencies_ms) > self.window_size:
            self.latencies_ms.pop(0)

class ToolReliabilityTracker:
    """全局工具可靠性跟踪器"""
    
    _stats: Dict[str, ToolReliabilityStats] = {}
    
    def get(self, tool_name: str) -> ToolReliabilityStats
    def record_call(self, tool_name: str, success: bool, latency_ms: float, is_timeout: bool)
    def get_reliability_score(self, tool_name: str) -> float
    def get_unreliable_tools(self, threshold: float = 0.5) -> List[str]
    
    def save_to_disk(self, path: str)  # 持久化
    def load_from_disk(self, path: str)
```

#### 6.1.2 `ReliabilityOrderingStrategy`

```text
class ReliabilityOrderingStrategy:
    """同层工具按可靠性降序排列（高可靠性的先执行）"""
    
    def __init__(self, tracker: ToolReliabilityTracker):
        self.tracker = tracker
    
    def apply(self, layer: ExecutionLayer) -> ExecutionLayer:
        layer.tool_calls.sort(
            key=lambda tc: self.tracker.get_reliability_score(tc.name),
            reverse=True  # 高可靠性优先
        )
        return layer

class GuardAction(Enum):
    """可靠性守卫动作"""
    PROCEED = "proceed"     # 正常执行
    PRECHECK = "precheck"   # 先预检查再执行
    DEGRADE = "degrade"     # 降级到 fallback 工具

class ReliabilityGuard:
    """低可靠性工具的保护机制"""
    
    RELIABILITY_PRECHECK_THRESHOLD = 0.8   # 低于 80% 启用预检查
    RELIABILITY_DEGRADE_THRESHOLD = 0.5    # 低于 50% 触发降级
    
    def guard(self, tool_call: ToolCall, tracker: ToolReliabilityTracker) -> GuardAction:
        score = tracker.get_reliability_score(tool_call.name)
        
        if score >= self.RELIABILITY_PRECHECK_THRESHOLD:
            return GuardAction.PROCEED       # 正常执行
        elif score >= self.RELIABILITY_DEGRADE_THRESHOLD:
            return GuardAction.PRECHECK      # 先预检查再执行
        else:
            return GuardAction.DEGRADE       # 降级到 fallback 工具
```

### 6.2 跨步骤推断式并行

#### 6.2.1 新增 `agents/speculative_prefetch.py`

```text
class SpeculativePreFetcher:
    """推断式预取器：在当前步骤执行期间，预判下一轮可能需要的工具调用"""
    
    def __init__(
        self,
        max_prefetch: int = 2,
        prefetch_timeout_ms: int = 5000,
    )
    
    async def analyze_and_prefetch(
        self,
        current_tool_calls: List[ToolCall],
        llm_response_text: str,            # LLM 的思考文本（可能包含"我还需要查 X"）
        available_tools: List[ToolDefinition],
        dependency_graph: ToolDependencyGraph,
    ) -> Dict[str, Any]:
        """
        分析 LLM 输出，识别可能的下一步工具调用，提前执行
        
        规则：
        1. 从 LLM 文本中匹配"我还需要"/"接下来要"/"然后查"等模式
        2. 从历史 ReAct 模式中学习常见工具调用序列
        3. 仅预取只读工具
        4. 不预取与当前工具有数据依赖的工具
        """
    
    def _extract_intent_from_text(self, text: str) -> List[str]:
        """从 LLM 思考文本中提取工具调用意图"""
        patterns = [
            r"还需要(?:调用|查询|搜索|读取?)?[「『]?(\w+)",
            r"接下来(?:要|需要)?[「『]?(\w+)",
            r"然后(?:调用|查询)?[「『]?(\w+)",
        ]
        # ...
    
    def _learn_from_history(self, recent_tool_sequences: List[List[str]]) -> Dict[str, float]:
        """从历史序列学习常见工具调用模式（马尔可夫链）"""
        # 构建转移概率矩阵：P(tool_next | tool_current)
    
    def cache_result(self, tool_name: str, params: dict, result: Any)
    def check_cache(self, tool_name: str, params: dict) -> Optional[Any]
```

#### 6.2.2 在 ReAct 循环中集成预取

```text
# 在 _handle_react() 中
async def _handle_react(self, ...):
    prefetcher = SpeculativePreFetcher() if self.speculative_parallel else None
    
    for step in range(max_steps):
        # ... 当前步骤的工具执行 ...
        
        if prefetcher and current_layer.layer_type == LayerType.READ_ONLY:
            # 在后台启动预取（不阻塞当前步骤）
            prefetch_task = asyncio.create_task(
                prefetcher.analyze_and_prefetch(
                    current_tool_calls=tool_calls,
                    llm_response_text=response_text,
                    available_tools=self.tools,
                    dependency_graph=dag,
                )
            )
        
        # ... 等待当前步骤完成 ...
        
        # 下一轮 ReAct 开始前检查缓存
        if prefetcher:
            for next_tool_call in llm_next_tool_calls:
                cached = prefetcher.check_cache(next_tool_call.name, next_tool_call.params)
                if cached:
                    results[next_tool_call.id] = cached  # 命中缓存
```

---

## 7. 改动文件清单

### 7.1 新增文件

| 文件 | Phase | 说明 |
|------|-------|------|
| `agents/tool_dependency.py` | P0 | 工具依赖图构建 + 拓扑排序 |
| `agents/tool_scheduler.py` | P0 | 工具调度器（主编排入口）+ ExecutionPlan |
| `agents/tool_reliability.py` | P2 | 工具可靠性滑动窗口统计 + 跟踪器 |
| `agents/speculative_prefetch.py` | P2 | 跨步骤推断式预取器 |
| `tests/test_tool_dependency.py` | P0 | 依赖图 + 拓扑排序单元测试 |
| `tests/test_tool_scheduler.py` | P0 | 调度器集成测试 |
| `tests/test_tool_reliability.py` | P2 | 可靠性评分测试 |
| `tests/test_speculative_prefetch.py` | P2 | 预取器测试 |

### 7.2 修改文件

| 文件 | Phase | 改动内容 |
|------|-------|----------|
| `agents/base.py` | P0 | `_handle_react()` 中接入 `ToolCallScheduler`，替换直接 `partition_tool_calls → asyncio.gather` |
| `mcp/tool_manager.py` | P0+P2 | `Tool`/`ToolManifest` 增加 `input_schema`、`output_schema`、`depends_on`、`cost_estimate`；工具调用后记录可靠性统计 |
| `mcp/tool_manifest.py` | P1 | 确保所有工具声明 `risk_level`（检查是否有缺省值） |
| `agents/pre_execution_pipeline.py` | P1 | 与调度器协同：高风险工具重排到末尾后仍需走审批管道 |
| `agents/cost_tracker.py` | P1 | 暴露 `get_daily_usage()` 和 `daily_budget` 供 `BudgetAwareMode` 查询 |
| `agents/__init__.py` | P0 | 导出 `ToolCallScheduler`、`ToolDependencyGraph` |

---

## 8. 降级与兼容策略

| 场景 | 降级策略 |
|------|----------|
| 依赖图构建失败（如参数 schema 不完整） | 退回 LLM 原始顺序，记录 `WARNING` 日志 |
| 检测到循环依赖 | 拒绝执行，返回错误给 LLM 让其修正 tool_calls |
| 拓扑排序超时（工具数 > 50） | 跳过依赖分析，退回 `partition_tool_calls` 的简单分批 |
| 成本元数据缺失 | 该工具的成本排序权重为 0（不影响其他工具排序） |
| 可靠性统计为空（新工具） | 默认可靠性评分 1.0（乐观初始化） |
| 调度器整体异常 | 完全降级到原始 `partition_tool_calls` 逻辑，确保用户请求不被阻塞 |
| 预取结果未命中 | 仅记录成本（预取浪费），不报错，不影响正常流程 |

---

## 9. 测试策略

### 9.1 单元测试

| 测试类 | 测试内容 |
|--------|----------|
| `TestToolDependencyGraph` | 无依赖场景、线性依赖、分叉依赖、合并依赖、循环依赖检测、显式 `depends_on`、参数字面量不建立伪依赖 |
| `TestTopologicalSort` | 单节点、线性链、菱形依赖、多层分叉、空图 |
| `TestPartitionAndDependency` | `ToolCallScheduler` 内部：`partition_tool_calls` 分批后 → `ToolDependencyGraph.build(tool_calls)` 的正确衔接（验证批量划分不影响依赖分析） |
| `TestRiskOrdering` | 不同风险等级工具的同层排序、`critical` 始终在最后 |
| `TestCostOrdering` | 不同成本工具的同层排序、`low_cost_mode` 替换逻辑 |
| `TestWriteAfterRead` | 写入工具自动重排到只读之后、`allow_write_before_read` 开关 |
| `TestReliabilityStats` | 滑动窗口、成功率计算、P50/P95 延迟、持久化/恢复 |
| `TestSpeculativePreFetcher` | 意图提取、缓存命中/未命中、预取限制 |

### 9.2 集成测试

| 测试场景 | 验证点 |
|----------|--------|
| LLM 输出错误顺序的工具调用 | 系统自动纠正为依赖正确的顺序 |
| 先写入后读取的错误顺序 | 系统自动将写入重排到最后 |
| 高风险工具在低风险校验之前 | 系统自动重排 |
| 预算超 80% 后的工具选择 | `low_cost_mode` 自动启用 |
| 低可靠性工具（< 50%）被调用 | 自动触发降级 |
| 预取命中 | 减少一轮 ReAct 的延迟 |

### 9.3 回归测试

- 现有 395+ 条 ReAct 循环测试全部通过
- `partition_tool_calls` 的行为保持不变（作为调度器的 Stage 1）
- 现有 MCP 工具调用不受影响

---

## 10. 里程碑与交付物

| 里程碑 | 交付物 | 验收标准 |
|--------|--------|----------|
| M1（P0 完成） | `agents/tool_dependency.py` + `agents/tool_scheduler.py` | 依赖分析正确率 > 95%（人工标注 50 个多工具调用场景验证）；现有回归测试全通过 |
| M2（P1 完成） | 风险排序 + 成本感知调度 | 高风险工具始终在低风险之后；预算超 80% 自动启用低成本模式 |
| M3（P2 完成） | 可靠性评分 + 推断式预取 | 工具可靠性统计准确；预取命中率 > 30%（常见多步场景） |

---

## 11. 风险与注意事项

| 风险 | 影响 | 缓解措施 |
|------|------|----------|
| 依赖推断不准确（schema 字段名模糊匹配） | 建立伪依赖，降低并行度 | 提供显式 `depends_on` 覆盖；参数为字面量时不建立依赖 |
| 过度重排导致 LLM 意图被扭曲 | 写入工具的语义顺序被打乱 | 写入工具之间保持 LLM 原始顺序 |
| 成本元数据维护负担 | 新增工具忘记声明成本 | 提供默认值（`is_expensive=False`）；CI 检查必须字段 |
| 可靠性统计冷启动 | 新工具默认高可靠性，可能掩盖问题 | 前 10 次调用标记为"预热期"，不做降级判断 |
| 推断式并行引入的复杂度 | 缓存一致性、资源竞争 | P2 且默认关闭，充分测试后再默认启用 |
