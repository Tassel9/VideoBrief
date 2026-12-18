"""Compile the production class and two baseline switches into the output directory."""
import argparse
import os
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[2]
JAVA = ROOT / "server/src/main/java/com/example/server"
HERE = Path(__file__).resolve().parent


def replace_once(text, old, new):
    if text.count(old) != 1:
        raise RuntimeError(f"Production source changed. Review baseline around {old!r}.")
    return text.replace(old, new)


def prepare(output, libraries):
    output.mkdir(parents=True, exist_ok=True)
    build = output / "build"
    build.mkdir(exist_ok=True)
    source = JAVA / "service/VideoContextService.java"
    control = source.read_text(encoding="utf-8").replace("VideoContextService", "ControlVideoContextService")
    selection = r'"select=eq(n\\,0)+gt(scene\\,0.35)+gte(t-prev_selected_t\\,30),showinfo"'
    fixed = r'"select=eq(n\\,0)+gte(t-prev_selected_t\\,30),showinfo"'
    control = replace_once(control, selection, f'(Boolean.getBoolean("bench.periodic") ? {fixed} : {selection})')
    control = replace_once(control, "        Long previousHash = null;\n", "")
    control = replace_once(control, """            long imageHash = differenceHash(frameFiles.get(i).toFile());
            if (previousHash != null && Long.bitCount(previousHash ^ imageHash) <= 5) {
                continue;
            }
            previousHash = imageHash;
""", "")
    baseline = output / "ControlVideoContextService.java"
    baseline.write_text(control, encoding="utf-8")
    # BusyBox reports user and system CPU seconds for the actual OCR process.
    (output / "ocr-time").write_bytes(
        b'#!/bin/sh\nexec /usr/bin/time -a -f "%U %S" -o /tmp/bench-ocr-cpu.tsv /usr/bin/tesseract "$@"\n')
    cp = os.pathsep.join(map(str, [ROOT / "server/target/classes", libraries / "*"]))
    subprocess.run(["javac", "-encoding", "UTF-8", "-cp", cp, "-d", str(build), str(source),
                    str(JAVA / "config/ThreadPoolConfig.java"), str(JAVA / "utils/OcrUtils.java"),
                    str(JAVA / "utils/AliyunAsrUtils.java"), str(JAVA / "service/SegmentedTranscriptionService.java"),
                    str(baseline), str(HERE / "Replay.java")], check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("libraries", type=Path)
    options = parser.parse_args()
    prepare(options.output, options.libraries)

