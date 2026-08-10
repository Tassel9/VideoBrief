# tests/test_eval_loader.py — YAML 用例加载器单元测试
"""
覆盖 EvalCaseLoader 的：
- 从目录加载所有 YAML 文件
- 按分类筛选
- 按 case_id 筛选
- 格式验证
- 无效文件的容错处理
"""
import os
import tempfile

import pytest
import yaml

from evaluation.eval_loader import EvalCaseLoader
from evaluation.eval_models import EvalCase


class TestEvalCaseLoader:
    """EvalCaseLoader 测试。"""

    @pytest.fixture
    def temp_cases_dir(self):
        """创建临时用例目录，含有效和无效的 YAML 文件。"""
        with tempfile.TemporaryDirectory() as tmpdir:
            # 创建子目录
            precise_dir = os.path.join(tmpdir, "precise_recall")
            edge_dir = os.path.join(tmpdir, "edge_cases")
            os.makedirs(precise_dir)
            os.makedirs(edge_dir)

            # 有效用例 1
            case1 = {
                "case_id": "eval_001",
                "category": "precise_recall",
                "difficulty": "easy",
                "question": "制度第5.3条的要求？",
                "expected_answer_keywords": ["验收"],
                "expected_tools": ["doc_search"],
                "expected_strategy": "DIRECT_TOOL",
                "max_expected_steps": 2,
                "min_expected_steps": 1,
                "description": "精确查询",
            }
            with open(os.path.join(precise_dir, "eval_001.yaml"), "w", encoding="utf-8") as f:
                yaml.dump(case1, f, allow_unicode=True, Dumper=yaml.SafeDumper)

            # 有效用例 2
            case2 = {
                "case_id": "eval_002",
                "category": "precise_recall",
                "difficulty": "medium",
                "question": "文档的风险条款？",
                "expected_tools": ["doc_search"],
                "expected_strategy": "DIRECT_TOOL",
            }
            with open(os.path.join(precise_dir, "eval_002.yaml"), "w", encoding="utf-8") as f:
                yaml.dump(case2, f, allow_unicode=True, Dumper=yaml.SafeDumper)

            # 有效用例 3（edge_cases）
            case3 = {
                "case_id": "eval_040",
                "category": "edge_cases",
                "difficulty": "easy",
                "question": "",
                "expected_strategy": "DIRECT_TOOL",
            }
            with open(os.path.join(edge_dir, "eval_040.yaml"), "w", encoding="utf-8") as f:
                yaml.dump(case3, f, allow_unicode=True, Dumper=yaml.SafeDumper)

            # 无效用例（不是 YAML 字典）
            invalid_path = os.path.join(precise_dir, "invalid.txt")
            with open(invalid_path, "w") as f:
                f.write("这不是 YAML 字典")

            # 无效 YAML（格式错误）
            bad_yaml_path = os.path.join(edge_dir, "bad.yaml")
            with open(bad_yaml_path, "w") as f:
                f.write("case_id: [unclosed")

            yield tmpdir

    def test_load_all(self, temp_cases_dir):
        """加载所有有效 YAML 文件。"""
        loader = EvalCaseLoader(cases_dir=temp_cases_dir)
        cases = loader.load_all()
        # 应该加载 3 个有效用例（invalid.txt 被跳过，bad.yaml 解析失败跳过）
        assert len(cases) >= 3
        case_ids = {c.case_id for c in cases}
        assert "eval_001" in case_ids
        assert "eval_002" in case_ids
        assert "eval_040" in case_ids

    def test_load_all_sorted(self, temp_cases_dir):
        """加载的用例按 case_id 排序。"""
        loader = EvalCaseLoader(cases_dir=temp_cases_dir)
        cases = loader.load_all()
        case_ids = [c.case_id for c in cases]
        assert case_ids == sorted(case_ids)

    def test_load_by_category(self, temp_cases_dir):
        """按分类筛选。"""
        loader = EvalCaseLoader(cases_dir=temp_cases_dir)
        precise = loader.load_by_category("precise_recall")
        assert len(precise) >= 2
        for c in precise:
            assert c.category == "precise_recall"

        edge = loader.load_by_category("edge_cases")
        assert len(edge) >= 1
        assert edge[0].category == "edge_cases"

    def test_load_by_category_nonexistent(self, temp_cases_dir):
        """不存在的分类返回空列表。"""
        loader = EvalCaseLoader(cases_dir=temp_cases_dir)
        cases = loader.load_by_category("nonexistent")
        assert cases == []

    def test_load_by_ids(self, temp_cases_dir):
        """按 case_id 加载。"""
        loader = EvalCaseLoader(cases_dir=temp_cases_dir)
        cases = loader.load_by_ids(["eval_001", "eval_040"])
        assert len(cases) == 2
        ids = {c.case_id for c in cases}
        assert ids == {"eval_001", "eval_040"}

    def test_load_by_ids_partial(self, temp_cases_dir):
        """部分 case_id 不存在时，只返回存在的。"""
        loader = EvalCaseLoader(cases_dir=temp_cases_dir)
        cases = loader.load_by_ids(["eval_001", "nonexistent_id"])
        assert len(cases) == 1
        assert cases[0].case_id == "eval_001"

    def test_validate_format(self, temp_cases_dir):
        """格式验证应正确区分有效/无效/警告。"""
        loader = EvalCaseLoader(cases_dir=temp_cases_dir)
        result = loader.validate_format()
        assert len(result["valid"]) >= 2  # eval_001, eval_002 有效；eval_040 空 question 被标记为 invalid
        # invalid.txt 和 bad.yaml 各算一条 invalid，eval_040 也算一条（空 question）
        # invalid.txt 和 bad.yaml 各算一条 invalid
        assert len(result["invalid"]) >= 2

    def test_nonexistent_dir(self):
        """不存在的目录返回空列表不崩溃。"""
        loader = EvalCaseLoader(cases_dir="/nonexistent/path/12345")
        cases = loader.load_all()
        assert cases == []

    def test_case_fields_mapping(self, temp_cases_dir):
        """YAML 字段正确映射到 EvalCase 属性。"""
        loader = EvalCaseLoader(cases_dir=temp_cases_dir)
        cases = loader.load_all()
        case1 = next(c for c in cases if c.case_id == "eval_001")
        assert case1.question == "制度第5.3条的要求？"
        assert case1.expected_strategy == "DIRECT_TOOL"
        assert case1.max_expected_steps == 2
        assert case1.difficulty == "easy"
        assert isinstance(case1, EvalCase)
