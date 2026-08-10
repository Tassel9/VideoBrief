"""
统一文本分块工具（Phase 0.5 — Chunk 策略统一）。

替换 mcp/knowledge_base.py 和 mcp/document_knowledge_base.py 中各自独立的 _chunk_text 实现。

策略:
  1. 按段落（\\n）优先切分
  2. 段落超长时按句子（。！？）切分
  3. 句子仍超长按 chunk_size 硬切
  4. 相邻 chunk 之间保留 chunk_overlap 的重叠区
"""
from __future__ import annotations

from typing import List


def chunk_text(
    text: str,
    chunk_size: int = 600,
    chunk_overlap: int = 60,
) -> List[str]:
    """
    将长文本按语义边界切分为定长 chunk，相邻 chunk 有 overlap。

    Args:
        text: 原始文本
        chunk_size: 每个 chunk 的目标最大字符数
        chunk_overlap: 相邻 chunk 重叠的字符数（0 表示无重叠）

    Returns:
        chunk 列表。空文本返回空列表。
    """
    clean = (text or "").strip()
    if not clean:
        return []
    if len(clean) <= chunk_size:
        return [clean]

    # Step 1: 按段落切分
    paragraphs = _split_by_newline(clean)

    # Step 2: 组装 chunk，带 overlap
    return _assemble_chunks(paragraphs, chunk_size, chunk_overlap)


def _split_by_newline(text: str) -> List[str]:
    """按换行符切分为段落，每个段落内部按句子进一步切分。"""
    raw_paragraphs = text.split("\n")
    result: List[str] = []
    for para in raw_paragraphs:
        para = para.strip()
        if not para:
            continue
        # 段落超长时按句子切分
        if len(para) > 600:
            sentences = _split_by_sentence(para)
            result.extend(sentences)
        else:
            result.append(para)
    return result


_SENTENCE_SEPS = "。！？；!?;"


def _split_by_sentence(text: str) -> List[str]:
    """按句子分隔符切分文本。"""
    sentences: List[str] = []
    current = ""
    for ch in text:
        current += ch
        if ch in _SENTENCE_SEPS:
            if current.strip():
                sentences.append(current.strip())
            current = ""
    if current.strip():
        sentences.append(current.strip())
    return sentences if sentences else [text]


def _assemble_chunks(
    segments: List[str],
    chunk_size: int,
    chunk_overlap: int,
) -> List[str]:
    """将段落列表组装为定长 chunk，相邻 chunk 有 overlap。"""
    if not segments:
        return []

    chunks: List[str] = []
    current = ""
    overlap_buffer = ""

    for seg in segments:
        # 单段超长：硬切
        if len(seg) > chunk_size:
            # 先保存当前 buffer
            if current:
                chunks.append(current)
            # 硬切超长段
            for i in range(0, len(seg), chunk_size - chunk_overlap):
                sub = seg[i:i + chunk_size]
                if sub.strip():
                    chunks.append(sub)
            current = ""
            overlap_buffer = ""
            continue

        # 当前 chunk 加上新段落后超长 → 保存当前，开始新 chunk
        if len(current) + len(seg) + 1 > chunk_size:
            if current:
                chunks.append(current)
                # 保留末尾 overlap_buffer 个字符作为下一个 chunk 的开头
                if chunk_overlap > 0 and len(current) > chunk_overlap:
                    overlap_buffer = current[-chunk_overlap:]
                else:
                    overlap_buffer = ""
            current = overlap_buffer + seg if overlap_buffer else seg
        else:
            sep = "\n" if current else ""
            current = f"{current}{sep}{seg}"

    if current.strip():
        chunks.append(current)

    return chunks
