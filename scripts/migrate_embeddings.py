#!/usr/bin/env python3
"""Rebuild local Chroma collections with the current embedding function.

This script is intentionally conservative.  By default it only reports what
would be rebuilt.  Pass --yes to delete and re-add existing documents so Chroma
recomputes embeddings using the current EMBEDDING_MODEL and chunk strategy.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

_SCRIPT_DIR = Path(__file__).resolve().parent
_PROJECT_ROOT = _SCRIPT_DIR.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

import chromadb

from core.embedding_factory import create_embedding_function


def _client(chroma_path: str):
    return chromadb.PersistentClient(
        path=chroma_path,
        settings=chromadb.Settings(anonymized_telemetry=False),
    )


def rebuild_collection(chroma_path: str, collection_name: str, *, apply: bool) -> Dict[str, Any]:
    client = _client(chroma_path)
    ef = create_embedding_function()
    collection = client.get_or_create_collection(name=collection_name, embedding_function=ef)
    data = collection.get()
    ids: List[str] = list(data.get("ids") or [])
    docs: List[str] = list(data.get("documents") or [])
    metas: List[Dict[str, Any]] = list(data.get("metadatas") or [])

    result = {
        "collection": collection_name,
        "count": len(ids),
        "applied": False,
    }
    if not apply or not ids:
        return result

    collection.delete(ids=ids)
    collection.add(ids=ids, documents=docs, metadatas=metas)
    result["applied"] = True
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Rebuild Chroma embeddings for local collections")
    parser.add_argument("--chroma-path", default="./data/chroma")
    parser.add_argument(
        "--collections",
        nargs="+",
        default=["knowledge_base", "documents"],
        help="collection names to rebuild",
    )
    parser.add_argument("--yes", action="store_true", help="apply rebuild; default is dry-run")
    parser.add_argument("--output", default=None)
    args = parser.parse_args()

    results = [
        rebuild_collection(args.chroma_path, name, apply=args.yes)
        for name in args.collections
    ]
    payload = {"chroma_path": args.chroma_path, "dry_run": not args.yes, "results": results}
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    if args.output:
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
