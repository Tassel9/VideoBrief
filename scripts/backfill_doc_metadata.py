#!/usr/bin/env python3
"""
回填已有文档的 metadata 字段（doc_date, source_authority, version, status）。

用法:
    python scripts/backfill_doc_metadata.py --dry-run     # 预览模式
    python scripts/backfill_doc_metadata.py               # 执行回填
    python scripts/backfill_doc_metadata.py --doc-id xxx  # 指定文档
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import datetime, timezone

# 添加项目根目录到 path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mcp.document_knowledge_base import DocumentKnowledgeBase

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)


def main():
    parser = argparse.ArgumentParser(description="回填已有文档的元数据字段")
    parser.add_argument("--dry-run", action="store_true", help="预览模式，不实际修改")
    parser.add_argument("--doc-id", type=str, default=None, help="仅处理指定文档")
    args = parser.parse_args()

    chroma_path = os.getenv("CHROMA_PATH", "./data/chroma")
    kb = DocumentKnowledgeBase(chroma_path=chroma_path)

    try:
        all_data = kb._collection.get()
    except Exception as e:
        logger.error("Failed to read collection: %s", e)
        return 1

    if not all_data or not all_data.get("ids"):
        logger.info("No documents found in collection")
        return 0

    ids = all_data["ids"]
    metas = all_data["metadatas"] or []

    updated = 0
    skipped = 0

    for i, (chroma_id, meta) in enumerate(zip(ids, metas)):
        if not meta:
            continue

        doc_id = meta.get("doc_id", "")
        if args.doc_id and doc_id != args.doc_id:
            continue

        needs_update = False
        new_meta = dict(meta)

        # 回填 doc_date（缺失时使用 created_at）
        if not new_meta.get("doc_date") or new_meta.get("doc_date") == "unknown":
            created_at = new_meta.get("created_at", "")
            if created_at:
                new_meta["doc_date"] = created_at
                needs_update = True

        # 回填 source_authority
        if not new_meta.get("source_authority") or new_meta.get("source_authority") == "unknown":
            new_meta["source_authority"] = "unknown"
            needs_update = True

        # 回填 version
        if not new_meta.get("version"):
            new_meta["version"] = "unknown"
            needs_update = True

        # 回填 status
        if not new_meta.get("status"):
            new_meta["status"] = "active"
            needs_update = True

        if needs_update:
            if args.dry_run:
                logger.info(
                    "[DRY-RUN] Would update doc_id=%s chunk=%s: doc_date=%s source_authority=%s",
                    doc_id,
                    new_meta.get("chunk_index", "?"),
                    new_meta.get("doc_date"),
                    new_meta.get("source_authority"),
                )
            else:
                try:
                    kb._collection.update(ids=[chroma_id], metadatas=[new_meta])
                    logger.debug("Updated chunk %s of doc %s", new_meta.get("chunk_index"), doc_id)
                except Exception as e:
                    logger.warning("Failed to update chunk %s: %s", chroma_id, e)
                    skipped += 1
                    continue
            updated += 1
        else:
            skipped += 1

    action = "[DRY-RUN] Would update" if args.dry_run else "Updated"
    logger.info("%s %d chunks, skipped %d (already complete)", action, updated, skipped)
    return 0


if __name__ == "__main__":
    sys.exit(main())
