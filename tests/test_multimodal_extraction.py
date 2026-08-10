from __future__ import annotations

import unittest
from unittest.mock import patch

from core.multimodal_extraction import (
    CompositeASRAdapter,
    ExtractionResult,
    ExtractionStatus,
    MultimodalExtractionService,
    OpenAITranscribeAdapter,
    OpenAIVisionCaptionAdapter,
    PaddleOCRAdapter,
    RapidOCRAdapter,
    QwenASRAdapter,
    QwenOCRAdapter,
    QwenVisionCaptionAdapter,
)
from core.multimodal_input import InputModality, ProcessingStatus


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def json(self):
        return self.payload

    def raise_for_status(self):
        return None


class FakeHTTPClient:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    async def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return FakeResponse(self.payload)


class FakeASR:
    def __init__(self, result):
        self.result = result

    async def transcribe(self, content, *, filename="", content_type=""):
        return self.result


class FakeOCR:
    async def extract_text(self, content, *, filename="", content_type=""):
        return ExtractionResult(
            modality=InputModality.IMAGE,
            pipeline="ocr",
            provider="fake_ocr",
            model="fake",
            text="invoice total 42",
        )


class FakeCaption:
    async def caption(self, content, *, filename="", content_type=""):
        return ExtractionResult(
            modality=InputModality.IMAGE,
            pipeline="caption",
            provider="fake_caption",
            model="fake",
            text="A scanned invoice with a total value.",
        )


class FakeRapidResult:
    txts = ("invoice", "total 42")
    scores = (0.9, 1.0)
    elapse = 0.01


class FakeRapidEngine:
    def __call__(self, content):
        if not content:
            raise ValueError("empty")
        return FakeRapidResult()


class MultimodalExtractionTests(unittest.IsolatedAsyncioTestCase):
    async def test_audio_extraction_turns_block_ready(self):
        service = MultimodalExtractionService(
            asr_adapter=FakeASR(ExtractionResult(
                modality=InputModality.AUDIO,
                pipeline="asr",
                provider="fake_asr",
                model="fake",
                text="meeting transcript",
            )),
            ocr_adapter=FakeOCR(),
            caption_adapter=FakeCaption(),
        )

        block, extraction = await service.extract_upload(
            filename="meeting.wav",
            content_type="audio/wav",
            content=b"audio-bytes",
        )

        self.assertEqual(block.modality, InputModality.AUDIO)
        self.assertEqual(block.status, ProcessingStatus.READY)
        self.assertEqual(block.text, "meeting transcript")
        self.assertTrue(extraction.ok)
        self.assertEqual(block.metadata["extraction"]["provider"], "fake_asr")

    async def test_image_extraction_combines_ocr_and_caption(self):
        service = MultimodalExtractionService(
            asr_adapter=FakeASR(ExtractionResult(
                modality=InputModality.AUDIO,
                pipeline="asr",
                provider="fake_asr",
                status=ExtractionStatus.UNAVAILABLE,
            )),
            ocr_adapter=FakeOCR(),
            caption_adapter=FakeCaption(),
        )

        block, extraction = await service.extract_upload(
            filename="invoice.png",
            content_type="image/png",
            content=b"image-bytes",
        )

        self.assertEqual(block.status, ProcessingStatus.READY)
        self.assertIn("[OCR]", block.text)
        self.assertIn("invoice total 42", block.text)
        self.assertIn("[Caption]", block.text)
        self.assertEqual(extraction.provider, "composite_image")
        self.assertEqual(len(extraction.metadata["children"]), 2)

    async def test_composite_asr_falls_back_when_primary_unavailable(self):
        primary = FakeASR(ExtractionResult(
            modality=InputModality.AUDIO,
            pipeline="asr",
            provider="primary",
            status=ExtractionStatus.UNAVAILABLE,
            error="missing key",
        ))
        fallback = FakeASR(ExtractionResult(
            modality=InputModality.AUDIO,
            pipeline="asr",
            provider="fallback",
            text="local transcript",
        ))

        result = await CompositeASRAdapter(primary, fallback).transcribe(b"audio")

        self.assertTrue(result.ok)
        self.assertEqual(result.provider, "fallback")
        self.assertEqual(result.metadata["primary_provider"], "primary")
        self.assertEqual(result.metadata["primary_status"], "unavailable")

    async def test_openai_transcribe_adapter_posts_multipart_payload(self):
        client = FakeHTTPClient({"text": "hello world", "language": "en"})
        adapter = OpenAITranscribeAdapter(
            api_key="test-key",
            model="gpt-4o-mini-transcribe",
            base_url="https://api.openai.test/v1",
            http_client=client,
        )

        result = await adapter.transcribe(b"audio", filename="speech.mp3", content_type="audio/mpeg")

        self.assertTrue(result.ok)
        self.assertEqual(result.text, "hello world")
        url, kwargs = client.calls[0]
        self.assertEqual(url, "https://api.openai.test/v1/audio/transcriptions")
        self.assertEqual(kwargs["data"]["model"], "gpt-4o-mini-transcribe")
        self.assertEqual(kwargs["files"]["file"][0], "speech.mp3")
        self.assertIn("Bearer test-key", kwargs["headers"]["Authorization"])

    async def test_openai_placeholder_key_is_treated_as_unavailable(self):
        adapter = OpenAITranscribeAdapter(api_key="your_openai_api_key_here")

        result = await adapter.transcribe(b"audio", filename="speech.mp3", content_type="audio/mpeg")

        self.assertEqual(result.status, ExtractionStatus.UNAVAILABLE)
        self.assertIn("OPENAI_API_KEY", result.error)

    async def test_openai_vision_caption_adapter_posts_responses_payload(self):
        client = FakeHTTPClient({"output_text": "A chart about quarterly growth."})
        adapter = OpenAIVisionCaptionAdapter(
            api_key="test-key",
            model="vision-model",
            base_url="https://api.openai.test/v1",
            http_client=client,
        )

        result = await adapter.caption(b"image", filename="chart.png", content_type="image/png")

        self.assertTrue(result.ok)
        self.assertEqual(result.text, "A chart about quarterly growth.")
        url, kwargs = client.calls[0]
        self.assertEqual(url, "https://api.openai.test/v1/responses")
        payload = kwargs["json"]
        content = payload["input"][0]["content"]
        self.assertEqual(content[0]["type"], "input_text")
        self.assertEqual(content[1]["type"], "input_image")
        self.assertTrue(content[1]["image_url"].startswith("data:image/png;base64,"))

    async def test_qwen_asr_adapter_posts_chat_completion_audio_payload(self):
        client = FakeHTTPClient({"choices": [{"message": {"content": "hello from qwen asr"}}]})
        adapter = QwenASRAdapter(
            api_key="test-key",
            model="qwen3-asr-flash",
            base_url="https://dashscope.test/compatible-mode/v1",
            language="zh",
            enable_itn=False,
            http_client=client,
        )

        result = await adapter.transcribe(b"audio", filename="speech.mp3", content_type="audio/mpeg")

        self.assertTrue(result.ok)
        self.assertEqual(result.text, "hello from qwen asr")
        url, kwargs = client.calls[0]
        self.assertEqual(url, "https://dashscope.test/compatible-mode/v1/chat/completions")
        payload = kwargs["json"]
        self.assertEqual(payload["model"], "qwen3-asr-flash")
        self.assertFalse(payload["stream"])
        self.assertEqual(payload["asr_options"]["language"], "zh")
        self.assertFalse(payload["asr_options"]["enable_itn"])
        content = payload["messages"][0]["content"][0]
        self.assertEqual(content["type"], "input_audio")
        self.assertTrue(content["input_audio"]["data"].startswith("data:audio/mpeg;base64,"))
        self.assertIn("Bearer test-key", kwargs["headers"]["Authorization"])

    async def test_qwen_ocr_adapter_posts_vision_payload(self):
        client = FakeHTTPClient({"choices": [{"message": {"content": "invoice total 42"}}]})
        adapter = QwenOCRAdapter(
            api_key="test-key",
            model="qwen-vl-ocr",
            base_url="https://dashscope.test/compatible-mode/v1",
            http_client=client,
        )

        result = await adapter.extract_text(b"image", filename="invoice.png", content_type="image/png")

        self.assertTrue(result.ok)
        self.assertEqual(result.text, "invoice total 42")
        url, kwargs = client.calls[0]
        self.assertEqual(url, "https://dashscope.test/compatible-mode/v1/chat/completions")
        payload = kwargs["json"]
        self.assertEqual(payload["model"], "qwen-vl-ocr")
        content = payload["messages"][0]["content"]
        self.assertEqual(content[0]["type"], "text")
        self.assertEqual(content[1]["type"], "image_url")
        self.assertTrue(content[1]["image_url"]["url"].startswith("data:image/png;base64,"))

    async def test_qwen_vision_caption_adapter_posts_vision_payload(self):
        client = FakeHTTPClient({"choices": [{"message": {"content": "A chart about quarterly growth."}}]})
        adapter = QwenVisionCaptionAdapter(
            api_key="test-key",
            model="qwen3-vl-plus",
            base_url="https://dashscope.test/compatible-mode/v1",
            http_client=client,
        )

        result = await adapter.caption(b"image", filename="chart.png", content_type="image/png")

        self.assertTrue(result.ok)
        self.assertEqual(result.text, "A chart about quarterly growth.")
        url, kwargs = client.calls[0]
        self.assertEqual(url, "https://dashscope.test/compatible-mode/v1/chat/completions")
        payload = kwargs["json"]
        self.assertEqual(payload["model"], "qwen3-vl-plus")
        content = payload["messages"][0]["content"]
        self.assertEqual(content[0]["type"], "text")
        self.assertEqual(content[1]["type"], "image_url")
        self.assertTrue(content[1]["image_url"]["url"].startswith("data:image/png;base64,"))

    async def test_qwen_placeholder_key_is_treated_as_unavailable(self):
        adapter = QwenASRAdapter(api_key="your_dashscope_api_key_here")

        result = await adapter.transcribe(b"audio", filename="speech.mp3", content_type="audio/mpeg")

        self.assertEqual(result.status, ExtractionStatus.UNAVAILABLE)
        self.assertIn("DASHSCOPE_API_KEY", result.error)

    def test_from_env_defaults_to_qwen_multimodal_adapters(self):
        with patch.dict(
            "os.environ",
            {
                "ASR_PROVIDER": "qwen_asr",
                "OCR_PROVIDER": "qwen_ocr",
                "CAPTION_PROVIDER": "qwen_vl",
                "DASHSCOPE_API_KEY": "test-key",
                "ASR_MODEL": "qwen3-asr-flash",
                "OCR_MODEL": "qwen-vl-ocr",
                "CAPTION_MODEL": "qwen3-vl-plus",
            },
            clear=False,
        ):
            service = MultimodalExtractionService.from_env()

        self.assertIsInstance(service.asr_adapter.primary, QwenASRAdapter)
        self.assertIsInstance(service.ocr_adapter, QwenOCRAdapter)
        self.assertIsInstance(service.caption_adapter, QwenVisionCaptionAdapter)

    def test_paddleocr_text_parser_supports_old_and_new_shapes(self):
        old_shape = [
            [[[[0, 0], [1, 0], [1, 1], [0, 1]], ("old text", 0.99)]],
        ]
        new_shape = {"rec_texts": ["new text", "amount 42"]}

        self.assertEqual(PaddleOCRAdapter._collect_texts(old_shape), ["old text"])
        self.assertEqual(PaddleOCRAdapter._collect_texts(new_shape), ["new text", "amount 42"])

    async def test_rapidocr_adapter_extracts_local_onnx_text(self):
        adapter = RapidOCRAdapter(ocr_factory=lambda: FakeRapidEngine())

        result = await adapter.extract_text(b"image", filename="invoice.png", content_type="image/png")

        self.assertTrue(result.ok)
        self.assertEqual(result.provider, "rapidocr")
        self.assertEqual(result.text, "invoice\ntotal 42")
        self.assertAlmostEqual(result.confidence, 0.95)

    def test_from_env_supports_rapidocr_for_isolated_evaluation(self):
        with patch.dict("os.environ", {"OCR_PROVIDER": "rapidocr"}, clear=False):
            service = MultimodalExtractionService.from_env()

        self.assertIsInstance(service.ocr_adapter, RapidOCRAdapter)


if __name__ == "__main__":
    unittest.main()
