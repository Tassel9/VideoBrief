# evaluation/eval_loader.py — YAML 评测用例加载器
"""
从 doc/eval_cases/ 目录加载 YAML 格式的评测用例。

支持：
- 按目录分类组织用例
- glob 模式筛选
- 缺失字段自动填充默认值
- 加载失败时跳过并记录 WARNING（不中断整体评测）
"""
import logging
import os
import pathlib
from typing import Dict, List, Optional

import yaml

from evaluation.eval_models import EvalCase

logger = logging.getLogger(__name__)

# 默认的用例根目录（相对于项目根目录）
DEFAULT_CASES_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "doc", "eval_cases",
)


class EvalCaseLoader:
    """从 YAML 文件中加载评测用例。"""

    def __init__(self, cases_dir: Optional[str] = None):
        self._cases_dir = cases_dir or DEFAULT_CASES_DIR

    @property
    def cases_dir(self) -> str:
        return self._cases_dir

    def load_all(self) -> List[EvalCase]:
        """加载所有 YAML 用例文件。

        Returns:
            List[EvalCase]: 按 case_id 排序的用例列表
        """
        cases: List[EvalCase] = []
        yaml_files = self._find_yaml_files()

        for filepath in yaml_files:
            try:
                case = self._load_single(filepath)
                if case:
                    cases.append(case)
            except Exception as ex:
                logger.warning(f"跳过无法加载的用例文件 {filepath}: {ex}")

        # 按 case_id 排序，保证运行顺序稳定
        cases.sort(key=lambda c: c.case_id)
        return cases

    def load_by_category(self, category: str) -> List[EvalCase]:
        """只加载指定分类的用例。

        Args:
            category: 分类名称（如 "precise_recall"）

        Returns:
            List[EvalCase]: 匹配的用例列表
        """
        return [c for c in self.load_all() if c.category == category]

    def load_by_ids(self, case_ids: List[str]) -> List[EvalCase]:
        """按 case_id 列表加载指定用例。

        Args:
            case_ids: 要加载的 case_id 列表

        Returns:
            List[EvalCase]: 匹配的用例列表
        """
        all_cases = {c.case_id: c for c in self.load_all()}
        result = []
        for cid in case_ids:
            if cid in all_cases:
                result.append(all_cases[cid])
            else:
                logger.warning(f"未找到用例: {cid}")
        return result

    def validate_format(self) -> Dict[str, List[str]]:
        """验证所有 YAML 文件的格式（不依赖 LLM 的 --dry-run 模式）。

        Returns:
            { "valid": [...], "invalid": [...], "warnings": [...] }
        """
        valid: List[str] = []
        invalid: List[str] = []
        warnings: List[str] = []

        for filepath in self._find_yaml_files():
            try:
                case = self._load_single(filepath)
                if not case:
                    invalid.append(f"{filepath}: 加载后为 None")
                    continue

                # 验证必填字段
                missing = []
                if not case.case_id:
                    missing.append("case_id")
                if not case.question:
                    missing.append("question")
                if not case.category:
                    missing.append("category")

                if missing:
                    invalid.append(f"{filepath}: 缺少必填字段 {missing}")
                else:
                    valid.append(filepath)
                    # 检查建议字段
                    if not case.expected_tools and case.category not in ("simple_direct",):
                        warnings.append(f"{filepath}: 建议标注 expected_tools")
                    if not case.expected_strategy:
                        warnings.append(f"{filepath}: 建议标注 expected_strategy")

            except Exception as ex:
                invalid.append(f"{filepath}: 解析失败 - {ex}")

        return {"valid": valid, "invalid": invalid, "warnings": warnings}

    # ── 内部方法 ──────────────────────────────────────────────────────────

    def _find_yaml_files(self) -> List[str]:
        """递归查找所有 .yaml / .yml 文件。"""
        yaml_files: List[str] = []
        if not os.path.isdir(self._cases_dir):
            logger.warning(f"用例目录不存在: {self._cases_dir}")
            return yaml_files

        for root, _dirs, files in os.walk(self._cases_dir):
            for fname in files:
                if fname.endswith((".yaml", ".yml")):
                    yaml_files.append(os.path.join(root, fname))
        return sorted(yaml_files)

    @staticmethod
    def _load_single(filepath: str) -> Optional[EvalCase]:
        """加载单个 YAML 文件为 EvalCase。"""
        with open(filepath, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)

        if not isinstance(data, dict):
            logger.warning(f"{filepath}: YAML 内容不是字典格式")
            return None

        return EvalCase.from_dict(data)
