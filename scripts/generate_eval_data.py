#!/usr/bin/env python3
"""
生成 RAG 检索评测用的预置测试文档，索引到本地 ChromaDB。

用法:
    python scripts/generate_eval_data.py [--chroma-path ./data/chroma_eval]

生成基础测试文档，并可叠加 evaluation/rag_eval_extra_documents.json 中的扩展文档：
  - eval_doc_system: 包含制度编号、规范描述
  - eval_doc_api:     包含字段名、API 文档
  - eval_doc_project: 包含项目计划、风险描述
  - 扩展文档: 退款、门店/城市、冲突/拒答、过期规则、权限、媒体、缓存阈值、订单规则
"""
from __future__ import annotations

import argparse
import json
import logging
import re
import sys
from pathlib import Path

# 确保可以导入项目模块
_SCRIPT_DIR = Path(__file__).resolve().parent
_PROJECT_ROOT = _SCRIPT_DIR.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)


_ENTITY_RE = re.compile(
    r"\b(?:[A-Z]{1,12}(?:-[A-Z]{0,8})?-\d{3,4}(?:-\d{3})?|"
    r"[A-Z]{2,}\d+(?:-\d+)?|"
    r"[A-Z_]{4,}|"
    r"S-(?:BJ|SH)-\d{3}|"
    r"/[A-Za-z0-9_./-]+)\b"
)


def _load_extra_documents() -> list:
    fixture_path = _PROJECT_ROOT / "evaluation" / "rag_eval_extra_documents.json"
    if not fixture_path.exists():
        return []
    with open(fixture_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    docs = data.get("documents", [])
    if not isinstance(docs, list):
        raise ValueError(f"invalid extra RAG eval fixture: {fixture_path}")
    return docs


def _infer_eval_metadata(doc: dict, chunk: str = "") -> dict:
    """Infer deterministic business metadata for eval-only documents."""
    doc_id = str(doc.get("doc_id", ""))
    full_text = f"{doc.get('title', '')}\n{doc.get('content', '')}"
    rule_text = f"{doc.get('title', '')}\n{chunk or doc.get('content', '')}"
    lowered = full_text.lower()
    lowered_rule = rule_text.lower()
    metadata = dict(doc.get("metadata") or {})

    doc_type = "policy"
    if "api" in lowered or "接口" in full_text:
        doc_type = "api_doc"
    elif "项目" in full_text or "里程碑" in full_text:
        doc_type = "project_doc"
    elif "媒体" in full_text or "ocr" in lowered or "asr" in lowered:
        doc_type = "media_policy"
    elif "归档" in full_text or "legacy" in lowered:
        doc_type = "legacy_policy"

    rule_types = []
    mapping = [
        ("refund", ("退款", "rf-", "售后", "核销")),
        ("deposit", ("押金", "dep-")),
        ("promo", ("优惠", "叠加", "member", "newuser", "full200", "券")),
        ("time_window", ("时段", "早餐", "晚餐", "time-")),
        ("city_store", ("城市", "门店", "北京", "上海", "bj-", "sh-", "s-bj", "s-sh")),
        ("channel", ("渠道", "抖音", "pos", "sso", "企业")),
        ("delivery", ("配送", "冷链", "dl-")),
        ("order", ("订单", "ord-", "库存", "支付", "回调", "退款审核")),
        ("access", ("权限", "租户", "隐私", "脱敏", "审计", "acl-", "pii-", "aud-")),
        ("media", ("ocr", "asr", "caption", "图片", "音频", "媒体", "表格")),
        ("cache", ("缓存", "阈值", "切片", "chunk", "score-", "cache-", "rerank-")),
        ("api", ("api", "header", "字段", "/documents/chat", "api_field")),
        ("project", ("项目", "里程碑", "风险", "张三", "李四", "王五", "时间表")),
        ("conflict", ("冲突", "矛盾", "c-007", "conflict-")),
        ("refusal", ("拒答", "信息不足", "缺少上下文", "noctx-")),
    ]
    for rule_type, terms in mapping:
        if any(term in lowered_rule for term in terms):
            rule_types.append(rule_type)

    status = "expired" if any(term in lowered_rule for term in ("过期", "失效", "归档", "legacy", "旧规则")) else "active"
    if "2026" in lowered and status != "expired":
        effective_start = "2026-01-01"
        effective_end = "2026-12-31"
    else:
        effective_start = "2023-01-01"
        effective_end = "2025-12-31" if status == "expired" else ""

    cities = []
    if "北京" in rule_text or "BJ-" in rule_text or "S-BJ" in rule_text:
        cities.append("BJ")
    if "上海" in rule_text or "SH-" in rule_text or "S-SH" in rule_text:
        cities.append("SH")

    channels = []
    if "App" in rule_text or "APP" in rule_text:
        channels.append("app")
    if "POS" in rule_text or "线下" in rule_text:
        channels.append("pos")
    if "抖音" in rule_text:
        channels.append("douyin")
    if "SSO" in rule_text or "企业" in rule_text:
        channels.append("sso")

    entities = list(dict.fromkeys(_ENTITY_RE.findall(rule_text)))
    metadata.update({
        "doc_type": doc_type,
        "rule_type": ",".join(dict.fromkeys(rule_types)),
        "city_code": ",".join(cities),
        "merchant_id": "merchant_eval" if any(rt in rule_types for rt in ("city_store", "channel", "order")) else "",
        "voucher_id": ",".join(e for e in entities if e in {"MEMBER10", "FULL200-20", "NEWUSER50"}),
        "effective_start": effective_start,
        "effective_end": effective_end,
        "status": status,
        "channel": ",".join(dict.fromkeys(channels)),
        "entity": ",".join(entities[:30]),
        "source_doc_id": doc_id,
    })
    return metadata


def build_test_documents() -> list:
    """构建中文测试文档，覆盖制度编号、字段名、业务规则和自然语言描述等场景。"""
    return [
        {
            "doc_id": "eval_doc_system",
            "title": "DocFlow 文档处理规范 v2.0",
            "file_type": "txt",
            "content": (
                "文档摘要规范\n\n"
                "文档摘要应覆盖核心主题、关键结论、重要数据和后续行动。"
                "摘要不应引入原文没有的信息。"
                "对于项目文档，摘要需要说明目标、范围、当前状态、风险和待办事项。"
                "对于制度文档，摘要需要说明适用对象、关键约束和执行流程。\n\n"

                "关键词抽取规范\n\n"
                "关键词抽取需要优先识别文档主题词、业务实体、时间节点、责任人、系统名称和风险术语。"
                "实体可以包括项目名、部门、人员、产品、接口、数据指标和流程节点。"
                "关键词结果应保持简洁，避免输出过多泛化词。\n\n"

                "文档问答引用规范\n\n"
                "文档问答应优先基于检索到的文档片段回答。"
                "如果检索片段无法支持结论，需要明确说明文档信息不足。"
                "回答中应尽量指出依据来自哪个标题或片段，避免编造不存在的规则和数字。\n\n"

                "文档纠错规范\n\n"
                "文档纠错需要识别错别字、语病、重复表达、语义不清、格式不一致和口语化表达。"
                "修改建议应保留原文含义，不应改变业务结论。"
                "对于制度或合同类文本，应避免擅自改写法律含义。\n\n"

                "待办事项抽取规范\n\n"
                "从会议纪要和项目文档中抽取待办事项时，应识别动作、负责人、截止时间和依赖条件。"
                "如果负责人或时间缺失，应在结果中标记为未明确。"
                "待办事项应转换为可执行描述，例如“完成接口联调”而不是“接口问题”。\n\n"

                "文档风险扫描规范\n\n"
                "文档风险扫描适用于制度、流程、项目计划和合同草案。"
                "常见风险包括责任边界不清、截止时间缺失、验收标准不明确、数据口径不一致和异常处理缺失。"
                "风险结论应给出依据和建议处理方式。\n\n"

                "制度 ZD-2024-003：文档处理质量管理办法\n\n"
                "第一条 适用范围：本办法适用于 DocFlow 系统中所有上传的技术文档、制度文件和合同草案。"
                "第二条 质量要求：文档处理结果需满足召回率不低于 80%，准确率不低于 90%。"
                "第三条 审核流程：所有文档处理结果需经系统自动质检后，由人工复核确认方可归档。"
            ),
        },
        {
            "doc_id": "eval_doc_api",
            "title": "DocFlow API 接口文档",
            "file_type": "txt",
            "content": (
                "API 认证配置\n\n"
                "所有 API 请求需要在 Header 中携带 API_KEY_HEADER 字段。"
                "格式：Authorization: Bearer <your_api_key>。"
                "开发环境可使用 DEEPSEEK_API_KEY 作为默认凭证。\n\n"

                "字段说明\n\n"
                "api_field_name: 接口字段名称，用于标识请求参数中的字段名。"
                "api_field_type: 字段类型，支持 string、integer、float、boolean、array、object。"
                "api_field_required: 是否必填，true 或 false。\n\n"

                "接口列表\n\n"
                "POST /documents/chat — 文档对话接口。接收 query 参数，返回 AI 生成的回答和 sources 证据列表。"
                "请求体包含 user_id、conv_id、doc_id、message 字段。"
                "响应包含 answer、sources、tool_traces 三个主要部分。\n\n"

                "错误码说明\n\n"
                "400: 请求参数错误 — api_field_name 缺少或类型不匹配。"
                "401: 认证失败 — API_KEY_HEADER 缺失或无效。"
                "500: 服务器内部错误 — 请联系管理员。"
            ),
        },
        {
            "doc_id": "eval_doc_project",
            "title": "DocFlow v2.1 项目计划",
            "file_type": "txt",
            "content": (
                "# 项目时间表\n\n"
                "Phase 1（2026-Q1）：完成 RAG 检索基础闭环，包括文档上传、切片、向量化和语义检索。\n"
                "Phase 2（2026-Q2）：引入多模态支持，实现音频 ASR 转写和图片 OCR 抽取。\n"
                "Phase 3（2026-Q3）：Agentic RAG 增强，增加源验证、冲突检测和知识缺口感知。\n"
                "里程碑 M1：2026-03-31 RAG 检索 Recall@3 达到 0.85。\n"
                "里程碑 M2：2026-06-30 多模态端到端演示闭环完成。\n\n"

                "# 风险登记\n\n"
                "风险 R1：制度编号（如 ZD-2024-003）在纯向量检索中召回率低。"
                "应对方案：引入 BM25 关键词索引，与向量检索做 RRF 融合。"
                "风险 R2：中文 all-MiniLM-L6-v2 Embedding 模型对中文语义理解不足。"
                "应对方案：切换到 bge-large-zh-v1.5。"
                "风险 R3：当前 chunk 策略无 overlap，chunk 边界语义断裂。"
                "应对方案：统一 chunk 策略，增加 chunk_overlap=60。\n\n"

                "# 团队分工\n\n"
                "张三：RAG 检索引擎负责人，负责 BM25 索引和混合检索。"
                "李四：Embedding 模型评估和切换。"
                "王五：评测框架和基线建立。"
            ),
        },
    ] + _load_extra_documents()


def generate(chroma_path: str = "./data/chroma_eval") -> None:
    """生成测试文档并索引到本地 ChromaDB。"""
    import chromadb
    from mcp.knowledge_base import KnowledgeBase

    docs = build_test_documents()

    # 使用独立的 ChromaDB 路径，不污染生产数据
    client = chromadb.PersistentClient(
        path=chroma_path,
        settings=chromadb.Settings(anonymized_telemetry=False),
    )
    try:
        client.delete_collection(name="eval_documents")
        logger.info("已删除旧评测 collection")
    except Exception:
        pass
    collection = client.get_or_create_collection(
        name="eval_documents",
        metadata={"description": "DocFlow RAG eval test documents"},
    )

    # 分块并索引
    from core.chunk_utils import chunk_text

    total_chunks = 0
    for doc in docs:
        chunks = chunk_text(doc["content"], chunk_size=600, chunk_overlap=60)
        ids, documents, metadatas = [], [], []
        for i, chunk in enumerate(chunks):
            import hashlib
            chunk_id = hashlib.md5(f"{doc['doc_id']}_{i}".encode()).hexdigest()
            ids.append(f"eval_{chunk_id}")
            documents.append(chunk)
            inferred_metadata = _infer_eval_metadata(doc, chunk)
            metadatas.append({
                "doc_id": doc["doc_id"],
                "title": doc["title"],
                "file_type": doc["file_type"],
                "chunk_index": i,
                "total_chunks": len(chunks),
                **inferred_metadata,
            })
        if ids:
            collection.add(ids=ids, documents=documents, metadatas=metadatas)
            total_chunks += len(ids)
            logger.info(f"已索引 {doc['doc_id']}: {len(ids)} chunks")

    # 保存 metadata 供评测脚本使用
    meta_path = Path(chroma_path) / "eval_metadata.json"
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump({
            "docs": [
                {"doc_id": d["doc_id"], "title": d["title"], "metadata": _infer_eval_metadata(d)}
                for d in docs
            ],
            "collection_name": "eval_documents",
            "total_chunks": total_chunks,
        }, f, ensure_ascii=False, indent=2)

    logger.info(f"评测数据生成完成: {len(docs)} 篇文档, {total_chunks} chunks → {chroma_path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="生成 RAG 评测测试数据")
    parser.add_argument("--chroma-path", default="./data/chroma_eval",
                        help="ChromaDB 持久化路径（默认 ./data/chroma_eval）")
    args = parser.parse_args()
    generate(chroma_path=args.chroma_path)
