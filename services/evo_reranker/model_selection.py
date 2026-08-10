"""Deterministic 4B/0.8B deployment selection from visible GPU memory."""
from __future__ import annotations

import argparse
import json
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import List, Optional


MIN_4B_MEMORY_MIB = 24 * 1024


@dataclass(frozen=True)
class ModelSelection:
    model_tier: str
    model_id: str
    model_revision: str
    tokenizer_id: str
    tokenizer_revision: str
    requirements: str
    visible_gpu_memory_mib: int
    reason: str

    def compose_env(self) -> str:
        values = {
            "EVO_MODEL_TIER": self.model_tier,
            "EVO_MODEL_ID": self.model_id,
            "EVO_MODEL_REVISION": self.model_revision,
            "EVO_TOKENIZER_ID": self.tokenizer_id,
            "EVO_TOKENIZER_REVISION": self.tokenizer_revision,
            "EVO_REQUIREMENTS": self.requirements,
            "EVO_VISIBLE_GPU_MEMORY_MIB": str(self.visible_gpu_memory_mib),
        }
        return "\n".join(f"{key}={value}" for key, value in values.items()) + "\n"


def select_model(memory_mib: int) -> ModelSelection:
    if memory_mib < 1:
        raise ValueError("visible GPU memory must be positive")
    if memory_mib >= MIN_4B_MEMORY_MIB:
        return ModelSelection(
            model_tier="4B",
            model_id="MiG-NJU/EvoEmbedding-4B",
            model_revision="ca0c93477b664acadd895f20755c12a0bd2855bb",
            tokenizer_id="Qwen/Qwen3-4B-Instruct-2507",
            tokenizer_revision="cdbee75f17c01a7cc42f958dc650907174af0554",
            requirements="requirements-evoembedding-4b.txt",
            visible_gpu_memory_mib=memory_mib,
            reason="visible_gpu_memory_at_least_24gb",
        )
    return ModelSelection(
        model_tier="0.8B",
        model_id="MiG-NJU/EvoEmbedding-0.8B",
        model_revision="d5b6c744808696915b7dc48d1f3b5bf4430418cd",
        tokenizer_id="Qwen/Qwen3.5-0.8B",
        tokenizer_revision="2fc06364715b967f1860aea9cf38778875588b17",
        requirements="requirements-evoembedding-lite.txt",
        visible_gpu_memory_mib=memory_mib,
        reason="visible_gpu_memory_below_24gb_fallback",
    )


def detect_visible_gpu_memory_mib() -> int:
    completed = subprocess.run(
        ["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
    )
    values: List[int] = []
    for line in completed.stdout.splitlines():
        try:
            values.append(int(line.strip()))
        except ValueError:
            continue
    if not values:
        raise RuntimeError("nvidia-smi returned no visible GPU memory values")
    return max(values)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--gpu-memory-mib", type=int)
    parser.add_argument("--output-env")
    parser.add_argument("--output-json")
    args = parser.parse_args()
    memory_mib = args.gpu_memory_mib or detect_visible_gpu_memory_mib()
    selection = select_model(memory_mib)
    if args.output_env:
        output = Path(args.output_env)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(selection.compose_env(), encoding="utf-8")
    if args.output_json:
        output = Path(args.output_json)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(asdict(selection), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(asdict(selection), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

