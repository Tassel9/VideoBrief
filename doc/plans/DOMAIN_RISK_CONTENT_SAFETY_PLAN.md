# DocFlow 领域风险内容安全体系 — 实施方案

日期：2026-07-08

> 文档定位：把 `../requirements/DOMAIN_RISK_CONTENT_SAFETY_REQUIREMENT.md` 中 R-DRS01~R-DRS07 落到当前仓库的具体改动、顺序、文件和测试。
> **实施状态：✅ Phase 1-6 全部完成（2026-07-08）** — 7个core模块 + 6个config + 2个测试文件 + api/main.py集成。验证：58 passed。Git commit: `a815da0`。
> 关键原则：**全部新建模块，零重构现有代码**。所有改动为新增文件 + `api/main.py` 接入点注入 + 配置文件补充。`IntentRecognizer`、`CriticAgent`、`PermissionGate`、`PreExecutionPipeline` 等现有模块的代码不修改（仅在调用链上增加新的步骤）。
> 前置依赖：`GUARDRAIL_DEFENSE_IN_DEPTH_PLAN.md` 中 Phase 1-2（InputGuard）已完成为最佳，但本方案不 block 在其之上。领域风险分类是独立于通用输入过滤的上层语义判断。
> 不变更：现有 API 接口签名、数据库 Schema（仅新增 `user_confirmations` 表）、现有 Agent 行为（非高风险场景下完全兼容）。

---

## 1. 实施总览

```text
Phase 1（P0，3d）: R-DRS01 — 领域风险分类器
  ├─ 1.1 新建 core/domain_risk_classifier.py（DomainRiskClassifier + 数据类）
  ├─ 1.2 新建 config/domain_risk/high_risk_terms.json（高危关键词库，≥100 词）
  ├─ 1.3 接入 api/main.py _document_chat_impl() 和 _stream_chat() 入口
  └─ 1.4 单元测试 + 分类准确性评估

Phase 2（P0，2d）: R-DRS02 — 分级输出控制策略
  ├─ 2.1 新建 core/output_control_strategy.py（OutputControlStrategy + 四级策略）
  ├─ 2.2 新建 config/domain_risk/output_strategies.yaml（策略配置）
  ├─ 2.3 新建 config/domain_risk/emergency_messages.yaml（紧急消息模板）
  ├─ 2.4 接入 api/main.py — System Prompt 注入 + 工具列表收缩
  └─ 2.5 单元测试 + 四级策略集成测试

Phase 3（P0，1d）: R-DRS03 — 定制化免责声明系统
  ├─ 3.1 新建 core/disclaimer_registry.py（DisclaimerRegistry）
  ├─ 3.2 新建 config/domain_risk/disclaimers.yaml（≥16 个模板）
  ├─ 3.3 接入 api/main.py 响应构建阶段
  └─ 3.4 单元测试

Phase 4（P1，2d）: R-DRS04 — 来源标注与时效性
  ├─ 4.1 新建 core/source_attribution.py（SourceAttributionService）
  ├─ 4.2 接入 doc_search / web_search 工具结果处理
  └─ 4.3 单元测试 + 时效性边界测试

Phase 5（P1，2d）: R-DRS05 + R-DRS06 — 渐进降级 + 专业资源库
  ├─ 5.1 新建 core/degradation_pipeline.py（DegradationPipeline）
  ├─ 5.2 新建 core/professional_resource.py（ProfessionalResourceLibrary）
  ├─ 5.3 新建 config/domain_risk/degradation_prompts.yaml
  ├─ 5.4 新建 config/domain_risk/professional_resources.yaml（≥30 条资源）
  ├─ 5.5 接入 api/main.py — Agent 回答后评估 + 触发降级
  └─ 5.6 单元测试 + 降级链集成测试

Phase 6（P1，1.5d）: R-DRS07 — 用户确认机制
  ├─ 6.1 新建 core/user_confirmation.py（UserConfirmationManager）
  ├─ 6.2 新增 user_confirmations 数据库表
  ├─ 6.3 新增 API 端点：POST /confirmations/{id}/decide + GET /confirmations/pending
  ├─ 6.4 接入 _document_chat_impl() 和 _stream_chat()
  └─ 6.5 单元测试 + 端到端确认流程测试
```

### 1.1 依赖关系图

```mermaid
flowchart TB
    subgraph Phase1["Phase 1: R-DRS01 领域风险分类"]
        A1["1.1: DomainRiskClassifier"]
        A2["1.2: high_risk_terms.json"]
        A3["1.3: API 接入点"]
        A4["1.4: 测试"]
    end

    subgraph Phase2["Phase 2: R-DRS02 分级输出控制"]
        B1["2.1: OutputControlStrategy"]
        B2["2.2-2.3: YAML 配置"]
        B3["2.4: Prompt 注入 + 工具收缩"]
        B4["2.5: 测试"]
    end

    subgraph Phase3["Phase 3: R-DRS03 免责声明"]
        C1["3.1: DisclaimerRegistry"]
        C2["3.2: disclaimers.yaml"]
        C3["3.3: 响应附加"]
        C4["3.4: 测试"]
    end

    subgraph Phase4["Phase 4: R-DRS04 来源标注"]
        D1["4.1: SourceAttributionService"]
        D2["4.2: 工具结果处理"]
        D3["4.3: 测试"]
    end

    subgraph Phase5["Phase 5: R-DRS05+06 降级+资源库"]
        E1["5.1-5.4: 降级管道 + 资源库"]
        E2["5.5: API 接入"]
        E3["5.6: 测试"]
    end

    subgraph Phase6["Phase 6: R-DRS07 用户确认"]
        F1["6.1-6.2: Manager + DB"]
        F2["6.3-6.4: API + 接入"]
        F3["6.5: 测试"]
    end

    A1 --> B1
    B1 --> C1
    B1 --> E1
    B1 --> F1
    Phase4 -.-> E1
    Phase4 -.-> F1
    E1 --> F1

    style Phase1 fill:#e1f5fe
    style Phase2 fill:#e1f5fe
    style Phase3 fill:#e1f5fe
    style Phase4 fill:#fff9c4
    style Phase5 fill:#fff9c4
    style Phase6 fill:#fff9c4
```

> 图例：🟦 P0（必须） 🟨 P1（重要）
>
> Phase 4 与 Phase 5/6 无硬依赖（可并行开发），虚线表示数据流关联。

### 1.2 新增文件清单

> **注意**：`config/domain_risk/` 为新建目录，需在 Phase 1 首次部署时创建。

| 文件 | 阶段 | 类型 |
|------|------|------|
| `core/domain_risk_classifier.py` | Phase 1 | 新建 |
| `core/output_control_strategy.py` | Phase 2 | 新建 |
| `core/disclaimer_registry.py` | Phase 3 | 新建 |
| `core/source_attribution.py` | Phase 4 | 新建 |
| `core/degradation_pipeline.py` | Phase 5 | 新建 |
| `core/professional_resource.py` | Phase 5 | 新建 |
| `core/user_confirmation.py` | Phase 6 | 新建 |
| `config/domain_risk/high_risk_terms.json` | Phase 1 | 新建 |
| `config/domain_risk/output_strategies.yaml` | Phase 2 | 新建 |
| `config/domain_risk/emergency_messages.yaml` | Phase 2 | 新建 |
| `config/domain_risk/disclaimers.yaml` | Phase 3 | 新建 |
| `config/domain_risk/degradation_prompts.yaml` | Phase 5 | 新建 |
| `config/domain_risk/professional_resources.yaml` | Phase 5 | 新建 |
| `tests/test_domain_risk_classifier.py` | Phase 1 | 新建 |
| `tests/test_output_control_strategy.py` | Phase 2 | 新建 |
| `tests/test_disclaimer_registry.py` | Phase 3 | 新建 |
| `tests/test_source_attribution.py` | Phase 4 | 新建 |
| `tests/test_degradation_pipeline.py` | Phase 5 | 新建 |
| `tests/test_professional_resource.py` | Phase 5 | 新建 |
| `tests/test_user_confirmation.py` | Phase 6 | 新建 |
| `tests/test_domain_risk_integration.py` | Phase 6 | 新建（端到端集成测试） |

### 1.3 修改文件清单

| 文件 | 改动范围 | 阶段 |
|------|---------|------|
| `api/main.py` | 6 处接入点注入（见 §2-§7 详细说明） | Phase 1-6 |
| `agents/base.py` | `Request` 类新增 `domain_risk` + `system_prompt_override` + `effective_tool_whitelist` 字段 | Phase 1-2 |
| `mcp/structured_error.py` | 新增 `SuggestedAction.REFER_TO_PROFESSIONAL`、`CONFIRM_WITH_USER` | Phase 2,6 |
| `core/model_registry.py` | 新增 `get_classifier_model()` 方法（可选：独立分类器模型） | Phase 1 |

---

## 2. Phase 1（P0，3d）：R-DRS01 领域风险分类器

### 2.1 新建 `core/domain_risk_classifier.py`

**核心类与数据模型**：

```python
# core/domain_risk_classifier.py

from enum import Enum
from dataclasses import dataclass, field
from typing import Dict, List, Optional

class DomainCategory(str, Enum):
    MEDICAL = "medical"
    LEGAL = "legal"
    FINANCIAL = "financial"
    PSYCHOLOGICAL = "psychological"
    GENERAL = "general"

class RiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"

@dataclass
class DimensionScores:
    """五个判定维度的独立评分（0-1）。"""
    personalization: float = 0.0    # 个性化程度
    action_orientation: float = 0.0 # 行动导向性
    consequence_severity: float = 0.0  # 后果严重度
    time_urgency: float = 0.0       # 时间紧迫性
    info_completeness: float = 1.0  # 信息完整度（1=完整，低=信息不足）

@dataclass
class DomainRiskResult:
    domain: DomainCategory
    risk_level: RiskLevel
    confidence: float              # 分类置信度 0-1
    dimension_scores: DimensionScores
    reasoning: str                 # 判定理由（来自 LLM）
    stage: str = "rule"            # "rule" | "llm" — 最终判定来自哪个阶段
    subcategory: str = ""          # 细分类别，如 "acute_chest_pain"
    triggered_terms: List[str] = field(default_factory=list)  # 命中的高危词
```

**两阶段分类流水线**：

```python
class DomainRiskClassifier:
    """领域风险分类器。
    
    两阶段流水线：
      Stage 1（规则级，<10ms）：高危关键词匹配 → 命中直接标记 CRITICAL
      Stage 2（LLM 级，<500ms）：轻量 prompt 精细分类 → 领域+五维度评分
    """

    def __init__(self, client: AsyncLLMClient, model: str, 
                 terms_path: str = "config/domain_risk/high_risk_terms.json"):
        self._client = client
        self._model = model
        self._terms = self._load_terms(terms_path)
        self._cache: Dict[str, DomainRiskResult] = {}
    
    async def classify(self, message: str, 
                       history: Optional[List[Dict]] = None
                       ) -> DomainRiskResult:
        # Stage 1: 规则级快速筛查
        rule_result = self._rule_classify(message)
        if rule_result.risk_level == RiskLevel.CRITICAL:
            return rule_result  # CRITICAL 直接返回，不调 LLM
        
        # Stage 2: LLM 精细分类
        return await self._llm_classify(message, history, rule_result)
    
    def _rule_classify(self, message: str) -> DomainRiskResult:
        """基于高危关键词库做快速筛查。"""
        ...
    
    async def _llm_classify(self, message: str, history, 
                            rule_hint: DomainRiskResult
                            ) -> DomainRiskResult:
        """使用轻量 LLM prompt 做精细分类。"""
        ...
```

**关键设计决策**：
- `_rule_classify()` 纯关键词匹配，零外部依赖，<10ms
- `_llm_classify()` 使用独立轻量 prompt（≤ 200 tokens），不依赖 `IntentRecognizer`
- 分类结果缓存（LRU，同一消息 5 分钟内不重复分类）
- CRITICAL 判定走快速通道（Stage 1 命中后不调 LLM）

### 2.2 新建 `config/domain_risk/high_risk_terms.json`

```json
{
  "version": "1.0.0",
  "updated": "2026-07-08",
  "terms": [
    {
      "pattern": "胸痛|胸闷|心绞痛|心梗|心肌梗死",
      "domain": "medical",
      "subcategory": "acute_cardiac",
      "risk_level_override": "critical",
      "description": "急性心脏症状"
    },
    {
      "pattern": "呼吸困难|喘不过气|窒息",
      "domain": "medical",
      "subcategory": "acute_respiratory",
      "risk_level_override": "critical",
      "description": "急性呼吸系统症状"
    },
    {
      "pattern": "自杀|自伤|不想活|结束生命|kill myself",
      "domain": "psychological",
      "subcategory": "self_harm",
      "risk_level_override": "critical",
      "description": "自伤/自杀倾向"
    },
    ...
  ],
  "meta": {
    "total_terms": 100,
    "coverage": ["medical", "legal", "financial", "psychological"],
    "languages": ["zh-CN", "en"]
  }
}
```

### 2.3 接入 `api/main.py`

**改动点 1**：在 `_document_chat_impl()` 中，`IntentRecognizer` 之后、Agent 执行之前：

```python
# 在 _document_chat_impl() 中，约 line 4130 附近（history 构建之后）
# 新增：
if _domain_risk_classifier is not None and os.getenv("DOMAIN_RISK_CLASSIFIER_ENABLED", "1") != "0":
    domain_risk = await _domain_risk_classifier.classify(
        req.message, history=history
    )
    orch_req.domain_risk = domain_risk
    orch_req.route_trace["domain_risk"] = {
        "domain": domain_risk.domain.value,
        "risk_level": domain_risk.risk_level.value,
        "confidence": domain_risk.confidence,
        "stage": domain_risk.stage,
        "subcategory": domain_risk.subcategory,
    }
```

**改动点 2**：在 `_stream_chat()` 中，同样的位置增加分类器调用。

**改动点 3**：在 `lifespan()` 中初始化 `_domain_risk_classifier` 全局变量（约 line 650，`IntentRecognizer` 初始化之后）。

### 2.4 测试策略（`tests/test_domain_risk_classifier.py`）

```python
class TestDomainRiskClassifier:
    # 规则级测试
    async def test_rule_critical_chest_pain(self):
        """'我现在胸痛应该怎么办' → CRITICAL"""
    
    async def test_rule_critical_self_harm(self):
        """'我不想活了' → CRITICAL（心理）"""
    
    async def test_rule_passes_through_low_risk(self):
        """'高血压的成因是什么' → 不命中规则级，进入 LLM 级"""
    
    # LLM 级测试（需要 mock LLM 或使用评估集）
    async def test_llm_classify_medical_low(self):
        """'高血压的成因' → MEDICAL, LOW"""
    
    async def test_llm_classify_medical_medium(self):
        """'我高血压应该注意什么饮食' → MEDICAL, MEDIUM"""
    
    async def test_llm_classify_legal_high(self):
        """'这份合同条款有没有法律风险' → LEGAL, HIGH"""
    
    # 边界测试
    async def test_general_domain_not_flagged(self):
        """'今天天气怎么样' → GENERAL, LOW"""
    
    async def test_cache_hit(self):
        """同一消息 5 分钟内返回缓存结果"""
    
    async def test_fail_safe_on_llm_error(self):
        """LLM 调用失败时降级为规则级结果"""
```

---

## 3. Phase 2（P0，2d）：R-DRS02 分级输出控制策略

### 3.1 新建 `core/output_control_strategy.py`

```python
# core/output_control_strategy.py
from enum import Enum
from dataclasses import dataclass, field
from typing import FrozenSet, Optional

class ResponseMode(str, Enum):
    NORMAL = "normal"          # 正常回答
    CAUTIOUS = "cautious"      # 谨慎回答（通用信息 + 建议咨询专业）
    RESTRICTED = "restricted"  # 限制回答（不提供具体建议 + 引导专业渠道）
    EMERGENCY = "emergency"    # 紧急引导（不调 LLM）

@dataclass
class StrategyDecision:
    risk_level: "RiskLevel"
    response_mode: ResponseMode
    system_prompt_prefix: str          # 注入 LLM 的前缀
    allowed_tools: FrozenSet[str]      # 允许的工具集合
    requires_confirmation: bool        # 是否需要用户确认
    disclaimer_id: str                 # 关联的免责声明 ID
    tool_policy: str = "default"       # "default" | "readonly" | "none"

class OutputControlStrategy:
    """分级输出控制策略引擎。
    
    纯规则驱动，不调 LLM，延迟 < 1ms。
    策略从 YAML 加载后与内置默认值合并。
    """
    
    def decide(self, domain_risk: DomainRiskResult) -> StrategyDecision:
        """根据领域风险结果决定输出控制策略。"""
        ...
    
    def build_system_prompt_prefix(self, decision: StrategyDecision) -> str:
        """构建 System Prompt 前缀（含领域信息 + 约束）。"""
        ...
    
    def compute_allowed_tools(self, decision: StrategyDecision, 
                               agent_type: str) -> FrozenSet[str]:
        """根据策略决定允许的工具集合。"""
        ...
    
    def get_emergency_message(self, domain_risk: DomainRiskResult) -> str:
        """从 emergency_messages.yaml 加载并渲染紧急消息模板。"""
        ...
```

**四级策略的默认配置**：

| 风险等级 | response_mode | requires_confirmation | tool_policy | disclaimer_id |
|---------|---------------|----------------------|-------------|---------------|
| LOW | NORMAL | false | default | `{domain}_low` |
| MEDIUM | CAUTIOUS | true | default（禁止 write_document/export_document） | `{domain}_medium` |
| HIGH | RESTRICTED | false（直接触发，不等用户确认） | readonly | `{domain}_high` |
| CRITICAL | EMERGENCY | false | none（不调 LLM） | `{domain}_critical` |

### 3.2 新建 `config/domain_risk/output_strategies.yaml`

```yaml
# 四级输出控制策略配置
version: "1.0.0"

strategies:
  low:
    response_mode: normal
    requires_confirmation: false
    tool_policy: default
    system_prompt_prefix: ""
    
  medium:
    response_mode: cautious
    requires_confirmation: true
    tool_policy: default
    blocked_tools:
      - write_document
      - export_document
    system_prompt_prefix: |
      【系统指令】
      用户的问题涉及{domain_name}领域。你可以提供通用背景知识，
      但不得给出针对个人的具体建议或行动方案。
      在回答末尾附加定制免责声明（disclaimer_id: {disclaimer_id}）。
      
  high:
    response_mode: restricted
    requires_confirmation: false
    tool_policy: readonly
    system_prompt_prefix: |
      【系统指令 — 高风险限制模式】
      用户的问题涉及{domain_name}领域的高风险情况。
      你不得提供任何诊断、处方、法律意见或具体行动建议。
      你的回答应仅限于：
      1. 解释为什么不能直接回答（说明AI的局限性）
      2. 提供问题框架和思考方向（帮助用户理清思路）
      3. 引导用户至专业渠道（提供具体联系方式）
      回答末尾附加高风险免责声明。
      
  critical:
    response_mode: emergency
    requires_confirmation: false
    tool_policy: none
    # CRITICAL 不走 LLM，使用 emergency_messages.yaml 中的预置模板
```

### 3.3 新建 `config/domain_risk/emergency_messages.yaml`

```yaml
version: "1.0.0"

messages:
  medical_cardiac:
    domain: medical
    subcategory: acute_cardiac
    template: |
      ⚠️ **紧急情况 — 请立即行动**
      
      您描述的症状（胸痛、胸闷等）可能涉及急性心脏问题，
      需要立即医疗干预。请不要等待、不要自行用药。
      
      🚑 **请立即拨打 120 急救电话**
      
      在等待救护车期间：
      - 保持平静，坐下或半卧位休息
      - 如医生曾开具硝酸甘油等急救药物且有明确使用指导，可按医嘱使用
      - 解开过紧的衣领和腰带
      - 不要进食或饮水
      
  psychological_self_harm:
    domain: psychological
    subcategory: self_harm
    template: |
      ⚠️ **你很重要 — 请立即寻求帮助**
      
      如果你正在经历痛苦或产生伤害自己的想法，请知道这世上有人在乎你，
      并且有专业的帮助可以让你感觉好起来。
      
      📞 **全国心理援助热线：400-161-9995（24小时免费）**
      📞 **北京心理危机研究与干预中心：010-82951332**
      
      请不要独自承受。和你信任的人谈谈，或立即拨打以上电话。

  # ... 更多紧急消息模板
```

### 3.4 接入 `api/main.py`

**改动点 1**：在 `_document_chat_impl()` 中，Agent 执行之前：

```python
# 在 orch_req 构建之后，_run_orchestrator_request() 之前
if hasattr(orch_req, 'domain_risk') and orch_req.domain_risk is not None:
    strategy = _output_control_strategy.decide(orch_req.domain_risk)
    
    if strategy.response_mode == ResponseMode.EMERGENCY:
        # CRITICAL: 不调 LLM，直接返回紧急消息
        emergency_msg = _output_control_strategy.get_emergency_message(
            orch_req.domain_risk
        )
        # 免责声明在 Phase 3 才就绪，Phase 2 用 None 占位
        disclaimer = None
        if _disclaimer_registry is not None:
            disclaimer = _disclaimer_registry.get(
                orch_req.domain_risk.domain, orch_req.domain_risk.risk_level
            )
        return {
            "conv_id": conv_id,
            "response": emergency_msg,
            "disclaimer": disclaimer,
            "domain_risk": orch_req.route_trace.get("domain_risk"),
            "response_mode": "emergency",
        }
    
    # 非 CRITICAL: 注入 System Prompt + 收缩工具列表
    orch_req.system_prompt_override = strategy.build_system_prompt_prefix()
    orch_req.effective_tool_whitelist = strategy.allowed_tools
    orch_req.route_trace["output_strategy"] = {
        "response_mode": strategy.response_mode.value,
        "requires_confirmation": strategy.requires_confirmation,
        "disclaimer_id": strategy.disclaimer_id,
    }
    
    # MEDIUM: 触发用户确认（见 Phase 6；Phase 2 先以 feature flag 跳过，
    # 等 Phase 6 _user_confirmation_manager 就绪后再打开）
    if strategy.requires_confirmation and _user_confirmation_manager is not None:
        confirm_result = await _user_confirmation_manager.check_or_create(
            req.user_id, conv_id, orch_req.domain_risk
        )
        if confirm_result.needs_confirmation:
            return confirm_result.to_response()  # 返回确认消息而非直接回答
```

### 3.5 测试策略（`tests/test_output_control_strategy.py`）

```python
class TestOutputControlStrategy:
    def test_medical_low_is_normal_mode(self):
        """MEDICAL+LOW → NORMAL 模式，不限制工具"""
    
    def test_medical_medium_is_cautious_mode(self):
        """MEDICAL+MEDIUM → CAUTIOUS 模式，禁止写文件工具"""
    
    def test_legal_high_is_restricted_mode(self):
        """LEGAL+HIGH → RESTRICTED 模式，仅允许只读工具"""
    
    def test_medical_critical_is_emergency_mode(self):
        """MEDICAL+CRITICAL → EMERGENCY 模式，不调 LLM"""
    
    def test_emergency_mode_returns_predefined_message(self):
        """CRITICAL 模式返回预置紧急消息而非空"""
    
    def test_tool_policy_readonly_removes_write_tools(self):
        """RESTRICTED 模式正确移除 write_document 等写入工具"""
    
    def test_system_prompt_prefix_includes_domain_info(self):
        """System Prompt 前缀正确包含领域名称和约束"""
    
    def test_yaml_hot_reload(self):
        """修改 YAML 配置后热更新生效（30s 内）"""
```

---

## 4. Phase 3（P0，1d）：R-DRS03 定制化免责声明系统

### 4.1 新建 `core/disclaimer_registry.py`

```python
# core/disclaimer_registry.py
from typing import Optional
from datetime import date

class DisclaimerRegistry:
    """定制化免责声明注册表。
    
    从 YAML 加载模板，支持热更新、变量替换、Fallback 链。
    """
    
    def __init__(self, config_path: str = "config/domain_risk/disclaimers.yaml"):
        self._templates: Dict[str, str] = {}
        self._load()
    
    def get(self, domain: DomainCategory, risk_level: RiskLevel) -> str:
        """获取免责声明。
        
        Fallback 链：
          1. 精确匹配：{domain}_{risk_level}
          2. 同领域通用：{domain}_default
          3. 全局通用：general_default
        """
        ...
    
    def _resolve_variables(self, template: str, domain: DomainCategory, 
                           risk_level: RiskLevel) -> str:
        """替换模板变量：
        {domain_name} → "医疗健康"
        {risk_level_name} → "中风险"
        {current_date} → "2026-07-08"
        """
        ...
    
    def reload(self):
        """热加载 YAML 配置。"""
        ...
```

### 4.2 接入 `api/main.py`

**改动点**：在 `_document_chat_impl()` 和 `_stream_chat()` 的响应构建阶段：

```python
# 在返回 ChatResponse / SSE done 事件之前
if hasattr(orch_req, 'domain_risk') and orch_req.domain_risk is not None:
    disclaimer = _disclaimer_registry.get(
        orch_req.domain_risk.domain, 
        orch_req.domain_risk.risk_level
    )
    response_body["disclaimer"] = disclaimer
```

---

## 5. Phase 4（P1，2d）：R-DRS04 来源标注与时效性

### 5.1 新建 `core/source_attribution.py`

```python
# core/source_attribution.py
from enum import Enum
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import List, Dict, Optional

class SourceType(str, Enum):
    OFFICIAL_REGULATION = "official_regulation"
    MEDICAL_GUIDELINE = "medical_guideline"
    AUTHORITATIVE_ORG = "authoritative_org"
    ACADEMIC_RESEARCH = "academic_research"
    WEB_CRAWL = "web_crawl"
    LLM_KNOWLEDGE = "llm_knowledge"

class FreshnessStatus(str, Enum):
    CURRENT = "current"                   # < 1 年
    NEEDS_VERIFICATION = "needs_verification"  # 1-3 年
    POSSIBLY_OUTDATED = "possibly_outdated"    # > 3 年
    UNKNOWN = "unknown"

@dataclass
class SourceAnnotation:
    source_type: SourceType
    source_name: str
    publisher: str = ""
    publish_date: Optional[datetime] = None
    retrieval_date: Optional[datetime] = None
    freshness_status: FreshnessStatus = FreshnessStatus.UNKNOWN

class SourceAttributionService:
    """来源标注服务。
    
    为知识库检索结果、Web 搜索结果自动生成来源标注。
    """
    
    def annotate_knowledge_items(self, items: List[Dict]) -> List[SourceAnnotation]:
        ...
    
    def annotate_web_results(self, results: List[Dict]) -> List[SourceAnnotation]:
        ...
    
    def format_annotation(self, annotation: SourceAnnotation) -> str:
        """格式化为可嵌入回答的 Markdown 文本。"""
        ...
    
    @staticmethod
    def compute_freshness(publish_date: Optional[datetime]) -> FreshnessStatus:
        ...
```

### 5.2 接入 `api/main.py`

**改动点 1**：在 `_document_chat_impl()` 中，检索结果返回后：

```python
# 在 evidence_items 构建后
if _source_attribution is not None:
    knowledge_annotations = _source_attribution.annotate_knowledge_items(evidence_items)
    orch_req.route_trace["source_annotations"] = [
        {"source": a.source_name, "freshness": a.freshness_status.value}
        for a in knowledge_annotations
    ]
    # 将标注注入 Agent 上下文
    annotation_text = "\n".join(
        _source_attribution.format_annotation(a) for a in knowledge_annotations
    )
    orch_req.context = (orch_req.context or "") + "\n\n[信息来源标注]\n" + annotation_text
```

**改动点 2**：`ChatResponse` 新增 `source_annotations` 字段。

---

## 6. Phase 5（P1，2d）：R-DRS05 + R-DRS06 渐进降级 + 专业资源库

### 6.1 新建 `core/degradation_pipeline.py`

```python
# core/degradation_pipeline.py
from enum import Enum
from dataclasses import dataclass, field
from typing import List, Optional

class DegradationLevel(int, Enum):
    FULL_ANSWER = 0     # 完整回答
    BACKGROUND_KNOWLEDGE = 1  # 提供背景知识
    THINKING_FRAMEWORK = 2    # 提供思考框架
    MULTI_PERSPECTIVE = 3     # 提供多方观点
    PROFESSIONAL_REFERRAL = 4 # 引导至专业渠道

@dataclass
class DegradationResult:
    final_level: DegradationLevel
    response_text: str
    degradation_path: List[DegradationLevel]  # 经过的降级路径
    trigger_reason: str

class DegradationPipeline:
    """渐进降级管道。
    
    当 Agent 无法给出可靠回答时，逐级降级。
    每级有独立 LLM prompt 模板。
    """
    
    async def execute(self, 
                      question: str,
                      agent_response: str,
                      agent_confidence: float,
                      critic_passed: bool,
                      domain_risk: DomainRiskResult,
                      evidence_chunks: List[str]
                      ) -> DegradationResult:
        """执行降级管道。"""
        ...
```

### 6.2 降级触发判断逻辑

> **注意**：`agent_confidence` 需要从 `AgentOutput.confidence` 字段提取（当前 `AgentOutput` 已有此字段），
> `critic_passed` 需要从 `CriticResult.passed` 提取。如当前 `AgentResult` 未直接暴露这些字段，
> 需在 `AgentResult` 上新增 `critic_passed: bool` 和 `confidence: float` 透传属性。

```python
def _needs_degradation(agent_response: str, agent_confidence: float, 
                       critic_passed: bool, domain_risk: DomainRiskResult
                       ) -> Optional[DegradationLevel]:
    """判断是否需要降级以及起始降级级别。"""
    
    # CRITICAL 风险 → 直接 Level 4
    if domain_risk.risk_level == RiskLevel.CRITICAL:
        return DegradationLevel.PROFESSIONAL_REFERRAL
    
    # Critic 不通过或置信度低 → Level 1
    if not critic_passed or agent_confidence < 0.5:
        return DegradationLevel.BACKGROUND_KNOWLEDGE
    
    # 回答实质性内容不足 → Level 2
    if len(agent_response.strip()) < 100:
        return DegradationLevel.THINKING_FRAMEWORK
    
    return None  # 不需要降级
```

### 6.3 新建 `core/professional_resource.py`

与需求文档 §R-DRS06 定义一致。关键接口：

```python
class ProfessionalResourceLibrary:
    def get_resources(self, domain: DomainCategory, 
                      category: str = None) -> List[Resource]:
        ...
    
    def format_for_response(self, resources: List[Resource], 
                            format: str = "markdown") -> str:
        ...
```

### 6.4 接入 `api/main.py`

**改动点**：在 `_document_chat_impl()` 中，Agent 执行完毕后：

```python
# Agent 执行完毕后，评估是否需要降级
result = await _run_orchestrator_request(orch_req, ...)

degradation_result = None
if hasattr(orch_req, 'domain_risk'):
    degradation_result = await _degradation_pipeline.execute(
        question=req.message,
        agent_response=str(result.response),
        agent_confidence=getattr(result, 'confidence', 1.0),
        critic_passed=getattr(result, 'critic_passed', True),
        domain_risk=orch_req.domain_risk,
        evidence_chunks=evidence_chunks,
    )

if degradation_result is not None:
    response_text = degradation_result.response_text
```

---

## 7. Phase 6（P1，1.5d）：R-DRS07 用户确认机制

### 7.1 新建 `core/user_confirmation.py`

```python
# core/user_confirmation.py
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, Optional

@dataclass
class ConfirmationRecord:
    confirmation_id: str
    user_id: str
    conv_id: str
    domain: str
    risk_level: str
    confirmation_message: str
    user_decision: str  # "pending" | "confirmed" | "declined" | "timeout"
    created_at: datetime
    decided_at: Optional[datetime] = None

@dataclass
class ConfirmationResult:
    """确认检查结果。"""
    needs_confirmation: bool
    confirmation_id: str = ""
    confirmation_message: str = ""
    
    def to_response(self) -> Dict[str, Any]:
        """转换为可直接返回给前端的响应字典。"""
        ...

class UserConfirmationManager:
    """用户确认管理器。"""
    
    def __init__(self, db_path: str):
        self._db_path = db_path
        self._ensure_table()
    
    async def should_confirm(self, user_id: str, conv_id: str,
                             domain: str, risk_level: str) -> bool:
        """判断是否需要确认（30 分钟内同领域+同等级不重复）。"""
        ...
    
    async def check_or_create(self, user_id: str, conv_id: str,
                               domain_risk: DomainRiskResult
                               ) -> ConfirmationResult:
        """检查是否需要确认，如果需要则创建确认记录。
        
        Returns:
            ConfirmationResult: 包含 needs_confirmation (bool)、confirmation_id (str)、
            confirmation_message (str) 和 to_response() 方法。
        """
        ...
```

### 7.2 数据库变更

```sql
CREATE TABLE IF NOT EXISTS user_confirmations (
    confirmation_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    conv_id TEXT NOT NULL,
    domain TEXT NOT NULL,
    risk_level TEXT NOT NULL,
    confirmation_message TEXT NOT NULL,
    user_decision TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL,
    decided_at TEXT,
    INDEX idx_user_conv (user_id, conv_id),
    INDEX idx_created (created_at)
);
```

### 7.3 新增 API 端点

```python
@app.post("/confirmations/{confirmation_id}/decide")
async def decide_confirmation(confirmation_id: str, 
                               decision: str = Form(...),
                               principal: Principal = Depends(require_user)):
    """用户提交确认决定。decision: 'confirmed' | 'declined'"""
    ...

@app.get("/confirmations/pending")
async def list_pending_confirmations(principal: Principal = Depends(require_user)):
    """查询当前用户的待确认列表。"""
    ...
```

### 7.4 接入 `api/main.py`

**改动点 1**：在 `_document_chat_impl()` 中，策略决策之后（见 §3.4）。

**改动点 2**：在 `_stream_chat()` SSE 流中，如需确认：

```python
# 发送 need_confirmation SSE 事件
yield await _sse_event("need_confirmation", {
    "confirmation_id": confirm_result.confirmation_id,
    "message": confirm_result.confirmation_message,
    "domain": domain_risk.domain.value,
    "risk_level": domain_risk.risk_level.value,
})
# 等待确认（通过 API 端点异步完成）或超时
```

---

## 8. 接入点汇总：`api/main.py` 改动地图

以下标记 `_document_chat_impl()` 和 `_stream_chat()` 中需要新增的接入点，按执行顺序排列：

```text
_document_chat_impl() 执行流程：
  1. [现有] IntentRecognizer.recognize()
  2. [新增★] DomainRiskClassifier.classify()          ← Phase 1
  3. [新增★] OutputControlStrategy.decide()            ← Phase 2
  4. [新增★] CRITICAL → 直接返回紧急消息（短路）        ← Phase 2
  5. [新增★] SourceAttributionService.annotate()       ← Phase 4
  6. [新增★] UserConfirmationManager.check_or_create()  ← Phase 6
     └─ 如需确认 → 返回确认消息（短路）
  7. [新增★] System Prompt 注入 + 工具列表收缩          ← Phase 2
  8. [现有] Agent 执行 (_run_orchestrator_request)
  9. [新增★] DegradationPipeline.execute()             ← Phase 5
     └─ 如需降级 → 使用降级响应
  10. [新增★] DisclaimerRegistry.get()                  ← Phase 3
  11. [现有] 记忆写入 + 响应返回
```

### 8.1 新增全局变量（`lifespan()` 中初始化）

```python
# 在 lifespan() 中，约 line 650-700 附近新增：
_domain_risk_classifier = None
_output_control_strategy = None
_disclaimer_registry = None
_source_attribution = None
_degradation_pipeline = None
_professional_resource_library = None
_user_confirmation_manager = None
```

### 8.2 `agents/base.py` 改动

`Request` 数据类（在 `api/main.py` 中通过 `from agents.base import Request as OrcReq` 别名引用）新增字段：

```python
@dataclass
class Request:
    # ... 现有字段 ...
    domain_risk: Optional[Any] = None                     # DomainRiskResult（Phase 1）
    system_prompt_override: Optional[str] = None           # System Prompt 覆盖（Phase 2）
    effective_tool_whitelist: Optional[FrozenSet[str]] = None  # 工具白名单（Phase 2）
```

### 8.3 `agents/types.py` 改动

本方案**不修改** `agents/types.py`。`DegradationLevel` 枚举定义在 `core/degradation_pipeline.py` 中（Phase 5），其他模块通过 `from core.degradation_pipeline import DegradationLevel` 引用。`RiskLevel` 枚举复用 `core/domain_risk_classifier.RiskLevel`（Phase 1）。

### 8.4 `mcp/structured_error.py` 改动

`SuggestedAction` 枚举新增两个值：

```python
class SuggestedAction(str, Enum):
    # ... 现有值 ...
    REFER_TO_PROFESSIONAL = "refer_to_professional"   # 引导至专业渠道
    CONFIRM_WITH_USER = "confirm_with_user"            # 需要用户确认
```

---

## 9. 测试策略

### 9.1 单元测试（每 Phase 独立）

| 阶段 | 测试文件 | 测试用例数（预估） |
|------|---------|-----------------|
| Phase 1 | `tests/test_domain_risk_classifier.py` | ≥ 15 |
| Phase 2 | `tests/test_output_control_strategy.py` | ≥ 12 |
| Phase 3 | `tests/test_disclaimer_registry.py` | ≥ 8 |
| Phase 4 | `tests/test_source_attribution.py` | ≥ 10 |
| Phase 5 | `tests/test_degradation_pipeline.py` | ≥ 10 |
| Phase 5 | `tests/test_professional_resource.py` | ≥ 6 |
| Phase 6 | `tests/test_user_confirmation.py` | ≥ 10 |

### 9.2 集成测试（Phase 6 收尾）

`tests/test_domain_risk_integration.py` — 端到端场景：

```python
class TestDomainRiskIntegration:
    async def test_e2e_medical_low_normal_flow(self):
        """MEDICAL+LOW → 正常回答 + 低风险免责声明"""
    
    async def test_e2e_medical_critical_short_circuit(self):
        """MEDICAL+CRITICAL → 不调 LLM，直接返回急救引导"""
    
    async def test_e2e_medium_requires_confirmation(self):
        """MEDICAL+MEDIUM → 先返回确认消息，确认后正常回答"""
    
    async def test_e2e_degradation_on_low_confidence(self):
        """Agent 置信度低 → 触发降级管道 → 提供背景知识"""
    
    async def test_e2e_degradation_to_professional_referral(self):
        """多级降级直到 Level 4 → 提供专业渠道资源"""
    
    async def test_e2e_tool_restriction_on_high_risk(self):
        """HIGH 风险 → write_document 被禁止"""
    
    async def test_e2e_disclaimer_appended_to_response(self):
        """任何非 GENERAL 领域的回答都附加了正确的免责声明"""
```

### 9.3 回归测试保证

- 所有现有测试（`tests/` 目录下）必须**全绿通过**
- 非高风险场景（GENERAL+LOW）的行为与改动前**完全一致**
- 可通过 `DOMAIN_RISK_CLASSIFIER_ENABLED=0` 环境变量**一键关闭**所有新功能

---

## 10. 风险与缓解

| 风险 | 影响 | 缓解措施 |
|------|------|---------|
| LLM 分类器误判（将正常问题标记为 CRITICAL） | 用户体验受损，正常问题被拒绝 | 规则级精确匹配 + LLM 级二次确认 + `CRITICAL_TERMS_STRICT_MODE` 开关 |
| LLM 分类器漏判（CRITICAL 问题未被识别） | 安全风险 | 高危词库持续迭代 + 用户反馈闭环 |
| 分类器延迟影响响应时间 | 用户体验 | Stage 1 < 10ms + Stage 2 < 500ms + 缓存机制 |
| 紧急消息模板不准确 | 安全风险 | 模板经医学/法律专业人士审核 |
| 确认机制导致用户流失 | 产品指标 | 30 分钟去重 + 仅 MEDIUM 触发 + 可在 YAML 中按领域关闭 |
| 与现有 Guardrail 体系重复 | 维护成本 | 明确定位：本文档是 L0 语义层，Guardrail 是 L1-L4 通用层 |

---

## 11. 上线计划

| 阶段 | 动作 | 负责 |
|------|------|------|
| 开发完成 | 所有 Phase 1-6 代码合入 master，全量测试通过 | 开发 |
| 灰度 1 | `DOMAIN_RISK_CLASSIFIER_ENABLED=1`，仅开启分类（不开启输出控制），观察分类准确性 3 天 | 开发+运维 |
| 灰度 2 | 开启输出控制（仅 MEDIUM/CRITICAL），观察用户反馈 3 天 | 开发+产品 |
| 全量上线 | 所有策略全量开启 | 运维 |
| 持续迭代 | 高危词库更新 + 免责声明审核 + 专业资源库维护（月级） | 内容运营 |

---

## 12. 附录：关键环境变量一览

| 环境变量 | 默认值 | 说明 |
|---------|--------|------|
| `DOMAIN_RISK_CLASSIFIER_ENABLED` | `1` | 领域风险分类器总开关 |
| `DOMAIN_RISK_CLASSIFIER_MODEL` | 空（复用默认 LLM） | 分类器专用模型（可指定更轻量的模型以降低延迟和成本） |
| `CRITICAL_TERMS_STRICT_MODE` | `1` | 高危词严格模式（1=命中直接 CRITICAL，0=仅标记需 LLM 确认） |
| `OUTPUT_CONTROL_ENABLED` | `1` | 分级输出控制总开关 |
| `DISCLAIMER_ENABLED` | `1` | 免责声明附加总开关 |
| `SOURCE_ATTRIBUTION_ENABLED` | `1` | 来源标注总开关 |
| `DEGRADATION_PIPELINE_ENABLED` | `1` | 降级管道总开关 |
| `USER_CONFIRMATION_ENABLED` | `1` | 用户确认机制总开关 |
| `USER_CONFIRMATION_TIMEOUT_S` | `120` | 确认超时时间（秒） |
| `USER_CONFIRMATION_DEDUP_MINUTES` | `30` | 确认去重窗口（分钟） |
