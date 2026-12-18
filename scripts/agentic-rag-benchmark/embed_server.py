"""Local OpenAI-compatible /embeddings server backed by BAAI/bge-base-zh-v1.5.

Loads the cached HuggingFace snapshot directly with PyTorch + tokenizers
(no transformers version coupling, zero network downloads) and serves
POST /embeddings and POST /v1/embeddings for Java EmbeddingUtils / HttpEmbeddingClient.
"""

from __future__ import annotations

import argparse
import json
import math
import pathlib
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import torch
import torch.nn as nn
import torch.nn.functional as F
from tokenizers import Tokenizer


class BertSelfAttention(nn.Module):
    def __init__(self, hidden_size: int, num_heads: int):
        super().__init__()
        self.num_heads = num_heads
        self.head_dim = hidden_size // num_heads
        self.query = nn.Linear(hidden_size, hidden_size)
        self.key = nn.Linear(hidden_size, hidden_size)
        self.value = nn.Linear(hidden_size, hidden_size)

    def forward(self, hidden: torch.Tensor, attn_mask: torch.Tensor) -> torch.Tensor:
        bsz, seq_len, dim = hidden.shape
        q = self.query(hidden).view(bsz, seq_len, self.num_heads, self.head_dim).transpose(1, 2)
        k = self.key(hidden).view(bsz, seq_len, self.num_heads, self.head_dim).transpose(1, 2)
        v = self.value(hidden).view(bsz, seq_len, self.num_heads, self.head_dim).transpose(1, 2)
        scores = torch.matmul(q, k.transpose(-1, -2)) / math.sqrt(self.head_dim)
        scores = scores + attn_mask
        probs = F.softmax(scores, dim=-1)
        ctx = torch.matmul(probs, v).transpose(1, 2).contiguous().view(bsz, seq_len, dim)
        return ctx


class BertAttention(nn.Module):
    def __init__(self, hidden_size: int, num_heads: int, eps: float):
        super().__init__()
        self.self = BertSelfAttention(hidden_size, num_heads)
        self.output = nn.Module()
        self.output.dense = nn.Linear(hidden_size, hidden_size)
        self.output.LayerNorm = nn.LayerNorm(hidden_size, eps=eps)

    def forward(self, hidden: torch.Tensor, attn_mask: torch.Tensor) -> torch.Tensor:
        ctx = self.self(hidden, attn_mask)
        return self.output.LayerNorm(self.output.dense(ctx) + hidden)


class BertLayer(nn.Module):
    def __init__(self, hidden_size: int, num_heads: int, intermediate_size: int, eps: float):
        super().__init__()
        self.attention = BertAttention(hidden_size, num_heads, eps)
        self.intermediate = nn.Module()
        self.intermediate.dense = nn.Linear(hidden_size, intermediate_size)
        self.output = nn.Module()
        self.output.dense = nn.Linear(intermediate_size, hidden_size)
        self.output.LayerNorm = nn.LayerNorm(hidden_size, eps=eps)

    def forward(self, hidden: torch.Tensor, attn_mask: torch.Tensor) -> torch.Tensor:
        attn_out = self.attention(hidden, attn_mask)
        inter = F.gelu(self.intermediate.dense(attn_out))
        return self.output.LayerNorm(self.output.dense(inter) + attn_out)


class LocalBgeEncoder(nn.Module):
    def __init__(self, snapshot_dir: pathlib.Path):
        super().__init__()
        cfg = json.loads((snapshot_dir / "config.json").read_text(encoding="utf-8"))
        hidden = int(cfg["hidden_size"])
        layers = int(cfg["num_hidden_layers"])
        heads = int(cfg["num_attention_heads"])
        inter = int(cfg["intermediate_size"])
        eps = float(cfg["layer_norm_eps"])
        self.max_len = int(cfg["max_position_embeddings"])
        self.pad_id = int(cfg.get("pad_token_id", 0))

        self.embeddings = nn.Module()
        self.embeddings.word_embeddings = nn.Embedding(int(cfg["vocab_size"]), hidden, padding_idx=self.pad_id)
        self.embeddings.position_embeddings = nn.Embedding(self.max_len, hidden)
        self.embeddings.token_type_embeddings = nn.Embedding(int(cfg["type_vocab_size"]), hidden)
        self.embeddings.LayerNorm = nn.LayerNorm(hidden, eps=eps)

        self.encoder = nn.Module()
        self.encoder.layer = nn.ModuleList([BertLayer(hidden, heads, inter, eps) for _ in range(layers)])

        state_dict = torch.load(snapshot_dir / "pytorch_model.bin", map_location="cpu", weights_only=True)
        filtered = {k: v for k, v in state_dict.items() if not k.startswith("pooler.") and k != "embeddings.position_ids"}
        missing, unexpected = self.load_state_dict(filtered, strict=False)
        if missing or unexpected:
            raise RuntimeError(f"State dict mismatch: missing={missing}, unexpected={unexpected}")
        self.eval()

        self.tokenizer = Tokenizer.from_file(str(snapshot_dir / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=self.max_len)
        self.tokenizer.enable_padding(pad_id=self.pad_id, pad_token="[PAD]")
        self._lock = threading.Lock()

    @torch.inference_mode()
    def encode(self, texts: list[str]) -> tuple[list[list[float]], int]:
        if not texts:
            return [], 0
        with self._lock:
            encodings = self.tokenizer.encode_batch(texts)
            input_ids = torch.tensor([e.ids for e in encodings], dtype=torch.long)
            type_ids = torch.tensor([e.type_ids for e in encodings], dtype=torch.long)
            mask = torch.tensor([e.attention_mask for e in encodings], dtype=torch.float32)
            total_tokens = int(mask.sum().item())

            seq_len = input_ids.size(1)
            pos_ids = torch.arange(seq_len, dtype=torch.long).unsqueeze(0).expand_as(input_ids)
            hidden = (
                self.embeddings.word_embeddings(input_ids)
                + self.embeddings.position_embeddings(pos_ids)
                + self.embeddings.token_type_embeddings(type_ids)
            )
            hidden = self.embeddings.LayerNorm(hidden)
            extended_mask = (1.0 - mask[:, None, None, :]) * -1e4
            for layer in self.encoder.layer:
                hidden = layer(hidden, extended_mask)

            cls = F.normalize(hidden[:, 0, :], p=2, dim=-1)
            return cls.tolist(), total_tokens


def find_snapshot(model_dir: str | None) -> pathlib.Path:
    if model_dir:
        return pathlib.Path(model_dir)
    hub = pathlib.Path.home() / ".cache" / "huggingface" / "hub" / "models--BAAI--bge-base-zh-v1.5" / "snapshots"
    if not hub.exists():
        raise FileNotFoundError(f"Cached BGE model directory not found: {hub}")
    for snap in sorted(hub.iterdir(), reverse=True):
        if (snap / "pytorch_model.bin").exists() and (snap / "tokenizer.json").exists():
            return snap
    raise FileNotFoundError(f"No valid snapshot with pytorch_model.bin + tokenizer.json under {hub}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18088)
    parser.add_argument("--model-dir", default=None)
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()

    torch.set_num_threads(min(8, max(2, torch.get_num_threads())))
    snap = find_snapshot(args.model_dir)
    t0 = time.perf_counter()
    encoder = LocalBgeEncoder(snap)
    load_ms = (time.perf_counter() - t0) * 1000.0

    if args.self_test:
        samples = [
            "二叉树前序遍历的步骤是什么？",
            "前序遍历先访问根节点，再递归访问左子树，最后访问右子树。",
            "MySQL InnoDB 幻读与间隙锁机制",
            "今天晚餐吃番茄炒蛋和米饭",
        ]
        t1 = time.perf_counter()
        vecs, toks = encoder.encode(samples)
        enc_ms = (time.perf_counter() - t1) * 1000.0

        def dot(a: list[float], b: list[float]) -> float:
            return sum(x * y for x, y in zip(a, b))

        print(json.dumps({
            "snapshot": str(snap),
            "dim": len(vecs[0]),
            "load_ms": round(load_ms, 1),
            "encode_4_ms": round(enc_ms, 1),
            "tokens": toks,
            "sim_same_topic": round(dot(vecs[0], vecs[1]), 4),
            "sim_other_tech": round(dot(vecs[0], vecs[2]), 4),
            "sim_unrelated": round(dot(vecs[0], vecs[3]), 4),
        }, ensure_ascii=False))
        return

    model_name = "BAAI/bge-base-zh-v1.5"

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *msg_args) -> None:
            pass

        def _send(self, code: int, payload: dict | str) -> None:
            body = (payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path in ("/", "/health"):
                self._send(200, {"status": "ready", "model": model_name, "dim": 768})
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self) -> None:
            if self.path not in ("/embeddings", "/v1/embeddings"):
                self._send(404, {"error": "not found"})
                return
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8")
            try:
                body = json.loads(raw)
                inp = body.get("input", "")
                texts = [inp] if isinstance(inp, str) else list(inp)
                vecs, toks = encoder.encode([str(t) for t in texts])
                resp = {
                    "object": "list",
                    "model": body.get("model", model_name),
                    "data": [
                        {"object": "embedding", "index": i, "embedding": vec}
                        for i, vec in enumerate(vecs)
                    ],
                    "usage": {"prompt_tokens": toks, "total_tokens": toks},
                }
                self._send(200, resp)
            except Exception as exc:
                self._send(500, {"error": str(exc)})

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"READY http://{args.host}:{args.port} model={model_name} load_ms={load_ms:.1f}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
