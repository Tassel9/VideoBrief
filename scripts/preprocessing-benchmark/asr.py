"""Local ASR endpoint using real PocketSphinx decoding, no transcript cache."""
import argparse
import json
import subprocess
from email.parser import BytesParser
from email.policy import default
from http.server import BaseHTTPRequestHandler, HTTPServer

import imageio_ffmpeg
from pocketsphinx import Decoder, Endpointer


def transcribe(audio):
    pcm = subprocess.run(
        [imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-i", "pipe:0",
         "-ac", "1", "-ar", "16000", "-f", "s16le", "pipe:1"],
        input=audio, stdout=subprocess.PIPE, check=True, timeout=30,
    ).stdout
    decoder = Decoder(samprate=16000)
    ep = Endpointer(sample_rate=16000)
    words = []
    for start in range(0, len(pcm), ep.frame_bytes):
        frame = pcm[start:start + ep.frame_bytes]
        was_speaking = ep.in_speech
        speech = ep.process(frame) if len(frame) == ep.frame_bytes else ep.end_stream(frame)
        if speech:
            if not was_speaking:
                decoder.start_utt()
            decoder.process_raw(speech, False, False)
            if not ep.in_speech:
                decoder.end_utt()
                words.append(decoder.hyp().hypstr if decoder.hyp() else "")
    if ep.in_speech:
        decoder.end_utt()
        words.append(decoder.hyp().hypstr if decoder.hyp() else "")
    return " ".join(words).strip()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ready")

    def do_POST(self):
        try:
            header = self.headers["Content-Type"].encode("ascii")
            body = self.rfile.read(int(self.headers["Content-Length"]))
            form = BytesParser(policy=default).parsebytes(b"Content-Type: " + header + b"\r\n\r\n" + body)
            audio = next(p.get_payload(decode=True) for p in form.iter_parts()
                         if p.get_param("name", header="Content-Disposition") == "file")
            result = transcribe(audio)
            if not result:
                raise ValueError("no speech recognized")
            response = json.dumps({"text": result}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)
        except Exception as exc:
            self.send_error(500, str(exc))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=18763)
    args = parser.parse_args()
    HTTPServer(("127.0.0.1", args.port), Handler).serve_forever()

