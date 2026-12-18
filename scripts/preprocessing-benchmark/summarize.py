"""Recompute timing, resource use, and OCR label coverage from the replay."""
import argparse
import csv
import json
import re
import statistics
import unicodedata
from pathlib import Path

MODES = ("fixed_serial", "scene_serial", "hash_serial", "hash_parallel")
METRICS = ("wall_s", "asr_s", "ocr_branch_s", "overlap_s", "ocr_cpu_s", "ocr_calls",
           "labels", "expected", "window_hits", "window_expected")


def write_csv(path, rows):
    with path.open("w", encoding="utf-8", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def score(segments, events):
    found, expected_windows, found_windows = set(), set(), set()
    expected = {event["code"] for event in events}
    for segment in segments:
        minute = segment["startMs"] // 1000
        wanted = {e["code"] for e in events if e["start"] < minute + 60 and e["end"] > minute}
        text = unicodedata.normalize("NFKC", "\n".join(segment["ocrTexts"]))
        matched = wanted.intersection(re.findall(r"(?<![0-9])[0-9]{4}(?![0-9])", text))
        found.update(matched)
        expected_windows.update((minute, code) for code in wanted)
        found_windows.update((minute, code) for code in matched)
    return dict(labels=len(found), expected=len(expected), window_hits=len(found_windows),
                window_expected=len(expected_windows), missed=" ".join(sorted(expected - found)))


def ui_coverage(source, output):
    pages = json.loads((source / "ui-events.json").read_text(encoding="utf-8"))
    times = json.loads((source / "ui-timestamps.json").read_text(encoding="utf-8"))
    runs = [json.loads(line) for line in (source / "ui.jsonl").read_text(encoding="utf-8").splitlines()]
    assert {r["mode"] for r in runs} == {"scene_serial", "hash_parallel"} and len(runs) == 2
    rows = []
    for run in runs:
        frames = []
        for segment in run["segments"]:
            assert len(segment["evidenceFrames"]) == len(segment["ocrTexts"])
            for frame, ocr in zip(segment["evidenceFrames"], segment["ocrTexts"]):
                number = int(re.search(r"frame_([0-9]+)\.jpg$", frame).group(1))
                frames.append((times[number - 1], "".join(ocr.split())))
        assert len(frames) == run["ocr_calls"]
        if run["mode"] == "scene_serial":
            assert len(frames) == len(times)
        for page in pages:
            selected = [(t, text) for t, text in frames if page["start"] <= t < page["end"]]
            hits = [str(t) for t, text in selected if page["label"] in text]
            rows.append(dict(mode=run["mode"], page=page["page"], label=page["label"],
                             ocr_calls=len(selected), label_found=int(bool(hits)), hit_seconds=" ".join(hits)))
    write_csv(output / "ui-coverage.csv", rows)


def discarded_candidates(content, events):
    rows = []
    for video, truth in events.items():
        expected = {e["code"] for e in truth}
        by_policy = {}
        for mode in ("scene_serial", "hash"):
            frames = {}
            for segment in content[(video, mode)]:
                assert len(segment["evidenceFrames"]) == len(segment["ocrTexts"])
                for frame, text in zip(segment["evidenceFrames"], segment["ocrTexts"]):
                    codes = expected.intersection(re.findall(r"(?<![0-9])[0-9]{4}(?![0-9])", text))
                    assert len(codes) == 1, f"Ambiguous OCR in {video}/{frame}: {text}"
                    frames[frame] = (segment["startMs"] // 1000, codes.pop())
            by_policy[mode] = frames
        before, after = by_policy["scene_serial"], by_policy["hash"]
        assert all(before[k] == value for k, value in after.items())
        kept_codes = {code for _, code in after.values()}
        for frame, (minute, code) in before.items():
            if frame not in after:
                rows.append(dict(video=video, frame=frame, window_start_s=minute, code=code,
                                 code_present_elsewhere=int(code in kept_codes)))
    return rows


def analyze(source, output):
    events = json.loads((source / "events.json").read_text(encoding="utf-8"))
    records = [json.loads(line) for line in (source / "runs.jsonl").read_text(encoding="utf-8").splitlines()]
    expected_keys = {(i, v, m) for i in range(1, 5) for v in events for m in MODES}
    keys = {(r["round"], r["video"], r["mode"]) for r in records}
    if len(records) != len(keys) or keys != expected_keys:
        raise ValueError(f"Incomplete or duplicate observations; missing {sorted(expected_keys - keys)}")
    content = {}
    transcript = {}
    flat = []
    for record in records:
        row = record.copy()
        segments = row.pop("segments")
        starts = [s["startMs"] for s in segments]
        assert starts == [0, 60_000, 120_000, 180_000, 240_000]
        assert all(s["transcript"].strip() for s in segments)
        assert row["ocr_calls"] == sum(len(s["evidenceFrames"]) for s in segments)
        evidence_key = (row["video"], "hash" if row["mode"].startswith("hash") else row["mode"])
        assert content.setdefault(evidence_key, segments) == segments, f"evidence drift in {evidence_key}"
        words = [s["transcript"] for s in segments]
        assert transcript.setdefault(row["video"], words) == words, f"ASR drift in {row['video']}"
        assert (row["overlap_s"] > 0) == (row["mode"] == "hash_parallel")
        row.update(score(segments, events[row["video"]]))
        flat.append(row)
    output.mkdir(parents=True, exist_ok=True)
    write_csv(output / "runs.csv", flat)
    write_csv(output / "discarded.csv", discarded_candidates(content, events))
    by_video = []
    by_suite = []
    for mode in MODES:
        for video in events:
            group = [r for r in flat if r["mode"] == mode and r["video"] == video]
            by_video.append(dict(mode=mode, video=video, **{
                k: round(statistics.mean(r[k] for r in group), 4) for k in METRICS
            }, missed=group[0]["missed"]))
        totals = [{k: sum(r[k] for r in flat if r["mode"] == mode and r["round"] == i)
                   for k in METRICS} for i in range(1, 5)]
        by_suite.append(dict(mode=mode, **{
            k: round(statistics.mean(t[k] for t in totals), 4) for k in METRICS
        }, min_wall_s=round(min(t["wall_s"] for t in totals), 4),
            max_wall_s=round(max(t["wall_s"] for t in totals), 4)))
    write_csv(output / "by_video.csv", by_video)
    write_csv(output / "suite.csv", by_suite)
    if (source / "ui.jsonl").exists():
        ui_coverage(source, output)
    for row in by_suite:
        print(row)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path, help="folder containing events.json and runs.jsonl")
    parser.add_argument("output", type=Path)
    opt = parser.parse_args()
    analyze(opt.source, opt.output)

