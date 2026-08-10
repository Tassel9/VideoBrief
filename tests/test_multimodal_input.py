from __future__ import annotations

import unittest

from core.multimodal_input import (
    InputModality,
    MultimodalInputNormalizer,
    ProcessingStatus,
)


class MultimodalInputNormalizerTests(unittest.TestCase):
    def test_text_upload_is_decoded_and_ready(self):
        normalizer = MultimodalInputNormalizer()

        block = normalizer.from_upload(
            filename="notes.md",
            content_type="text/markdown",
            content="项目风险说明".encode("utf-8"),
        )

        self.assertEqual(block.modality, InputModality.TEXT)
        self.assertEqual(block.status, ProcessingStatus.READY)
        self.assertEqual(block.text, "项目风险说明")
        self.assertEqual(block.size_bytes, len("项目风险说明".encode("utf-8")))
        self.assertTrue(block.digest)

    def test_audio_image_video_are_marked_for_extraction(self):
        normalizer = MultimodalInputNormalizer()

        audio = normalizer.from_upload(filename="meeting.wav", content_type="audio/wav", content=b"audio")
        image = normalizer.from_upload(filename="chart.png", content_type="image/png", content=b"image")
        video = normalizer.from_upload(filename="review.mp4", content_type="video/mp4", content=b"video")

        self.assertEqual(audio.modality, InputModality.AUDIO)
        self.assertEqual(audio.status, ProcessingStatus.NEEDS_EXTRACTION)
        self.assertEqual(audio.metadata["required_pipeline"], "asr")
        self.assertEqual(image.metadata["required_pipeline"], "ocr_caption")
        self.assertEqual(video.metadata["required_pipeline"], "audio_asr_frame_caption")

    def test_unknown_upload_is_unsupported(self):
        normalizer = MultimodalInputNormalizer()

        block = normalizer.from_upload(filename="archive.bin", content_type="application/octet-stream", content=b"x")

        self.assertEqual(block.modality, InputModality.UNKNOWN)
        self.assertEqual(block.status, ProcessingStatus.UNSUPPORTED)

    def test_prompt_context_summarizes_blocks(self):
        normalizer = MultimodalInputNormalizer()
        blocks = normalizer.normalize_message(
            text="请总结会议图片",
            uploads=[{"filename": "whiteboard.jpg", "content_type": "image/jpeg", "content": b"img"}],
        )

        context = normalizer.prompt_context(blocks)

        self.assertIn("[Multimodal input summary]", context)
        self.assertIn("modality=text", context)
        self.assertIn("modality=image", context)
        self.assertIn("required_pipeline=ocr_caption", context)


if __name__ == "__main__":
    unittest.main()
