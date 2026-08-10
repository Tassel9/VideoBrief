"""R-KCR02: 权威性与时效性加权单元测试。"""
from __future__ import annotations

import os
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

from mcp.document_knowledge_base import (
    _DEFAULT_AUTHORITY_WEIGHTS,
    _apply_authority_boost,
    _load_authority_weights,
    _validate_metadata_contract,
    _infer_authority,
    VALID_AUTHORITIES,
    VALID_STATUSES,
)


class TestAuthorityWeights(unittest.TestCase):
    """权威权重配置测试。"""

    def test_default_weights_have_all_keys(self):
        weights = _DEFAULT_AUTHORITY_WEIGHTS
        for key in VALID_AUTHORITIES:
            self.assertIn(key, weights)

    def test_load_weights_from_env(self):
        with patch.dict(os.environ, {"RAG_AUTHORITY_WEIGHTS": '{"official": 1.0, "draft": 0.5}'}):
            weights = _load_authority_weights()
            self.assertEqual(weights["official"], 1.0)
            self.assertEqual(weights["draft"], 0.5)
            # 未覆盖的保留默认
            self.assertEqual(weights["community"], _DEFAULT_AUTHORITY_WEIGHTS["community"])

    def test_load_weights_invalid_json_falls_back(self):
        with patch.dict(os.environ, {"RAG_AUTHORITY_WEIGHTS": "not-json"}):
            weights = _load_authority_weights()
            self.assertEqual(weights, _DEFAULT_AUTHORITY_WEIGHTS)


class TestApplyAuthorityBoost(unittest.TestCase):
    """加权计算正确性测试。"""

    def _make_item(self, source_authority="unknown", doc_date=None, raw_score=0.8, doc_id="test"):
        return {
            "doc_id": doc_id,
            "title": "Test Doc",
            "content": "test content",
            "score": raw_score,
            "raw_similarity_score": raw_score,
            "metadata": {
                "source_authority": source_authority,
                "doc_date": doc_date or "",
                "created_at": doc_date or "",
            },
            "source_authority": source_authority,
            "doc_date": doc_date or "",
        }

    def test_official_ranks_higher_than_draft_same_recency(self):
        today = datetime.now().isoformat()
        items = [
            self._make_item(source_authority="draft", doc_date=today, raw_score=0.8),
            self._make_item(source_authority="official", doc_date=today, raw_score=0.8),
        ]
        result = _apply_authority_boost(items, prefer_recent=True)
        self.assertEqual(result[0]["source_authority"], "official")
        self.assertEqual(result[1]["source_authority"], "draft")

    def test_recent_ranks_higher_than_old_same_authority(self):
        today = datetime.now().isoformat()
        old = (datetime.now() - timedelta(days=400)).isoformat()
        items = [
            self._make_item(source_authority="official", doc_date=old, raw_score=0.8),
            self._make_item(source_authority="official", doc_date=today, raw_score=0.8),
        ]
        result = _apply_authority_boost(items, prefer_recent=True)
        self.assertEqual(result[0]["doc_id"], "test")  # newer first (both same doc_id, check by date)
        self.assertGreater(result[0]["recency_weight"], result[1]["recency_weight"])

    def test_boosted_score_preserves_original_score(self):
        items = [self._make_item(raw_score=0.8)]
        result = _apply_authority_boost(items)
        self.assertEqual(result[0]["score"], 0.8)
        self.assertIn("boosted_score", result[0])
        self.assertIn("authority_weight", result[0])
        self.assertIn("recency_weight", result[0])

    def test_prefer_recent_false_all_recency_one(self):
        today = datetime.now().isoformat()
        old = (datetime.now() - timedelta(days=400)).isoformat()
        items = [
            self._make_item(doc_date=old, raw_score=0.8, doc_id="old"),
            self._make_item(doc_date=today, raw_score=0.8, doc_id="new"),
        ]
        result = _apply_authority_boost(items, prefer_recent=False)
        # recency_weight 都为 1.0
        for item in result:
            self.assertEqual(item["recency_weight"], 1.0)

    def test_missing_doc_date_recency_one(self):
        items = [self._make_item(doc_date="", raw_score=0.8)]
        result = _apply_authority_boost(items)
        self.assertEqual(result[0]["recency_weight"], 1.0)

    def test_old_document_near_min_weight(self):
        very_old = (datetime.now() - timedelta(days=1000)).isoformat()
        items = [self._make_item(doc_date=very_old, raw_score=0.8)]
        result = _apply_authority_boost(items)
        # 1000 天后，半衰期 180，权重应接近 min(0.3)
        expected = max(0.3, 0.5 ** (1000 / 180))
        self.assertAlmostEqual(result[0]["recency_weight"], expected, places=4)

    def test_empty_list(self):
        result = _apply_authority_boost([])
        self.assertEqual(result, [])

    def test_env_disabled(self):
        with patch.dict(os.environ, {"RAG_AUTHORITY_BOOST_ENABLED": "false"}):
            # 这里只测试函数本身；集成开关在 search() 中
            # 函数调用不受 env 影响，env 由调用方检查
            items = [self._make_item(raw_score=0.8)]
            result = _apply_authority_boost(items)
            self.assertEqual(len(result), 1)


class TestValidateMetadataContract(unittest.TestCase):
    """元数据校验测试。"""

    def test_valid_input_passes_through(self):
        doc_date = "2025-06-01T12:00:00"
        result = _validate_metadata_contract(
            doc_date=doc_date,
            source_authority="official",
            version="v2.0",
            status="active",
            from_upload_api=True,
        )
        d, a, v, s = result
        self.assertEqual(d, doc_date)
        self.assertEqual(a, "official")
        self.assertEqual(v, "v2.0")
        self.assertEqual(s, "active")

    def test_missing_doc_date_uses_current_time(self):
        result = _validate_metadata_contract(
            doc_date="",
            source_authority="unknown",
            version="",
            status="unknown",
        )
        d, a, v, s = result
        self.assertIsNotNone(d)
        self.assertNotEqual(d, "")
        self.assertNotEqual(d, "unknown")

    def test_invalid_authority_infers(self):
        result = _validate_metadata_contract(
            doc_date="2025-01-01",
            source_authority="草稿版本",
            version="v1",
            status="active",
            from_upload_api=True,
        )
        d, a, v, s = result
        self.assertEqual(a, "draft")

    def test_invalid_status_defaults_active(self):
        result = _validate_metadata_contract(
            doc_date="2025-01-01",
            source_authority="unknown",
            version="v1",
            status="invalid_status",
        )
        d, a, v, s = result
        self.assertEqual(s, "active")

    def test_empty_version_defaults_unknown(self):
        result = _validate_metadata_contract(
            doc_date="2025-01-01",
            source_authority="unknown",
            version="",
            status="active",
        )
        d, a, v, s = result
        self.assertEqual(v, "unknown")


class TestInferAuthority(unittest.TestCase):
    """来源权威推断测试。"""

    def test_system_builtin_is_official(self):
        self.assertEqual(_infer_authority("", from_upload_api=False), "official")
        self.assertEqual(_infer_authority("any", from_upload_api=False), "official")

    def test_upload_api_defaults_unknown(self):
        self.assertEqual(_infer_authority("", from_upload_api=True), "unknown")
        self.assertEqual(_infer_authority("random_text", from_upload_api=True), "unknown")

    def test_draft_keyword(self):
        self.assertEqual(_infer_authority("草稿", from_upload_api=True), "draft")
        self.assertEqual(_infer_authority("DRAFT_version", from_upload_api=True), "draft")

    def test_archive_keyword(self):
        self.assertEqual(_infer_authority("归档", from_upload_api=True), "archived")
        self.assertEqual(_infer_authority("archive_2024", from_upload_api=True), "archived")


if __name__ == "__main__":
    unittest.main()
