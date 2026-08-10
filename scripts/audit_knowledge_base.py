#!/usr/bin/env python3
"""
知识库过期/矛盾条目审核工具。

用法:
    python scripts/audit_knowledge_base.py --dry-run              # 预览模式
    python scripts/audit_knowledge_base.py --auto-archive         # 自动归档超期文档
    python scripts/audit_knowledge_base.py --output report.md     # 输出 Markdown 报告
    python scripts/audit_knowledge_base.py --max-age-days 180     # 自定义过期阈值

功能:
    1. 列出 status=expired 或 doc_date 超过 N 天的文档
    2. 按 title 分组，标记存在多版本的文档组
    3. 输出结构化审核报告
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from collections import defaultdict
from datetime import datetime, timezone, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mcp.document_knowledge_base import DocumentKnowledgeBase

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)


def parse_date(date_str: str) -> datetime | None:
    """尝试解析 ISO 8601 日期。"""
    if not date_str or date_str == "unknown":
        return None
    try:
        return datetime.fromisoformat(date_str.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None


def main():
    parser = argparse.ArgumentParser(description="知识库过期/矛盾条目审核工具")
    parser.add_argument("--dry-run", action="store_true", help="预览模式，不实际修改")
    parser.add_argument("--auto-archive", action="store_true", help="自动归档超期文档")
    parser.add_argument("--output", type=str, default=None, help="输出报告文件路径")
    parser.add_argument("--max-age-days", type=int, default=365, help="过期阈值（天），默认 365")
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

    metas = all_data["metadatas"] or []
    cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=args.max_age_days)

    # ── 分析阶段 ──
    expired_docs: set = set()
    multi_version_docs: dict[str, list[dict]] = defaultdict(list)
    doc_info: dict[str, dict] = {}

    for meta in metas:
        if not meta:
            continue
        doc_id = meta.get("doc_id", "")
        title = meta.get("title", "")
        status = meta.get("status", "unknown")
        doc_date_str = meta.get("doc_date", meta.get("created_at", ""))
        version = meta.get("version", "unknown")

        if doc_id not in doc_info:
            doc_info[doc_id] = {
                "doc_id": doc_id,
                "title": title,
                "status": status,
                "doc_date": doc_date_str,
                "version": version,
            }

        # 检测过期
        if status == "expired":
            expired_docs.add(doc_id)
        else:
            doc_date = parse_date(doc_date_str)
            if doc_date and doc_date < cutoff:
                expired_docs.add(doc_id)

        # 检测多版本
        if title and title != "unknown":
            multi_version_docs[title].append({
                "doc_id": doc_id,
                "version": version,
                "doc_date": doc_date_str,
                "status": status,
            })

    # 筛选真正多版本的（同一 title 下 ≥2 个不同 doc_id）
    multi_version = {
        title: versions
        for title, versions in multi_version_docs.items()
        if len({v["doc_id"] for v in versions}) >= 2
    }

    # ── 执行归档 ──
    archived_count = 0
    if args.auto_archive and expired_docs and not args.dry_run:
        for i, (chroma_id, meta) in enumerate(zip(all_data["ids"], metas)):
            if not meta:
                continue
            if meta.get("doc_id") in expired_docs and meta.get("status") != "archived":
                new_meta = dict(meta)
                new_meta["status"] = "archived"
                try:
                    kb._collection.update(ids=[chroma_id], metadatas=[new_meta])
                    archived_count += 1
                except Exception as e:
                    logger.warning("Failed to archive chunk %s: %s", chroma_id, e)

    # ── 生成报告 ──
    lines = []
    lines.append("# 知识库审核报告")
    lines.append(f"")
    lines.append(f"**审核时间**: {datetime.now().isoformat()}")
    lines.append(f"**过期阈值**: {args.max_age_days} 天")
    lines.append(f"**总文档数**: {len(doc_info)}")
    lines.append(f"")
    lines.append(f"## 过期文档 ({len(expired_docs)} 个)")
    lines.append(f"")
    if expired_docs:
        lines.append("| doc_id | title | status | doc_date |")
        lines.append("|---|---|---|---|")
        for doc_id in sorted(expired_docs):
            info = doc_info.get(doc_id, {})
            lines.append(
                f"| {doc_id} | {info.get('title', '')} | {info.get('status', '')} | {info.get('doc_date', '')} |"
            )
    else:
        lines.append("无过期文档。")
    lines.append(f"")
    lines.append(f"## 多版本文档组 ({len(multi_version)} 组)")
    lines.append(f"")
    if multi_version:
        for title, versions in sorted(multi_version.items()):
            lines.append(f"### {title}")
            lines.append("| doc_id | version | doc_date | status |")
            lines.append("|---|---|---|---|")
            for v in versions:
                lines.append(f"| {v['doc_id']} | {v['version']} | {v['doc_date']} | {v['status']} |")
            lines.append("")
    else:
        lines.append("无多版本文档组。")

    if args.auto_archive:
        lines.append(f"")
        action = "[DRY-RUN] Would archive" if args.dry_run else "Archived"
        lines.append(f"**{action}**: {archived_count} chunks from {len(expired_docs)} expired documents.")

    report = "\n".join(lines)

    if args.output:
        with open(args.output, "w", encoding="utf-8") as f:
            f.write(report)
        logger.info("Report written to %s", args.output)
    else:
        print(report)

    return 0


if __name__ == "__main__":
    sys.exit(main())
