"""
句子窗口切分器 — Small-to-Big 检索的文本预处理层。

将文档按"段落→句子"两层切分：
  - 父块（parent_chunks）：~500 字段落，用于 LLM 上下文
  - 句子（sentences）：~50-100 字，用于 ChromaDB 向量索引
  - 映射（sentence_to_parent）：{sentence_hash → parent_chunk_hash}

与 core/chunk_utils.py 独立共存，不互相依赖。
"""
from __future__ import annotations

import hashlib
from typing import Dict, List, Tuple

# 默认句子分隔符：中英文句号、问号、感叹号、分号
DEFAULT_SENTENCE_SEPS = "。！？；!?;."
# 英文缩写白名单：这些词后的 "." 不是句子边界
EN_ABBREVIATIONS = frozenset({
    "mr", "mrs", "ms", "dr", "prof", "sr", "jr",
    "vs", "etc", "inc", "ltd", "co", "corp",
    "e.g", "i.e", "a.d", "b.c", "a.m", "p.m",
})


def _is_sentence_boundary(text: str, pos: int) -> bool:
    """判断 pos 位置的标点是否是真正的句子边界（排除英文缩写）。"""
    ch = text[pos]
    if ch not in DEFAULT_SENTENCE_SEPS:
        return False

    # 中文标点永远是边界
    if ch in "。！？；":
        return True

    # 英文标点需要上下文判断
    if ch == '.':
        # 向前找最近的空白/行首
        start = pos - 1
        while start >= 0 and text[start].isalpha():
            start -= 1
        word = text[start + 1:pos].lower()
        if word in EN_ABBREVIATIONS:
            return False
        # 判断后面是空格+大写字母或换行符
        after = text[pos + 1:pos + 3] if pos + 1 < len(text) else ""
        if after and (after[0] in ' \n\r' or (len(after) > 1 and after[0].isupper() and after[1].islower())):
            return True
        return False

    # ! ? ; 视为边界
    return True


def _split_sentences(paragraph: str) -> List[str]:
    """将段落按句子分隔符切分为句子列表。"""
    sentences: List[str] = []
    start = 0
    for i, ch in enumerate(paragraph):
        if _is_sentence_boundary(paragraph, i):
            sent = paragraph[start:i + 1].strip()
            if sent:
                sentences.append(sent)
            start = i + 1
    # 尾部残余文本
    tail = paragraph[start:].strip()
    if tail:
        sentences.append(tail)
    return sentences if sentences else [paragraph]


def _make_hash(text: str, prefix: int = 80) -> str:
    """生成短文本的内容 hash（幂等，不依赖顺序）。"""
    return hashlib.md5(text[:prefix].encode("utf-8")).hexdigest()[:12]


def chunk_to_sentence_windows(
    text: str,
    parent_max_chars: int = 500,
) -> Tuple[List[str], List[str], Dict[str, str]]:
    """
    将文档文本拆为两层结构：句子（用于索引）+ 父块（用于 LLM 上下文）。

    Args:
        text: 原始文档文本
        parent_max_chars: 父块最大字符数。超长段落按句子边界拆分为多个父块（不截断）

    Returns:
        sentences: 句子列表，每个 ~50-100 字，用于写入 ChromaDB 向量索引
        parent_chunks: 父块列表，每个 ≤ parent_max_chars 字，用于 LLM 上下文
        sentence_to_parent: {sentence_hash: parent_chunk_hash} 映射表
    """
    clean = (text or "").strip()
    if not clean:
        return [], [], {}

    # Step 1: 按段落切分
    raw_paragraphs = [p.strip() for p in clean.split("\n") if p.strip()]

    # Step 2: 组装父块
    # - 正常段落：累积直到超过 parent_max_chars，然后开始新父块
    # - 超长段落（单段 > parent_max_chars）：按句子边界拆为多个父块
    parent_chunks: List[str] = []
    current_parent = ""
    for para in raw_paragraphs:
        # 单段落超长 → 按句子拆分为多个父块
        if len(para) > parent_max_chars:
            # 先保存当前累积的父块
            if current_parent:
                parent_chunks.append(current_parent)
                current_parent = ""
            # 将超长段落按句子切分，再按 parent_max_chars 组装
            para_sentences = _split_sentences(para)
            para_current = ""
            for sent in para_sentences:
                if len(para_current) + len(sent) + 1 > parent_max_chars and para_current:
                    parent_chunks.append(para_current)
                    para_current = sent
                else:
                    para_current = sent if not para_current else para_current + sent
            if para_current:
                parent_chunks.append(para_current)
        elif len(current_parent) + len(para) + 1 > parent_max_chars and current_parent:
            parent_chunks.append(current_parent)
            current_parent = para
        else:
            current_parent = para if not current_parent else current_parent + "\n" + para
    if current_parent:
        parent_chunks.append(current_parent)

    # Step 3: 每个父块内按句子切分
    sentences: List[str] = []
    sentence_to_parent: Dict[str, str] = {}

    for parent in parent_chunks:
        parent_hash = _make_hash(parent)
        parent_sentences = _split_sentences(parent)
        for sent in parent_sentences:
            sent_hash = _make_hash(sent)
            sentences.append(sent)
            sentence_to_parent[sent_hash] = parent_hash

    return sentences, parent_chunks, sentence_to_parent
