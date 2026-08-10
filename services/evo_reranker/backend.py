"""GPU and deterministic backends for the Evo rerank HTTP service."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Dict, List, Sequence


UPSTREAM_REVISION = "a040ef1e0023077eb8641175858f070ba9bb86cb"
MODEL_REVISIONS = {
    "MiG-NJU/EvoEmbedding-4B": "ca0c93477b664acadd895f20755c12a0bd2855bb",
    "MiG-NJU/EvoEmbedding-0.8B": "d5b6c744808696915b7dc48d1f3b5bf4430418cd",
}
TOKENIZER_REVISIONS = {
    "Qwen/Qwen3-4B-Instruct-2507": "cdbee75f17c01a7cc42f958dc650907174af0554",
    "Qwen/Qwen3.5-0.8B": "2fc06364715b967f1860aea9cf38778875588b17",
}


class EvoBackend:
    model_id: str
    model_revision: str
    model_sha256: str
    tokenizer_id: str = ""
    tokenizer_revision: str = ""
    upstream_revision: str = UPSTREAM_REVISION

    def score_group(
        self,
        *,
        query: str,
        segment_ids: Sequence[str],
        texts: Sequence[str],
        candidate_ids: Sequence[str],
    ) -> List[Dict[str, object]]:
        raise NotImplementedError


class DeterministicBackend(EvoBackend):
    """Explicitly opt-in backend used by contract tests and local CPU smoke."""

    model_id = "deterministic-evo-test-backend"
    model_revision = "test-v1"
    model_sha256 = hashlib.sha256(model_id.encode("utf-8")).hexdigest()
    tokenizer_id = "deterministic-tokenizer"
    tokenizer_revision = "test-v1"

    def score_group(
        self,
        *,
        query: str,
        segment_ids: Sequence[str],
        texts: Sequence[str],
        candidate_ids: Sequence[str],
    ) -> List[Dict[str, object]]:
        query_terms = {term.lower() for term in query.split() if term}
        rows: List[Dict[str, object]] = []
        for segment_id, text in zip(segment_ids, texts):
            if segment_id not in candidate_ids:
                continue
            lowered = text.lower()
            overlap = sum(1 for term in query_terms if term in lowered)
            recency = (segment_ids.index(segment_id) + 1) / max(len(segment_ids), 1)
            cosine = min(0.95, -0.2 + (0.25 * overlap) + (0.2 * recency))
            rows.append({"segment_id": segment_id, "cosine_score": float(cosine)})
        rows.sort(key=lambda row: float(row["cosine_score"]), reverse=True)
        for rank, row in enumerate(rows, start=1):
            row["evo_rank"] = rank
        return rows


class OfficialEvoEmbeddingBackend(EvoBackend):
    def __init__(self) -> None:
        self.model_id = os.getenv("EVO_MODEL_ID", "MiG-NJU/EvoEmbedding-4B").strip()
        if self.model_id not in MODEL_REVISIONS:
            raise RuntimeError("EVO_MODEL_ID must be one of the locked EvoEmbedding candidates")
        self.model_revision = os.getenv(
            "EVO_MODEL_REVISION", MODEL_REVISIONS.get(self.model_id, "")
        ).strip()
        if self.model_revision != MODEL_REVISIONS[self.model_id]:
            raise RuntimeError("EVO_MODEL_REVISION does not match upstream.lock.json")
        self.tokenizer_id = os.getenv(
            "EVO_TOKENIZER_ID",
            "Qwen/Qwen3-4B-Instruct-2507" if self.model_id.endswith("4B") else "Qwen/Qwen3.5-0.8B",
        ).strip()
        self.tokenizer_revision = os.getenv(
            "EVO_TOKENIZER_REVISION", TOKENIZER_REVISIONS.get(self.tokenizer_id, "")
        ).strip()
        expected_tokenizer = (
            "Qwen/Qwen3-4B-Instruct-2507"
            if self.model_id == "MiG-NJU/EvoEmbedding-4B"
            else "Qwen/Qwen3.5-0.8B"
        )
        if self.tokenizer_id != expected_tokenizer:
            raise RuntimeError("EVO_TOKENIZER_ID does not match the locked model candidate")
        if self.tokenizer_revision != TOKENIZER_REVISIONS[self.tokenizer_id]:
            raise RuntimeError("EVO_TOKENIZER_REVISION does not match upstream.lock.json")

        upstream_root = Path(os.getenv("EVO_UPSTREAM_ROOT", "/opt/evoembedding")).resolve()
        if not (upstream_root / "model" / "client.py").exists():
            raise RuntimeError(f"EvoEmbedding upstream checkout is missing: {upstream_root}")
        sys.path.insert(0, str(upstream_root))

        import torch
        from huggingface_hub import snapshot_download
        from model.evo_embedding import EvoRAGConfig, EvoRAGModel
        from safetensors.torch import load_model
        from transformers import AutoProcessor

        model_path = Path(snapshot_download(self.model_id, revision=self.model_revision))
        tokenizer_path = Path(snapshot_download(self.tokenizer_id, revision=self.tokenizer_revision))
        self.model_sha256 = _snapshot_sha256(model_path)
        expected_sha = os.getenv("EVO_MODEL_SHA256", "").strip()
        if expected_sha and expected_sha != self.model_sha256:
            raise RuntimeError("EvoEmbedding model snapshot SHA-256 mismatch")
        self._tokenizer = AutoProcessor.from_pretrained(str(tokenizer_path))
        self._text_tokenizer = getattr(self._tokenizer, "tokenizer", self._tokenizer)
        config = EvoRAGConfig.from_pretrained(str(model_path))
        # Transformers 5 constructs every ``from_pretrained`` model on the
        # meta device. EvoRAG's constructor loads its base and embedding models
        # recursively, which Transformers intentionally rejects inside that
        # context. Instantiate normally, then load the same locked safetensors
        # checkpoint explicitly.
        self._model = EvoRAGModel(config=config, tokenizer=self._text_tokenizer)
        checkpoint = model_path / "model.safetensors"
        if not checkpoint.exists():
            raise RuntimeError("locked EvoEmbedding snapshot has no model.safetensors")
        missing, unexpected = load_model(
            self._model,
            checkpoint,
            strict=False,
            device="cpu",
        )
        if missing or unexpected:
            raise RuntimeError(
                "EvoEmbedding checkpoint mismatch: "
                f"missing={len(missing)}, unexpected={len(unexpected)}"
            )
        self._model.to(dtype=torch.bfloat16, device=os.getenv("EVO_DEVICE", "cuda"))
        self._model.eval()

    @staticmethod
    def _messages_to_turns(messages: Sequence[Dict[str, str]]) -> List[str]:
        """Mirror the locked upstream client's chat-turn representation.

        The upstream ``model.client`` module imports its training/evaluation
        stack at import time. The service needs only these two small inference
        helpers, so keeping them here avoids pulling incompatible optional
        dependencies into the production image.
        """
        turns: List[str] = []
        for turn_idx, message in enumerate(messages):
            if turn_idx % 2 != 0:
                continue
            if turn_idx + 1 >= len(messages):
                turns.append(f"User: {message['content']}")
                continue
            assistant_message = messages[turn_idx + 1]
            if not message["content"]:
                content = f"Assistant: {assistant_message['content']}"
            elif not assistant_message["content"]:
                content = f"User: {message['content']}"
            else:
                content = (
                    f"User: {message['content']}\n"
                    f"Assistant: {assistant_message['content']}"
                )
            turns.append(content)
        return turns

    def _tokenize(self, messages: Sequence[Dict[str, str]]):
        text = self._tokenizer.apply_chat_template(
            messages,
            tokenize=False,
            add_generation_prompt=True,
        )
        return self._text_tokenizer([text], return_tensors="pt").to(self._model.device)

    def score_group(
        self,
        *,
        query: str,
        segment_ids: Sequence[str],
        texts: Sequence[str],
        candidate_ids: Sequence[str],
    ) -> List[Dict[str, object]]:
        messages = []
        for text in texts:
            messages.extend([
                {"role": "user", "content": str(text)},
                {"role": "assistant", "content": ""},
            ])
        messages.append({"role": "user", "content": query})
        model_inputs = self._tokenize(messages)
        turns = self._messages_to_turns(messages[:-1])
        turns.append(messages[-1]["content"].strip())
        meta = {"turns": [self._text_tokenizer(turn)["input_ids"] for turn in turns]}
        result = self._model.generate_retrieve_idx(
            **copy.deepcopy(model_inputs),
            meta=meta,
            native=False,
            save_dir=None,
        )
        raw_scores = result.get("scores")
        if raw_scores is None:
            return []
        cosine_scores = (raw_scores.detach().float().cpu() * 0.1).tolist()
        rows = [
            {"segment_id": segment_id, "cosine_score": float(cosine_scores[index])}
            for index, segment_id in enumerate(segment_ids)
            if segment_id in candidate_ids
        ]
        rows.sort(key=lambda row: float(row["cosine_score"]), reverse=True)
        for rank, row in enumerate(rows, start=1):
            row["evo_rank"] = rank
        return rows


def build_backend() -> EvoBackend:
    backend_name = os.getenv("EVO_BACKEND", "official").strip().lower()
    if backend_name == "deterministic":
        if os.getenv("EVO_ALLOW_DETERMINISTIC_BACKEND", "0").strip().lower() not in {"1", "true", "yes"}:
            raise RuntimeError("deterministic Evo backend requires EVO_ALLOW_DETERMINISTIC_BACKEND=1")
        return DeterministicBackend()
    if backend_name != "official":
        raise RuntimeError("EVO_BACKEND must be official or deterministic")
    return OfficialEvoEmbeddingBackend()


def _snapshot_sha256(root: Path) -> str:
    cache_path = root / ".docflow-snapshot-sha256.json"
    if cache_path.exists():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            digest = str(cached.get("sha256") or "")
            if digest:
                return digest
        except Exception:
            pass
    digest = hashlib.sha256()
    excluded = {cache_path.name, ".gitattributes"}
    for path in sorted(item for item in root.rglob("*") if item.is_file() and item.name not in excluded):
        digest.update(path.relative_to(root).as_posix().encode("utf-8"))
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(8 * 1024 * 1024), b""):
                digest.update(chunk)
    value = digest.hexdigest()
    try:
        cache_path.write_text(json.dumps({"sha256": value}), encoding="utf-8")
    except OSError:
        pass
    return value
