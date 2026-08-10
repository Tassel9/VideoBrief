from __future__ import annotations

import unittest

from agents.react_executor import ReActExecutionResult, ToolTrace


class ReActExecutionResultTests(unittest.TestCase):
    """ReActExecutionResult 数据类和行为测试（evidence_items / format_context / _is_media_query）。"""

    def test_evidence_items_preserve_media_extraction_metadata(self):
        trace = ToolTrace(
            id="trace-media",
            request_id="req-media",
            user_id="user-1",
            conv_id="conv-1",
            step_index=1,
            tool_name="doc_search",
            decision_reason="document_search",
            params={"query": "invoice", "doc_id": "doc-1"},
            success=True,
            observation="",
            doc_id="doc-1",
            result_data=[{
                "source_type": "media_extraction",
                "doc_id": "doc-1",
                "media_id": "media-1",
                "extraction_id": "ext-1",
                "user_id": "user-1",
                "modality": "image",
                "pipeline": "ocr_caption",
                "provider": "composite_image",
                "model": "qwen-vl",
                "filename": "invoice.png",
                "title": "invoice.png",
                "chunk": 0,
                "score": 0.96,
                "content": "invoice total is 128 dollars",
            }],
        )

        evidence = ReActExecutionResult(request_id="req-media", traces=[trace]).evidence_items()

        self.assertEqual(evidence[0]["source_type"], "media_extraction")
        self.assertEqual(evidence[0]["media_id"], "media-1")
        self.assertEqual(evidence[0]["extraction_id"], "ext-1")
        self.assertEqual(evidence[0]["pipeline"], "ocr_caption")
        self.assertEqual(evidence[0]["provider"], "composite_image")
        self.assertEqual(evidence[0]["filename"], "invoice.png")
        self.assertIn("invoice total", evidence[0]["content_preview"])

    def test_evidence_items_preserve_structural_scope_locator(self):
        trace = ToolTrace(
            id="trace-structure",
            request_id="req-structure",
            user_id="user-1",
            conv_id="conv-1",
            step_index=1,
            tool_name="doc_search",
            decision_reason="document_search",
            params={"query": "区域", "doc_id": "doc-1"},
            success=True,
            observation="",
            result_data=[{
                "doc_id": "doc-1",
                "content": "区域 | 华南",
                "metadata": {
                    "block_id": "table-1-row-2",
                    "block_type": "table_row",
                    "table_index": 1,
                    "row_index": 2,
                    "document_scope_id": "doc:doc-1",
                    "structure_scope_id": "doc:doc-1:table:1",
                },
            }],
        )

        evidence = ReActExecutionResult(
            request_id="req-structure", traces=[trace]
        ).evidence_items()

        self.assertEqual(evidence[0]["locator"]["table_index"], 1)
        self.assertEqual(evidence[0]["locator"]["row_index"], 2)
        self.assertEqual(
            evidence[0]["locator"]["structure_scope_id"],
            "doc:doc-1:table:1",
        )

    def test_format_context_keeps_media_evidence_for_media_questions(self):
        trace = ToolTrace(
            id="trace-audio",
            request_id="req-audio",
            user_id="user-1",
            conv_id="conv-1",
            step_index=1,
            tool_name="doc_search",
            decision_reason="document_search",
            params={"query": "音频内容是什么", "doc_id": "doc-1"},
            success=True,
            observation="",
            doc_id="doc-1",
            result_data=[
                {
                    "doc_id": "doc-1",
                    "title": "Long document",
                    "chunk": 0,
                    "score": 0.92,
                    "content": "document background " * 100,
                },
                {
                    "source_type": "media_extraction",
                    "doc_id": "doc-1",
                    "media_id": "media-audio",
                    "extraction_id": "ext-audio",
                    "modality": "audio",
                    "pipeline": "asr",
                    "provider": "fake_asr",
                    "model": "fake-model",
                    "filename": "meeting.mp3",
                    "chunk": 0,
                    "score": 0.88,
                    "content": "audio transcript says the speaker discussed RTX 3080 pricing risk",
                },
            ],
        )

        context = ReActExecutionResult(request_id="req-audio", traces=[trace]).format_context()

        self.assertIn("media_extraction audio meeting.mp3", context)
        self.assertIn("RTX 3080 pricing risk", context)
        self.assertLess(context.index("media_extraction"), context.index("document Long document"))


if __name__ == "__main__":
    unittest.main()
