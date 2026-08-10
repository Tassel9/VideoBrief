# evaluation/eval_models.py — 基线评测数据模型
"""
EvalCase / EvalCaseResult — 评测用例与结果的核心数据结构。

设计原则：
- EvalCase: 纯数据，描述一条评测用例的输入和预期
- EvalCaseResult: 一条用例的评测结果，由各 Phase 逐步填充
- 两个类都使用 dataclass，确保 JSON 序列化友好
"""
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class EvalCase:
    """单条评测用例。

    对应 YAML 文件的完整字段，由 eval_loader 加载。
    """
    case_id: str
    category: str              # precise_recall / keyword_extraction / ...
    difficulty: str            # easy / medium / hard
    question: str
    document_ids: List[str] = field(default_factory=list)
    media_file: Optional[str] = None    # 媒体文件路径（相对于 data/media/），仅音频/OCR 用例使用
    expected_answer_keywords: List[str] = field(default_factory=list)
    expected_tools: List[str] = field(default_factory=list)
    forbidden_tools: List[str] = field(default_factory=list)
    # 使用 Strategy 枚举成员名（如 "DIRECT_TOOL"），非 .value
    expected_strategy: Optional[str] = None
    max_expected_steps: int = 3
    min_expected_steps: int = 1         # 用于步数效率评估（TrajectoryEvaluator 消费）
    requires_media: bool = False
    description: str = ""

    def to_dict(self) -> Dict[str, Any]:
        """转为 JSON 可序列化的字典。"""
        return {
            "case_id": self.case_id,
            "category": self.category,
            "difficulty": self.difficulty,
            "question": self.question,
            "document_ids": self.document_ids,
            "media_file": self.media_file,
            "expected_answer_keywords": self.expected_answer_keywords,
            "expected_tools": self.expected_tools,
            "forbidden_tools": self.forbidden_tools,
            "expected_strategy": self.expected_strategy,
            "max_expected_steps": self.max_expected_steps,
            "min_expected_steps": self.min_expected_steps,
            "requires_media": self.requires_media,
            "description": self.description,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "EvalCase":
        """从字典构建 EvalCase。"""
        return cls(
            case_id=data.get("case_id", ""),
            category=data.get("category", ""),
            difficulty=data.get("difficulty", "medium"),
            question=data.get("question", ""),
            document_ids=data.get("document_ids", []),
            media_file=data.get("media_file"),
            expected_answer_keywords=data.get("expected_answer_keywords", []),
            expected_tools=data.get("expected_tools", []),
            forbidden_tools=data.get("forbidden_tools", []),
            expected_strategy=data.get("expected_strategy"),
            max_expected_steps=data.get("max_expected_steps", 3),
            min_expected_steps=data.get("min_expected_steps", 1),
            requires_media=data.get("requires_media", False),
            description=data.get("description", ""),
        )


@dataclass
class EvalCaseResult:
    """单条用例的评测结果。

    由各 Phase 逐步填充：
    - Phase 1: answer_quality, keyword_hit_rate, latency_ms
    - Phase 2: trajectory
    - Phase 3: router, actual_strategy
    """
    case_id: str
    passed: bool = False
    answer_quality: Any = None           # QualityScores (from LLMJudge)
    keyword_hit_rate: float = 0.0        # expected_answer_keywords 命中率
    trajectory: Any = None               # TrajectoryEvalResult (Phase 2 填充)
    router: Any = None                   # RouterEvalResult 单条明细 (Phase 3 填充)
    actual_strategy: Optional[str] = None  # 实际执行的策略
    latency_ms: float = 0.0
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        """转为 JSON 可序列化的字典。"""
        result: Dict[str, Any] = {
            "case_id": self.case_id,
            "passed": self.passed,
            "keyword_hit_rate": self.keyword_hit_rate,
            "actual_strategy": self.actual_strategy,
            "latency_ms": self.latency_ms,
            "error": self.error,
        }
        # 复杂对象转 dict（如果实现了 to_dict）
        if self.answer_quality is not None:
            if hasattr(self.answer_quality, '__dataclass_fields__'):
                from dataclasses import asdict
                result["answer_quality"] = asdict(self.answer_quality)
            else:
                result["answer_quality"] = str(self.answer_quality)
        if self.trajectory is not None:
            if hasattr(self.trajectory, '__dataclass_fields__'):
                from dataclasses import asdict
                result["trajectory"] = asdict(self.trajectory)
            elif isinstance(self.trajectory, dict):
                result["trajectory"] = self.trajectory
            else:
                result["trajectory"] = str(self.trajectory)
        if self.router is not None:
            if hasattr(self.router, '__dataclass_fields__'):
                from dataclasses import asdict
                result["router"] = asdict(self.router)
            elif isinstance(self.router, dict):
                result["router"] = self.router
            else:
                result["router"] = str(self.router)
        return result


@dataclass
class BaselineReport:
    """一次完整基线评测的汇总报告。"""
    timestamp: str
    total_cases: int
    passed_cases: int
    pass_rate: float
    avg_answer_quality: Dict[str, float] = field(default_factory=dict)
    avg_trajectory_score: float = 0.0
    router_accuracy: float = 0.0
    results: List[EvalCaseResult] = field(default_factory=list)
    compared_to: Optional[str] = None    # 对比的基线文件路径
    regressions: List[str] = field(default_factory=list)
