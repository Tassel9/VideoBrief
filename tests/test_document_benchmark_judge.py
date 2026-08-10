from __future__ import annotations

import unittest
from unittest.mock import patch

from evaluation.document_benchmark_judge import OpenAICompatibleSemanticJudge


class DocumentBenchmarkJudgeTests(unittest.TestCase):
    @patch.dict("os.environ", {
        "DOCUMENT_EVAL_JUDGE_PROVIDER": "deepseek",
        "DOCUMENT_EVAL_JUDGE_THINKING": "disabled",
        "DOCUMENT_EVAL_JUDGE_MAX_TOKENS": "4096",
    }, clear=True)
    def test_deepseek_payload_uses_json_object_and_disables_thinking(self):
        payload = OpenAICompatibleSemanticJudge._request_payload("return json", model="deepseek-v4-pro")

        self.assertEqual(payload["response_format"], {"type": "json_object"})
        self.assertEqual(payload["thinking"], {"type": "disabled"})
        self.assertEqual(payload["max_tokens"], 4096)

    @patch.dict("os.environ", {
        "DOCUMENT_EVAL_JUDGE_PROVIDER": "openai",
    }, clear=True)
    def test_openai_payload_keeps_strict_json_schema(self):
        payload = OpenAICompatibleSemanticJudge._request_payload("return json", model="judge-model")

        self.assertEqual(payload["response_format"]["type"], "json_schema")
        self.assertNotIn("thinking", payload)


if __name__ == "__main__":
    unittest.main()
