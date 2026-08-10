# evaluation/__init__.py — 评测模块
"""
DocFlow 评测模块。

导出：
- EvalCase / EvalCaseResult / BaselineReport: 数据模型
- EvalCaseLoader: YAML 用例加载器
- run_baseline: 一键运行基线评测的入口函数
"""
from evaluation.eval_models import BaselineReport, EvalCase, EvalCaseResult
from evaluation.eval_loader import EvalCaseLoader
from evaluation.baseline_runner import run_baseline
from evaluation.memory_evaluator import (
    MemoryEvalObservation,
    MemoryEvaluationReport,
    MemoryEvaluator,
)

__all__ = [
    "EvalCase",
    "EvalCaseResult",
    "BaselineReport",
    "EvalCaseLoader",
    "run_baseline",
    "MemoryEvalObservation",
    "MemoryEvaluationReport",
    "MemoryEvaluator",
]
