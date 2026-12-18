"""Create labelled 296 s screen videos with an English speech track on Windows."""
import argparse
import json
import subprocess
import tempfile
from pathlib import Path

import imageio_ffmpeg
import win32com.client
from PIL import Image, ImageDraw, ImageFont, ImageOps

DURATION = 296
SCENES = {
    "static": [0],
    "slides": [0, 47, 111, 170, 239],
    "cuts": [0, 19, 43, 48, 77, 96, 127, 147, 167, 172, 196, 219, 237, 259, 280],
    "counter": [0, 28, 58, 88, 118, 148, 178, 208, 238, 268],
}
TITLES = ["TRAINING OVERVIEW", "LESSON NOTES", "PRODUCT TOUR", "SYSTEM MONITOR"]


def speech_track(folder):
    voice = win32com.client.Dispatch("SAPI.SpVoice")
    voices = voice.GetVoices("Language=409")
    voice.Voice = voices.Item(0)
    stream = win32com.client.Dispatch("SAPI.SpFileStream")
    file = folder / "voice.wav"
    stream.Open(str(file), 3)
    voice.AudioOutputStream = stream
    voice.Speak("Welcome to the training session. Please look at the information on the screen.")
    stream.Close()
    return file


def create_ui(output):
    """Join four original project UI screenshots and reuse the first fixture's audio."""
    assets = Path(__file__).resolve().parents[2] / "docs/images"
    pages = [("login-register", 75, "新用户注册"), ("video-library", 74, "工作台"),
             ("agent-compose", 76, "开始分析"), ("agent-result", 71, "核心结论")]
    markers = []
    with tempfile.TemporaryDirectory() as temp:
        stage = Path(temp)
        playlist = []
        start = 0
        for name, duration, label in pages:
            with Image.open(assets / (name + ".png")) as source:
                frame = ImageOps.pad(source.convert("RGB"), (1280, 720), method=Image.Resampling.LANCZOS,
                                     color="black")
                frame.save(stage / (name + ".png"))
            playlist.extend([f"file '{name}.png'", f"duration {duration}"])
            markers.append(dict(page=name, start=start, end=start + duration, label=label))
            start += duration
        playlist.append(f"file '{name}.png'")
        (stage / "frames.txt").write_text("\n".join(playlist), encoding="ascii")
        subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-y", "-f", "concat",
                        "-safe", "0", "-i", "frames.txt", "-i", str(output.resolve() / "static.mp4"),
                        "-map", "0:v:0", "-map", "1:a:0", "-vf", "fps=15", "-t", str(DURATION),
                        "-c:v", "libx264", "-threads", "4", "-crf", "22", "-preset", "veryfast",
                        "-pix_fmt", "yuv420p", "-c:a", "copy", str(output.resolve() / "ui.mp4")],
                       cwd=stage, check=True)
    (output / "ui-events.json").write_text(json.dumps(markers, indent=2, ensure_ascii=False), encoding="utf-8")


def create(output):
    output.mkdir(parents=True, exist_ok=True)
    ff = imageio_ffmpeg.get_ffmpeg_exe()
    font = ImageFont.truetype("C:/Windows/Fonts/arialbd.ttf", 46)
    manifest = {}
    with tempfile.TemporaryDirectory() as temp:
        stage = Path(temp)
        voice = speech_track(stage)
        # One spoken prompt every 20 s. Pad first, then loop the complete 20 s unit.
        subprocess.run([ff, "-v", "error", "-y", "-i", str(voice), "-af", "apad", "-t", "20",
                        "-ar", "16000", "-ac", "1", str(stage / "unit.wav")], check=True)
        for kind_no, (kind, starts) in enumerate(SCENES.items()):
            events = []
            playlist = []
            for i, (start, end) in enumerate(zip(starts, starts[1:] + [DURATION])):
                dark = kind != "counter" and i % 2 == 1
                bg, ink = ((28, 31, 35), (243, 246, 248)) if dark else ((244, 246, 248), (18, 22, 27))
                image = Image.new("RGB", (960, 540), bg)
                draw = ImageDraw.Draw(image)
                code = 4200 + 100 * kind_no + i
                draw.text((60, 60), TITLES[kind_no], fill=ink, font=font)
                draw.text((60, 175), f"ITEM {code}", fill=ink, font=font)
                for x in range(0, 960, 192):
                    draw.rectangle((x, 345, x + 95, 510), fill=ink)
                filename = f"{kind}-{i}.png"
                image.save(stage / filename)
                playlist.extend([f"file '{filename}'", f"duration {end-start}"])
                events.append(dict(start=start, end=end, code=str(code)))
            playlist.append(f"file '{filename}'")
            (stage / "frames.txt").write_text("\n".join(playlist), encoding="ascii")
            subprocess.run([ff, "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i",
                            "frames.txt", "-stream_loop", "-1", "-i", "unit.wav", "-vf", "fps=15",
                            "-t", str(DURATION), "-c:v", "libx264", "-preset", "veryfast",
                            "-crf", "22", "-pix_fmt", "yuv420p", "-threads", "4", "-c:a", "aac",
                            "-b:a", "48k", str(output.resolve() / (kind + ".mp4"))], cwd=stage, check=True)
            manifest[kind] = events
    (output / "events.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--ui", action="store_true")
    options = parser.parse_args()
    if options.ui:
        create_ui(options.output)
    else:
        create(options.output)

