from core.video_evidence import VideoEvidenceValidator


def test_validator_accepts_citation_overlapping_retrieved_video_range():
    result = VideoEvidenceValidator().validate(
        "预算在 [01:05-01:20] 被确认。",
        [{"modality": "video", "start_ms": 60000, "end_ms": 120000, "timecode": "01:00-02:00"}],
    )
    assert result.applies
    assert result.valid
    assert result.grounding_score == 1.0
    assert result.coverage_score == 1.0


def test_validator_rejects_missing_and_out_of_range_citations():
    validator = VideoEvidenceValidator()
    missing = validator.validate(
        "预算被确认。",
        [{"modality": "video", "start_ms": 60000, "end_ms": 120000}],
    )
    invalid = validator.validate(
        "预算在 [05:00-05:30] 被确认。",
        [{"modality": "video", "start_ms": 60000, "end_ms": 120000}],
    )
    assert not missing.valid
    assert missing.citation_count == 0
    assert not invalid.valid
    assert invalid.invalid_citations == ("05:00-05:30",)


def test_validator_reports_coverage_across_available_ranges():
    result = VideoEvidenceValidator().validate(
        "结论见 [00:05-00:10]。",
        [
            {"modality": "video", "start_ms": 0, "end_ms": 30000},
            {"modality": "video", "start_ms": 60000, "end_ms": 90000},
        ],
    )
    assert result.valid
    assert result.covered_range_count == 1
    assert result.coverage_score == 0.5
