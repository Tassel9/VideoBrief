# DocFlow 基线评测与轨迹评估 — 实施方案

日期：2026-06-10

> 文档定位：P1.0 基线评测 + 智能体轨迹评估的技术实施方案、改动清单和测试策略。
> 何时阅读：开始编码前阅读，了解具体怎么改、改哪些文件。
> 不负责：不展开需求背景和验收标准；需求定义看 `BASELINE_EVAL_AND_TRACE_REQUIREMENT.md`。
> 前置依赖：现有评估基础设施（`LLMJudge`、`EndToEndEvaluator`、`IntentEvaluator`）均已就绪。

---

## 1. 实施总览

```text
Phase 0（手工，2-3 天）: 用例编写与标注
  ├─ 0.1 编写 20-30 条 YAML 评测用例
  └─ 0.2 标注 expected_tools / expected_strategy / expected_answer_keywords

Phase 1（P0，2-3 天）: R-EVAL01 + R-EVAL04 — 数据模型 + 一键运行入口
  ├─ 1.1 实现 EvalCase 数据模型与加载器
  ├─ 1.2 实现 baseline runner 主入口
  └─ 1.3 接入现有 LLMJudge + EndToEndEvaluator

Phase 2（P0，2-3 天）: R-EVAL02 — 轨迹评估器
  ├─ 2.1 实现 TrajectoryEvaluator 核心类
  ├─ 2.2 实现 4 种比较模式（exact_match / in_order / precision / recall）
  ├─ 2.3 将轨迹评估接入 baseline runner
  └─ 2.4 编写 TrajectoryEvaluator 单元测试

Phase 3（P0，2-3 天）: R-EVAL03 — 路由决策评估
  ├─ 3.1 实现 RouterDecisionEvaluator
  ├─ 3.2 接入 ExecutionRouter 的实际决策记录
  └─ 3.3 统计 Router 准确率 + 误判模式

Phase 4（P1，后续）: R-EVAL05 — CI 集成
  ├─ 4.1 提供 --ci 模式（返回退出码）
  ├─ 4.2 Prometheus 评测指标暴露
  └─ 4.3 PerformanceMonitor 集成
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

## 2.1 当前状态（2026-06-10）

| Phase | 编号 | 需求 | 状态 | 测试 |
|-------|------|------|------|------|
| Phase 0 | — | 用例编写与标注（20-30 条 YAML） | � 进行中（12/20 条已完成） | — |
| Phase 1 | R-EVAL01 | 基线评测用例集（代码部分） | 🟢 已完成 | 21 条新测试 PASS |
| Phase 1 | R-EVAL04 | 可重复运行评测入口 | 🟢 已完成 | baseline_runner.py + CLI |
| Phase 2 | R-EVAL02 | 轨迹评估器 | 🔴 未开始 | — |
| Phase 3 | R-EVAL03 | 路由决策评估 | 🔴 未开始 | — |
| Phase 4 | R-EVAL05 | CI/监控集成 | 🔴 未开始 | — |
| — | R-EVAL06 | 答案质量评分增强 | ⏸️ 暂缓（P2） | — |

---

## 3. Phase 1（P0）：用例集 + 一键运行入口

### 3.1 文件结构

```text
doc/eval_cases/                       # 新增：评测用例目录
  ├── precise_recall/                 # 精确召回类
  │   ├── eval_001_regulation_5_3.yaml
  │   ├── eval_002_person_name.yaml
  │   └── ...
  ├── keyword_extraction/             # 关键词提取类
  ├── audio_transcription/            # 音频转写类
  ├── ocr_text/                       # OCR 识别类
  ├── cross_turn_memory/              # 跨轮 Memory 类
  ├── complex_routing/                # 复杂路由类
  ├── simple_direct/                  # 简单直达类
  └── edge_cases/                     # 边界情况

evaluation/
  ├── evaluator.py                    # 已有：EndToEndEvaluator
  ├── eval_models.py                  # 新增：EvalCase 数据模型
  ├── eval_loader.py                  # 新增：YAML 用例加载器
  └── baseline_runner.py              # 新增：baseline 主入口

data/eval/
  └── baselines/                      # 新增：基线快照存放
      ├── baseline_2026-06-XX.json
      └── report_2026-06-XX.md
```

### 3.2 EvalCase 数据模型（`evaluation/eval_models.py`）

```python
@dataclass
class EvalCase:
    """单条评测用例。"""
    case_id: str
    category: str              # precise_recall / keyword_extraction / ...
    difficulty: str            # easy / medium / hard
    question: str
    document_ids: List[str] = field(default_factory=list)
    media_file: Optional[str] = None  # 媒体文件路径（相对于 data/media/），仅音频/OCR 用例使用
    expected_answer_keywords: List[str] = field(default_factory=list)
    expected_tools: List[str] = field(default_factory=list)
    forbidden_tools: List[str] = field(default_factory=list)
    expected_strategy: Optional[str] = None  # 使用 Strategy 枚举成员名（如 "DIRECT_TOOL"），非 .value
    max_expected_steps: int = 3
    min_expected_steps: int = 1            # 用于步数效率评估（Phase 2 TrajectoryEvaluator 消费）
    requires_media: bool = False
    description: str = ""


@dataclass
class EvalCaseResult:
    """单条用例的评测结果。"""
    case_id: str
    passed: bool
    answer_quality: Any = None           # QualityScores (from LLMJudge)
    keyword_hit_rate: float = 0.0        # expected_answer_keywords 命中率
    trajectory: Any = None               # TrajectoryEvalResult (Phase 2 填充)
    router: Any = None                   # RouterEvalResult 单条明细 (Phase 3 填充)
    actual_strategy: Optional[str] = None  # 实际执行的策略
    latency_ms: float = 0.0
    error: Optional[str] = None
```

### 3.3 YAML 用例格式（`doc/eval_cases/precise_recall/eval_001.yaml`）

```yaml
case_id: "eval_001"
category: "precise_recall"
difficulty: "easy"
description: "制度编号精确查询"
question: "制度第5.3条关于验收标准的具体要求是什么？"
document_ids: ["demo_regulation_001"]
media_file: null                       # 仅音频/OCR 用例填写，如 "sample_meeting.mp3"
expected_answer_keywords:
  - "验收"
  - "5.3"
  - "标准"
expected_tools:
  - "doc_search"
forbidden_tools:
  - "knowledge_search"
expected_strategy: "DIRECT_TOOL"
max_expected_steps: 2
min_expected_steps: 1
requires_media: false
```

### 3.4 Baseline Runner（`evaluation/baseline_runner.py`）

**运行环境**：

```text
- 自包含初始化：baseline_runner 自行创建 AsyncLLMClient + AgentOrchestrator，不依赖 FastAPI 进程
- 需要 DEEPSEEK_API_KEY 环境变量（用于 LLMJudge 评分和 Orchestrator 执行）
- 评测专用文档需预先上传到 DocFlow 并获取 doc_id，或使用 doc/demo_docs/ 中已有文档
- 媒体用例（音频/OCR）需预先将媒体文件放入 data/media/，并完成 ASR/OCR 抽取入库
- 支持 --dry-run 模式：仅验证用例 YAML 格式，不调用 LLM
```

**核心流程**：

```text
0. 评测环境一致性保证：
   - Orchestrator 初始化时 Critic=关闭, Supervisor=关闭
   - LLM 调用统一使用 temperature=0.0
   - （评测关注 Agent 基本能力基线，而非 Critic 修正后结果）
   - 注：Critic 误杀/漏检评估见 Phase 3，届时会单独开启 Critic 跑第二轮
1. 加载所有 YAML 用例 → List[EvalCase]
2. 对每条用例：
   a. 检查前置条件（文档是否存在、媒体文件是否已处理）
   b. 构建 Request → Orchestrator.run()
   c. 获取 AgentResponse（含 react_traces）
   d. LLMJudge.judge(question, answer) → QualityScores
   e. 答案关键词检测（expected_answer_keywords）
   f. 如果用例有 expected_tools → 对 react_traces 逐条调用 .to_dict() 后
      写入 EvalCaseResult.trajectory（TraceTool.to_dict() 确保 JSON 可序列化；
      （供 Phase 2 TrajectoryEvaluator 消费，数据通过 baseline JSON 传递）
      注意：ToolTrace 非 JSON 原生类型，必须调用 trace.to_dict() 后再序列化
3. 汇总：
   - 答案质量分（LLMJudge 四维度）
   - 关键词命中率
   - 整体通过率（答案质量分 ≥ threshold）
4. 输出：
   - data/eval/baselines/baseline_YYYY-MM-DD.json
   - data/eval/baselines/report_YYYY-MM-DD.md
```

<!-- LLMJudge 导入说明：LLMJudge 定义在 evaluation/evaluator.py 中，
     baseline_runner 使用 from evaluation.evaluator import LLMJudge 导入。
     LLMJudge 内部依赖 AsyncLLMClient，需与 Orchestrator 共用同一个 client 实例。 -->

**CLI 接口**：

```bash
# 运行全量
python -m evaluation.baseline_runner

# 按分类筛选
python -m evaluation.baseline_runner --category precise_recall

# 与历史基线对比
python -m evaluation.baseline_runner --compare data/eval/baselines/baseline_2026-06-10.json

# CI 模式（返回退出码）
python -m evaluation.baseline_runner --ci --threshold 0.85
```

### 3.5 改动清单（Phase 1）

| 文件 | 操作 | 说明 |
|---|---|---|
| `evaluation/eval_models.py` | 新增 | EvalCase、EvalCaseResult 数据模型 |
| `evaluation/eval_loader.py` | 新增 | YAML 用例加载器，支持 glob 模式 |
| `evaluation/baseline_runner.py` | 新增 | 主入口，编排评测流程 |
| `evaluation/__init__.py` | 新增 | 模块初始化，导出 eval_models / eval_loader / baseline_runner |
| `doc/eval_cases/**/*.yaml` | 新增 | 20-30 条评测用例 |
| `scripts/run_baseline.sh` | 新增 | Shell 包装脚本（可选） |

---

## 4. Phase 2（P0）：轨迹评估器

### 4.1 TrajectoryEvaluator（`evaluation/trajectory_evaluator.py`）

```python
from dataclasses import dataclass, field
from typing import List, Optional

from agents.react_executor import ToolTrace


class TrajectoryEvaluator:
    """智能体执行轨迹的结构化评估器。
    
    参考第19章的六种比较方法：
    - exact_match: 必须与理想序列完全一致
    - in_order: 正确操作按顺序出现，允许额外步骤
    - any_order: 正确操作以任意顺序出现
    - precision: |预期 ∩ 实际| / |实际|
    - recall: |预期 ∩ 实际| / |预期|
    - single_tool_use: 检查特定工具是否被调用
    """
    
    def evaluate(
        self,
        traces: List[ToolTrace],
        expected_tools: List[str],
        mode: str = "in_order",
        forbidden_tools: Optional[List[str]] = None,
        max_expected_steps: int = 5,
    ) -> TrajectoryEvalResult:
        ...
```

### 4.2 评估输出（`TrajectoryEvalResult`）

```python
@dataclass
class TrajectoryEvalResult:
    case_id: str
    mode: str                           # 使用的比较模式
    passed: bool
    
    # 工具选择
    tool_selection_score: float         # precision 或 recall（取决于 mode）
    actual_tools: List[str]             # 实际调用的工具
    expected_tools: List[str]           # 预期的工具
    missing_tools: List[str]            # 应该调用但未调用的
    extra_tools: List[str]              # 调用了但未预期的
    forbidden_tool_violation: bool      # 是否调用了禁止的工具
    forbidden_tools_called: List[str]   # 实际调用的禁止工具
    
    # 步数效率
    actual_steps: int
    expected_max_steps: int
    expected_min_steps: int             # 来自 EvalCase.min_expected_steps
    step_efficiency: float              # min(1.0, expected_max / actual)；若 actual < expected_min 则额外扣 0.2
    
    # 路由
    expected_strategy: Optional[str]
    actual_strategy: Optional[str]
    router_accuracy: Optional[bool]     # True 表示预期策略 == 实际策略；None 表示未标注策略
    
    # 详细
    trace_summary: str
    issues: List[str]
```

### 4.3 比较模式实现细节

| 模式 | 通过条件 | 适用场景 |
|---|---|---|
| `exact_match` | 实际工具序列 == 预期工具序列（长度+顺序完全一致） | 高风险场景（如合规审查） |
| `in_order` | 预期工具按顺序全部出现，允许中间有额外工具调用 | 有灵活性的标准流程 |
| `precision` | `|预期 ∩ 实际| / |实际| ≥ threshold`（默认 0.5） | 关注"是否滥用了工具" |
| `recall` | `|预期 ∩ 实际| / |预期| ≥ threshold`（默认 0.5） | 关注"是否遗漏了必要工具" |

**默认模式**：`in_order` + `recall` 双重评估，PASS 需两者都满足。

### 4.4 改动清单（Phase 2）

| 文件 | 操作 | 说明 |
|---|---|---|
| `evaluation/trajectory_evaluator.py` | 新增 | TrajectoryEvaluator + TrajectoryEvalResult；import ToolTrace from agents.react_executor |
| `evaluation/baseline_runner.py` | 编辑 | 集成轨迹评估到主流程 |
| `tests/test_trajectory_evaluator.py` | 新增 | ≥ 10 条单元测试 |

---

## 5. Phase 3（P0）：路由决策评估

### 5.1 RouterDecisionEvaluator（`evaluation/router_evaluator.py`）

**RouteDecision 获取方式**：

```text
baseline_runner 不通过 Orchestrator.run()（该方法不返回 RouteDecision），
而是直接调用 ExecutionRouter.route(message) 获取 RouteDecision，
然后根据决策结果手动选择执行路径。

关键：使用 decision.strategy.name（而非 .value）获取策略名，
     因为 .name 返回 "DIRECT_TOOL" 等枚举成员名，与 YAML 标注一致；
     .value 返回 "direct" 等小写值，与 YAML 标注不匹配。

伪代码：
  # router 来自 Orchestrator._router（需在 enable_router() 后可用）
  router = orchestrator._router
  decision = await router.route(case.question)
  case_result.actual_strategy = decision.strategy.name  # "DIRECT_TOOL" 等
  if decision.strategy == Strategy.DIRECT_TOOL:
      response = await orchestrator.run(req, use_supervisor=False)
  elif decision.strategy == Strategy.PLAN_AND_SOLVE:
      response = await orchestrator.run(req, use_supervisor=True)
  else:
      response = await orchestrator.run(req, use_supervisor=False)
```

**数据结构**：

```python
@dataclass
class RouterEvalResult:
    total_cases: int
    router_accuracy: float              # 策略匹配率
    simple_misrouted_to_complex: int    # 简单→复杂（资源浪费）
    complex_misrouted_to_simple: int    # 复杂→简单（质量风险）
    critic_false_positive: int          # Critic 误杀（需开启 Critic 跑第二轮）
    critic_false_negative: int          # Critic 漏检（需开启 Critic 跑第二轮）
    detail: List[Dict[str, Any]]        # 每条: {"case_id", "expected", "actual", "match", "complexity_score"}
```

### 5.2 数据流

```text
EvalCase.expected_strategy ─┐
                             ├─→ RouterEvalResult
ExecutionRouter.route() ────┘    （统计准确率和误判模式）

（Critic 误杀/漏检需要第二轮：Orchestrator 开启 Critic，
  对比 CriticResult.passed 与 LLMJudge 评分）
CriticResult.passed ────┐
                         ├─→ 误杀/漏检统计
LLMJudge 评分 ──────────┘    （Critic 说不行但 Judge 说行 → 误杀）
```

### 5.3 改动清单（Phase 3）

| 文件 | 操作 | 说明 |
|---|---|---|
| `evaluation/router_evaluator.py` | 新增 | RouterDecisionEvaluator |
| `evaluation/baseline_runner.py` | 编辑 | 集成路由评估到主流程 |
| `tests/test_router_evaluator.py` | 新增 | ≥ 5 条单元测试 |

---

## 6. Phase 4（P1）：CI 与监控集成

### 6.1 CI 集成

在 `.github/workflows/` 或本地 CI 脚本中：

```yaml
# .github/workflows/eval.yml (示例)
- name: Run Baseline Evaluation
  run: |
    python -m evaluation.baseline_runner --ci --threshold 0.85
```

### 6.2 Prometheus 指标

```python
# evaluation/metrics.py
from prometheus_client import Gauge

eval_overall_score = Gauge(
    "docflow_eval_overall_score",
    "Baseline evaluation overall score (0-1)",
    ["category"]
)

eval_router_accuracy = Gauge(
    "docflow_eval_router_accuracy",
    "Router decision accuracy (0-1)",
)

eval_trajectory_score = Gauge(
    "docflow_eval_trajectory_score",
    "Trajectory evaluation score (0-1)",
    ["category"]                       # 按用例分类聚合，避免高基数
)
```

### 6.3 PerformanceMonitor 集成

在 `PerformanceMonitor` 中新增 `eval_*` 指标的采集和告警：
- `eval_overall_score < 0.75` → WARNING
- `eval_router_accuracy < 0.60` → ERROR

### 6.4 改动清单（Phase 4）

| 文件 | 操作 | 说明 |
|---|---|---|
| `evaluation/metrics.py` | 新增 | Prometheus 评测指标 |
| `monitor/performance_monitor.py` | 编辑 | 新增 eval 指标采集 |
| `.github/workflows/eval.yml` | 新增 | CI 评测工作流（可选） |

---

## 7. 测试策略

### 7.1 单元测试

| 测试文件 | 覆盖 | 预估数量 |
|---|---|---|
| `tests/test_eval_models.py` | EvalCase 数据模型序列化/反序列化 | 5 |
| `tests/test_eval_loader.py` | YAML 加载器（有效/无效/缺失字段） | 5 |
| `tests/test_trajectory_evaluator.py` | 4 种比较模式 + 边界情况 | 12 |
| `tests/test_router_evaluator.py` | 路由决策统计 | 5 |
| `tests/test_baseline_runner.py` | 主入口集成测试 | 5 |
| **合计** | | **32** |

### 7.2 回归测试

- 运行全量 395 条现有测试：`python -m pytest tests/ -v`
- 新增 32 条测试全部 PASS
- 全量回归：**241+ 条 PASS**

### 7.3 评测数据验证

- 首次运行 baseline，人工抽查 5 条用例的评分是否合理
- 故意写错一条答案，验证 LLMJudge 能给出更低分
- 故意调用错误的工具，验证 TrajectoryEvaluator 能检测到

---

## 8. 风险与缓解

| 风险 | 缓解措施 |
|---|---|
| 用例质量不高，评测无区分度 | 首批用例从真实使用场景提取；每类至少 3 条；包含 easy/medium/hard 三级 |
| LLMJudge 评分不稳定 | 设置 temperature=0.0；同一用例跑 3 次取中位数 |
| 轨迹标注工作量 | 优先标注工具调用链（有 react_traces 可参考），关键词标注可后补 |
| 评测运行太慢 | 用例控制在 30 条以内；LLM 调用并行化（asyncio.gather） |
| 缺少真实文档作为评测素材 | 使用 `doc/demo_docs/` 中的现有文档；创建最小化的评测专用文档 |

---

## 9. 与现有 IMPLEMENTATION_TRACKER.md 的关系

本方案对应 `IMPLEMENTATION_TRACKER.md` 中的：

```text
第 1 步：P1.0 基线评测 → 本方案 Phase 0 + 1 + 2 + 3
  "建 20-30 条固定 case，覆盖制度编号、人名、关键词、音频转写关键词、
   OCR 文字、跨轮 memory、复杂任务路由；
   记录当前 Recall@K、tool 成功率、memory 命中率、策略路由命中；
   提供可重复运行的 eval 脚本或测试入口。"

  注：Phase 0 = 用例编写（手动工作），Phase 1-3 = 代码实现。
  时间估算：Phase 0 约 2-3 天（20-30 条用例标注），Phase 1-3 各约 2-3 天。

第 9 步：P1.4 健康状态 → 本方案 Phase 4（部分覆盖，Prometheus 指标）
```

完成后需在 `IMPLEMENTATION_TRACKER.md` 中更新 P1.0 状态为 🟢 已完成。
