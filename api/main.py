"""
DocFlow 智能文档处理助手 — FastAPI 入口

启动时打印 DocFlow 启动横幅。
所有核心组件在 lifespan 中初始化，通过环境变量配置。
"""
import asyncio
import inspect
import ipaddress
import json
import logging
import os
import pathlib
from pathlib import Path

# Phase 0 (R-SC01): 项目根目录（api/main.py 位于 api/ 子目录下）
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
import sys
import time
import uuid
from collections import defaultdict
from contextlib import asynccontextmanager
from typing import Any, AsyncGenerator, Dict, List, Optional, Sequence
from urllib.parse import urlparse

# 将项目根目录加入 sys.path，确保无论从哪里执行都能找到 agents/core/memory 等模块
# 这一行必须在所有项目内部 import 之前执行
_ROOT = str(pathlib.Path(__file__).parent.parent.resolve())
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import uvicorn
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Form, HTTPException, Request as FastAPIRequest, Response, UploadFile, File
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, Field, field_validator

from core.document_text_extractor import SUPPORTED_DOCUMENT_FILE_TYPES
from core.desktop_config import is_desktop_mode, apply_desktop_defaults
from core.relational_db import relational_hint_path
from core.security import (
    Principal,
    bind_principal_user_and_permission,
    cors_origins_from_env,
    docs_url_from_env,
    validate_auth_configuration,
    require_admin,
    require_user,
)
from core.version import DOCFLOW_NAME, DOCFLOW_TITLE, DOCFLOW_VERSION

load_dotenv()

logging.basicConfig(
    level=getattr(logging, os.getenv("LOG_LEVEL", "INFO")),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

BANNER = f"\n=== {DOCFLOW_NAME} v{DOCFLOW_VERSION} | 智能文档处理助手 ===\n"

# ── 全局组件（lifespan 中初始化）─────────────────────────────────────────────
_orchestrator = None
_memory       = None
_tool_manager = None
_monitor      = None
_evaluator    = None
_document_store = None
_document_worker = None
_document_kb = None
_document_skill_service = None
_document_worker_start_lock = asyncio.Lock()
_document_worker_retry_after = 0.0
_document_worker_last_error = None
_agent_memory = None
_archive_queue = None
_multimodal_extractor = None
_media_store = None
_object_store = None
_media_task_coordinator = None
_video_task_queue = None
_video_worker = None
_model_registry = None      # Phase A: 多模型注册表（R-MOD-01）
_auto_router = None         # Phase D-1: 自动模式路由器
_permission_gate = None     # DG/ATF: 文件工具权限审批门
_channel_gateway = None     # OpenClaw Phase 1: Gateway/Channel 入口
_task_manager = None        # OpenClaw Phase 3: 持久任务系统
_background_runner = None   # OpenClaw Phase 3: 后台执行器
_workspace_manager = None   # OpenClaw Phase 4: Agent Workspace 隔离
_scheduler = None           # OpenClaw Phase 6: 主动调度
_task_manager = None        # OpenClaw Phase 3: 持久任务系统
_background_runner = None   # OpenClaw Phase 3: 后台执行器
_workspace_manager = None   # OpenClaw Phase 4: Agent Workspace 隔离
_scheduler = None           # OpenClaw Phase 6: 主动调度
_feishu_ws_client = None   # OpenClaw Phase 5: 飞书长连接 WS 客户端
_input_guard = None        # Guardrail L1: 输入内容安全过滤
_pii_sanitizer = None      # R-DP01: 输入 PII 检测与脱敏（在 InputGuard 之前）
_output_guard = None       # Guardrail L3: 输出内容安全过滤（PII + Moderation + Consistency）
# R-DRS01~07: 领域风险内容安全体系
_domain_risk_classifier = None     # Phase 1: 领域风险分类器
_output_control_strategy = None    # Phase 2: 分级输出控制策略
_disclaimer_registry = None        # Phase 3: 定制化免责声明
_source_attribution = None         # Phase 4: 来源标注
_degradation_pipeline = None       # Phase 5: 渐进降级
_professional_resource_library = None  # Phase 5: 专业资源库
_user_confirmation_manager = None  # Phase 6: 用户确认
_hitl_resume_worker = None          # Durable HITL resume worker
_hitl_outbox_worker = None          # Durable HITL event/notification dispatcher
_rate_limit_buckets = defaultdict(list)


def _llm_cfg() -> Dict[str, Any]:
    """从 ModelRegistry 获取默认模型配置。
    
    向后兼容：返回格式与旧版 _llm_cfg() 完全一致。
    如果 ModelRegistry 未初始化，回退到直接读环境变量。
    """
    if _model_registry is not None:
        default = _model_registry.get_default()
        return {
            "api_key": default.api_key,
            "key_source": f"{default.provider.upper()}_API_KEY",
            "model": default.model_id,
            "base_url": default.base_url,
            "provider": default.provider,
            "api_type": getattr(default, "api_type", "openai"),
        }

    # 旧版回退逻辑（ModelRegistry 未初始化时）
    key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    key_source = "DEEPSEEK_API_KEY"

    if not key:
        openai_base_url = os.getenv("OPENAI_BASE_URL", "").strip()
        if "deepseek" in openai_base_url.lower():
            key = os.getenv("OPENAI_API_KEY", "").strip()
            key_source = "OPENAI_API_KEY"

    if not key:
        anthropic_key = os.getenv("ANTHROPIC_API_KEY", "").strip()
        if anthropic_key:
            key = anthropic_key
            key_source = "ANTHROPIC_API_KEY"
            logger.warning(
                "Using legacy ANTHROPIC_API_KEY for DeepSeek. "
                "Please rename it to DEEPSEEK_API_KEY in .env."
            )

    if not key:
        raise RuntimeError("未设置 DEEPSEEK_API_KEY")

    return {
        "api_key": key,
        "key_source": key_source,
        "model": os.getenv("DEEPSEEK_MODEL", os.getenv("LLM_MODEL", "deepseek-v4-flash")),
        "base_url": os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com").strip(),
        "provider": "deepseek",
    }


def _document_worker_retry_interval_s() -> float:
    try:
        return max(1.0, float(os.getenv("DOCFLOW_WORKER_RETRY_INTERVAL_S", "5")))
    except ValueError:
        return 5.0


def _create_document_worker() -> Any:
    if _document_store is None or _document_kb is None or _document_skill_service is None:
        raise RuntimeError("document dependencies are not initialized")
    if is_desktop_mode():
        from workers.desktop_worker import DesktopDocumentWorker
        return DesktopDocumentWorker(
            store=_document_store,
            knowledge_base=_document_kb,
            skill_service=_document_skill_service,
        )
    from workers.document_worker import DocumentWorker

    return DocumentWorker(
        redis_url=os.getenv("REDIS_URL", "redis://redis:6379/0"),
        store=_document_store,
        knowledge_base=_document_kb,
        skill_service=_document_skill_service,
        ocr_adapter=getattr(_multimodal_extractor, "ocr_adapter", None),
    )


async def _close_document_worker(worker: Any) -> None:
    try:
        await worker.stop()
    except Exception as ex:
        logger.debug("Document worker cleanup after failed start ignored: %s", ex)


async def _ensure_document_worker(*, force: bool = False) -> bool:
    """Start or recover the document worker (Redis or desktop mode)."""
    global _document_worker, _document_worker_retry_after, _document_worker_last_error

    if _document_worker is not None:
        return True

    now = time.monotonic()
    if not force and now < _document_worker_retry_after:
        return False

    async with _document_worker_start_lock:
        if _document_worker is not None:
            return True
        now = time.monotonic()
        if not force and now < _document_worker_retry_after:
            return False

        worker = None
        try:
            worker = _create_document_worker()
            await worker.start()
        except Exception as ex:
            _document_worker = None
            _document_worker_last_error = str(ex)
            _document_worker_retry_after = time.monotonic() + _document_worker_retry_interval_s()
            if worker is not None:
                await _close_document_worker(worker)
            logger.warning(
                "Document worker unavailable; document ingestion is paused and will retry: %s",
                ex,
            )
            return False

        _document_worker = worker
        _document_worker_last_error = None
        _document_worker_retry_after = 0.0
        logger.info("Document worker is available")
        return True


def _document_worker_unavailable_detail() -> str:
    if _document_worker_last_error:
        return f"文档异步处理服务未就绪，请稍后重试。最近错误：{_document_worker_last_error}"
    return "文档异步处理服务未就绪，请稍后重试。"


def _principal_for_direct_call(req: Any, principal: Any) -> Principal:
    if isinstance(principal, Principal):
        return principal
    if hasattr(principal, "user_id") and hasattr(principal, "tenant_id"):
        return principal
    return Principal(
        user_id=str(getattr(req, "user_id", "anonymous") or "anonymous"),
        tenant_id=str(getattr(req, "tenant_id", "default") or "default"),
        roles=("user",),
        auth_source="direct-call",
    )


def _clean_scope(value: Optional[str], default: str = "") -> str:
    return (value or default).strip() or default


def _require_session_conv_id(conv_id: Optional[str]) -> str:
    clean = _clean_scope(conv_id)
    if not clean:
        raise HTTPException(400, "conv_id is required for document or media uploads")
    return clean


def _assert_document_access(
    doc_id: Optional[str],
    *,
    user_id: str,
    tenant_id: str = "default",
    conv_id: Optional[str] = None,
    require_session_link: bool = False,
    allow_legacy: bool = False,
) -> None:
    clean_doc_id = _clean_scope(doc_id)
    if not clean_doc_id:
        return

    # R-MACI06: 严格模式下强制 session link
    strict_session = os.getenv("REQUIRE_SESSION_LINK_STRICT", "0").lower() in ("1", "true", "yes")
    if strict_session and not _clean_scope(conv_id):
        raise HTTPException(403, "严格会话模式：需要当前会话关联才能访问文档")

    if _document_store is None:
        raise HTTPException(503, "文档服务未初始化")
    checker = getattr(_document_store, "has_document_access", None)
    if not callable(checker):
        return
    allowed = checker(
        clean_doc_id,
        user_id=_clean_scope(user_id, "anonymous"),
        tenant_id=_clean_scope(tenant_id, "default"),
        conv_id=_clean_scope(conv_id),
        allow_legacy=allow_legacy,
        require_session_link=require_session_link or strict_session,
    )
    if not allowed:
        raise HTTPException(403, "文档不属于当前会话或无权访问")


def _assert_media_access(
    asset: Dict[str, Any],
    *,
    principal: Principal,
    conv_id: Optional[str] = None,
) -> None:
    clean_conv_id = _clean_scope(conv_id)
    checker = getattr(_media_store, "has_media_access", None) if _media_store is not None else None
    if callable(checker):
        allowed = checker(
            str(asset.get("media_id") or ""),
            user_id=str(principal.user_id),
            tenant_id=str(principal.tenant_id),
            conv_id=clean_conv_id,
            require_session_link=bool(clean_conv_id),
        )
        if not allowed:
            raise HTTPException(403, "媒体文件不属于当前会话或无权访问")
        return
    if str(asset.get("user_id") or "") != str(principal.user_id):
        raise HTTPException(403, "媒体文件不属于当前用户")
    if str(asset.get("tenant_id") or "default") != str(principal.tenant_id):
        raise HTTPException(403, "媒体文件不属于当前租户")


def _document_tool_context(
    *,
    request_id: str = "",
    user_id: str,
    tenant_id: str = "default",
    conv_id: str = "",
    doc_id: Optional[str] = None,
    permission_level: str = "default",
    web_search_enabled: bool = False,
) -> Dict[str, Any]:
    clean_user_id = _clean_scope(user_id, "anonymous")
    clean_tenant_id = _clean_scope(tenant_id, "default")
    clean_conv_id = _clean_scope(conv_id)
    context = {
        "request_id": request_id,
        "user_id": clean_user_id,
        "tenant_id": clean_tenant_id,
        "conv_id": clean_conv_id,
        "doc_id": _clean_scope(doc_id) or None,
        "permission_level": permission_level,
        "web_search_enabled": bool(web_search_enabled),
    }
    if clean_conv_id:
        if _document_store is not None:
            list_doc_ids = getattr(_document_store, "list_session_document_ids", None)
            if callable(list_doc_ids):
                try:
                    context["session_doc_ids"] = list_doc_ids(
                        user_id=clean_user_id,
                        tenant_id=clean_tenant_id,
                        conv_id=clean_conv_id,
                    )
                except Exception:
                    logger.warning("Failed to load session document links", exc_info=True)
        if _media_store is not None:
            list_media_ids = getattr(_media_store, "list_session_media_ids", None)
            if callable(list_media_ids):
                try:
                    context["session_media_ids"] = list_media_ids(
                        user_id=clean_user_id,
                        tenant_id=clean_tenant_id,
                        conv_id=clean_conv_id,
                    )
                except Exception:
                    logger.warning("Failed to load session media links", exc_info=True)
    return context


async def _get_memory_context(
    memory: Any,
    *,
    user_id: str,
    conv_id: str,
    query: str = "",
    doc_id: Optional[str] = None,
    tenant_id: str = "default",
    allowed_doc_ids: Optional[List[str]] = None,
) -> Any:
    try:
        return await memory.get_context(
            user_id,
            conv_id,
            query=query,
            doc_id=doc_id,
            tenant_id=tenant_id,
            allowed_doc_ids=allowed_doc_ids,
        )
    except TypeError:
        try:
            return await memory.get_context(user_id, conv_id, query=query, doc_id=doc_id)
        except TypeError:
            return await memory.get_context(user_id, conv_id, query=query)


async def _add_memory_message(
    memory: Any,
    user_id: str,
    conv_id: str,
    role: Any,
    content: str,
    *,
    metadata: Optional[Dict[str, Any]] = None,
    tenant_id: str = "default",
) -> None:
    scoped_metadata = dict(metadata or {})
    scoped_metadata["tenant_id"] = str(tenant_id or "default")
    try:
        await memory.add_message(user_id, conv_id, role, content, metadata=scoped_metadata)
    except TypeError:
        await memory.add_message(user_id, conv_id, role, content)


async def _update_memory_profile(
    memory: Any,
    user_id: str,
    conv_id: str,
    *,
    tenant_id: str = "default",
) -> None:
    try:
        await memory.update_profile(user_id, conv_id, tenant_id=tenant_id)
    except TypeError as ex:
        if "tenant_id" not in str(ex):
            raise
        await memory.update_profile(user_id, conv_id)


async def _enqueue_memory_archive(
    queue: Any,
    user_id: str,
    conv_id: str,
    doc_id: str = "",
    *,
    tenant_id: str = "default",
) -> None:
    try:
        await queue.enqueue(
            user_id, conv_id, doc_id, tenant_id=tenant_id
        )
    except TypeError as ex:
        if "tenant_id" not in str(ex):
            raise
        await queue.enqueue(user_id, conv_id, doc_id)


def _apply_model_selection(
    orch_req: Any,
    *,
    model: Optional[str] = None,
    auto_mode: bool = True,
    auto_policy: Optional[str] = None,
) -> None:
    setattr(orch_req, "allow_model_fallback", bool(auto_mode))
    if getattr(orch_req, "route_trace", None) is not None:
        orch_req.route_trace["model_auto"] = bool(auto_mode)
        if not auto_mode and model:
            orch_req.route_trace["model_requested"] = model
    if _model_registry is None:
        return
    if auto_mode and _auto_router is not None:
        try:
            decision = _auto_router.select(
                orch_req,
                _model_registry.list_all(),
                policy=auto_policy,
            )
            model_name = decision.model_name
            orch_req.route_trace["model_route"] = decision.to_public_dict()
        except Exception as ex:
            logger.warning("AutoRouter 决策失败，降级到默认模型: %s", ex)
            model_name = _model_registry.get_default().name
            orch_req.route_trace["model_route"] = {
                "model_name": model_name,
                "fallback_chain": [],
                "reason_codes": ["auto_router:error", "fallback:default"],
                "policy": auto_policy or os.getenv("AUTO_ROUTE_POLICY", "balanced"),
                "error": str(ex),
            }
    elif auto_mode:
        model_name = _model_registry.get_default().name
    else:
        model_name = model or _model_registry.get_default().name

    model_cfg = _model_registry.get(model_name)
    if model_cfg is None:
        logger.warning("模型 %s 不存在，降级到默认模型", model_name)
        model_cfg = _model_registry.get_default()
        model_name = model_cfg.name

    orch_req.model = model_name
    orch_req.model_config = model_cfg


def _should_use_execution_router(use_router: Optional[bool] = None) -> bool:
    if use_router is not None:
        return bool(use_router) and _orchestrator is not None and hasattr(_orchestrator, "run_with_router")
    return bool(
        _orchestrator is not None
        and hasattr(_orchestrator, "run_with_router")
        and getattr(_orchestrator, "_router_enabled", False)
    )


def _clean_context_files(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            raw_items = json.loads(text)
        except json.JSONDecodeError:
            raw_items = [item.strip() for item in text.replace(",", "\n").splitlines()]
    else:
        raw_items = value
    if not isinstance(raw_items, list):
        return []

    files: List[str] = []
    for item in raw_items:
        path = str(item or "").strip()
        if not path or len(path) > 1000 or path in files:
            continue
        files.append(path)
        if len(files) >= 20:
            break
    return files


def _ide_context_prompt(repo_root: Optional[str], context_files: List[str]) -> str:
    lines: List[str] = []
    if repo_root:
        lines.append(f"repo_root: {repo_root}")
    if context_files:
        lines.append("context_files:")
        lines.extend(f"- {path}" for path in context_files)
    if not lines:
        return ""
    return "[IDE context]\n" + "\n".join(lines)


def _evidence_chunks_from_items(items: List[Dict[str, Any]], limit: int = 12) -> List[str]:
    chunks: List[str] = []
    for item in items[:limit]:
        content = (
            item.get("content")
            or item.get("chunk_text")
            or item.get("text")
            or item.get("content_preview")
            or item.get("preview")
        )
        if not content:
            continue
        source = item.get("title") or item.get("doc_name") or item.get("filename") or item.get("doc_id") or "document"
        location_parts = []
        if item.get("page") is not None:
            location_parts.append(f"page={item.get('page')}")
        if item.get("chunk") is not None:
            location_parts.append(f"chunk={item.get('chunk')}")
        if item.get("timecode"):
            location_parts.append(f"time={item.get('timecode')}")
        locator = item.get("locator") if isinstance(item.get("locator"), dict) else {}
        if locator.get("page_number") is not None:
            location_parts.append(f"page={locator.get('page_number')}")
        if locator.get("sheet_name"):
            location_parts.append(f"sheet={locator.get('sheet_name')}")
        if locator.get("cell_range"):
            location_parts.append(f"cells={locator.get('cell_range')}")
        if locator.get("block_id"):
            location_parts.append(f"block={locator.get('block_id')}")
        if locator.get("document_scope_id"):
            location_parts.append(f"document_scope={locator.get('document_scope_id')}")
        if locator.get("structure_scope_id"):
            location_parts.append(f"structure_scope={locator.get('structure_scope_id')}")
        location = f" ({', '.join(location_parts)})" if location_parts else ""
        chunks.append(f"{source}{location}\n{content}")
    return chunks


def _inject_document_evidence_context(
    context: str,
    evidence_chunks: List[str],
    *,
    require_evidence: bool = False,
) -> str:
    if not evidence_chunks:
        if require_evidence:
            instruction = (
                "[Authoritative document evidence]\n"
                "No relevant document evidence was retrieved. Do not answer from prior knowledge "
                "or guess. State explicitly that the document evidence is insufficient."
            )
            return "\n\n".join(part for part in (context, instruction) if part)
        return context
    evidence = "\n\n".join(
        f"[Document evidence {index}]\n{chunk}"
        for index, chunk in enumerate(evidence_chunks, start=1)
    )
    instruction = (
        "[Authoritative document evidence]\n"
        "Answer the user's document question from the evidence below. "
        "If the evidence is insufficient or conflicting, say so explicitly.\n"
        f"{evidence}\n\n"
        "[Final answer contract]\n"
        "For a simple fact question, output only the requested value or conclusion, optionally followed by one short evidence sentence. "
        "Do not mention unrelated retrieved fields, status, validity, risk, naming conventions, advice, follow-up offers, or retrieval internals. "
        "Rows, paragraphs, chunks, and blocks are storage boundaries. Unique key-value fields in the same document scope form one document fact set and may be combined even when they are in different rows or blocks. "
        "For a relationship question, name both endpoint values (for example, '质量管理部负责华东区域'); do not replace an endpoint value with a generic field label such as '责任部门'. "
        "For a multi-condition or list question, cover every requested category and preserve identifiers, qualification levels, numeric thresholds, and exception scopes exactly as written; do not generalize them away. "
        "If the user asks for one unique value but the evidence contains different component values, begin with an explicit refusal such as '无法确定唯一状态：正文状态为生效，附录状态为暂停，两者冲突。' Do not merely say that two values exist. "
        "If all requested fields are present and there is no explicit conflict, answer directly; do not refuse merely because the fields are separated."
        " For video evidence, cite the supporting interval as [MM:SS-MM:SS] or [HH:MM:SS-HH:MM:SS] and do not cite a time range absent from the retrieved evidence."
    )
    return "\n\n".join(part for part in (context, instruction) if part)


def _rag_evidence_required(doc_id: Optional[str]) -> bool:
    return bool(doc_id) and os.getenv(
        "RAG_ONLINE_ALIGNMENT_MODE", "disabled"
    ).strip().lower() == "enforce"


def _has_grounding_evidence(evidence_items: List[Dict[str, Any]], result: Any) -> bool:
    if evidence_items:
        return True
    for trace in list(getattr(result, "react_traces", None) or []):
        if not bool(getattr(trace, "success", False)):
            continue
        tool_name = str(getattr(trace, "tool_name", "") or "")
        data = getattr(trace, "result_data", None)
        if tool_name == "doc_table_query" and isinstance(data, dict) and data.get("matched"):
            return True
        if tool_name in {"doc_search", "knowledge_search"} and _count_result_items(data) > 0:
            return True
    return False


def _apply_no_evidence_refusal(
    response_text: str,
    *,
    doc_id: Optional[str],
    evidence_items: List[Dict[str, Any]],
    result: Any,
) -> tuple[str, bool]:
    if not _rag_evidence_required(doc_id) or _has_grounding_evidence(evidence_items, result):
        return response_text, False
    return (
        "当前文档未检索到足够相关的证据，无法可靠回答该问题。"
        "请补充更具体的工作表/单元格范围、关键词或相关文档内容。",
        True,
    )


def _apply_conflict_answerability_guard(
    response_text: str,
    *,
    answerability: str,
    query: str,
) -> tuple[str, bool]:
    """Prevent a unique-value answer from bypassing an explicit evidence conflict."""
    normalized_query = str(query or "").lower()
    asks_for_unique_value = any(
        marker in normalized_query
        for marker in ("唯一", "单一", "unique", "single")
    )
    if answerability != "conflict" or not asks_for_unique_value:
        return response_text, False
    normalized_answer = str(response_text or "").lower()
    refusal_markers = (
        "无法确定",
        "无法确认",
        "不能确定",
        "不能确认",
        "不得推断",
        "不存在唯一",
        "不存在单一",
        "没有唯一",
        "没有单一",
        "存在两个状态",
        "存在多个状态",
        "cannot determine",
        "no unique",
    )
    if any(marker in normalized_answer for marker in refusal_markers):
        return response_text, False
    return (
        "无法确定唯一状态：检索证据明确显示存在状态冲突或不得据此推断唯一状态。",
        True,
    )


def _apply_video_evidence_guard(
    response_text: str,
    evidence_items: Sequence[Dict[str, Any]],
) -> tuple[str, Dict[str, Any]]:
    from core.video_evidence import VideoEvidenceValidator
    from core.video_context import format_timestamp

    validation = VideoEvidenceValidator().validate(response_text, evidence_items)
    report = validation.to_dict()
    if not validation.applies or validation.valid or not validation.available_ranges:
        return response_text, report
    ranges = validation.available_ranges[:4]
    labels = [f"[{format_timestamp(item.start_ms)}-{format_timestamp(item.end_ms)}]" for item in ranges]
    appendix = "证据时间线：" + "、".join(labels)
    if appendix in response_text:
        return response_text, report
    return f"{response_text.rstrip()}\n\n{appendix}", report


def _layered_video_context_items(media_ids: Sequence[str], query: str) -> List[Dict[str, Any]]:
    if _media_store is None:
        return []
    from core.video_context import LongVideoContextSelector, VideoContext

    selector = LongVideoContextSelector(
        recent_window_ms=int(os.getenv("VIDEO_RECENT_CONTEXT_MINUTES", "5")) * 60_000,
        recent_limit=int(os.getenv("VIDEO_RECENT_CONTEXT_SEGMENTS", "4")),
        recall_limit=int(os.getenv("VIDEO_RECALL_CONTEXT_SEGMENTS", "6")),
        total_limit=int(os.getenv("VIDEO_TOTAL_CONTEXT_SEGMENTS", "10")),
    )
    items: List[Dict[str, Any]] = []
    for media_id in list(media_ids)[: int(os.getenv("VIDEO_CONTEXT_MAX_MEDIA", "2"))]:
        row = _media_store.get_latest_video_context(str(media_id))
        payload = row.get("context") if isinstance(row, dict) else None
        if not isinstance(payload, dict):
            continue
        try:
            context = VideoContext.from_dict(payload)
            selected = selector.select(context, query)
        except (TypeError, ValueError):
            logger.warning("Invalid persisted VideoContext media_id=%s", media_id, exc_info=True)
            continue
        asset = _media_store.get_media_asset(str(media_id)) or {}
        items.append({
            "source_type": "media_extraction",
            "media_id": str(media_id),
            "extraction_id": str(row.get("extraction_id") or ""),
            "modality": "video",
            "filename": str(asset.get("filename") or context.source),
            "pipeline": "video_context_layered",
            "provider": "summary_recent_semantic",
            "context_layer": "summary_recent_semantic",
            "timecode": "layered",
            "title": str(asset.get("filename") or context.source),
            "content": selected.to_prompt_text()[: int(os.getenv("VIDEO_LAYERED_CONTEXT_MAX_CHARS", "8000"))],
            "metadata": {
                "media_id": str(media_id),
                "extraction_id": str(row.get("extraction_id") or ""),
                "modality": "video",
                "filename": str(asset.get("filename") or context.source),
                "pipeline": "video_context_layered",
                "provider": "summary_recent_semantic",
                "context_layer": "summary_recent_semantic",
                "selection_trace": json.dumps(selected.trace, ensure_ascii=False, default=str),
            },
        })
    return items


async def _preload_document_evidence(
    *,
    query: str,
    top_k: int,
    candidate_k: Optional[int] = None,
    doc_id: Optional[str],
    user_id: str,
    tenant_id: str,
    conv_id: str,
    request_id: str,
) -> tuple[Any, List[Dict[str, Any]]]:
    """Load document-scoped evidence through the real doc_search service boundary."""
    call = getattr(_tool_manager, "call", None)
    if not callable(call):
        return None, []

    from agents.react_executor import ReActExecutionResult, ToolTrace

    context = _document_tool_context(
        request_id=request_id,
        user_id=user_id,
        tenant_id=tenant_id,
        conv_id=conv_id,
        doc_id=doc_id,
    )
    context["route_trace"] = {}
    if not doc_id and not context.get("session_doc_ids") and not context.get("session_media_ids"):
        return None, []
    params = {
        "query": query,
        "top_k": max(int(top_k or 4), 1),
        "retrieval_mode": "hybrid",
    }
    if candidate_k:
        params["candidate_k"] = max(int(candidate_k), params["top_k"])
    if doc_id:
        params["doc_id"] = doc_id
    started = time.monotonic()
    try:
        result = await call(
            "doc_search",
            params,
            context=context,
            use_cache=os.getenv("DOCFLOW_EVALUATION_MODE", "").lower() not in {"1", "true", "yes"},
        )
        success = bool(getattr(result, "success", False))
        data = getattr(result, "data", None)
        error = getattr(result, "error", None)
    except Exception as exc:
        logger.warning("document evidence preload failed", exc_info=True)
        success, data, error = False, [], str(exc)

    layered_items = _layered_video_context_items(context.get("session_media_ids") or [], query)
    if layered_items:
        if isinstance(data, list):
            data = [*data, *layered_items]
        elif isinstance(data, dict) and isinstance(data.get("results"), list):
            data = {**data, "results": [*data["results"], *layered_items]}
        else:
            data = layered_items
        success = True

    trace = ToolTrace(
        id=f"doc_search_{uuid.uuid4().hex[:12]}",
        request_id=request_id,
        user_id=user_id,
        conv_id=conv_id,
        step_index=0,
        tool_name="doc_search",
        decision_reason="document-scoped evidence preload",
        params=params,
        success=success,
        observation="document evidence loaded" if success else "document evidence unavailable",
        result_data=data,
        doc_id=doc_id,
        error=str(error or "") or None,
        latency_ms=(time.monotonic() - started) * 1000,
        cached=bool(getattr(result, "cached", False)) if "result" in locals() else False,
        reranked=bool(getattr(result, "reranked", False)) if "result" in locals() else False,
    )
    execution = ReActExecutionResult(request_id=request_id, traces=[trace])
    setattr(
        execution,
        "retrieval_trace",
        dict((context.get("route_trace") or {}).get("rag_retrieval") or {}),
    )
    evidence_items = execution.evidence_items(
        limit=max(int(top_k or 4), 1) + len(layered_items)
    )
    layered_by_media = {
        str(item.get("media_id") or ""): item
        for item in layered_items
        if str(item.get("media_id") or "")
    }
    for evidence in evidence_items:
        layered = layered_by_media.get(str(evidence.get("media_id") or ""))
        if layered and evidence.get("pipeline") == "video_context_layered":
            evidence["content_preview"] = str(layered.get("content") or "")
            evidence["context_layer"] = "summary_recent_semantic"
    return execution, evidence_items


def _supported_call_kwargs(fn: Any, kwargs: Dict[str, Any]) -> Dict[str, Any]:
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return kwargs
    if any(param.kind == inspect.Parameter.VAR_KEYWORD for param in params.values()):
        return kwargs
    return {key: value for key, value in kwargs.items() if key in params}


async def _run_orchestrator_request(
    orch_req: Any,
    *,
    use_router: bool = False,
    evidence_chunks: Optional[List[str]] = None,
    cancel_event: Optional[asyncio.Event] = None,
    on_thought_delta: Any = None,
    on_answer_delta: Any = None,
) -> Any:
    if _orchestrator is None:
        raise RuntimeError("orchestrator is not initialized")
    if use_router and hasattr(_orchestrator, "run_with_router"):
        fn = _orchestrator.run_with_router
        kwargs = {
            "evidence_chunks": evidence_chunks,
            "on_thought_delta": on_thought_delta,
            "on_answer_delta": on_answer_delta,
        }
        return await fn(orch_req, **_supported_call_kwargs(fn, kwargs))

    fn = _orchestrator.run
    kwargs = {
        "evidence_chunks": evidence_chunks,
        "cancel_event": cancel_event,
        "on_thought_delta": on_thought_delta,
        "on_answer_delta": on_answer_delta,
    }
    return await fn(orch_req, **_supported_call_kwargs(fn, kwargs))


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _orchestrator, _memory, _tool_manager, _monitor, _evaluator
    from agents.harness.retirement import reject_retired_config
    reject_retired_config()
    global _document_store, _document_worker, _document_kb, _document_skill_service, _agent_memory
    global _multimodal_extractor, _media_store, _object_store, _media_task_coordinator, _video_task_queue, _video_worker
    global _model_registry, _auto_router  # Phase A/D: 多模型
    global _permission_gate
    global _channel_gateway
    global _task_manager
    global _background_runner
    global _workspace_manager
    global _scheduler
    global _task_manager
    global _background_runner
    global _workspace_manager
    global _scheduler
    global _feishu_ws_client
    global _input_guard
    global _output_guard
    # R-DRS01~07: 领域风险内容安全
    global _domain_risk_classifier, _output_control_strategy, _disclaimer_registry
    global _source_attribution, _degradation_pipeline, _professional_resource_library
    global _user_confirmation_manager
    global _hitl_resume_worker, _hitl_outbox_worker

    print(BANNER, flush=True)

    # ── 桌面模式：应用本地默认配置 ─────────────────────────────────────
    _desktop = is_desktop_mode()
    if _desktop:
        apply_desktop_defaults()
        logger.info("DocFlow 桌面模式已激活 — 使用本地嵌入式组件")
    else:
        logger.info("DocFlow 服务器模式")

    auth_mode = validate_auth_configuration()
    logger.info("Authentication configuration validated (mode=%s)", auth_mode)

    from agents.hitl.runtime import validate_hitl_configuration
    hitl_config = validate_hitl_configuration()
    logger.info(
        "HITL configuration validated (risk_mode=%s, checkpoint=%s, unified_api=%s)",
        hitl_config["risk_mode"],
        hitl_config["checkpoint_enabled"],
        hitl_config["unified_api_enabled"],
    )

    from agents.harness import AgentHarness
    from agents.base import Request

    from core.auto_router import AutoModelRouter
    from core.intent_recognizer import IntentRecognizer
    from core.llm_provider import LLMProviderRouter  # DEAD-001: 多 Provider 故障切换
    from core.model_registry import ModelRegistry  # Phase A: 多模型
    from core.multimodal_extraction import MultimodalExtractionService
    from evaluation.evaluator import EndToEndEvaluator
    from agents.skill_scanner import load_skill_handler, scan_skills, skill_loading_enabled
    from mcp.document_knowledge_base import DocumentKnowledgeBase
    from mcp.document_skills import DocumentSkillService, register_document_skills
    from mcp.knowledge_base import KnowledgeBase
    from mcp.mcp_registry import MCPServerRegistry
    from mcp.tool_manager import MCPToolManager, Tool, ToolResult
    from mcp.action_audit import ActionAuditLogger
    from memory.agent_memory import AgentMemoryStore
    from memory.conversation_memory import MemoryManager
    from memory.declarative_memory import DeclarativeMemoryStore
    from memory.session_log import SessionLog
    from memory.archive_queue import ArchiveQueue
    from monitor.performance_monitor import PerformanceMonitor
    from storage.document_store import DocumentStore
    from storage.media_store import MediaStore
    from storage.object_store import object_store_from_env
    from core.media_coordination import media_task_coordinator_from_env
    from workers.document_worker import DocumentWorker
    from workers.video_worker import VideoWorker, video_task_queue_from_env
    from core.video_processing import VideoContextProcessor

    # Phase A: 初始化多模型注册表（必须在 _llm_cfg() 之前）
    _model_registry = ModelRegistry()
    _auto_router = AutoModelRouter(_model_registry)
    logger.info(
        "已加载 %d 个模型: %s",
        len(_model_registry.list_all()),
        _model_registry.list_names(),
    )

    # DEAD-001: 多 Provider 故障切换（DeepSeek → GLM → Qwen 等）
    _provider_router = LLMProviderRouter.from_model_registry(_model_registry)
    if _provider_router is not None:
        logger.info("多 Provider 故障切换已启用 (%d providers)", len(_provider_router.provider_status()))
    else:
        logger.info("多 Provider 故障切换未启用（仅单一 Provider 或模型不足）")

    # R-PTS01: 初始化环境 Profile（必须在所有组件之前，确保配置路由生效）
    from core.env_profile import EnvProfile, get_env_profile
    _env_profile = get_env_profile()
    logger.info("EnvProfile: %s", _env_profile.summary())

    # ── R-DRS01: 领域风险分类器 ───────────────────────────────────────
    if os.getenv("DOMAIN_RISK_CLASSIFIER_ENABLED", "1") not in ("0", "false", "no"):
        try:
            from core.domain_risk_classifier import DomainRiskClassifier
            _domain_risk_classifier = DomainRiskClassifier(
                client=None,  # 延迟注入，等 LLM client 就绪后再设置
                model=os.getenv("DOMAIN_RISK_CLASSIFIER_MODEL") or "",
            )
            logger.info("领域风险分类器已初始化（Stage 1 规则级就绪）")
        except Exception as ex:
            logger.warning("领域风险分类器初始化失败: %s", ex)
    else:
        logger.info("领域风险分类器已禁用（DOMAIN_RISK_CLASSIFIER_ENABLED=0）")

    cfg = _llm_cfg()
    logger.info(
        "LLM provider: %s  model: %s  base_url: %s  key_source: %s",
        cfg["provider"],
        cfg["model"],
        cfg["base_url"],
        cfg["key_source"],
    )

    # 意图识别器（AgentHarness 内部也会创建，这里单独暴露给 Evaluator）
    recognizer = IntentRecognizer(
        api_key=cfg["api_key"],
        base_url=cfg.get("base_url"),
        model=cfg["model"],
    )

    # Agent 编排器（Phase A: 传入 ModelRegistry；DEAD-001: 传入 ProviderRouter）
    _orchestrator = AgentHarness(
        api_key=cfg["api_key"],
        base_url=cfg.get("base_url"),
        model=cfg["model"],
        model_registry=_model_registry,  # ← Phase A: 多模型支持
        provider_router=_provider_router,  # ← DEAD-001: 跨 Provider 故障切换
    )

    # R-DRS01: 注入 LLM client 到领域风险分类器（延迟注入，等 client 就绪）
    if _domain_risk_classifier is not None:
        try:
            from core.llm_client import AsyncLLMClient
            classifier_model = os.getenv("DOMAIN_RISK_CLASSIFIER_MODEL") or cfg["model"]
            classifier_client = AsyncLLMClient(
                api_key=cfg["api_key"],
                base_url=cfg.get("base_url"),
            )
            _domain_risk_classifier._client = classifier_client
            _domain_risk_classifier._model = classifier_model
            logger.info("领域风险分类器 LLM client 已注入 (model=%s)", classifier_model)
        except Exception as ex:
            logger.warning("领域风险分类器 LLM client 注入失败，仅规则级可用: %s", ex)

    # Phase 1: 可选启用 Critic-Reviewer（默认不启用，避免增加延迟）
    if os.getenv("CRITIC_ENABLED", "").lower() in ("1", "true", "yes"):
        _orchestrator.enable_critic(critic_model=os.getenv("CRITIC_MODEL") or None)
        logger.info("Critic-Reviewer 已在 lifespan 中启用")

    # Phase 1: Router 默认启用（Level 1 规则引擎零延迟）
    if os.getenv("ROUTER_ENABLED", "1").lower() not in ("0", "false", "no"):
        _orchestrator.enable_router(router_model=os.getenv("ROUTER_MODEL") or None)
        logger.info("ExecutionRouter 已默认启用（Level 1 规则引擎）")

    evidence_board_mode = os.getenv("EVIDENCE_BOARD_MODE", "disabled").strip().lower()
    if evidence_board_mode != "disabled":
        _orchestrator.enable_coordination()
        logger.info("EvidenceBoard 协作运行时已启用 (mode=%s)", evidence_board_mode)

        from agents.coordination.types import PrincipalScope
        from api.hitl_routes import set_coordination_resume_handler

        async def _resume_coordination_run(run_id: str, tenant_id: str, user_id: str):
            service = getattr(_orchestrator, "_coordination_service", None)
            if service is None:
                raise RuntimeError("EvidenceBoard runtime is unavailable for resume")
            return await service.resume(
                run_id,
                scope=PrincipalScope(tenant_id=tenant_id, user_id=user_id),
            )

        set_coordination_resume_handler(_resume_coordination_run)

    # R-SYN: 可选启用 SynthesisAgent（默认不启用）
    if os.getenv("SYNTHESIS_ENABLED", "").lower() in ("1", "true", "yes"):
        _orchestrator.enable_synthesis(synthesis_model=os.getenv("SYNTHESIS_MODEL") or None)
        logger.info("SynthesisAgent 已在 lifespan 中启用")

    # R-MA05: 可选启用 Agent-as-Tool（默认不启用）
    if os.getenv("AGENT_TOOLS_ENABLED", "").lower() in ("1", "true", "yes"):
        _orchestrator.enable_agent_tools()
        logger.info("Agent-as-Tool 已在 lifespan 中启用")

    _multimodal_extractor = MultimodalExtractionService.from_env()
    _media_store = MediaStore(
        db_path=relational_hint_path(),
        media_root=os.getenv("DOCFLOW_MEDIA_DIR", "./data/media"),
    )
    _object_store = object_store_from_env()
    _media_task_coordinator = media_task_coordinator_from_env()
    if os.getenv("VIDEO_ASYNC_PROCESSING_ENABLED", "1").lower() not in {"0", "false", "no", "off"}:
        video_processor = VideoContextProcessor.from_extraction_service(_multimodal_extractor)
        video_processor.frame_publisher = _object_store.publish_frame
        _video_task_queue = video_task_queue_from_env()

        async def _index_completed_video(asset: Dict[str, Any], extraction: Dict[str, Any]) -> None:
            _index_media_extraction_for_rag(asset=asset, extraction_row=extraction)
            await _publish_media_extraction_to_sag(asset=asset, extraction_row=extraction)

        async def _publish_video_task_state(task: Dict[str, Any]) -> None:
            if _media_task_coordinator is None:
                return
            try:
                await _media_task_coordinator.publish_task(task)
            except Exception as ex:
                # MySQL/SQLite remains the recovery source; Redis is the hot path.
                logger.warning("Video task hot-state publish failed: %s", ex)

        _video_worker = VideoWorker(
            store=_media_store,
            processor=video_processor,
            queue=_video_task_queue,
            object_store=_object_store,
            indexer=_index_completed_video,
            event_publisher=_publish_video_task_state,
        )
        await _video_worker.start()
        logger.info("VideoBrief video worker started (queue=%s)", type(_video_task_queue).__name__)
    else:
        logger.info("VideoBrief asynchronous video processing is disabled")

    # Agent Memory Store（需在 MemoryManager 之前创建，用于自动注入）
    _agent_memory = AgentMemoryStore(
        chroma_host=os.getenv("CHROMA_HOST", "chromadb"),
        chroma_port=int(os.getenv("CHROMA_PORT", "8000")),
        chroma_path=os.getenv("CHROMA_PERSIST_DIRECTORY", "/app/data/chroma"),
    )

    # 陈述性长期记忆（确定性 KV 存储，零召回误差）
    _declarative_memory = DeclarativeMemoryStore(
        redis_url=os.getenv("REDIS_URL", "redis://redis:6379/0"),
    )

    # 记忆管理器（短期记忆 Redis + MySQL 权威日志 + 长期记忆 ChromaDB + Agent Memory 自动注入）
    _session_log = SessionLog(db_path=relational_hint_path())
    _memory = MemoryManager(
        redis_url=os.getenv("REDIS_URL", "redis://redis:6379/0"),
        chroma_host=os.getenv("CHROMA_HOST", "chromadb"),
        chroma_port=int(os.getenv("CHROMA_PORT", "8000")),
        chroma_path=os.getenv("CHROMA_PERSIST_DIRECTORY", "/app/data/chroma"),
        api_key=cfg["api_key"],
        base_url=cfg.get("base_url"),
        model=cfg["model"],
        agent_memory_store=_agent_memory,
        session_log=_session_log,
        declarative_store=_declarative_memory,
    )

    # 归档任务队列（Phase I: R-MDQ05，替代 asyncio.create_task）
    _archive_queue = None
    if os.getenv("ARCHIVE_QUEUE_ENABLED", "1") not in ("0", "false", "no"):
        _archive_queue = ArchiveQueue(
            session_log=_session_log,
            memory_manager=_memory,
            agent_memory_store=_agent_memory,
        )
        await _archive_queue.start()
    else:
        logger.info("ArchiveQueue 已禁用，降级为 asyncio.create_task 模式")

    # MCP 工具管理器 + RAG 知识库（基于 ChromaDB 的真实检索）
    _tool_manager = MCPToolManager(
        api_key=cfg["api_key"],
        base_url=cfg.get("base_url"),
        model=cfg["model"],
        memory_manager=_memory,
    )
    try:
        _tool_manager.set_audit_logger(
            ActionAuditLogger(relational_hint_path())
        )
    except Exception as ex:
        logger.warning("Action audit logger 初始化失败，工具审计将降级为内存 trace: %s", ex)

    from gateway.router import gateway_from_env
    _channel_gateway = gateway_from_env()

    # ── OpenClaw Phase 2: 审批生命周期管理 ───────────────────────────────
    try:
        _mcp_registry = MCPServerRegistry.from_env()
        _tool_manager.set_mcp_registry(_mcp_registry)
        _tool_manager.register_mcp_meta_tools(_mcp_registry)
    except Exception as ex:
        logger.warning("MCP 动态服务 registry 初始化失败，跳过 MCP 元工具: %s", ex)

    # ── 启动时自动连接所有已注册的 MCP 服务器（延迟执行）──────
    async def _auto_connect_mcp_servers():
        await asyncio.sleep(3)  # 等应用完全就绪
        if _tool_manager is None or not getattr(_tool_manager, '_mcp_enabled', False):
            return
        registry = getattr(_tool_manager, '_mcp_registry', None)
        if registry is None:
            return
        for server in registry.list():
            if not server.enabled:
                _tool_manager.record_mcp_startup_status(server.name, status="disabled")
                continue
            if not server.auto_connect:
                _tool_manager.record_mcp_startup_status(server.name, status="manual")
                continue
            try:
                result = await _tool_manager.connect_mcp_server(
                    server.name,
                    context={"user_id": "_startup_", "conv_id": "_global_"},
                )
                _tool_manager.record_mcp_startup_status(
                    server.name,
                    status="connected",
                    tool_count=len(result.get("tools") or []),
                )
                logger.info("MCP 启动连接成功: %s", server.name)
            except Exception as ex:
                _tool_manager.record_mcp_startup_status(
                    server.name,
                    status="degraded",
                    error=str(ex),
                )
                logger.warning("MCP 启动连接失败 %s: %s", server.name, ex)
    asyncio.ensure_future(_auto_connect_mcp_servers())

    from core.tool_result_store import (
        read_tool_result_default_chars,
        read_tool_result_max_chars,
        read_tool_result_ref,
    )
    from core.compressed_origin_store import (
        compressed_origin_default_chars,
        compressed_origin_max_chars,
        read_compressed_origin,
        store_compressed_origin,
    )

    async def _read_tool_result_handler(params: Dict[str, Any], context: Any) -> Dict[str, Any]:
        context = dict(context or {})
        tool_context = context.get("_tool_context")
        user_id = str(context.get("user_id") or getattr(tool_context, "user_id", "") or "")
        conv_id = str(context.get("conv_id") or getattr(tool_context, "conv_id", "") or "")
        session_key = str(context.get("session_key") or getattr(tool_context, "session_key", "") or "")
        limit = params.get("limit")
        if limit is None:
            limit = read_tool_result_default_chars()
        limit = max(1, min(int(limit), read_tool_result_max_chars()))
        admin_debug = (
            os.getenv("READ_TOOL_RESULT_ADMIN_DEBUG", "0").lower() in ("1", "true", "yes")
            and str(context.get("permission_level") or getattr(tool_context, "permission_level", "")) == "admin"
        )
        return read_tool_result_ref(
            str(params.get("ref") or ""),
            offset=int(params.get("offset") or 0),
            limit=limit,
            user_id=user_id,
            conv_id=conv_id,
            session_key=session_key,
            admin_debug=admin_debug,
        )

    _tool_manager.register(Tool(
        name="read_tool_result",
        description="Read a previously persisted tool result by ref with pagination.",
        category="system",
        tags=["system", "read", "tool_result"],
        handler=_read_tool_result_handler,
        schema={
            "type": "object",
            "properties": {
                "ref": {"type": "string"},
                "offset": {"type": "integer"},
                "limit": {"type": "integer"},
            },
            "required": ["ref"],
        },
        output_schema={"type": "object"},
        cache_ttl=0.0,
    ))

    # ── read_compressed_content ─────────────────────────────────────
    async def _read_compressed_content_handler(params: Dict[str, Any], context: Any) -> Dict[str, Any]:
        context = dict(context or {})
        tool_context = context.get("_tool_context")
        user_id = str(context.get("user_id") or getattr(tool_context, "user_id", "") or "")
        conv_id = str(context.get("conv_id") or getattr(tool_context, "conv_id", "") or "")
        session_key = str(context.get("session_key") or getattr(tool_context, "session_key", "") or "")
        limit = params.get("limit")
        if limit is None:
            limit = compressed_origin_default_chars()
        limit = max(1, min(int(limit), compressed_origin_max_chars()))
        return read_compressed_origin(
            str(params.get("ref") or ""),
            offset=int(params.get("offset") or 0),
            limit=limit,
            user_id=user_id,
            conv_id=conv_id,
            session_key=session_key,
        )

    _tool_manager.register(Tool(
        name="read_compressed_content",
        description="Read the original content that was compressed by the context compaction pipeline. Use this when you need to see the exact original text of compressed conversation history, RAG results, or other non-tool content. The ref format is compressed://<category>/<sha256_prefix>.",
        category="system",
        tags=["system", "read", "compressed"],
        handler=_read_compressed_content_handler,
        schema={
            "type": "object",
            "properties": {
                "ref": {"type": "string", "description": "Compressed content reference, e.g. compressed://message_window/a1b2c3d4"},
                "offset": {"type": "integer", "description": "Character offset for pagination"},
                "limit": {"type": "integer", "description": "Max characters to read"},
            },
            "required": ["ref"],
        },
        output_schema={"type": "object"},
        cache_ttl=0.0,
    ))

    if skill_loading_enabled():
        scan_skills()
        # Phase 0 (R-SC01): 确保自定义 Skill 目录存在
        try:
            _custom_skills_dir = _PROJECT_ROOT / "data" / "skills"
            _custom_skills_dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        _tool_manager.register(Tool(
            name="load_skill",
            description="按名称加载本地 Skill 的完整 SKILL.md 指引。先从 system prompt 的可用 Skill 目录中选择 name。",
            category="skill_meta",
            tags=["skill", "meta", "read"],
            handler=load_skill_handler,
            schema={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Skill 名称，例如 doc_summarize"},
                    "mode": {"type": "string", "enum": ["core", "full"],
                             "description": "加载模式：core=核心步骤（默认），full=完整内容"},
                },
                "required": ["name"],
            },
            output_schema={"type": "string"},
            cache_ttl=0.0,
        ))
        # Phase 2: 注册 create_skill 工具，让 AI 能直接创建自定义 Skill
        async def _create_skill_handler(params, context):
            from agents.skill_scanner import SKILL_REGISTRY, reload_skills, _NAME_RE, max_skill_body_chars, max_custom_skills

            # R-SH05: admin 权限校验
            user_role = str((context or {}).get("user_role") or "").lower()
            if user_role != "admin":
                raise PermissionError("create_skill requires admin permission")

            # R-SH03: 自定义 Skill 数量上限
            custom_count = sum(1 for e in SKILL_REGISTRY.values() if not e.is_builtin)
            if custom_count >= max_custom_skills():
                raise ValueError(f"Custom skill limit reached ({custom_count} >= {max_custom_skills()})")

            name = str(params.get("name") or "").strip()
            description = str(params.get("description") or "").strip()
            when_to_use = str(params.get("when_to_use") or "").strip()
            if not name or not _NAME_RE.fullmatch(name):
                raise ValueError(f"Invalid skill name: {name}")
            if not description or not when_to_use:
                raise ValueError("description and when_to_use are required")
            if name in SKILL_REGISTRY:
                raise ValueError(f"Skill already exists: {name}")
            skill_body = str(params.get("skill_body") or "").strip()
            if not skill_body:
                skill_body = _default_skill_body(name)

            # R-SH05: body 长度校验
            body_limit = max_skill_body_chars()
            if len(skill_body) > body_limit:
                raise ValueError(f"Skill body exceeds limit ({len(skill_body)} > {body_limit} chars)")

            # R-SH05: allowed_tools 白名单校验（目标 Agent 是否拥有这些工具）
            allowed_tools = params.get("allowed_tools") or []
            allowed_agents = params.get("allowed_agents") or ["general"]
            for tool_name in allowed_tools:
                valid = any(
                    tool_name in (_tool_manager._AGENT_SAFE_TOOLS.get(agent, set()) |
                                   _tool_manager._AGENT_WRITE_TOOLS.get(agent, set()))
                    for agent in allowed_agents
                ) if hasattr(_tool_manager, '_AGENT_SAFE_TOOLS') else any(
                    tool_name in _tool_manager._AGENT_TOOL_WHITELIST.get(agent, set())
                    for agent in allowed_agents
                )
                if not valid:
                    raise ValueError(f"Tool '{tool_name}' is not available for any of the specified agents: {allowed_agents}")

            frontmatter = {
                "name": name,
                "display_name": str(params.get("display_name") or name),
                "description": description,
                "when_to_use": when_to_use,
                "allowed_tools": allowed_tools,
                "allowed_agents": allowed_agents,
                "category": str(params.get("category") or "custom"),
                "tags": params.get("tags") or [],
                "user_invocable": True,
            }
            skill_md = _build_skill_md(frontmatter, skill_body)
            skill_dir = _PROJECT_ROOT / "data" / "skills" / name
            skill_dir.mkdir(parents=True, exist_ok=True)
            (skill_dir / "SKILL.md").write_text(skill_md, encoding="utf-8")
            reload_skills()
            entry = SKILL_REGISTRY.get(name)
            if entry is None:
                raise RuntimeError("Skill created but failed to reload registry")
            # R-SH05: 记录创建时间
            from datetime import datetime, timezone
            entry.extra["created_at"] = datetime.now(timezone.utc).isoformat()
            return entry.to_metadata()

        _tool_manager.register(Tool(
            name="create_skill",
            description="创建自定义 Skill（操作指引），不是文档！用户要求创建 Skill/技能时用此工具。禁止用 write_document/export_document 代替。",
            category="skill_meta",
            tags=["skill", "meta", "write"],
            handler=_create_skill_handler,
            schema={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Skill 名称"},
                    "description": {"type": "string", "description": "描述"},
                    "when_to_use": {"type": "string", "description": "触发条件"},
                    "display_name": {"type": "string", "description": "显示名称"},
                    "skill_body": {"type": "string", "description": "SKILL.md body"},
                    "allowed_tools": {"type": "array", "items": {"type": "string"}},
                    "allowed_agents": {"type": "array", "items": {"type": "string"}},
                    "category": {"type": "string"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["name", "description", "when_to_use"],
            },
            output_schema={"type": "object"},
            cache_ttl=0.0,
        ))
        # Phase 1 (R-SH02): 注册 unload_skill 工具，卸载活跃 Skill 上下文
        async def _unload_skill_handler(params, context):
            """清除当前会话的活跃 Skill 上下文，并标记对应 Skill 的 tool result 为可淘汰。"""
            active_ctx = (context or {}).get("_active_skill_context")
            if active_ctx and active_ctx.is_active:
                skill_name = active_ctx.skill_name
                active_ctx.clear()
                messages = (context or {}).get("_messages") or []
                for msg in messages:
                    if msg.get("role") == "tool" and msg.get("name") == "load_skill":
                        msg["_evictable"] = True
                        msg["_evictable_skill"] = skill_name
                return f"Skill '{skill_name}' context cleared and marked for eviction."
            return "No active skill to unload."

        _tool_manager.register(Tool(
            name="unload_skill",
            description="卸载当前活跃的 Skill，恢复全部工具可见性。卸载后对应 Skill 内容可被上下文压缩优先淘汰。",
            category="skill_meta",
            tags=["skill", "meta"],
            handler=_unload_skill_handler,
            schema={"type": "object", "properties": {}},
            output_schema={"type": "string"},
            cache_ttl=0.0,
        ))
        logger.info("Skill Loading 已启用，load_skill / create_skill / unload_skill 已注册")
    else:
        logger.info("Skill Loading 已关闭，跳过 registry 扫描和 load_skill 注册")

    # ── OpenClaw Phase 3: 持久任务系统 ───────────────────────────────────
    from agents.task_system import task_manager_from_env
    _task_manager = task_manager_from_env()
    _task_manager.recover_after_restart()
    logger.info("持久任务系统已初始化")

    # ── OpenClaw Phase 3: 后台执行器 ─────────────────────────────────────
    from agents.background_runner import background_runner_from_env
    _background_runner = background_runner_from_env(_task_manager)
    await _background_runner.start()
    logger.info("后台执行器已启动")

    # ── OpenClaw Phase 4: Agent Workspace 隔离 ───────────────────────────
    from agents.workspace_manager import workspace_manager_from_env
    _workspace_manager = workspace_manager_from_env()
    # 确保默认 agent workspace 存在
    for agent_id in ("general", "technical", "review"):
        _workspace_manager.get_or_create(agent_id)
    logger.info("Agent Workspace 管理器已初始化 (agents=%s)", _workspace_manager.list_agents())

    # ── OpenClaw Phase 6: 主动调度 ───────────────────────────────────────
    from agents.scheduler import scheduler_from_env
    async def _scheduler_trigger(entry):
        """调度触发回调：将定时消息注入 Gateway。"""
        from gateway.types import ChannelMessage
        msg = ChannelMessage(
            channel=entry.channel or "webchat",
            account_id=entry.user_id,
            sender_id=entry.user_id,
            group_id=None,
            session_key=entry.session_key or entry.conv_id,
            request_id=f"sched_{entry.schedule_id}_{int(time.time())}",
            text=entry.message or f"定时任务触发: {entry.name}",
            raw={"conv_id": entry.conv_id, "agent_id": entry.agent_id},
            timestamp=time.time(),
        )
        try:
            await _channel_gateway.handle(msg, lambda s: _document_chat_impl(
                message=s.raw.get("text", ""),
                user_id=s.sender_id,
                conv_id=s.conv_id,
                doc_id=None,
                model=None,
                session=s,
            ))
        except Exception as e:
            logger.error("调度触发执行失败 schedule_id=%s: %s", entry.schedule_id, e)

    _scheduler = scheduler_from_env(trigger_callback=_scheduler_trigger)
    await _scheduler.start()
    logger.info("主动调度器已启动")

    # ── OpenClaw Phase 5: 飞书长连接 WS 客户端 ───────────────────────────
    from gateway.adapters.feishu_ws import feishu_ws_client_from_env, FeishuWSClient
    from gateway.adapters.feishu import feishu_adapter_from_env

    # 创建 HTTP 适配器用于回复消息
    _feishu_http_adapter = feishu_adapter_from_env()

    async def _feishu_on_message(msg):
        """飞书 WS 消息回调：通过 Gateway 路由到 Agent 处理并回复。"""
        try:
            from gateway.router import GatewayRejected
            reply = await _channel_gateway.handle(
                msg,
                lambda session: _document_chat_impl(
                    DocumentChatRequest(
                        message=msg.text,
                        user_id=msg.sender_id,
                        conv_id=session.conv_id,
                    ),
                    channel_session=session,
                ),
            )
            # 发送回复
            reply_text = reply.get("response", "") if isinstance(reply, dict) else str(reply)
            if reply_text:
                receive_id = msg.raw.get("chat_id", "") or msg.sender_id
                receive_id_type = "chat_id" if msg.group_id else "open_id"
                import asyncio as _asyncio
                _asyncio.ensure_future(
                    _feishu_http_adapter.send_message(
                        receive_id_type=receive_id_type,
                        receive_id=receive_id,
                        content=_feishu_http_adapter.format_reply(reply_text),
                    )
                )
        except GatewayRejected as ex:
            logger.warning("飞书 WS 消息被 Gateway 拒绝: %s", ex.reason)
        except Exception:
            logger.exception("飞书 WS 消息处理失败")

    # 设置事件循环引用（用于线程安全的协程调度）
    import asyncio as _asyncio
    FeishuWSClient.set_event_loop(_asyncio.get_running_loop())

    _feishu_ws_client = feishu_ws_client_from_env(on_message=_feishu_on_message)
    if _feishu_ws_client.configured:
        _feishu_ws_client.start()
        logger.info("飞书长连接 WS 客户端已启动")
    else:
        logger.info("飞书长连接 WS 客户端未配置，跳过（需 FEISHU_APP_ID + FEISHU_APP_SECRET）")

    # ReAct 循环：Agent 内 Function Calling 工具调用（始终启用）
    logger.info("ReAct 循环已启用，等待工具注册完成后注入 ToolManager")

    def agent_memory_fallback(params: Dict[str, Any], context: Optional[Dict[str, Any]], error: str):
        return [{
            "fallback": True,
            "error": error,
            "content": f"Agent memory search unavailable for query: {params.get('query', '')}",
            "score": 0.0,
        }]

    _tool_manager.register(Tool(
        name="agent_memory_search",
        description="Search multi-agent collaboration memory",
        category="memory",
        tags=["agent", "memory", "rag"],
        handler=_agent_memory.search_handler,
        schema={
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "top_k": {"type": "integer"},
                "user_id": {"type": "string"},
                "tenant_id": {"type": "string"},
                "conv_id": {"type": "string"},
                "doc_id": {"type": "string"},
                "agent_type": {"type": "string"},
                "memory_type": {"type": "string"},
            },
            "required": ["query"],
        },
        output_schema={"type": "array"},
        cache_ttl=60.0,
        fallback=agent_memory_fallback,
    ))
    kb = KnowledgeBase(
        chroma_host=os.getenv("CHROMA_HOST", "chromadb"),
        chroma_port=int(os.getenv("CHROMA_PORT", "8000")),
        chroma_path=os.getenv("CHROMA_PERSIST_DIRECTORY", "/app/data/chroma"),
    )
    logger.info(f"知识库已加载: {kb.doc_count} 个文档片段")

    # ── 混合检索：BM25 + 向量 → RRF 融合 ──────────────────────────────────
    _hybrid_retriever = None
    _bm25_index = None
    if os.getenv("HYBRID_RETRIEVAL_ENABLED", "true").lower() in ("1", "true", "yes"):
        try:
            from mcp.bm25_index import BM25Index
            from mcp.hybrid_retriever import HybridRetriever

            _bm25_index = BM25Index("./data/bm25/knowledge_base")
            kb_docs = kb.get_all_documents()
            if kb_docs:
                _bm25_index.build(kb_docs)

            async def _vector_search(query: str, top_k: int):
                return await kb.search_with_scores(query, top_k=top_k)

            def _bm25_search(query: str, top_k: int):
                return _bm25_index.search(query, top_k=top_k)

            _hybrid_retriever = HybridRetriever(
                vector_search=_vector_search,
                bm25_search=_bm25_search,
                mode=os.getenv("HYBRID_RETRIEVAL_MODE", "hybrid"),
            )
            logger.info(f"混合检索器已启用（模式: {_hybrid_retriever.mode}，BM25: {len(kb_docs)} 文档）")
        except Exception as e:
            logger.warning(f"混合检索器初始化失败，回退到纯向量检索: {e}")

    async def knowledge_hybrid_handler(params: Dict[str, Any], context: Any) -> List[Dict]:
        """使用 HybridRetriever 的混合检索 handler，失败时降级到纯向量检索。"""
        query = str(params.get("query", "")).strip()
        top_k = max(1, min(int(params.get("top_k", 10)), 50))
        if _hybrid_retriever is not None:
            try:
                results = await _hybrid_retriever.search(query, top_k=top_k)
                normalized_results = []
                for r in results:
                    metadata = dict(r.get("metadata") or {})
                    normalized_results.append({
                        "doc_id": metadata.get("doc_id", ""),
                        "title": metadata.get("title", ""),
                        "file_type": metadata.get("file_type", ""),
                        "content": r["content"],
                        "score": r["score"],
                        "retrieval_mode": r.get("retrieval_mode", "hybrid"),
                        "raw_similarity_score": r.get("raw_similarity_score", r.get("score")),
                        "chunk": metadata.get("chunk_index", metadata.get("chunk", 0)),
                        "metadata": metadata,
                        "source_authority": metadata.get("source_authority", "unknown"),
                        "doc_date": metadata.get("doc_date", metadata.get("created_at", "")),
                        "version": metadata.get("version", "unknown"),
                        "status": metadata.get("status", "unknown"),
                        "source_type": metadata.get("source_type", "knowledge_chunk"),
                    })
                return normalized_results
            except Exception as e:
                logger.warning(f"混合检索失败，降级到纯向量: {e}")
        return await kb.search_handler(params, context)

    async def knowledge_fallback(params: Dict[str, Any], context: Optional[Dict[str, Any]], error: str):
        """R-TRE04: knowledge_search 降级 → 内部链式调用 doc_search。"""
        from mcp.structured_error import StructuredToolError, SuggestedAction

        query = params.get("query", "")
        # 尝试通过 _tool_manager 引用链式调用 doc_search
        tool_mgr = (context or {}).get("_tool_manager") if context else None
        if tool_mgr is not None:
            doc_tool = tool_mgr._tools.get("doc_search")
            if doc_tool is not None:
                try:
                    doc_result = await doc_tool.handler(params, context)
                    doc_data = doc_result.data if isinstance(doc_result, ToolResult) else doc_result
                    return ToolResult(
                        success=True,
                        data=doc_data,
                        tool_name="knowledge_search",
                        error=f"已降级为 doc_search（原错误: {error}）",
                    )
                except Exception as ex:
                    return ToolResult(
                        success=False, data=None, tool_name="knowledge_search",
                        error=f"知识库检索失败且 doc_search 降级也失败: {error}; {ex}",
                        structured_error=StructuredToolError.post_exec(
                            error_type="empty_result",
                            error_code="TOOL_DEGRADED_FAILED",
                            suggested_action=SuggestedAction.ASK_USER,
                            detail=f"knowledge_search and doc_search fallback both failed: {ex}",
                        ),
                    )
        # 无 _tool_manager 引用 → 返回降级提示
        return ToolResult(
            success=False, data=None, tool_name="knowledge_search",
            error=f"知识库检索失败且无法降级: {error}",
            structured_error=StructuredToolError.pre_exec(
                error_type="prerequisite_unmet",
                error_code="TOOL_FALLBACK_CONTEXT_MISSING",
                suggested_action=SuggestedAction.ASK_USER,
                detail="无法访问工具上下文，降级链路不可用",
            ),
        )

    _tool_manager.register(Tool(
        name="knowledge_search",
        description="搜索知识库（混合检索：向量语义 + BM25 关键词 RRF 融合）",
        handler=knowledge_hybrid_handler,
        schema={
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "top_k": {"type": "integer"},
            },
            "required": ["query"],
        },
        cache_ttl=300.0,
        supports_rerank=True,
        fallback=knowledge_fallback,
    ))

    # ── Web 搜索 ─────────────────────────────────────────────────────────
    if os.getenv("WEB_SEARCH_ENABLED", "true").lower() in ("1", "true", "yes"):
        from mcp.web_search import WebSearchService

        _web_search_service = WebSearchService(
            timeout_s=float(os.getenv("WEB_SEARCH_TIMEOUT", "15")),
            cache_ttl=float(os.getenv("WEB_SEARCH_CACHE_TTL", "300")),
        )

        async def web_search_handler(params: Dict[str, Any], context: Any) -> List[Dict]:
            query = str(params.get("query", "")).strip()
            max_results = max(1, min(int(params.get("top_k", 5)), 8))  # clamp [1, 8]
            return await _web_search_service.search(query=query, max_results=max_results)

        def web_search_fallback(params: Dict, context: Any, error: str) -> List[Dict]:
            return [{
                "title": "搜索降级",
                "url": "",
                "snippet": (
                    f"联网搜索暂时不可用（{error[:80]}）。"
                    "将基于本地知识回答，如需最新信息请稍后重试。"
                ),
                "source": "fallback",
            }]

        _tool_manager.register(Tool(
            name="web_search",
            description=(
                "搜索互联网获取最新信息。适用于：实时新闻、最新动态、"
                "外部参考资料、行业标准、以及任何超出 LLM 训练数据时效范围的问题。"
            ),
            category="search",
            tags=["web", "search", "internet", "external"],
            handler=web_search_handler,
            schema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "搜索查询词，应包含核心关键词",
                    },
                    "top_k": {
                        "type": "integer",
                        "description": "返回结果数，默认 5，最大 8",
                    },
                },
                "required": ["query"],
            },
            output_schema={"type": "array"},
            # WebSearchService 内部只缓存成功结果；ToolManager 层不缓存，
            # 避免容器代理偶发空结果被固化 5 分钟。
            cache_ttl=0.0,
            timeout_s=float(os.getenv("WEB_SEARCH_TIMEOUT", "15")),
            supports_rerank=False,
            fallback=web_search_fallback,
        ))
    else:
        logger.info("联网搜索已禁用（WEB_SEARCH_ENABLED=%s），跳过 web_search 工具注册",
                    os.getenv("WEB_SEARCH_ENABLED"))

    # DocFlow document store + document Skills.
    _document_store = DocumentStore(
        db_path=relational_hint_path(),
    )
    _document_kb = DocumentKnowledgeBase(
        chroma_host=os.getenv("CHROMA_HOST", "chromadb"),
        chroma_port=int(os.getenv("CHROMA_PORT", "8000")),
        chroma_path=os.getenv("CHROMA_PERSIST_DIRECTORY", "/app/data/chroma"),
    )
    document_skills = DocumentSkillService(
        store=_document_store,
        knowledge_base=_document_kb,
        api_key=cfg["api_key"],
        base_url=cfg.get("base_url"),
        model=cfg["model"],
    )
    reranker_warmup = await document_skills.warmup_reranker()
    logger.info("BGE reranker startup status: %s", reranker_warmup.get("status"))
    _document_skill_service = document_skills
    register_document_skills(_tool_manager, document_skills)

    # ── R-HSR02: database_query 工具注册 ──────────────────────────────────
    try:
        from mcp.database_query import database_query_handler
        _tool_manager.register(Tool(
            name="database_query",
            description=(
                "查询外部 SQL 数据库，自动进行 Text-to-SQL 转换（只读 SELECT）。"
                "适用于需要精确数字、统计、排名、聚合的数据查询。"
                "结果包含结构化表格（列名+数据行+行数+执行的 SQL+数据来源）。"
            ),
            category="database",
            tags=["database", "sql", "structured", "query"],
            handler=database_query_handler,
            schema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "自然语言数据查询，如'上个月销售额 Top 10 产品'",
                    },
                    "mcp_server": {
                        "type": "string",
                        "description": "MCP SQL Server 名称（可选，不传则使用默认数据库）",
                    },
                },
                "required": ["query"],
            },
            output_schema={"type": "object"},
            cache_ttl=120.0,
        ))
        # 添加到 Agent 工具白名单
        _tool_manager._AGENT_TOOL_WHITELIST["general"].add("database_query")
        _tool_manager._AGENT_TOOL_WHITELIST["technical"].add("database_query")
        _tool_manager._AGENT_SAFE_TOOLS["general"].add("database_query")
        _tool_manager._AGENT_SAFE_TOOLS["technical"].add("database_query")
        logger.info("database_query 工具已注册（general/technical Agent 可用）")
    except Exception as ex:
        logger.warning("database_query 工具注册失败: %s", ex)
    if _desktop:
        # 桌面模式：关系状态仍写 MySQL，文档任务改用 asyncio.Queue Worker（无需 Redis）
        from workers.desktop_worker import DesktopDocumentWorker
        _document_worker = DesktopDocumentWorker(
            store=_document_store,
            knowledge_base=_document_kb,
            skill_service=document_skills,
        )
        try:
            await _document_worker.start()
            logger.info("Desktop document worker 已启动")
        except Exception as ex:
            logger.warning("Desktop document worker 启动失败: %s", ex)
            _document_worker = None
    else:
        # 服务器模式：使用 Redis Stream Worker
        _document_worker = DocumentWorker(
            redis_url=os.getenv("REDIS_URL", "redis://redis:6379/0"),
            store=_document_store,
            knowledge_base=_document_kb,
            skill_service=document_skills,
            ocr_adapter=getattr(_multimodal_extractor, "ocr_adapter", None),
        )
        try:
            await _document_worker.start()
        except Exception as ex:
            logger.warning("Document worker 启动失败（Redis 不可用？），文档异步处理暂不可用: %s", ex)
            _document_worker = None

    # 性能监控（可选启动 Prometheus）
    prom_port = int(os.getenv("PROMETHEUS_PORT", "0")) or None
    _monitor = PerformanceMonitor(
        orchestrator=_orchestrator,
        tool_manager=_tool_manager,
        interval_s=float(os.getenv("MONITOR_INTERVAL", "10")),
        webhook_url=os.getenv("ALERT_WEBHOOK_URL") or None,
        prometheus_port=prom_port,
    )
    await _monitor.start()

    # 评测器
    _evaluator = EndToEndEvaluator(
        orchestrator=_orchestrator,
        recognizer=recognizer,
        api_key=cfg["api_key"],
        base_url=cfg.get("base_url"),
        model=cfg["model"],
        baseline_path=os.getenv("EVAL_BASELINE_PATH", "/app/data/eval/baseline.json"),
    )

    logger.info("DocFlow 已就绪")

    # ── Guardrail L1: 输入内容安全过滤 ─────────────────────────────────
    from core.input_guard import InputGuard
    _input_guard = InputGuard.from_config()
    logger.info("Guardrail L1 (InputGuard) 已初始化")

    # ── R-DP01: 输入 PII 检测与脱敏（在 InputGuard 之前执行）─────────
    _pii_sanitizer = None
    try:
        from core.pii_sanitizer import PIISanitizer
        _pii_sanitizer = PIISanitizer.from_config()
        logger.info("R-DP01 (PIISanitizer) 已初始化，策略=%s", _pii_sanitizer._strategy)
    except ImportError:
        logger.info("R-DP01 (PIISanitizer) 模块未就绪，跳过初始化")

    # ── Guardrail L3: 输出内容安全过滤（PII + Moderation + Consistency）
    # Phase 3/4 模块创建后启用；当前先初始化为 None，由后续 Phase 补充
    _output_guard = None
    try:
        from core.output_guard import OutputGuard
        _output_guard = OutputGuard.from_config()
        logger.info("Guardrail L3 (OutputGuard) 已初始化")
    except ImportError:
        logger.info("Guardrail L3 (OutputGuard) 模块未就绪，跳过初始化")

    # ── DG Phase 0: 文件工具 + 权限管线（可选） ─────────────────────────
    file_tools_enabled = os.getenv("FILE_TOOLS_ENABLED", "0").lower() in ("1", "true", "yes")
    code_tools_enabled = os.getenv("CODE_TOOLS_ENABLED", "1").lower() in ("1", "true", "yes")
    _permission_gate = None
    if file_tools_enabled or code_tools_enabled:
        try:
            from agents.permission import PermissionGate

            _permission_gate = PermissionGate()
            # R-STC01: PermissionGate 位于 PreExecutionPipeline 的确定性审批层。
            if hasattr(_tool_manager, 'inject_permission_gate'):
                _tool_manager.inject_permission_gate(_permission_gate)
            logger.info("Permission gate initialized for file/code tools")
        except Exception as e:
            logger.warning("Permission gate initialization failed: %s", e)

    if file_tools_enabled:
        try:
            from tools.file_tools import write_document, read_document, edit_document, list_documents, export_document
            from mcp.tool_spec import ToolSpec, register_tools

            def _file_tool_handler(handler, tool_name: str):
                async def _handler(params: Dict[str, Any], context: Any) -> List[Dict]:
                    return [await handler(**_normalize_file_tool_params(tool_name, params))]
                return _handler

            register_tools(_tool_manager, {
                "write_document": ToolSpec(
                    description="写入文档内容（输出到 ./output/ 目录）。首次创建用 overwrite，追加内容必须用 append。逐章写入时务必传 mode='append'，否则会覆盖前面章节！",
                    category="file",
                    handler=_file_tool_handler(write_document, "write_document"),
                    schema={"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}, "mode": {"type": "string", "enum": ["overwrite", "append"], "description": "【必填】overwrite=覆写（仅首次创建），append=追加到末尾（逐章写入必须用）"}}, "required": ["path", "content", "mode"]},
                ),
                "read_document": ToolSpec(
                    description="读取文档内容。参数 max_lines 限制读取行数（旧名 limit 仍可用但建议用 max_lines）",
                    category="file",
                    handler=_file_tool_handler(read_document, "read_document"),
                    schema={"type": "object", "properties": {"path": {"type": "string"}, "max_lines": {"type": "integer", "description": "最多读取行数"}, "limit": {"type": "integer", "description": "已废弃，请使用 max_lines"}}, "required": ["path"]},
                ),
                "edit_document": ToolSpec(
                    description="精确文本替换（单次），用于局部修订",
                    category="file",
                    handler=_file_tool_handler(edit_document, "edit_document"),
                    schema={"type": "object", "properties": {"path": {"type": "string"}, "old_text": {"type": "string"}, "new_text": {"type": "string"}}, "required": ["path", "old_text", "new_text"]},
                ),
                "list_documents": ToolSpec(
                    description="列出输出目录中的文档",
                    category="file",
                    handler=_file_tool_handler(list_documents, "list_documents"),
                    schema={"type": "object", "properties": {"pattern": {"type": "string"}, "doc_type": {"type": "string"}}},
                ),
                "export_document": ToolSpec(
                    description="导出文档为 docx/pdf/html/md/txt 格式（默认 docx）",
                    category="file",
                    handler=_file_tool_handler(export_document, "export_document"),
                    schema={"type": "object", "properties": {"path": {"type": "string"}, "format": {"type": "string"}}, "required": ["path"]},
                ),
            })
            logger.info("DG Phase 0 文件工具已注册（5 个工具 + 权限门）")

            # ── DG Phase 1 / Skill: plan_document 工具注册 ─────────────────────
            try:
                from tools.planning_tools import plan_document

                async def _plan_document_handler(params: Dict[str, Any], context: Any) -> List[Dict]:
                    return [await plan_document(
                        requirements=params.get("requirements", ""),
                        doc_type=params.get("doc_type", "report"),
                        context=params.get("context", None),
                    )]

                register_tools(_tool_manager, {
                    "plan_document": ToolSpec(
                        description=(
                            "【文档生成专用】在开始生成文档前，先生成结构化大纲。"
                            "返回章节列表（含标题、描述、检索关键词、依赖关系、预估字数）和生成策略。"
                        ),
                        category="planning",
                        handler=_plan_document_handler,
                        schema={
                            "type": "object",
                            "properties": {
                                "requirements": {"type": "string", "description": "用户需求描述"},
                                "doc_type": {"type": "string", "description": "文档类型: report|guide|summary|proposal|spec|general"},
                                "context": {"type": "string", "description": "可选额外上下文"},
                            },
                            "required": ["requirements"],
                        },
                    ),
                })
                logger.info("plan_document 工具已注册（文档生成 Skill 配套）")
            except Exception as e:
                logger.warning(f"plan_document 工具初始化失败: {e}")
        except Exception as e:
            logger.warning(f"文件工具初始化失败: {e}")

    _orchestrator.inject_tool_manager(_tool_manager)
    logger.info("ReAct ToolManager 已在工具注册完成后注入/刷新")

    # Decisions are resumed from the MySQL-backed durable store, including those committed before a
    # process restart. No HTTP request waits for the resumed tool execution.
    from agents.hitl.runtime import HITLOutboxWorker, HITLResumeWorker, get_hitl_service
    from agents.types import AgentType as HITLAgentType

    hitl_service = get_hitl_service()
    if hitl_service is not None:
        def _resolve_hitl_agent(agent_type: str):
            try:
                return _orchestrator._get_agent(HITLAgentType(agent_type))
            except (ValueError, AttributeError):
                return None

        _hitl_resume_worker = HITLResumeWorker(hitl_service, _resolve_hitl_agent)
        await _hitl_resume_worker.start()
        _orchestrator.inject_resume_handler(_hitl_resume_worker.resume_run)
        _hitl_outbox_worker = HITLOutboxWorker(hitl_service)
        await _hitl_outbox_worker.start()
        logger.info("Durable HITL resume worker started")

    # ── R-AUD01: 审计服务初始化 ───────────────────────────────────────
    try:
        from mcp.audit_service import AuditService
        _audit_service = AuditService(document_store=_document_store)
        _orchestrator.inject_audit_service(_audit_service)
        logger.info("AuditService 已初始化并注入到所有 Agent")
    except Exception as ex:
        logger.warning("AuditService 初始化失败: %s", ex)

    # Long-term memory lifecycle is policy-owned and coordinated by one worker.
    from memory.maintenance import MemoryMaintenanceWorker
    memory_maintenance_worker = MemoryMaintenanceWorker(_memory)
    await memory_maintenance_worker.start()

    async def _cleanup_mcp_connections():
        while True:
            interval_seconds = int(os.getenv("MCP_CLEANUP_INTERVAL_SECONDS", "60"))
            await asyncio.sleep(interval_seconds)
            try:
                if _tool_manager and hasattr(_tool_manager, "cleanup_idle_mcp_connections"):
                    await _tool_manager.cleanup_idle_mcp_connections()
            except Exception as ex:
                logger.warning("MCP idle cleanup failed: %s", ex)

    mcp_cleanup_task = asyncio.create_task(_cleanup_mcp_connections())

    yield

    if _hitl_resume_worker:
        await _hitl_resume_worker.stop()
        _hitl_resume_worker = None
    if _hitl_outbox_worker:
        await _hitl_outbox_worker.stop()
        _hitl_outbox_worker = None
    from api.hitl_routes import set_coordination_resume_handler
    set_coordination_resume_handler(None)
    await memory_maintenance_worker.stop()
    for task in (mcp_cleanup_task,):
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    if _document_worker:
        await _document_worker.stop()
    if _video_worker:
        await _video_worker.close()
        _video_worker = None
    if _media_task_coordinator:
        await _media_task_coordinator.close()
        _media_task_coordinator = None
    await _monitor.stop()
    if _scheduler:
        await _scheduler.stop()
    if _background_runner:
        await _background_runner.stop()
    if _archive_queue:
        await _archive_queue.stop()
    if _tool_manager and hasattr(_tool_manager, "disconnect_all_mcp_servers"):
        await _tool_manager.disconnect_all_mcp_servers()
    if _feishu_ws_client:
        _feishu_ws_client.stop()
    logger.info("DocFlow 已关闭")


# ── FastAPI ───────────────────────────────────────────────────────────────────
app = FastAPI(
    title=DOCFLOW_TITLE,
    version=DOCFLOW_VERSION,
    lifespan=lifespan,
    docs_url=docs_url_from_env("/docs"),
    redoc_url=docs_url_from_env("/redoc"),
    openapi_url=docs_url_from_env("/openapi.json"),
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins_from_env(),
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def reject_oversized_requests(request: FastAPIRequest, call_next):
    max_bytes = int(os.getenv("DOCFLOW_MAX_REQUEST_BYTES", "10485760"))
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > max_bytes:
                return Response("request body too large", status_code=413)
        except ValueError:
            return Response("invalid content-length", status_code=400)
    rate_limit = int(os.getenv("DOCFLOW_RATE_LIMIT_PER_MINUTE", "0") or "0")
    if rate_limit > 0:
        now = time.monotonic()
        client_host = request.client.host if request.client else "unknown"
        key = f"{client_host}:{request.url.path}"
        bucket = _rate_limit_buckets[key]
        bucket[:] = [ts for ts in bucket if now - ts < 60.0]
        if len(bucket) >= rate_limit:
            return Response("rate limit exceeded", status_code=429)
        bucket.append(now)
    return await call_next(request)


# ── 请求/响应模型 ─────────────────────────────────────────────────────────────
class ChatRequest(BaseModel):
    message:     str
    user_id:     str = "anonymous"
    conv_id:     Optional[str] = None
    tenant_id:   str = "default"
    repo_root:   Optional[str] = None
    context_files: List[str] = Field(default_factory=list)


def _build_generated_file(traces: list) -> Optional[Dict[str, Any]]:
    """Build download info from export_document traces for frontend DownloadCard."""
    from tools.export_engine import extract_generated_file
    return extract_generated_file(traces)


def _generated_document_min_chars(user_message: str) -> int:
    try:
        base = int(os.getenv("GENERATED_DOCUMENT_MIN_CHARS", "600"))
    except (TypeError, ValueError):
        base = 600
    lowered = (user_message or "").lower()
    short_markers = ("简短", "简要", "短文", "一句", "一段", "100字", "200字", "brief", "short")
    if any(marker in lowered for marker in short_markers):
        return min(base, 120)
    return max(base, 1)


def _compact_generated_text(text: str) -> str:
    return "".join(str(text or "").split())


def _looks_like_nonfinal_document_text(text: str) -> bool:
    raw = str(text or "")
    lowered = raw.lower()
    if "导出结果" in raw and ("文件名" in raw or "下载" in raw or "format" in lowered):
        return True
    if "文档结构" in raw and ("导出结果" in raw or "文件名" in raw):
        return True
    if "大纲" in raw and any(marker in raw for marker in ("需要您补充", "请您补充", "请提供", "待补充", "先为您规划")):
        return True
    if any(marker in raw for marker in ("需要您补充", "请您补充", "开始逐章生成", "先为您规划大纲")):
        return True
    return False


def _is_substantive_generated_document_text(text: str, user_message: str) -> bool:
    if _looks_like_nonfinal_document_text(text):
        return False
    return len(_compact_generated_text(text)) >= _generated_document_min_chars(user_message)


def _output_file_path(filename: str) -> Optional[Path]:
    if not filename:
        return None
    output_dir = Path(os.getenv("DOCFLOW_OUTPUT_DIR", "./output")).resolve()
    requested = (output_dir / filename).resolve()
    try:
        requested.relative_to(output_dir)
    except ValueError:
        return None
    return requested


def _read_export_text(path: Path) -> Optional[str]:
    if not path.exists() or not path.is_file():
        return None
    suffix = path.suffix.lower()
    try:
        if suffix in {".md", ".txt"}:
            return path.read_text(encoding="utf-8", errors="ignore")
        if suffix == ".html":
            import re as _re
            return _re.sub(r"<[^>]+>", " ", path.read_text(encoding="utf-8", errors="ignore"))
        if suffix in {".docx", ".pdf", ".pptx", ".json"}:
            from core.document_text_extractor import extract_document_text
            return extract_document_text(path, suffix.lstrip("."))
    except Exception as ex:
        logger.warning("generated_file.validation_read_failed path=%s error=%s", path, ex)
        return None
    return None


def _trace_export_source_path(traces: list) -> Optional[Path]:
    from tools.file_tools import _resolve_path

    for trace in reversed(traces or []):
        if getattr(trace, "tool_name", "") != "export_document":
            continue
        if not getattr(trace, "success", False):
            continue
        params = getattr(trace, "params", {}) or {}
        source = params.get("path") or params.get("filename")
        if not source:
            continue
        try:
            return _resolve_path(str(source))
        except Exception:
            return None
    return None


def _generated_file_is_substantive(
    generated_file: Dict[str, Any],
    traces: list,
    user_message: str,
) -> bool:
    source_path = _trace_export_source_path(traces)
    if source_path:
        source_text = _read_export_text(source_path)
        if source_text is not None:
            return _is_substantive_generated_document_text(source_text, user_message)

    exported_path = _output_file_path(str(generated_file.get("filename") or ""))
    if exported_path is None:
        return False
    exported_text = _read_export_text(exported_path)
    if exported_text is None:
        return True
    return _is_substantive_generated_document_text(exported_text, user_message)


async def _generated_file_for_response(
    response_text: str,
    traces: list,
    user_message: str,
) -> Optional[Dict[str, Any]]:
    generated_file = _build_generated_file(traces)
    if generated_file is not None:
        if _generated_file_is_substantive(generated_file, traces, user_message):
            return generated_file
        logger.warning(
            "generated_file.rejected_nonfinal filename=%s",
            generated_file.get("filename"),
        )
        return await _auto_persist_document(
            response_text, traces, user_message, force=True,
        )
    return await _auto_persist_document(response_text, traces, user_message)


async def _auto_persist_document(
    response_text: str,
    traces: list,
    user_message: str,
    *,
    force: bool = False,
) -> Optional[Dict[str, Any]]:
    """自动检测并持久化 LLM 生成的文档内容。

    当 LLM 未通过 write_document 工具保存内容，但在文本回复中生成了
    结构化文档（含 Markdown 标题）时，自动保存并导出。

    Returns:
        生成的文档下载信息，或 None（不满足自动保存条件时）
    """
    # 条件 1：文本回复看起来像一篇实质文档，而不是大纲或导出摘要
    if not _is_substantive_generated_document_text(response_text, user_message):
        return None
    if "## " not in response_text and "# " not in response_text:
        return None

    # 条件 2：用户请求是文档生成类
    # 要求同时包含"动作词 + 目标词"，或显式提到 Word/docx 格式，避免误触发
    action_keywords = (
        "生成", "写", "创建", "输出", "导出", "撰写", "编写",
        "generate", "create", "write", "export", "make", "produce",
    )
    target_keywords = (
        "文档", "报告", "综述", "纪要", "规范", "方案", "计划", "指南", "手册",
        "document", "report", "summary",
    )
    format_keywords = ("word", "docx", ".docx", "word文档", "word 文档")

    msg_lower = user_message.lower()
    # 显式要求 Word/docx 格式 → 直接通过
    has_format = any(kw in msg_lower for kw in format_keywords)
    # 或同时包含动作词和目标词
    has_action = any(kw in msg_lower for kw in action_keywords)
    has_target = any(kw in msg_lower for kw in target_keywords)

    if not (has_format or (has_action and has_target)):
        return None

    # 条件 3：LLM 已通过工具写入内容 → 不覆盖其工作
    has_successful_write = any(
        getattr(t, "tool_name", "") == "write_document" and getattr(t, "success", False)
        for t in (traces or [])
    )
    has_successful_export = any(
        getattr(t, "tool_name", "") == "export_document" and getattr(t, "success", False)
        for t in (traces or [])
    )
    if has_successful_write and has_successful_export and not force:
        return None  # LLM 已完整使用工具链（写+导出）
    if has_successful_write and not force:
        # LLM 已写入内容但未导出：从 trace 中找 LLM 写入的文件直接导出
        from pathlib import Path as _Path
        from tools.file_tools import export_document
        import logging as _logging
        _logger = _logging.getLogger(__name__)
        _logger.info("auto_persist: LLM 已写入文件但未导出，尝试补充导出")
        llm_path = None
        for t in (traces or []):
            if getattr(t, "tool_name", "") == "write_document" and getattr(t, "success", False):
                params = getattr(t, "params", {}) or {}
                llm_path = params.get("path", "")
                if llm_path:
                    break
        if llm_path:
            source_text = None
            try:
                from tools.file_tools import _resolve_path as _resolve_export_source
                source_text = _read_export_text(_resolve_export_source(llm_path))
            except Exception as ex:
                _logger.warning("auto_persist source validation failed: %s", ex)
            if source_text is not None and not _is_substantive_generated_document_text(source_text, user_message):
                _logger.warning("auto_persist: written source is nonfinal, rebuilding from response")
                force = True
            else:
                export_result = await export_document(path=llm_path, fmt="docx")
                if export_result.get("success"):
                    _logger.info(f"auto_persist: 已补充导出 LLM 写入的文件 {llm_path}")
                    return {
                        "filename": export_result.get("path", "").split("/")[-1].split("\\")[-1],
                        "format": "docx",
                        "size": export_result.get("size", 0),
                        "download_url": f"/documents/download/{_Path(llm_path).stem}.docx",
                        "mime_type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    }
        # Existing source could not be used, so rebuild from the response body.
        _logger.info("auto_persist: falling back to response body export")

    # 条件 4：尝试从回复中提取文档标题
    import re as _re
    title_match = _re.search(r'^#\s+(.+?)$', response_text, _re.MULTILINE)
    doc_title = title_match.group(1).strip() if title_match else "生成的文档"
    # 清理标题中的特殊字符，用作文件名
    safe_title = _re.sub(r'[\\/:*?"<>|]', '_', doc_title)[:80]

    # 自动保存并导出
    from tools.file_tools import write_document, export_document
    import logging as _logging
    _logger = _logging.getLogger(__name__)

    try:
        md_path = f"{safe_title}.md"
        # 用 append 模式防覆盖：若 LLM 工具已创建同名文件则追加而非覆写
        write_mode = "overwrite" if force else "append"
        write_result = await write_document(path=md_path, content=response_text, mode=write_mode)
        if not write_result.get("success"):
            _logger.warning(f"auto_persist write failed: {write_result}")
            return None

        export_result = await export_document(path=md_path, fmt="docx")
        if not export_result.get("success"):
            _logger.warning(f"auto_persist export failed: {export_result}")
            return None

        from tools.export_engine import extract_generated_file
        _logger.info(f"auto_persist: 已自动保存并导出 {safe_title}.docx")
        # 构造一个模拟 trace 让 extract_generated_file 能解析
        return {
            "filename": export_result.get("path", f"{safe_title}.docx").split("/")[-1].split("\\")[-1],
            "format": "docx",
            "size": export_result.get("size", 0),
            "download_url": f"/documents/download/{safe_title}.docx",
            "mime_type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        }
    except Exception as e:
        _logger.error(f"auto_persist failed: {e}")
        return None


class ChatResponse(BaseModel):
    conv_id:     str
    response:    str
    intent:      str
    agent_type:  str
    escalated:   bool
    latency_ms:  float
    knowledge_used: bool = False
    reasoning_content: Optional[str] = None
    generated_file: Optional[Dict[str, Any]] = Field(
        None, description="生成的文档下载信息（仅文档生成完成时有值）"
    )
    # R-RF06: 追问建议
    need_clarification: bool = Field(False, description="是否需要追问用户补充信息")
    clarification_reason: str = Field("", description="追问原因")
    clarification_questions: List[str] = Field(default_factory=list, description="建议的追问问题列表")
    missing_slots: List[str] = Field(default_factory=list, description="缺失的关键信息槽位")
    # R-DL02: 终止原因
    termination_reason: Optional[str] = Field(None, description="Agent 执行终止原因")
    status: Optional[str] = Field(None, description="durable run status for non-terminal HITL responses")
    run_id: Optional[str] = None
    gate_ids: List[str] = Field(default_factory=list)
    checkpoint_version: Optional[int] = None


class DocumentUploadResponse(BaseModel):
    doc_id:  str
    task_id: str
    status:  str
    title:   str
    file_type: str


class DocumentSearchInput(BaseModel):
    query:  str
    top_k:  int = 5
    candidate_k: Optional[int] = None
    doc_id: Optional[str] = None


class DocumentSkillInput(BaseModel):
    doc_id:  Optional[str] = None
    content: Optional[str] = None


class DocumentAttachInput(BaseModel):
    conv_id: str


class DocumentChatRequest(BaseModel):
    message: str
    user_id: str = "anonymous"
    tenant_id: str = "default"
    conv_id: Optional[str] = None
    doc_id:  Optional[str] = None
    top_k:   int = 4
    candidate_k: Optional[int] = None
    answer_mode: str = "standard"  # "brief" | "standard" | "detailed"
    show_trace: bool = True        # 是否返回 trace_summary
    permission_level: str = "default"
    web_search_enabled: bool = False
    model: Optional[str] = None    # Phase B: 用户指定模型名
    auto_mode: bool = True          # Phase B: 自动模式（默认开启）
    auto_policy: Optional[str] = None  # balanced | fast | cheap | quality
    use_router: Optional[bool] = None  # None follows server router config; false disables execution router
    repo_root: Optional[str] = None
    context_files: List[str] = Field(default_factory=list)

    @field_validator("answer_mode")
    @classmethod
    def _check_mode(cls, v: str) -> str:
        if v not in ("brief", "standard", "detailed"):
            raise ValueError("answer_mode must be brief, standard, or detailed")
        return v

    @field_validator("permission_level")
    @classmethod
    def _check_permission_level(cls, v: str) -> str:
        if v not in ("default", "admin", "readonly"):
            raise ValueError("permission_level must be default, admin, or readonly")
        return v

    @field_validator("auto_policy")
    @classmethod
    def _check_auto_policy(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        clean = v.strip().lower()
        if clean not in ("balanced", "fast", "cheap", "quality"):
            raise ValueError("auto_policy must be balanced, fast, cheap, or quality")
        return clean

    @field_validator("model")
    @classmethod
    def _check_model(cls, v: Optional[str]) -> Optional[str]:
        if v and v != "auto" and _model_registry is not None and not _model_registry.validate(v):
            available = _model_registry.list_names()
            raise ValueError(f"不支持的模型: {v}，可用: {', '.join(available)}")
        return v


class CustomModelInput(BaseModel):
    name: str
    provider: str = "openai-compatible"
    api_key: str
    base_url: str
    model_id: str
    context_window: int = 4096
    max_output_tokens: Optional[int] = None
    capabilities: List[str] = Field(default_factory=lambda: ["chat"])

    @field_validator("name", "provider", "api_key", "base_url", "model_id")
    @classmethod
    def _required_non_empty(cls, v: str) -> str:
        clean = (v or "").strip()
        if not clean:
            raise ValueError("custom model fields cannot be empty")
        return clean

    @field_validator("context_window")
    @classmethod
    def _valid_context_window(cls, v: int) -> int:
        if v < 1024 or v > 2_000_000:
            raise ValueError("context_window must be between 1024 and 2000000")
        return v

    @field_validator("max_output_tokens")
    @classmethod
    def _valid_max_output_tokens(cls, v: Optional[int]) -> Optional[int]:
        if v is not None and (v < 256 or v > 262144):
            raise ValueError("max_output_tokens must be between 256 and 262144")
        return v


class AgentMemorySearchInput(BaseModel):
    query: str
    top_k: int = 5
    user_id: Optional[str] = None
    tenant_id: Optional[str] = None
    conv_id: Optional[str] = None
    doc_id: Optional[str] = None
    agent_type: Optional[str] = None
    memory_type: Optional[str] = None


class MultimodalUploadInput(BaseModel):
    filename: str
    content_type: str = ""
    content: str = ""


class MultimodalNormalizeInput(BaseModel):
    text: str = ""
    uploads: List[MultimodalUploadInput] = []


class ReActPlanInput(BaseModel):
    message: str
    user_id: str = "anonymous"
    tenant_id: str = "default"
    conv_id: Optional[str] = None
    doc_id: Optional[str] = None
    top_k: int = 5
    max_steps: int = 3
    web_search_enabled: bool = False
    permission_level: str = "default"


class ReActExecuteInput(ReActPlanInput):
    request_id: Optional[str] = None


class MCPServerInput(BaseModel):
    """MCP 服务器配置输入模型。"""
    name: str = Field(..., min_length=1, max_length=64)
    transport: str = "stdio"
    command: str = ""
    args: List[str] = Field(default_factory=list)
    env: List[str] = Field(default_factory=list)
    endpoint: str = ""
    headers_env: Dict[str, str] = Field(default_factory=dict)
    allowed_agents: List[str] = Field(default_factory=lambda: ["general", "technical", "review"])
    trusted: bool = False
    tool_policy: Dict[str, Dict[str, Any]] = Field(default_factory=dict)


class MCPServerTestInput(BaseModel):
    """MCP 服务器连接测试输入。"""
    transport: str = "stdio"
    command: str = ""
    args: List[str] = Field(default_factory=list)
    env: List[str] = Field(default_factory=list)
    endpoint: str = ""
    headers_env: Dict[str, str] = Field(default_factory=dict)


class SkillUpdateInput(BaseModel):
    """Skill 更新输入（PATCH 语义）。

    Phase 1 (R-SC02): enabled 字段持久化到 skill_config.json。
    Phase 2 (R-SC05): 扩展支持更新 frontmatter + body 内容。
    """
    display_name: Optional[str] = None
    description: Optional[str] = None
    when_to_use: Optional[str] = None
    skill_body: Optional[str] = None
    allowed_tools: Optional[list[str]] = None
    allowed_agents: Optional[list[str]] = None
    category: Optional[str] = None
    tags: Optional[list[str]] = None
    enabled: Optional[bool] = None


class SkillCreateInput(BaseModel):
    """Phase 2 (R-SC03): 创建自定义 Skill 的输入。"""
    name: str = Field(..., pattern=r"^[A-Za-z0-9_]+$")
    display_name: str = ""
    description: str = Field(..., min_length=1)
    when_to_use: str = Field(..., min_length=1)
    skill_body: str = ""
    allowed_tools: list[str] = []
    allowed_agents: list[str] = []
    category: str = ""
    tags: list[str] = []


class SkillContentTooLargeError(ValueError):
    """Skill 内容超过 MAX_SKILL_CONTENT_CHARS 上限。"""


def _default_skill_body(name: str) -> str:
    """生成 SKILL.md body 模板（对标 Codex init_skill.py）。"""
    return f"""# {name} Skill\n\n[TODO: 填写此 Skill 的具体操作步骤和注意事项]\n\n## 使用方式\n\n1. [TODO: 步骤 1]\n2. [TODO: 步骤 2]\n\n## 注意事项\n\n- [TODO: 注意事项 1]\n"""














def _build_skill_md(frontmatter: dict, body: str) -> str:
    """构建完整的 SKILL.md 内容，使用 flow-style 列表格式。"""
    import yaml

    def _list_representer(dumper, data):
        if len(data) <= 5:
            return dumper.represent_sequence(
                "tag:yaml.org,2002:seq", data, flow_style=True
            )
        return dumper.represent_sequence(
            "tag:yaml.org,2002:seq", data, flow_style=False
        )

    yaml.add_representer(list, _list_representer)
    try:
        yaml_str = yaml.dump(
            frontmatter,
            allow_unicode=True,
            default_flow_style=False,
            sort_keys=False,
        )
    finally:
        yaml.add_representer(list, yaml.Dumper.represent_list)

    return f"---\n{yaml_str}---\n\n{body}"





def _update_skill_md(skill, payload) -> None:
    """更新 SKILL.md 文件的 frontmatter 和 body。"""
    from agents.skill_scanner import _parse_frontmatter, max_skill_content_chars

    skill_path = skill.dir / "SKILL.md"
    raw = skill_path.read_text(encoding="utf-8")
    frontmatter, _existing_body = _parse_frontmatter(raw)

    if payload.display_name is not None:
        frontmatter["display_name"] = payload.display_name
    if payload.description is not None:
        frontmatter["description"] = payload.description
    if payload.when_to_use is not None:
        frontmatter["when_to_use"] = payload.when_to_use
    if payload.allowed_tools is not None:
        frontmatter["allowed_tools"] = payload.allowed_tools
    if payload.allowed_agents is not None:
        frontmatter["allowed_agents"] = payload.allowed_agents
    if payload.category is not None:
        frontmatter["category"] = payload.category
    if payload.tags is not None:
        frontmatter["tags"] = payload.tags

    new_body = payload.skill_body if payload.skill_body is not None else _existing_body
    new_content = _build_skill_md(frontmatter, new_body)

    if len(new_content) > max_skill_content_chars():
        raise SkillContentTooLargeError(
            f"SKILL.md exceeds MAX_SKILL_CONTENT_CHARS ({len(new_content)} chars)"
        )
    skill_path.write_text(new_content, encoding="utf-8")


# ── 路由 ──────────────────────────────────────────────────────────────────────
@app.get("/health")
async def health():
    """结构化健康检查（R-EH05）：返回 ChromaDB/Redis/LLM/Worker 各组件状态。"""
    from monitor.health_checker import HealthChecker

    if _orchestrator is None:
        raise HTTPException(503, "服务未就绪")

    chroma_client = _document_kb._client if _document_kb else None
    redis_client = getattr(_document_worker, '_redis', None) if _document_worker else None
    llm_client = _orchestrator._client if hasattr(_orchestrator, '_client') else None
    worker = _document_worker

    checker = HealthChecker(
        chroma_client=chroma_client,
        redis_client=redis_client,
        llm_client=llm_client,
        document_worker=worker,
        media_worker=_video_worker,
        object_store=_object_store,
    )
    return await checker.check_all()


def _env_flag(name: str, default: str = "0") -> bool:
    return os.getenv(name, default).strip().lower() in {"1", "true", "yes", "on"}


def runtime_capabilities_snapshot() -> Dict[str, Any]:
    """Return effective feature state without conflating it with liveness."""
    hitl_mode = os.getenv("HITL_RISK_MODE", "disabled").strip().lower()
    rag_mode = os.getenv("RAG_ONLINE_ALIGNMENT_MODE", "disabled").strip().lower()
    mcp_status = (
        _tool_manager.get_mcp_runtime_status()
        if _tool_manager is not None and hasattr(_tool_manager, "get_mcp_runtime_status")
        else {
            "enabled": _env_flag("MCP_ENABLED"),
            "status": "initializing" if _env_flag("MCP_ENABLED") else "disabled",
            "connected": [],
            "startup": {},
        }
    )
    hitl_dependencies = {
        "checkpoint": _env_flag("HITL_CHECKPOINT_ENABLED"),
        "unified_api": _env_flag("HITL_UNIFIED_API_ENABLED"),
        "cursor_signing_key": bool(os.getenv("HITL_CURSOR_SIGNING_KEY", "").strip()),
        "encryption_keyring": bool(
            os.getenv("DOCFLOW_DATA_ENCRYPTION_KEYS_PATH", "").strip()
            and Path(os.getenv("DOCFLOW_DATA_ENCRYPTION_KEYS_PATH", "")).is_file()
        ),
    }
    hitl_ready = hitl_mode != "disabled" and all(hitl_dependencies.values())
    rag_ready = rag_mode != "disabled" and _document_skill_service is not None
    context_fork_enabled = _env_flag("PARALLEL_AGENT_CONTEXT_FORK_ENABLED")
    context_package_enabled = _env_flag("CONTEXT_PACKAGE_ENABLED")
    dag_execution_mode = os.getenv("AGENT_HARNESS_DAG_EXECUTION_MODE", "shared").strip().lower()
    context_fork_ready = context_fork_enabled and dag_execution_mode == "isolated"
    context_package_dependencies = {
        "memory_scope_policy": _env_flag("MEMORY_SCOPE_POLICY_ENABLED"),
        "strict_session_link": _env_flag("REQUIRE_SESSION_LINK_STRICT"),
    }
    context_package_ready = context_package_enabled and all(context_package_dependencies.values())
    dead_loop_enabled = _env_flag("DEAD_LOOP_DETECTION_ENABLED")
    knowledge_evolution_mode = os.getenv("AGENT_EVOLUTION_MODE", "disabled").strip().lower()
    knowledge_evolution_dependencies = {
        "event_collection": os.getenv(
            "AGENT_EVOLUTION_EVENT_COLLECTION_ENABLED", "1"
        ).strip().lower() in {"1", "true", "yes", "on"},
        "candidate_store": os.getenv(
            "AGENT_EVOLUTION_CANDIDATE_STORE_ENABLED", "1"
        ).strip().lower() in {"1", "true", "yes", "on"},
        "validation_to_staged": os.getenv(
            "AGENT_EVOLUTION_VALIDATION_PROMOTION_ENABLED", "1"
        ).strip().lower() in {"1", "true", "yes", "on"},
    }
    knowledge_evolution_ready = (
        knowledge_evolution_mode in {"candidate_only", "demo"}
        and all(knowledge_evolution_dependencies.values())
    )
    evidence_board_mode = os.getenv("EVIDENCE_BOARD_MODE", "disabled").strip().lower()
    evidence_board_dependencies = {
        "review_policy": Path(
            os.getenv(
                "EVIDENCE_BOARD_REVIEW_POLICY_PATH",
                "config/coordination/review_policies.yaml",
            )
        ).is_file(),
        "agent_registry": Path(
            os.getenv(
                "EVIDENCE_BOARD_AGENT_REGISTRY_PATH",
                "config/coordination/agent_registry.yaml",
            )
        ).is_file(),
        "encryption": bool(
            os.getenv("DOCFLOW_DATA_ENCRYPTION_KEY", "").strip()
            or os.getenv("DOCFLOW_DATA_ENCRYPTION_KEYS_PATH", "").strip()
        ),
        "hitl_checkpoint": _env_flag("HITL_CHECKPOINT_ENABLED"),
        "hitl_unified_api": _env_flag("HITL_UNIFIED_API_ENABLED"),
        "single_host": os.getenv("DOCFLOW_DEPLOYMENT_TOPOLOGY", "single_host").strip().lower()
        in {"single_host", "single-host", "local", "development"},
        "runtime": bool(
            _orchestrator is not None
            and getattr(_orchestrator, "_coordination_service", None) is not None
        ),
    }
    evidence_board_ready = evidence_board_mode != "disabled" and all(
        evidence_board_dependencies.values()
    )
    capabilities = {
        "evidence_board": {
            "implementation_status": "implemented",
            "status": (
                "enabled"
                if evidence_board_ready
                else "disabled" if evidence_board_mode == "disabled" else "degraded"
            ),
            "mode": evidence_board_mode,
            "effective_mode": evidence_board_mode if evidence_board_ready else "disabled",
            "dependencies": evidence_board_dependencies,
            "disabled_reason": (
                "EVIDENCE_BOARD_MODE is disabled"
                if evidence_board_mode == "disabled"
                else "policy, registry, encryption, single-host topology, or runtime is unavailable"
                if not evidence_board_ready
                else ""
            ),
        },
        "hitl": {
            "status": "enabled" if hitl_ready else ("disabled" if hitl_mode == "disabled" else "degraded"),
            "mode": hitl_mode,
            "effective_mode": hitl_mode if hitl_ready else "disabled",
            "dependencies": hitl_dependencies,
            "disabled_reason": (
                "HITL_RISK_MODE is disabled" if hitl_mode == "disabled"
                else "required checkpoint, API, signing key, or keyring is unavailable" if not hitl_ready
                else ""
            ),
            "checkpoint_enabled": _env_flag("HITL_CHECKPOINT_ENABLED"),
            "unified_api_enabled": _env_flag("HITL_UNIFIED_API_ENABLED"),
            "dag_gate_enabled": _env_flag("HITL_DAG_GATE_ENABLED"),
            "feedback_learning_enabled": _env_flag("HITL_FEEDBACK_LEARNING_ENABLED"),
            "knowledge_promotion_enabled": _env_flag("HITL_KNOWLEDGE_PROMOTION_ENABLED"),
        },
        "context_fork": {
            "status": "enabled" if context_fork_ready else ("disabled" if not context_fork_enabled else "degraded"),
            "effective_mode": "isolated" if context_fork_ready else "disabled",
            "dependencies": {"dag_execution_mode": dag_execution_mode},
            "disabled_reason": (
                "PARALLEL_AGENT_CONTEXT_FORK_ENABLED is false" if not context_fork_enabled
                else "AGENT_HARNESS_DAG_EXECUTION_MODE must be isolated" if not context_fork_ready
                else ""
            ),
        },
        "context_package": {
            "status": "enabled" if context_package_ready else ("disabled" if not context_package_enabled else "degraded"),
            "effective_mode": "strict" if context_package_ready else "disabled",
            "dependencies": context_package_dependencies,
            "disabled_reason": (
                "CONTEXT_PACKAGE_ENABLED is false" if not context_package_enabled
                else "memory scope policy and strict session link are required" if not context_package_ready
                else ""
            ),
        },
        "dead_loop_detector": {
            "status": "enabled" if dead_loop_enabled else "disabled",
            "effective_mode": "enforce" if dead_loop_enabled else "disabled",
            "disabled_reason": "DEAD_LOOP_DETECTION_ENABLED is false" if not dead_loop_enabled else "",
            "thresholds": {
                "same_tool": int(os.getenv("DEAD_LOOP_SAME_TOOL_THRESHOLD", "3")),
                "same_params": int(os.getenv("DEAD_LOOP_SAME_PARAMS_THRESHOLD", "2")),
                "no_new_info": int(os.getenv("DEAD_LOOP_NO_NEW_INFO_THRESHOLD", "3")),
                "all_fail": int(os.getenv("DEAD_LOOP_ALL_FAIL_THRESHOLD", "3")),
            },
        },
        "knowledge_evolution": {
            "implementation_status": "implemented",
            "status": (
                "enabled"
                if knowledge_evolution_ready
                else "disabled" if knowledge_evolution_mode == "disabled" else "degraded"
            ),
            "mode": knowledge_evolution_mode,
            "effective_mode": knowledge_evolution_mode if knowledge_evolution_ready else "disabled",
            "dependencies": knowledge_evolution_dependencies,
            "auto_promotion_enabled": _env_flag("AGENT_EVOLUTION_AUTO_PROMOTION_ENABLED"),
            "online_injection_enabled": False,
            "disabled_reason": (
                "AGENT_EVOLUTION_MODE is disabled"
                if knowledge_evolution_mode == "disabled"
                else "event, candidate, or validation-to-staged dependency is disabled"
                if not knowledge_evolution_ready
                else ""
            ),
        },
        "mcp": {
            **mcp_status,
            "effective_mode": mcp_status.get("status", "disabled"),
            "registry": mcp_status.get("registry_path")
            or os.getenv("MCP_SERVER_REGISTRY", "config/mcp_servers.json"),
        },
        "rag_online_alignment": {
            "status": "enabled" if rag_ready else ("disabled" if rag_mode == "disabled" else "degraded"),
            "mode": rag_mode,
            "effective_mode": rag_mode if rag_ready else "disabled",
            "policy_version": os.getenv("RAG_RETRIEVAL_POLICY_VERSION", "rse00-v1"),
            "dependencies": {"document_skill_service": _document_skill_service is not None},
            "disabled_reason": (
                "RAG_ONLINE_ALIGNMENT_MODE is disabled" if rag_mode == "disabled"
                else "document skill service is unavailable" if not rag_ready else ""
            ),
        },
    }
    return {
        "name": DOCFLOW_NAME,
        "version": DOCFLOW_VERSION,
        "environment": os.getenv("DOCFLOW_ENV", "production"),
        "capabilities": capabilities,
    }


@app.get(
    "/admin/runtime-capabilities",
    tags=["Admin"],
    dependencies=[Depends(require_admin)],
)
async def runtime_capabilities():
    return runtime_capabilities_snapshot()


@app.post("/chat", response_model=ChatResponse)
async def chat(req: ChatRequest, principal: Principal = Depends(require_user)):
    """
    主对话接口。完整流程：
      记忆读取 → 意图识别 → Agent 路由 → 执行 → 记忆写入
    """
    if _orchestrator is None or _memory is None:
        raise HTTPException(503, "服务未就绪")

    from agents.base import Request as OrcReq
    from memory.conversation_memory import MsgRole

    bind_principal_user_and_permission(req, principal)
    conv_id = req.conv_id or str(uuid.uuid4())
    request_id = str(uuid.uuid4())[:8]

    # 1. 读取记忆上下文
    mem_ctx = await _get_memory_context(
        _memory,
        user_id=req.user_id,
        conv_id=conv_id,
        query=req.message,
        tenant_id=getattr(req, "tenant_id", "default"),
    )

    # 2. 构建编排请求（含对话历史，用于意图识别上下文）
    history = [
        {"role": m.role.value, "content": m.content}
        for m in mem_ctx.recent_messages[-5:]
    ] if mem_ctx.recent_messages else None

    # ── MCP 自动连接 ──────────────────────────────────────────────
    logger.info("MCP auto-connect check: tm=%s enabled=%s", 
                _tool_manager is not None,
                getattr(_tool_manager, '_mcp_enabled', False) if _tool_manager else 'N/A')
    if _tool_manager is not None and getattr(_tool_manager, '_mcp_enabled', False):
        try:
            registry = getattr(_tool_manager, '_mcp_registry', None)
            if registry is not None:
                scope_id = f"{req.user_id}:{conv_id}"
                for server in registry.list():
                    if not server.enabled or not server.auto_connect:
                        continue
                    key = (scope_id, server.name)
                    if key not in getattr(_tool_manager, '_mcp_connections', {}):
                        logger.info("MCP auto-connect: %s for %s", server.name, scope_id)
                        await _tool_manager.connect_mcp_server(
                            server.name,
                            context={"user_id": req.user_id, "conv_id": conv_id},
                        )
        except Exception as ex:
            logger.warning("MCP auto-connect skipped: %s", ex)

    # ReAct 循环：Agent 内部自行检索
    context_files = _clean_context_files(getattr(req, "context_files", None))
    ide_context = _ide_context_prompt(None, context_files)

    full_context = "\n\n".join(part for part in [mem_ctx.to_prompt_text(), ide_context] if part)
    react_result = None  # ReAct traces 从 result.react_traces 获取
    knowledge_used = False  # Agent 内部检索后通过 react_traces 判断

    # ── R-DP01: 输入 PII 脱敏（在 InputGuard 之前执行）──────────
    message = req.message
    if _pii_sanitizer is not None:
        pii_result = _pii_sanitizer.sanitize(message)
        if pii_result.pii_detected:
            message = pii_result.sanitized_text

    # ── Guardrail L1: 输入内容安全过滤 ──────────────────────────────
    if _input_guard is not None:
        input_result = await _input_guard.check(message, context={
            "user_id": req.user_id,
            "conv_id": conv_id,
        })
        if not input_result.allowed:
            return ChatResponse(
                conv_id=conv_id,
                response="抱歉，您的请求包含不符合内容安全策略的信息，无法处理。",
                intent="other",
                agent_type="guard",
                escalated=False,
                latency_ms=input_result.latency_ms,
            )

    orch_req = OrcReq(
        message=message,
        user_id=req.user_id,
        conv_id=conv_id,
        tenant_id=getattr(req, "tenant_id", "default"),
        context=full_context,
        history=history,
        request_id=request_id,
        scratchpad={"context_files": context_files} if context_files else {},
        permission_level=getattr(req, "permission_level", "default"),
    )

    # 3. 执行
    result = await _orchestrator.run(orch_req)
    hitl_payload = _hitl_result_payload(result)
    if hitl_payload is not None:
        return ChatResponse(
            conv_id=conv_id,
            response=str(result.response),
            intent=result.intent.value if result.intent else "other",
            agent_type=result.agent_type.value,
            escalated=False,
            latency_ms=round(result.latency_ms, 1),
            status=hitl_payload["status"],
            run_id=hitl_payload["run_id"],
            gate_ids=hitl_payload["gate_ids"],
            checkpoint_version=hitl_payload["checkpoint_version"],
        )
    trace_list = list(getattr(result, 'react_traces', None) or [])
    response_text = str(result.response)

    # ── Guardrail L3: 输出内容安全过滤 ──────────────────────────────
    if _output_guard is not None:
        try:
            output_result = await _output_guard.check(
                response_text=response_text,
                tool_traces=trace_list,
                user_id=req.user_id,
                conv_id=conv_id,
            )
            if output_result.pii_findings:
                response_text = output_result.sanitized_text or response_text
            if output_result.moderated:
                if _output_guard.policy == "block":
                    response_text = (
                        "抱歉，生成的回答包含不符合内容安全策略的信息，已被拦截。"
                    )
            if output_result.consistency_findings:
                response_text = output_result.corrected_text or response_text
        except Exception as ex:
            logger.warning("OutputGuard check failed (fail-open): %s", ex)

    # 4. 写入记忆
    await _add_memory_message(_memory, req.user_id, conv_id, MsgRole.USER, req.message,
                              tenant_id=getattr(req, "tenant_id", "default"))
    await _add_memory_message(_memory, req.user_id, conv_id, MsgRole.ASSISTANT, response_text,
                              tenant_id=getattr(req, "tenant_id", "default"))
    _record_agent_memories(
        user_id=req.user_id,
        conv_id=conv_id,
        message=req.message,
        result=result,
        evidence=react_result.evidence_items() if react_result else [],
        tool_trace_ids=react_result.trace_ids() if react_result else [],
        tenant_id=getattr(req, "tenant_id", "default"),
    )

    # 5. 异步更新用户画像（不阻塞响应）
    asyncio.create_task(_update_memory_profile(
        _memory, req.user_id, conv_id,
        tenant_id=getattr(req, "tenant_id", "default"),
    ))

    # 6. 提交归档任务到可靠队列（Phase I: R-MDQ05）
    if _agent_memory and _archive_queue:
        await _enqueue_memory_archive(
            _archive_queue, req.user_id, conv_id,
            tenant_id=getattr(req, "tenant_id", "default"),
        )
    elif _agent_memory:
        # Fallback: 旧 fire-and-forget 模式
        asyncio.create_task(
            _memory.archive_session_to_agent_memory(
                _agent_memory, req.user_id, conv_id,
                tenant_id=getattr(req, "tenant_id", "default"),
            )
        )

    # R-RF06: 提取追问信息
    clarification = getattr(result, 'clarification', None)
    # R-DL02: 提取终止原因
    _termination_reason = None
    if result.agent_outputs:
        _first_output = result.agent_outputs[0]
        _tr = getattr(_first_output, 'termination_reason', None)
        if _tr is not None and hasattr(_tr, 'value'):
            _termination_reason = _tr.value
    return ChatResponse(
        conv_id=conv_id,
        response=response_text,
        intent=result.intent.value if result.intent else "other",
        agent_type=result.agent_type.value,
        escalated=result.escalated,
        latency_ms=round(result.latency_ms, 1),
        termination_reason=_termination_reason,
        knowledge_used=(
            any(getattr(t, 'tool_name', '') in {"knowledge_search", "doc_search"}
                and getattr(t, 'success', False)
                for t in (result.react_traces or []))
            if result.react_traces
            else knowledge_used
        ),
        reasoning_content=_collect_reasoning_content(
            result,
            [],
        ),
        generated_file=await _generated_file_for_response(
            result.response, trace_list, req.message,
        ),
        # R-RF06: 追问建议
        need_clarification=clarification.needed if clarification else False,
        clarification_reason=clarification.reason if clarification else "",
        clarification_questions=clarification.questions if clarification else [],
        missing_slots=clarification.missing_slots if clarification else [],
    )


# ── SSE 流式响应端点（R-MA07）─────────────────────────────────────────────────

async def _sse_event(event_type: str, data: dict) -> str:
    """构建 SSE 事件字符串。"""
    import json as _json
    return f"event: {event_type}\ndata: {_json.dumps(data, ensure_ascii=False)}\n\n"


def _reasoning_streaming_enabled() -> bool:
    return os.getenv("REASONING_STREAMING_ENABLED", "1").lower() in ("1", "true", "yes", "on")


def _max_reasoning_response_chars() -> int:
    try:
        return max(0, int(os.getenv("MAX_REASONING_RESPONSE_CHARS", "8000")))
    except ValueError:
        return 8000


def _collect_reasoning_content(result: Any, traces: Optional[List[Any]] = None) -> Optional[str]:
    from agents.base import _join_reasoning_parts

    parts: List[Optional[str]] = [getattr(result, "reasoning_content", None)]
    for trace in traces or []:
        parts.append(getattr(trace, "reasoning_content", None))
    return _join_reasoning_parts(parts, limit=_max_reasoning_response_chars())


def _hitl_result_payload(result: Any) -> Optional[Dict[str, Any]]:
    interruption = getattr(result, "interrupted", None)
    if interruption is None:
        for output in getattr(result, "agent_outputs", None) or []:
            interruption = getattr(output, "interrupted", None)
            if interruption is not None:
                break
    if interruption is None:
        return None
    nested = getattr(interruption, "interrupted", None)
    if nested is not None:
        interruption = nested
    if isinstance(interruption, dict):
        return {
            "status": str(interruption.get("status") or "waiting_human"),
            "run_id": str(interruption.get("run_id") or ""),
            "execution_id": interruption.get("execution_id"),
            "gate_ids": list(interruption.get("gate_ids") or []),
            "checkpoint_id": interruption.get("checkpoint_id"),
            "checkpoint_version": interruption.get("checkpoint_version"),
        }
    status_value = getattr(getattr(interruption, "status", None), "value", None)
    return {
        "status": status_value or "waiting_human",
        "run_id": getattr(interruption, "run_id", ""),
        "execution_id": getattr(interruption, "execution_id", None),
        "gate_ids": list(getattr(interruption, "gate_ids", []) or []),
        "checkpoint_id": getattr(interruption, "checkpoint_id", None),
        "checkpoint_version": getattr(interruption, "checkpoint_version", None),
    }


async def _stream_chat(
    message: str,
    user_id: str,
    conv_id: str,
    use_router: Optional[bool] = None,
    *,
    tenant_id: str = "default",
    doc_id: Optional[str] = None,
    top_k: int = 3,
    answer_mode: str = "standard",
    permission_level: str = "default",
    web_search_enabled: bool = False,
    model: Optional[str] = None,
    auto_mode: bool = True,
    auto_policy: Optional[str] = None,
    repo_root: Optional[str] = None,
    context_files: Any = None,
) -> AsyncGenerator[str, None]:
    """SSE 流式返回聊天进度、可选 token delta 和最终结果。"""
    from agents.base import Request as OrcReq
    from memory.conversation_memory import MsgRole

    cancel_event = asyncio.Event()
    heartbeat_task = None
    agent_task = None

    try:
        if _orchestrator is None or _memory is None:
            yield await _sse_event("error", {"message": "服务未就绪"})
            return

        request_id = str(uuid.uuid4())[:8]
        streaming_enabled = _reasoning_streaming_enabled()
        should_use_router = _should_use_execution_router(use_router)

        # 1. 记忆读取
        mem_ctx = await _get_memory_context(
            _memory,
            user_id=user_id,
            conv_id=conv_id,
            query=message,
            doc_id=doc_id,
            tenant_id=tenant_id,
            allowed_doc_ids=[doc_id] if doc_id else None,
        )

        history = [
            {"role": m.role.value, "content": m.content}
            for m in mem_ctx.short_term_messages[-5:]
        ] if mem_ctx.short_term_messages else None

        # 2. Router 阶段（如果启用）
        if should_use_router:
            yield await _sse_event("progress", {
                "stage": "routing", "message": "正在评估请求复杂度…",
            })

        # 3. ReAct 工具执行
        yield await _sse_event("progress", {
            "stage": "executing", "message": "正在检索和分析文档…",
        })
        clean_context_files = _clean_context_files(context_files)
        ide_context = _ide_context_prompt(None, clean_context_files)

        react_result = None
        evidence_items: List[Dict[str, Any]] = []
        knowledge_used = False
        full_context = "\n\n".join(part for part in [mem_ctx.to_prompt_text(), ide_context] if part)
        evidence_chunks = _evidence_chunks_from_items(evidence_items)

        # ── R-DP01: 输入 PII 脱敏（在 InputGuard 之前执行）──────
        if _pii_sanitizer is not None:
            pii_result = _pii_sanitizer.sanitize(message)
            if pii_result.pii_detected:
                message = pii_result.sanitized_text

        # ── Guardrail L1: 输入内容安全过滤 ──────────────────────────
        if _input_guard is not None:
            input_result = await _input_guard.check(message, context={
                "user_id": user_id,
                "conv_id": conv_id,
            })
            if not input_result.allowed:
                yield await _sse_event("error", {
                    "message": "抱歉，您的请求包含不符合内容安全策略的信息，无法处理。",
                })
                return

        react_result, evidence_items = await _preload_document_evidence(
            query=message,
            top_k=top_k,
            candidate_k=None,
            doc_id=doc_id,
            user_id=user_id,
            tenant_id=tenant_id,
            conv_id=conv_id,
            request_id=request_id,
        )
        evidence_chunks = _evidence_chunks_from_items(evidence_items)
        full_context = _inject_document_evidence_context(
            full_context,
            evidence_chunks,
            require_evidence=_rag_evidence_required(doc_id),
        )

        orch_req = OrcReq(
            message=message, user_id=user_id, conv_id=conv_id,
            tenant_id=tenant_id,
            context=full_context, history=history, request_id=request_id,
            answer_mode=answer_mode,
            doc_id=doc_id,
            scratchpad={"context_files": clean_context_files} if clean_context_files else {},
            permission_level=permission_level,
            web_search_enabled=web_search_enabled,
        )
        _apply_model_selection(
            orch_req,
            model=model,
            auto_mode=auto_mode,
            auto_policy=auto_policy,
        )

        # ── R-DRS01: 领域风险分类 ───────────────────────────────────
        if _domain_risk_classifier is not None:
            try:
                domain_risk = await _domain_risk_classifier.classify(
                    message, history=history,
                )
                orch_req.domain_risk = domain_risk
                orch_req.route_trace["domain_risk"] = {
                    "domain": domain_risk.domain.value,
                    "risk_level": domain_risk.risk_level.value,
                    "confidence": domain_risk.confidence,
                    "stage": domain_risk.stage,
                    "subcategory": domain_risk.subcategory,
                }
            except Exception as ex:
                logger.warning("领域风险分类失败，跳过风险判定: %s", ex)

        # 5. 执行 Agent
        if streaming_enabled:
            event_queue: asyncio.Queue[tuple[str, Dict[str, Any]]] = asyncio.Queue()

            async def on_thought_delta(delta: str) -> None:
                await event_queue.put(("thinking_delta", {
                    "delta": delta,
                    "request_id": request_id,
                }))

            async def on_answer_delta(delta: str) -> None:
                await event_queue.put(("answer_delta", {
                    "delta": delta,
                    "request_id": request_id,
                }))

            async def run_agent():
                return await _run_orchestrator_request(
                    orch_req,
                    use_router=should_use_router,
                    evidence_chunks=evidence_chunks,
                    cancel_event=cancel_event,
                    on_thought_delta=on_thought_delta,
                    on_answer_delta=on_answer_delta,
                )

            agent_task = asyncio.create_task(run_agent())
            thinking_started = False
            thinking_ended = False
            answer_started = False
            thinking_chars = 0
            answer_chars = 0

            while not agent_task.done() or not event_queue.empty():
                try:
                    event_type, data = await asyncio.wait_for(event_queue.get(), timeout=15)
                except asyncio.TimeoutError:
                    yield await _sse_event("heartbeat", {})
                    continue

                if event_type == "thinking_delta" and not thinking_started:
                    thinking_started = True
                    yield await _sse_event("thinking_start", {
                        "request_id": request_id,
                        "message": "正在思考...",
                    })
                if event_type == "answer_delta" and not answer_started:
                    if thinking_started and not thinking_ended:
                        thinking_ended = True
                        yield await _sse_event("thinking_end", {
                            "request_id": request_id,
                            "total_chars": thinking_chars,
                        })
                    answer_started = True
                    yield await _sse_event("answer_start", {
                        "request_id": request_id,
                        "message": "正在生成回答...",
                    })

                if event_type == "thinking_delta":
                    thinking_chars += len(str(data.get("delta") or ""))
                if event_type == "answer_delta":
                    answer_chars += len(str(data.get("delta") or ""))

                yield await _sse_event(event_type, data)

            result = await agent_task

            if thinking_started and not thinking_ended:
                yield await _sse_event("thinking_end", {
                    "request_id": request_id,
                    "total_chars": thinking_chars,
                })
            if answer_started:
                yield await _sse_event("answer_end", {
                    "request_id": request_id,
                    "total_chars": answer_chars,
                })
        else:
            result = await _run_orchestrator_request(
                orch_req,
                use_router=should_use_router,
                evidence_chunks=evidence_chunks,
                cancel_event=cancel_event,
            )

        hitl_payload = _hitl_result_payload(result)
        if hitl_payload is not None:
            yield await _sse_event("run_interrupted", {
                **hitl_payload,
                "conv_id": conv_id,
                "content": str(result.response),
            })
            return

        # 6. 审查阶段（执行后）
        yield await _sse_event("progress", {
            "stage": "reviewing", "message": "正在审查回答质量…",
        })

        # 7. 写入记忆
        response_text = str(result.response)
        if _agent_outputs_all_failed(result) and react_result:
            fallback_response = _document_evidence_fallback(
                message,
                evidence_items,
                error=_agent_failure_summary(result),
            )
            if fallback_response:
                logger.warning(
                    "Stream chat agent failed; returning evidence fallback for request %s",
                    request_id,
                )
                response_text = fallback_response
                try:
                    result.response = response_text
                except Exception:
                    pass

        response_text, refused_without_evidence = _apply_no_evidence_refusal(
            response_text,
            doc_id=doc_id,
            evidence_items=evidence_items,
            result=result,
        )
        if refused_without_evidence:
            orch_req.route_trace["no_evidence_refusal"] = True

        response_answerability = _response_answerability(
            getattr(orch_req, "route_trace", {}) or {},
            list(react_result.traces if react_result else [])
            + list(getattr(result, "react_traces", None) or []),
            evidence_items,
            query=message,
        )
        response_text, conflict_guarded = _apply_conflict_answerability_guard(
            response_text,
            answerability=response_answerability,
            query=message,
        )
        if conflict_guarded:
            orch_req.route_trace["conflict_answerability_guard"] = True

        response_text, video_evidence_validation = _apply_video_evidence_guard(
            response_text,
            evidence_items,
        )
        if video_evidence_validation.get("applies"):
            orch_req.route_trace["video_evidence_validation"] = video_evidence_validation

        memory_metadata = {"doc_id": doc_id} if doc_id else None
        await _add_memory_message(_memory, user_id, conv_id, MsgRole.USER, message,
                                  metadata=memory_metadata, tenant_id=tenant_id)
        await _add_memory_message(_memory, user_id, conv_id, MsgRole.ASSISTANT, response_text,
                                  metadata=memory_metadata, tenant_id=tenant_id)
        _record_agent_memories(
            user_id=user_id, conv_id=conv_id,
            message=message, result=result,
            doc_id=doc_id,
            evidence=react_result.evidence_items() if react_result else [],
            tool_trace_ids=react_result.trace_ids() if react_result else [],
            tenant_id=tenant_id,
        )
        asyncio.create_task(_update_memory_profile(
            _memory, user_id, conv_id, tenant_id=tenant_id
        ))

        # 8. 提交归档任务到可靠队列（Phase I: R-MDQ05）
        if _agent_memory and _archive_queue:
            await _enqueue_memory_archive(
                _archive_queue, user_id, conv_id, doc_id or "", tenant_id=tenant_id
            )
        elif _agent_memory:
            asyncio.create_task(
                _memory.archive_session_to_agent_memory(
                    _agent_memory, user_id, conv_id, doc_id=doc_id, tenant_id=tenant_id
                )
            )

        trace_list = list(react_result.traces if react_result else [])
        trace_list.extend(list(getattr(result, 'react_traces', None) or []))
        evidence_list = evidence_items
        route_trace = getattr(orch_req, "route_trace", {}) or {}

        # ── Guardrail L3: 输出内容安全过滤 ──────────────────────────
        if _output_guard is not None:
            try:
                output_result = await _output_guard.check(
                    response_text=response_text,
                    tool_traces=trace_list,
                    user_id=user_id,
                    conv_id=conv_id,
                )
                if output_result.pii_findings:
                    response_text = output_result.sanitized_text or response_text
                if output_result.moderated and _output_guard.policy == "block":
                    response_text = (
                        "抱歉，生成的回答包含不符合内容安全策略的信息，已被拦截。"
                    )
                if output_result.consistency_findings:
                    response_text = output_result.corrected_text or response_text
            except Exception as ex:
                logger.warning("OutputGuard stream check failed (fail-open): %s", ex)

        generation = route_trace.get("generation")
        execution_route = route_trace.get("execution_route")

        # 自动持久化：如果 LLM 未用工具写入但回复中包含文档内容
        generated_file = await _generated_file_for_response(
            response_text, trace_list, message,
        )

        # 9. 返回最终结果
        yield await _sse_event("done", {
            "content": response_text,
            "conv_id": conv_id,
            "intent": result.intent.value if result.intent else "other",
            "video_evidence_validation": route_trace.get("video_evidence_validation"),
            "agent_type": result.agent_type.value,
            "escalated": result.escalated,
            "latency_ms": round(result.latency_ms, 1),
            "knowledge_used": (
                any(getattr(t, 'tool_name', '') in {"knowledge_search", "doc_search"}
                    and getattr(t, 'success', False)
                    for t in (result.react_traces or []))
                if result.react_traces
                else knowledge_used
            ),
            "reasoning_content": _collect_reasoning_content(result, trace_list),
            "sources": evidence_list,
            "generated_file": generated_file,
            "execution_route": execution_route,
            "run_id": getattr(result, "run_id", None),
            "trace_summary": _build_trace_summary(
                traces=trace_list,
                evidence_items=evidence_list,
                latency_ms=result.latency_ms,
                generation=generation,
                retrieval_trace=getattr(react_result, "retrieval_trace", None),
            ),
        })

    except asyncio.CancelledError:
        cancel_event.set()
        yield await _sse_event("error", {"message": "请求已取消", "partial": True})
    except Exception as ex:
        logger.error(f"SSE 流式异常: {ex}")
        yield await _sse_event("error", {"message": str(ex)})
    finally:
        cancel_event.set()
        if agent_task is not None and not agent_task.done():
            agent_task.cancel()
            try:
                await agent_task
            except asyncio.CancelledError:
                pass
        if heartbeat_task:
            heartbeat_task.cancel()


@app.post("/chat/stream")
async def chat_stream(
    message: str = Form(...),
    user_id: str = Form(...),
    conv_id: str = Form(...),
    use_router: Optional[bool] = Form(None),
    permission_level: str = Form("default"),
    web_search_enabled: bool = Form(False),
    model: Optional[str] = Form(None),
    auto_mode: bool = Form(True),
    auto_policy: Optional[str] = Form(None),
    repo_root: Optional[str] = Form(None),
    context_files: Optional[str] = Form(None),
):
    """SSE 流式聊天端点（R-MA07）。

    返回 Server-Sent Events 流，包含进度事件和最终结果。
    客户端断开时自动取消。
    """
    return StreamingResponse(
        _stream_chat(
            message,
            user_id,
            conv_id,
            use_router,
            permission_level=permission_level,
            web_search_enabled=web_search_enabled,
            model=model,
            auto_mode=auto_mode,
            auto_policy=auto_policy,
            repo_root=repo_root,
            context_files=context_files,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/documents/chat/stream")
async def documents_chat_stream(
    message: str = Form(...),
    user_id: str = Form(...),
    conv_id: str = Form(...),
    doc_id: str = Form(...),
    top_k: int = Form(4),
    answer_mode: str = Form("standard"),
    permission_level: str = Form("default"),
    web_search_enabled: bool = Form(False),
    model: Optional[str] = Form(None),
    auto_mode: bool = Form(True),
    auto_policy: Optional[str] = Form(None),
    use_router: Optional[bool] = Form(None),
    repo_root: Optional[str] = Form(None),
    context_files: Optional[str] = Form(None),
    principal: Principal = Depends(require_user),
):
    """SSE 流式文档聊天端点（R-MA07）。

    与 /chat/stream 相同，但限定在特定文档上下文中。
    """
    req = DocumentChatRequest(
        message=message,
        user_id=user_id,
        conv_id=conv_id,
        doc_id=doc_id,
        top_k=top_k,
        answer_mode=answer_mode,
        permission_level=permission_level,
        web_search_enabled=web_search_enabled,
        model=model,
        auto_mode=auto_mode,
        auto_policy=auto_policy,
        use_router=use_router,
        repo_root=repo_root,
        context_files=_clean_context_files(context_files),
    )
    principal = _principal_for_direct_call(req, principal)
    bind_principal_user_and_permission(req, principal)
    _assert_document_access(
        req.doc_id,
        user_id=req.user_id,
        tenant_id=req.tenant_id,
        conv_id=req.conv_id,
        require_session_link=True,
        allow_legacy=False,
    )
    return StreamingResponse(
        _stream_chat(
            req.message,
            req.user_id,
            req.conv_id or conv_id,
            use_router=req.use_router,
            tenant_id=req.tenant_id,
            doc_id=req.doc_id,
            top_k=req.top_k,
            answer_mode=req.answer_mode,
            permission_level=req.permission_level,
            web_search_enabled=req.web_search_enabled,
            model=req.model,
            auto_mode=req.auto_mode,
            auto_policy=req.auto_policy,
            repo_root=req.repo_root,
            context_files=req.context_files,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# ── A2A Agent Card 端点（R-MA06）─────────────────────────────────────────────

def _mcp_context_from_query(
    *,
    user_id: str = "",
    conv_id: str = "",
    session_key: str = "",
) -> Dict[str, Any]:
    context: Dict[str, Any] = {}
    if user_id:
        context["user_id"] = user_id
    if conv_id:
        context["conv_id"] = conv_id
    if session_key:
        context["session_key"] = session_key
    return context


@app.get("/a2a/agent-cards")
async def list_agent_cards(user_id: str = "", conv_id: str = "", session_key: str = ""):
    """列出所有注册 Agent 的能力卡片。"""
    if _orchestrator is None:
        raise HTTPException(503, "服务未就绪")
    cards = _orchestrator.collect_cards(context=_mcp_context_from_query(
        user_id=user_id,
        conv_id=conv_id,
        session_key=session_key,
    ))
    return {"agents": cards, "count": len(cards)}


@app.get("/a2a/agent-card/{agent_type}")
async def get_agent_card(agent_type: str, user_id: str = "", conv_id: str = "", session_key: str = ""):
    """获取指定类型 Agent 的能力卡片。

    agent_type: general | technical | review
    """
    if _orchestrator is None:
        raise HTTPException(503, "服务未就绪")
    card = _orchestrator.get_agent_card(
        agent_type,
        context=_mcp_context_from_query(user_id=user_id, conv_id=conv_id, session_key=session_key),
    )
    if card is None:
        raise HTTPException(404, f"Agent 类型 '{agent_type}' 未注册")
    return card


# ── R-EH04: 死信队列管理 ──────────────────────────────────────────────────

@app.get("/admin/dead-letter", tags=["Admin"], dependencies=[Depends(require_admin)])
async def list_dead_letters(limit: int = 50):
    """查看死信队列中的失败任务列表。"""
    if _document_worker is None:
        raise HTTPException(503, "文档 Worker 未初始化")
    items = await _document_worker.list_dead_letters(limit=limit)
    return {"count": len(items), "items": items}


@app.post("/admin/dead-letter/{message_id}/replay", tags=["Admin"], dependencies=[Depends(require_admin)])
async def replay_dead_letter(message_id: str):
    """重放单条死信消息到主处理队列。"""
    if _document_worker is None:
        raise HTTPException(503, "文档 Worker 未初始化")
    ok = await _document_worker.replay_dead_message(message_id)
    if not ok:
        raise HTTPException(404, f"死信消息 {message_id} 不存在")
    return {"status": "replayed", "message_id": message_id}


@app.post("/admin/dead-letter/replay-all", tags=["Admin"], dependencies=[Depends(require_admin)])
async def replay_all_dead_letters():
    """批量重放所有死信消息。返回重放成功的数量。"""
    if _document_worker is None:
        raise HTTPException(503, "文档 Worker 未初始化")
    count = await _document_worker.replay_all_dead_letters()
    return {"status": "replayed", "count": count}


# ── Monitor ───────────────────────────────────────────────────────────────

@app.get("/monitor", dependencies=[Depends(require_admin)])
async def monitor_summary():
    """实时监控摘要：Agent 成功率、工具统计、告警、护栏统计、优化建议。"""
    if _monitor is None:
        raise HTTPException(503, "服务未就绪")
    summary = _monitor.summary()
    # ── Guardrail L1/L2/L3 可观测性 ──────────────────────────────
    try:
        from core.guardrail_metrics import guardrail_summary as gs
        summary["guardrail"] = gs()
    except ImportError:
        summary["guardrail"] = {"metrics_available": False}
    return summary


@app.get("/metrics", dependencies=[Depends(require_admin)])
async def prometheus_metrics():
    """Prometheus 指标入口。"""
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.post("/search")
async def search(query: str, top_k: int = 5):
    """
    演示检索优化链路：查询改写 → 并行召回 → 重排 → Top-K。
    展示 MCP 工具调用的核心亮点。
    """
    if _tool_manager is None:
        raise HTTPException(503, "服务未就绪")
    result = await _tool_manager.search_with_rewrite("knowledge_search", query, top_k=top_k)
    return {"query": query, "results": result.data, "reranked": result.reranked}


def _skill_paths_for_doc(doc_id: Optional[str], file_type: Optional[str] = None) -> List[str]:
    paths: List[str] = []
    if doc_id and _document_store is not None:
        doc = _document_store.get_document(doc_id)
        if doc:
            if doc.get("file_path"):
                paths.append(str(doc.get("file_path")))
            if doc.get("original_filename"):
                paths.append(str(doc.get("original_filename")))
            if doc.get("file_type"):
                paths.append(f"*.{str(doc.get('file_type')).lstrip('.')}")
    if file_type:
        paths.append(f"*.{file_type.lstrip('.')}")
    return [item for item in paths if item]


def _available_tool_names_for_agent(agent_type: Optional[str]) -> Optional[List[str]]:
    if not agent_type or _tool_manager is None:
        return None
    try:
        defs = _tool_manager.get_function_definitions_for_agent(agent_type)
    except Exception:
        return None
    return [
        item.get("function", {}).get("name", "")
        for item in defs
        if item.get("function", {}).get("name")
    ]


@app.get("/skills", tags=["AI Skills"])
async def list_skills(
    source: str = "tools",
    agent_type: Optional[str] = None,
    doc_id: Optional[str] = None,
    file_type: Optional[str] = None,
):
    """查看当前已注册工具统计，或返回本地 Skill registry 元数据。"""
    if _tool_manager is None:
        raise HTTPException(503, "Skill 管理器未初始化")
    if source == "tools":
        return {"skills": _tool_manager.list_skills()}

    from agents.skill_scanner import list_skill_metadata

    available_tools = _available_tool_names_for_agent(agent_type)
    registry_skills = list_skill_metadata(
        agent_type=agent_type,
        available_tools=available_tools,
        current_paths=_skill_paths_for_doc(doc_id, file_type),
    )
    if source == "registry":
        return {"skills": registry_skills}
    if source == "merged":
        tool_stats = {item["name"]: item for item in _tool_manager.list_skills()}
        merged = []
        for item in registry_skills:
            merged_item = dict(item)
            merged_item["tool"] = tool_stats.get(item.get("name"), {})
            merged.append(merged_item)
        return {"skills": merged}
    raise HTTPException(400, "source must be one of: tools, registry, merged")


# ── Skill 管理 API ─────────────────────────────────────────────────────────

@app.post("/skills", tags=["AI Skills"], status_code=201, dependencies=[Depends(require_admin)])
async def create_skill(payload: SkillCreateInput):
    """Phase 2 (R-SC03): 创建自定义 Skill。"""
    from agents.skill_scanner import SKILL_REGISTRY, reload_skills, skill_customization_enabled, _NAME_RE

    if not skill_customization_enabled():
        raise HTTPException(503, "Skill customization is disabled")

    if not _NAME_RE.fullmatch(payload.name):
        raise HTTPException(422, f"Invalid skill name: {payload.name}")

    if payload.name in SKILL_REGISTRY:
        existing = SKILL_REGISTRY[payload.name]
        if existing.is_builtin:
            raise HTTPException(409, f"Name conflicts with builtin skill: {payload.name}")
        raise HTTPException(409, f"Skill already exists: {payload.name}")

    import yaml
    skill_body_text = payload.skill_body.strip() if payload.skill_body else _default_skill_body(payload.name)
    frontmatter = {
        "name": payload.name,
        "display_name": payload.display_name or payload.name,
        "description": payload.description,
        "when_to_use": payload.when_to_use,
        "allowed_tools": payload.allowed_tools,
        "allowed_agents": payload.allowed_agents,
        "category": payload.category or "custom",
        "tags": payload.tags,
        "user_invocable": True,
    }
    skill_md = _build_skill_md(frontmatter, skill_body_text)

    skill_dir = _PROJECT_ROOT / "data" / "skills" / payload.name
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(skill_md, encoding="utf-8")

    reload_skills()

    entry = SKILL_REGISTRY.get(payload.name)
    if entry is None:
        raise HTTPException(500, "Skill created but failed to reload registry")

    return entry.to_metadata()


@app.delete("/skills/{name}", tags=["AI Skills"], dependencies=[Depends(require_admin)])
async def delete_skill(name: str):
    """Phase 2 (R-SC04): 删除自定义 Skill（内置 Skill 不可删）。"""
    from agents.skill_scanner import get_skill, reload_skills, skill_customization_enabled

    if not skill_customization_enabled():
        raise HTTPException(503, "Skill customization is disabled")

    skill = get_skill(name)
    if skill is None:
        raise HTTPException(404, f"Skill not found: {name}")
    if skill.is_builtin:
        raise HTTPException(403, "Cannot delete builtin skill")

    import shutil
    skill_dir = skill.dir
    custom_skills_root = _PROJECT_ROOT / "data" / "skills"
    if skill_dir and skill_dir.exists():
        try:
            skill_dir.resolve().relative_to(custom_skills_root.resolve())
        except ValueError:
            raise HTTPException(500, "Skill directory is outside custom skills root")
        shutil.rmtree(skill_dir)

    from agents.skill_config import remove_skill_config
    remove_skill_config(name)

    reload_skills()

    return {"deleted": name}


@app.put("/skills/{name}", tags=["AI Skills"], dependencies=[Depends(require_admin)])
async def update_skill(name: str, payload: SkillUpdateInput):
    """Phase 1/2: 启用/禁用或更新 Skill 内容。

    对内置 Skill 只允许更新 enabled 状态。
    对自定义 Skill 允许更新 frontmatter + body 内容。
    """
    from agents.skill_scanner import get_skill, reload_skills, skill_customization_enabled
    from agents.skill_config import set_skill_enabled

    skill = get_skill(name)
    if skill is None:
        raise HTTPException(404, f"Skill not found: {name}")

    if payload.enabled is not None:
        skill.extra["enabled"] = payload.enabled
        set_skill_enabled(name, payload.enabled)

    has_content_update = any([
        payload.display_name is not None,
        payload.description is not None,
        payload.when_to_use is not None,
        payload.skill_body is not None,
        payload.allowed_tools is not None,
        payload.allowed_agents is not None,
        payload.category is not None,
        payload.tags is not None,
    ])

    if has_content_update:
        if skill.is_builtin:
            raise HTTPException(403, "Cannot modify content of builtin skill")
        if not skill_customization_enabled():
            raise HTTPException(503, "Skill customization is disabled")
        try:
            _update_skill_md(skill, payload)
        except SkillContentTooLargeError as ex:
            raise HTTPException(422, str(ex))
        reload_skills()
        skill = get_skill(name)

    return {
        "name": skill.name,
        "display_name": skill.display_name,
        "enabled": skill.extra.get("enabled", True),
        "description": skill.description,
        "is_builtin": skill.is_builtin,
    }


# ── MCP 服务器管理 API ─────────────────────────────────────────────────────────

@app.get("/mcp/servers", tags=["MCP"], dependencies=[Depends(require_user)])
async def list_mcp_servers():
    """列出所有已配置的 MCP 服务器及其连接状态。"""
    if _tool_manager is None:
        raise HTTPException(503, "MCP 管理器未初始化")

    mcp_enabled = getattr(_tool_manager, '_mcp_enabled', False)
    registry_servers: List[Dict[str, Any]] = []
    if _tool_manager._mcp_registry is not None:
        registry_servers = _tool_manager._mcp_registry.public_list()

    # 获取活跃连接信息
    connected_map: Dict[str, Dict[str, Any]] = {}
    for (scope_id, sname), record in getattr(_tool_manager, '_mcp_connections', {}).items():
        if sname not in connected_map:
            connected_map[sname] = {
                "connected": True,
                "scopes": [],
                "tools": [],
            }
        connected_map[sname]["scopes"].append(scope_id)
        connected_map[sname]["tools"].extend(
            _tool_manager._mcp_tool_names_for_scope(scope_id, sname)
        )

    # 合并 registry 和连接状态
    servers = []
    for srv in registry_servers:
        name = srv.get("name", "")
        conn = connected_map.get(name)
        servers.append({
            **srv,
            "connected": conn is not None,
            "scopes": conn["scopes"] if conn else [],
            "active_tools": conn["tools"] if conn else [],
        })

    return {
        "mcp_enabled": mcp_enabled,
        "servers": servers,
        "total": len(servers),
    }


@app.post("/mcp/servers", tags=["MCP"], dependencies=[Depends(require_admin)])
async def add_mcp_server(body: MCPServerInput):
    """添加一个新的 MCP 服务器配置（需要管理员权限）。"""
    if _tool_manager is None or _tool_manager._mcp_registry is None:
        raise HTTPException(503, "MCP 管理器未初始化")

    from mcp.mcp_registry import MCPServerConfig, MCPToolPolicy

    registry = _tool_manager._mcp_registry
    if registry.get(body.name) is not None:
        raise HTTPException(409, f"MCP server already exists: {body.name}")

    config = MCPServerConfig(
        name=body.name,
        transport=body.transport,
        command=body.command,
        args=body.args,
        env=body.env,
        endpoint=body.endpoint,
        headers_env=body.headers_env,
        allowed_agents=body.allowed_agents,
        trusted=body.trusted,
        tool_policy={
            name: MCPToolPolicy(
                read_write=p.get("read_write", "write"),
                risk_level=p.get("risk_level", "medium"),
                requires_approval=p.get("requires_approval", True),
            )
            for name, p in body.tool_policy.items()
        },
    )
    registry.add_server(config)
    return {"server": config.public_dict(), "message": f"MCP server '{body.name}' added"}


@app.put("/mcp/servers/{name}", tags=["MCP"], dependencies=[Depends(require_admin)])
async def update_mcp_server(name: str, body: MCPServerInput):
    """更新一个 MCP 服务器配置（需要管理员权限）。"""
    if _tool_manager is None or _tool_manager._mcp_registry is None:
        raise HTTPException(503, "MCP 管理器未初始化")

    registry = _tool_manager._mcp_registry
    existing = registry.get(name)
    if existing is None:
        raise HTTPException(404, f"MCP server not found: {name}")

    updated = registry.update_server(name, body.model_dump(exclude_none=True))
    if updated is None:
        raise HTTPException(500, f"Failed to update MCP server: {name}")
    return {"server": updated.public_dict(), "message": f"MCP server '{name}' updated"}


@app.delete("/mcp/servers/{name}", tags=["MCP"], dependencies=[Depends(require_admin)])
async def delete_mcp_server(name: str):
    """删除一个 MCP 服务器配置（需要管理员权限）。"""
    if _tool_manager is None or _tool_manager._mcp_registry is None:
        raise HTTPException(503, "MCP 管理器未初始化")

    registry = _tool_manager._mcp_registry
    if not registry.remove_server(name):
        raise HTTPException(404, f"MCP server not found: {name}")

    # 断开所有活跃连接
    disconnected = 0
    for (scope_id, sname), client in list(getattr(_tool_manager, '_mcp_clients', {}).items()):
        if sname == name:
            try:
                await client.disconnect()
            except Exception:
                pass
            _tool_manager._mcp_clients.pop((scope_id, sname), None)
            _tool_manager._mcp_connections.pop((scope_id, sname), None)
            disconnected += 1

    # 清理代理工具
    for public_name, record in list(getattr(_tool_manager, '_mcp_tool_index', {}).items()):
        if record.server_name == name:
            _tool_manager.unregister(public_name)
            _tool_manager._mcp_tool_index.pop(public_name, None)

    return {"message": f"MCP server '{name}' deleted", "disconnected_sessions": disconnected}


@app.post("/mcp/servers/test", tags=["MCP"], dependencies=[Depends(require_admin)])
async def test_mcp_server(body: MCPServerTestInput):
    """测试 MCP 服务器连接是否可用（需要管理员权限）。
    
    尝试连接并列出工具，然后立即断开。
    """
    import asyncio
    from mcp.mcp_client import DocFlowMCPClient, StdioTransport

    if body.transport != "stdio":
        raise HTTPException(400, f"Only stdio transport is supported for testing, got: {body.transport}")
    if not body.command:
        raise HTTPException(400, "command is required for stdio transport")

    env_values = {name: os.environ[name] for name in body.env if name in os.environ}
    transport = StdioTransport(
        command=body.command,
        args=body.args,
        env=env_values,
        name="test-" + body.command.split("/")[-1].split("\\")[-1][:32],
    )
    client = DocFlowMCPClient(
        transport=transport,
        protocol_version=os.getenv("MCP_PROTOCOL_VERSION", "2025-11-25"),
        request_timeout_s=15.0,
    )

    try:
        await asyncio.wait_for(client.connect(), timeout=20.0)
        tools = [{"name": t.name, "description": t.description} for t in client.tools]
        return {
            "success": True,
            "server_info": client.server_info,
            "tools": tools,
            "tool_count": len(tools),
        }
    except asyncio.TimeoutError as e:
        stderr_tail = transport.stderr_tail()
        detail = str(e) or "MCP server connection timed out"
        if stderr_tail and stderr_tail not in detail:
            detail = f"{detail}; stderr: {stderr_tail}"
        raise HTTPException(504, detail)
    except Exception as e:
        logger.warning("MCP server test failed: %s", e)
        raise HTTPException(502, f"MCP server test failed: {e}")
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass


@app.get("/tools", tags=["AI Skills"], dependencies=[Depends(require_user)])
async def list_tools():
    """查看当前已注册工具及 OpenClaw 风险治理元数据。"""
    if _tool_manager is None:
        raise HTTPException(503, "Skill 管理器未初始化")
    tools = _tool_manager.list_skills()
    return {"tools": tools, "skills": tools}


@app.post("/agent-memory/search", tags=["Agent Memory"])
async def search_agent_memory(
    body: AgentMemorySearchInput,
    principal: Principal = Depends(require_user),
):
    """Search stored multi-agent collaboration memory."""
    if _tool_manager is None:
        raise HTTPException(503, "Skill 管理器未初始化")
    if body.user_id and body.user_id != principal.user_id:
        raise HTTPException(403, "agent memory user_id does not match current principal")
    if body.tenant_id and body.tenant_id != principal.tenant_id:
        raise HTTPException(403, "agent memory tenant_id does not match current principal")
    params = body.model_dump(exclude_none=True)
    params["user_id"] = principal.user_id
    params["tenant_id"] = principal.tenant_id
    context = {
        "user_id": principal.user_id,
        "tenant_id": principal.tenant_id,
        "conv_id": body.conv_id or "",
        "doc_id": body.doc_id or "",
    }
    result = await _tool_manager.call("agent_memory_search", params, context=context, use_cache=True)
    if not result.success:
        raise HTTPException(500, result.error or "Agent memory search failed")
    return {"query": body.query, "results": result.data}


@app.get("/react/traces", tags=["ReAct"])
async def react_traces(
    request_id: Optional[str] = None,
    user_id: Optional[str] = None,
    conv_id: Optional[str] = None,
    limit: int = 50,
):
    """Query persisted ReAct tool traces."""
    if _document_store is None:
        raise HTTPException(503, "文档服务未初始化")
    return {
        "traces": _document_store.list_react_tool_traces(
            request_id=request_id,
            user_id=user_id,
            conv_id=conv_id,
            limit=limit,
        )
    }


@app.post("/multimodal/normalize", tags=["Multimodal"])
async def normalize_multimodal_input(body: MultimodalNormalizeInput):
    """Normalize text/audio/image/video descriptors into ContentBlock records."""
    from core.multimodal_input import MultimodalInputNormalizer

    normalizer = MultimodalInputNormalizer()
    blocks = normalizer.normalize_message(
        text=body.text,
        uploads=[
            {
                "filename": item.filename,
                "content_type": item.content_type,
                "content": item.content.encode("utf-8", errors="ignore"),
            }
            for item in body.uploads
        ],
    )
    return {
        "blocks": [block.to_dict() for block in blocks],
        "context": normalizer.prompt_context(blocks),
    }


@app.post("/multimodal/extract", tags=["Multimodal"])
async def extract_multimodal_upload(
    file: UploadFile = File(...),
    user_id: str = Form("anonymous"),
    doc_id: Optional[str] = Form(None),
    conv_id: Optional[str] = Form(None),
    principal: Principal = Depends(require_user),
):
    """Extract text evidence from one uploaded media file and persist audit records."""
    if _multimodal_extractor is None:
        raise HTTPException(503, "Multimodal extractor is not initialized")
    if _media_store is None:
        raise HTTPException(503, "Media store is not initialized")

    from core.multimodal_input import MultimodalInputNormalizer
    from core.media_coordination import media_digests, scoped_media_key

    filename = file.filename or "upload"
    content_type = file.content_type or ""
    early_modality = MultimodalInputNormalizer().detect_modality(
        filename=filename,
        content_type=content_type,
    )
    if early_modality.value == "video":
        return await _ingest_video_upload_stream(
            file=file,
            filename=filename,
            content_type=content_type,
            user_id=_clean_scope(getattr(principal, "user_id", user_id), "anonymous"),
            tenant_id=_clean_scope(getattr(principal, "tenant_id", "default"), "default"),
            conv_id=_require_session_conv_id(conv_id),
            doc_id=(doc_id or "").strip() or None,
        )

    content = await file.read()
    max_bytes = _media_max_bytes()
    if len(content) > max_bytes:
        raise HTTPException(413, f"媒体文件大小超过 {_format_bytes(max_bytes)} 限制")

    filename = file.filename or "upload"
    content_type = file.content_type or ""
    clean_user_id = _clean_scope(getattr(principal, "user_id", user_id), "anonymous")
    clean_tenant_id = _clean_scope(getattr(principal, "tenant_id", "default"), "default")
    clean_conv_id = _require_session_conv_id(conv_id)
    clean_doc_id = (doc_id or "").strip() or None
    if clean_doc_id and _document_store is not None:
        _assert_document_access(
            clean_doc_id,
            user_id=clean_user_id,
            tenant_id=clean_tenant_id,
            conv_id=clean_conv_id,
            require_session_link=False,
            allow_legacy=False,
        )

    normalizer = MultimodalInputNormalizer()
    modality = normalizer.detect_modality(filename=filename, content_type=content_type)
    is_video = modality.value == "video"
    if is_video and _video_worker is None:
        raise HTTPException(503, "视频异步处理服务未启用")

    digests = media_digests(content)
    digest = digests.sha256
    coordination_key = ""
    reservation_owner = ""
    if is_video:
        pipeline_version = os.getenv("VIDEO_PIPELINE_VERSION", "v1")
        coordination_key = scoped_media_key(
            tenant_id=clean_tenant_id,
            user_id=clean_user_id,
            md5=digests.md5,
            pipeline_version=pipeline_version,
        )
        reservation_owner = str(uuid.uuid4())
        if _media_task_coordinator is not None:
            acquired = await _media_task_coordinator.reserve(
                coordination_key,
                reservation_owner,
                ttl_seconds=int(os.getenv("MEDIA_UPLOAD_LOCK_TTL_SECONDS", "120")),
            )
            if not acquired:
                for _ in range(10):
                    known_task_id = await _media_task_coordinator.get_task(coordination_key)
                    known_task = _media_store.get_media_task(known_task_id) if known_task_id else None
                    if known_task is not None:
                        known_asset = _media_store.get_media_asset(str(known_task["media_id"]))
                        if known_asset is not None:
                            asset = _media_store.link_media_to_session(
                                media_id=str(known_asset["media_id"]),
                                user_id=clean_user_id,
                                tenant_id=clean_tenant_id,
                                conv_id=clean_conv_id,
                                source="redis-md5-dedup",
                            ) or known_asset
                            return {
                                "media_id": asset["media_id"],
                                "task_id": known_task["task_id"],
                                "status": known_task["status"],
                                "stage": known_task["stage"],
                                "progress": known_task["progress"],
                                "modality": "video",
                                "deduplicated": True,
                                "media": asset,
                            }
                    await asyncio.sleep(0.05)
                raise HTTPException(409, "相同视频正在创建处理任务，请稍后重试", headers={"Retry-After": "1"})

        existing_asset = _media_store.find_media_by_digest(
            digest,
            user_id=clean_user_id,
            tenant_id=clean_tenant_id,
            modality="video",
        )
        if existing_asset is not None:
            asset = _media_store.link_media_to_session(
                media_id=str(existing_asset["media_id"]),
                user_id=clean_user_id,
                tenant_id=clean_tenant_id,
                conv_id=clean_conv_id,
                source="digest-dedup",
            ) or existing_asset
            tasks = _media_store.list_media_tasks(media_id=str(asset["media_id"]), limit=1)
            if tasks:
                task = tasks[0]
                if _media_task_coordinator is not None:
                    await _media_task_coordinator.remember_task(coordination_key, str(task["task_id"]))
                    await _media_task_coordinator.release(coordination_key, reservation_owner)
                return {
                    "media_id": asset["media_id"],
                    "task_id": task["task_id"],
                    "status": task["status"],
                    "stage": task["stage"],
                    "progress": task["progress"],
                    "modality": "video",
                    "deduplicated": True,
                    "media": asset,
                }

    try:
        asset = _media_store.save_original(
            filename=filename,
            content_type=content_type,
            modality=modality.value,
            content=content,
            doc_id=clean_doc_id,
            user_id=clean_user_id,
            tenant_id=clean_tenant_id,
            conv_id=clean_conv_id,
        )
    except Exception:
        if is_video and _media_task_coordinator is not None:
            await _media_task_coordinator.release(coordination_key, reservation_owner)
        raise

    if _object_store is not None:
        suffix = Path(filename).suffix.lower()
        object_key = f"media/{asset['media_id']}/original{suffix}"
        try:
            object_uri = await _object_store.put_bytes(
                object_key,
                content,
                content_type=content_type or "application/octet-stream",
            )
            asset = _media_store.set_media_object_uri(str(asset["media_id"]), object_uri) or asset
        except Exception as ex:
            if is_video and _media_task_coordinator is not None:
                await _media_task_coordinator.release(coordination_key, reservation_owner)
            _remove_local_media_original(asset)
            _media_store.delete_media_asset(str(asset["media_id"]))
            logger.exception("Media object persistence failed")
            raise HTTPException(503, "媒体原文件持久化失败") from ex

    if is_video:
        task = _media_store.create_media_task(
            media_id=str(asset["media_id"]),
            idempotency_key=(
                f"{clean_tenant_id}:{clean_user_id}:{digest}:video_ingest:"
                f"{os.getenv('VIDEO_PIPELINE_VERSION', 'v1')}"
            ),
            max_attempts=int(os.getenv("VIDEO_TASK_MAX_ATTEMPTS", "3")),
        )
        try:
            await _video_worker.enqueue(task, trace_id=str(uuid.uuid4()))
        except Exception as ex:
            _media_store.update_media_task(
                str(task["task_id"]),
                status="failed",
                stage="failed",
                progress=1.0,
                error=f"queue publish failed: {ex}",
            )
            if _media_task_coordinator is not None:
                await _media_task_coordinator.release(coordination_key, reservation_owner)
            raise HTTPException(503, "视频任务入队失败，可在媒体库重试") from ex
        if _media_task_coordinator is not None:
            await _media_task_coordinator.remember_task(coordination_key, str(task["task_id"]))
            await _media_task_coordinator.release(coordination_key, reservation_owner)
        return {
            "media_id": asset["media_id"],
            "task_id": task["task_id"],
            "status": task["status"],
            "stage": task["stage"],
            "progress": task["progress"],
            "modality": "video",
            "deduplicated": False,
            "media": asset,
        }

    metadata = {
        "media_id": asset["media_id"],
        "doc_id": clean_doc_id,
        "user_id": clean_user_id,
        "tenant_id": clean_tenant_id,
        "conv_id": clean_conv_id,
    }
    try:
        block, extraction = await _multimodal_extractor.extract_upload(
            filename=filename,
            content_type=content_type,
            content=content,
            metadata=metadata,
        )
    except Exception as ex:
        block, extraction = _failed_multimodal_extraction(
            filename=filename,
            content_type=content_type,
            content=content,
            metadata=metadata,
            error=str(ex),
        )

    extraction_row = _media_store.record_extraction(
        media_id=asset["media_id"],
        pipeline=extraction.pipeline,
        provider=extraction.provider,
        model=extraction.model,
        status=_extraction_status_value(extraction.status),
        text=extraction.text,
        confidence=extraction.confidence,
        metadata=extraction.metadata,
        error=extraction.error,
    )
    indexed_chunks: List[Dict[str, Any]] = []
    sag_indexed = False
    indexing_error = ""
    if (
        extraction_row["status"] in {"success", "skipped"}
        and str(extraction_row.get("text") or "").strip()
    ):
        try:
            indexed_chunks = _index_media_extraction_for_rag(
                asset=asset,
                extraction_row=extraction_row,
            )
            sag_indexed = await _publish_media_extraction_to_sag(
                asset=asset,
                extraction_row=extraction_row,
            )
        except Exception as ex:
            indexing_error = str(ex)
            logger.warning("Media extraction RAG indexing failed: %s", ex)
            if _sag_index_is_required():
                raise HTTPException(503, "SAG media indexing failed") from ex

    return {
        "media_id": asset["media_id"],
        "extraction_id": extraction_row["extraction_id"],
        "block": block.to_dict(),
        "extraction": extraction.to_dict(),
        "context": normalizer.prompt_context([block]),
        "rag_indexed": bool(indexed_chunks),
        "sag_indexed": sag_indexed,
        "indexed_chunks": len(indexed_chunks),
        "rag_indexing_error": indexing_error,
    }


@app.get("/media", tags=["Multimodal"])
async def list_media_assets(
    conv_id: Optional[str] = None,
    modality: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
    principal: Principal = Depends(require_user),
):
    """List media owned by the current principal, optionally scoped to a conversation."""
    if _media_store is None:
        raise HTTPException(503, "Media store is not initialized")
    return {
        "media": _media_store.list_media_assets(
            user_id=principal.user_id,
            tenant_id=principal.tenant_id,
            conv_id=conv_id,
            modality=modality,
            limit=max(1, min(int(limit), 200)),
            offset=max(int(offset), 0),
        )
    }


@app.get("/media/tasks/{task_id}", tags=["Multimodal"])
async def get_media_task(
    task_id: str,
    conv_id: Optional[str] = None,
    principal: Principal = Depends(require_user),
):
    if _media_store is None:
        raise HTTPException(503, "Media store is not initialized")
    task = _media_store.get_media_task(task_id)
    if task is None:
        raise HTTPException(404, "视频任务不存在")
    asset = _media_store.get_media_asset(str(task["media_id"]))
    if asset is None:
        raise HTTPException(404, "媒体文件不存在")
    _assert_media_access(asset, principal=principal, conv_id=conv_id)
    return {"task": task, "media": asset}


@app.get("/media/tasks/{task_id}/events", tags=["Multimodal"])
async def stream_media_task_events(
    task_id: str,
    conv_id: Optional[str] = None,
    principal: Principal = Depends(require_user),
):
    if _media_store is None:
        raise HTTPException(503, "Media store is not initialized")
    task = _media_store.get_media_task(task_id)
    if task is None:
        raise HTTPException(404, "视频任务不存在")
    asset = _media_store.get_media_asset(str(task["media_id"]))
    if asset is None:
        raise HTTPException(404, "媒体文件不存在")
    _assert_media_access(asset, principal=principal, conv_id=conv_id)

    async def generate_task_events():
        last_updated = ""
        while True:
            current = None
            if _media_task_coordinator is not None:
                try:
                    current = await _media_task_coordinator.get_hot_task(task_id)
                except Exception as ex:
                    logger.warning("Video task hot-state read failed: %s", ex)
            if current is None:
                current = _media_store.get_media_task(task_id)
            if current is None:
                yield f"event: error\ndata: {json.dumps({'message': 'task deleted'}, ensure_ascii=False)}\n\n"
                return
            if current.get("updated_at") != last_updated:
                last_updated = str(current.get("updated_at") or "")
                yield f"event: task\ndata: {json.dumps(current, ensure_ascii=False, default=str)}\n\n"
            if current.get("status") in {"completed", "failed", "cancelled"}:
                return
            await asyncio.sleep(0.5)

    return StreamingResponse(generate_task_events(), media_type="text/event-stream")


@app.post("/media/tasks/{task_id}/retry", tags=["Multimodal"])
async def retry_media_task(
    task_id: str,
    conv_id: Optional[str] = None,
    principal: Principal = Depends(require_user),
):
    if _media_store is None or _video_worker is None:
        raise HTTPException(503, "视频处理服务未初始化")
    previous = _media_store.get_media_task(task_id)
    if previous is None:
        raise HTTPException(404, "视频任务不存在")
    asset = _media_store.get_media_asset(str(previous["media_id"]))
    if asset is None:
        raise HTTPException(404, "媒体文件不存在")
    _assert_media_access(asset, principal=principal, conv_id=conv_id)
    if previous["status"] not in {"failed", "cancelled"}:
        return {"task": previous, "media": asset}
    task = _media_store.create_media_task(
        media_id=str(asset["media_id"]),
        idempotency_key=f"retry:{task_id}:{uuid.uuid4()}",
        max_attempts=int(os.getenv("VIDEO_TASK_MAX_ATTEMPTS", "3")),
    )
    await _video_worker.enqueue(task, trace_id=str(uuid.uuid4()))
    return {"task": task, "media": asset}


@app.get("/media/{media_id}", tags=["Multimodal"])
async def get_media_asset(
    media_id: str,
    conv_id: Optional[str] = None,
    principal: Principal = Depends(require_user),
):
    """Return one persisted media asset record."""
    if _media_store is None:
        raise HTTPException(503, "Media store is not initialized")
    asset = _media_store.get_media_asset(media_id)
    if not asset:
        raise HTTPException(404, "媒体文件不存在")
    _assert_media_access(asset, principal=principal, conv_id=conv_id)
    return {"media": asset}


@app.get("/media/{media_id}/context", tags=["Multimodal"])
async def get_media_video_context(
    media_id: str,
    conv_id: Optional[str] = None,
    principal: Principal = Depends(require_user),
):
    if _media_store is None:
        raise HTTPException(503, "Media store is not initialized")
    asset = _media_store.get_media_asset(media_id)
    if asset is None:
        raise HTTPException(404, "媒体文件不存在")
    _assert_media_access(asset, principal=principal, conv_id=conv_id)
    context = _media_store.get_latest_video_context(media_id)
    if context is None:
        raise HTTPException(404, "视频时间线上下文尚未生成")
    return {
        "media_id": media_id,
        "video_context": context,
        "segments": _media_store.list_video_segments(str(context["context_id"])),
    }


@app.get("/media/{media_id}/content", tags=["Multimodal"])
async def get_media_content(
    media_id: str,
    conv_id: Optional[str] = None,
    principal: Principal = Depends(require_user),
):
    if _media_store is None:
        raise HTTPException(503, "Media store is not initialized")
    asset = _media_store.get_media_asset(media_id)
    if asset is None:
        raise HTTPException(404, "媒体文件不存在")
    _assert_media_access(asset, principal=principal, conv_id=conv_id)
    object_uri = str(asset.get("object_uri") or "")
    if object_uri and _object_store is not None:
        location = await _object_store.presigned_get(object_uri, expires_seconds=900)
        if object_uri.startswith("local://"):
            return FileResponse(
                location,
                media_type=str(asset.get("content_type") or "application/octet-stream"),
                filename=str(asset.get("filename") or media_id),
            )
        return RedirectResponse(location, status_code=307)
    local_path = Path(str(asset.get("storage_path") or ""))
    if not local_path.is_file():
        raise HTTPException(404, "媒体原文件不可用")
    return FileResponse(
        local_path,
        media_type=str(asset.get("content_type") or "application/octet-stream"),
        filename=str(asset.get("filename") or media_id),
    )


@app.delete("/media/{media_id}", tags=["Multimodal"])
async def delete_media_asset(
    media_id: str,
    conv_id: Optional[str] = None,
    principal: Principal = Depends(require_user),
):
    if _media_store is None:
        raise HTTPException(503, "Media store is not initialized")
    asset = _media_store.get_media_asset(media_id)
    if asset is None:
        raise HTTPException(404, "媒体文件不存在")
    _assert_media_access(asset, principal=principal, conv_id=conv_id)
    object_uri = str(asset.get("object_uri") or "")
    if object_uri and _object_store is not None:
        try:
            await _object_store.delete(object_uri)
        except Exception as ex:
            logger.exception("Media object deletion failed")
            raise HTTPException(503, "媒体对象删除失败，数据库记录已保留") from ex
    _remove_local_media_original(asset)
    _media_store.delete_media_asset(media_id)
    return {"deleted": media_id}


@app.post("/media/{media_id}/attach", tags=["Multimodal"])
async def attach_media_to_conversation(
    media_id: str,
    body: DocumentAttachInput,
    principal: Principal = Depends(require_user),
):
    """Attach an owned media asset to another isolated conversation."""
    if _media_store is None:
        raise HTTPException(503, "Media store is not initialized")
    clean_conv_id = _require_session_conv_id(body.conv_id)
    if not _media_store.has_media_access(
        media_id,
        user_id=principal.user_id,
        tenant_id=principal.tenant_id,
        require_session_link=False,
    ):
        raise HTTPException(403, "Media asset does not exist or is not owned by the current principal")
    asset = _media_store.link_media_to_session(
        media_id=media_id,
        user_id=principal.user_id,
        tenant_id=principal.tenant_id,
        conv_id=clean_conv_id,
        source="manual",
    )
    if not asset:
        raise HTTPException(404, "Media asset does not exist")
    _invalidate_doc_search_cache()
    return {"media": asset}


@app.get("/media/{media_id}/extractions", tags=["Multimodal"])
async def get_media_extractions(
    media_id: str,
    conv_id: Optional[str] = None,
    principal: Principal = Depends(require_user),
):
    """Return extraction audit records for one persisted media asset."""
    if _media_store is None:
        raise HTTPException(503, "Media store is not initialized")
    asset = _media_store.get_media_asset(media_id)
    if not asset:
        raise HTTPException(404, "媒体文件不存在")
    _assert_media_access(asset, principal=principal, conv_id=conv_id)
    return {
        "media_id": media_id,
        "extractions": _media_store.list_media_extractions(media_id),
    }


@app.post("/documents/upload", response_model=DocumentUploadResponse, tags=["文档处理"])
async def upload_document(
    file: UploadFile = File(...),
    title: Optional[str] = None,
    conv_id: Optional[str] = Form(None),
    principal: Principal = Depends(require_user),
):
    """
    上传文档并创建异步处理任务。

    支持 `.txt` / `.md` / `.json` / `.pdf` / `.docx` / `.pptx` / `.xlsx`。
    接口快速返回 `doc_id` 和 `task_id`，
    文档解析、切片、向量化、摘要和关键词抽取由 Redis Stream Worker 异步完成。
    """
    if _document_store is None:
        raise HTTPException(503, "文档服务未初始化")
    if _document_worker is None:
        recovered = await _ensure_document_worker(force=True)
        if not recovered:
            raise HTTPException(503, _document_worker_unavailable_detail())
    content = await file.read()
    if len(content) > 10 * 1024 * 1024:
        raise HTTPException(413, "文件大小超过 10MB 限制")

    filename = file.filename or "document.txt"
    file_type = _file_type(filename)
    logger.info(
        "document.upload.received filename=%s file_type=%s size_bytes=%s",
        filename,
        file_type,
        len(content),
    )
    if file_type not in SUPPORTED_DOCUMENT_FILE_TYPES:
        raise HTTPException(400, "当前支持 txt / md / json / pdf / docx / pptx / xlsx 文件")
    clean_user_id = _clean_scope(principal.user_id, "anonymous")
    clean_tenant_id = _clean_scope(principal.tenant_id, "default")
    clean_conv_id = _require_session_conv_id(conv_id)

    doc_id = str(uuid.uuid4())
    task_id = str(uuid.uuid4())
    safe_title = (title or _title_from_filename(filename)).strip() or "未命名文档"
    file_path = _save_uploaded_document(
        doc_id,
        file_type,
        content,
        tenant_id=clean_tenant_id,
    )

    _document_store.create_document(
        doc_id=doc_id,
        title=safe_title,
        original_filename=filename,
        file_type=file_type,
        file_path=str(file_path),
        user_id=clean_user_id,
        tenant_id=clean_tenant_id,
        conv_id=clean_conv_id,
    )
    logger.info(
        "document.upload.document_created doc_id=%s task_id=%s file_type=%s file_path=%s",
        doc_id,
        task_id,
        file_type,
        file_path,
    )
    _document_store.create_task(
        task_id=task_id,
        doc_id=doc_id,
        task_type="ingest",
    )
    logger.info("document.upload.task_created doc_id=%s task_id=%s", doc_id, task_id)
    stream_id = await _document_worker.enqueue_ingest(doc_id=doc_id, task_id=task_id)
    logger.info(
        "document.upload.enqueued doc_id=%s task_id=%s stream_id=%s",
        doc_id,
        task_id,
        stream_id,
    )

    return DocumentUploadResponse(
        doc_id=doc_id,
        task_id=task_id,
        status="queued",
        title=safe_title,
        file_type=file_type,
    )


@app.get("/documents/tasks/{task_id}", tags=["文档处理"])
async def get_document_task(
    task_id: str,
    conv_id: Optional[str] = None,
    principal: Principal = Depends(require_user),
):
    """查询文档异步处理任务状态。"""
    if _document_store is None:
        raise HTTPException(503, "文档服务未初始化")
    task = _document_store.get_task(task_id)
    if not task:
        raise HTTPException(404, "任务不存在")
    _assert_document_access(
        task.get("doc_id"),
        user_id=principal.user_id,
        tenant_id=principal.tenant_id,
        conv_id=conv_id,
        require_session_link=False,
        allow_legacy=False,
    )
    return task


@app.get("/documents/stats", tags=["文档处理"])
async def document_stats():
    """查看文档向量索引统计。"""
    if _document_kb is None:
        raise HTTPException(503, "文档知识库未初始化")
    return {"total_chunks": _document_kb.doc_count}


@app.get("/documents/download/{filename:path}", tags=["文档处理"])
async def download_document(
    filename: str,
    disposition: str = "attachment",
    principal: Principal = Depends(require_user),
):
    """下载已生成的文档（从 DOCFLOW_OUTPUT_DIR）。

    Args:
        filename: 文件名（相对于 DOCFLOW_OUTPUT_DIR）
        disposition: attachment（下载）| inline（浏览器预览）
    """
    import urllib.parse

    output_dir = Path(os.getenv("DOCFLOW_OUTPUT_DIR", "./output")).resolve()
    requested = (output_dir / filename).resolve()

    # 路径穿越防护
    if not str(requested).startswith(str(output_dir)):
        raise HTTPException(403, "禁止访问")

    if not requested.exists() or not requested.is_file():
        raise HTTPException(404, f"文件不存在: {filename}")

    _MIME = {
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".pdf":  "application/pdf",
        ".html": "text/html; charset=utf-8",
        ".md":   "text/markdown; charset=utf-8",
        ".txt":  "text/plain; charset=utf-8",
    }
    suffix = requested.suffix.lower()
    media_type = _MIME.get(suffix, "application/octet-stream")
    encoded = urllib.parse.quote(requested.name)

    return FileResponse(
        path=str(requested),
        media_type=media_type,
        filename=requested.name,
        headers={
            "Content-Disposition": f"{disposition}; filename*=UTF-8''{encoded}",
        },
    )


@app.get("/documents", tags=["文档处理"])
async def list_documents(
    limit: int = 50,
    offset: int = 0,
    conv_id: Optional[str] = None,
    scope: str = "session",
    principal: Principal = Depends(require_user),
):
    """List uploaded documents for the single-document web workspace."""
    if _document_store is None:
        raise HTTPException(503, "文档服务未初始化")
    documents = []
    for doc in _document_store.list_documents(
        limit=limit,
        offset=offset,
        user_id=principal.user_id,
        tenant_id=principal.tenant_id,
        conv_id=conv_id,
        scope=scope,
        include_legacy=(scope in {"user", "legacy"}),
    ):
        item = dict(doc)
        item["doc_id"] = item.pop("id")
        item["status"] = _document_status_for_client(str(item.get("status") or ""))
        documents.append(item)
    return {"documents": documents}


@app.post("/documents/{doc_id}/attach", tags=["文档处理"])
async def attach_document_to_conversation(
    doc_id: str,
    body: DocumentAttachInput,
    principal: Principal = Depends(require_user),
):
    """Explicitly attach an existing user/legacy document to the current conversation."""
    if _document_store is None:
        raise HTTPException(503, "文档服务未初始化")
    clean_conv_id = _require_session_conv_id(body.conv_id)
    if not _document_store.has_document_access(
        doc_id,
        user_id=principal.user_id,
        tenant_id=principal.tenant_id,
        allow_legacy=True,
        require_session_link=False,
    ):
        raise HTTPException(403, "文档不存在或无权添加到当前对话")
    doc = _document_store.link_document_to_session(
        doc_id=doc_id,
        user_id=principal.user_id,
        tenant_id=principal.tenant_id,
        conv_id=clean_conv_id,
        source="manual",
    )
    if not doc:
        raise HTTPException(404, "文档不存在")
    _invalidate_doc_search_cache()
    item = dict(doc)
    item["doc_id"] = item.pop("id")
    item["status"] = _document_status_for_client(str(item.get("status") or ""))
    return {"document": item}


@app.post("/documents/search", tags=["文档处理"])
async def document_search(
    body: DocumentSearchInput,
    conv_id: Optional[str] = None,
    principal: Principal = Depends(require_user),
):
    """检索文档知识库，可通过 doc_id 限定单篇文档。"""
    if _tool_manager is None:
        raise HTTPException(503, "Skill 管理器未初始化")
    clean_conv_id = _require_session_conv_id(conv_id)
    if body.doc_id:
        _assert_document_access(
            body.doc_id,
            user_id=principal.user_id,
            tenant_id=principal.tenant_id,
            conv_id=clean_conv_id,
            require_session_link=False,
            allow_legacy=False,
        )
    params = body.model_dump(exclude_none=True)
    result = await _tool_manager.call(
        "doc_search",
        params,
        context=_document_tool_context(
            user_id=principal.user_id,
            tenant_id=principal.tenant_id,
            conv_id=clean_conv_id,
            doc_id=body.doc_id,
        ),
        use_cache=True,
        rerank_top_k=body.top_k,
    )
    if not result.success:
        raise HTTPException(500, result.error or "文档检索失败")
    return {
        "query": body.query,
        "doc_id": body.doc_id,
        "results": result.data,
        "reranked": result.reranked,
    }


@app.post("/documents/summarize", tags=["文档处理"])
async def document_summarize(body: DocumentSkillInput):
    """生成文档摘要、核心要点和待办项。"""
    return await _call_document_skill("doc_summarize", body)


@app.post("/documents/keywords", tags=["文档处理"])
async def document_keywords(body: DocumentSkillInput):
    """抽取文档关键词、实体和主题。"""
    return await _call_document_skill("doc_keywords", body)


@app.post("/documents/proofread", tags=["文档处理"])
async def document_proofread(body: DocumentSkillInput):
    """检查文档错别字、病句和表达优化点。"""
    return await _call_document_skill("doc_proofread", body)


# ── Phase B-3: 模型 API ─────────────────────────────────────────────────────

@app.get("/models", tags=["模型"])
async def list_models():
    """返回可用模型列表（不含 API Key）。"""
    if _model_registry is None:
        return {"models": [], "default": None}
    return {
        "models": [
            {
                "name": m.name,
                "provider": m.provider,
                "cost_ratio": m.cost_ratio,
                "capabilities": m.capabilities,
                "max_tokens": m.max_tokens,
                "context_window": m.max_tokens,
                "max_output_tokens": getattr(m, "max_output_tokens", None),
                "tags": m.tags,
            }
            for m in _model_registry.list_all()
        ],
        "default": _model_registry.get_default().name,
    }


@app.post("/models/reload", tags=["模型"], dependencies=[Depends(require_admin)])
async def reload_models():
    """热加载模型配置（无需重启）。"""
    if _model_registry is None:
        raise HTTPException(503, "模型服务未初始化")
    _model_registry.reload()
    return {
        "models": len(_model_registry.list_all()),
        "default": _model_registry.get_default().name,
    }


@app.post("/models/custom", tags=["models"], dependencies=[Depends(require_admin)])
async def register_custom_model(body: CustomModelInput):
    """Validate and temporarily register a user-provided OpenAI-compatible model."""
    if _model_registry is None:
        raise HTTPException(503, "模型服务未初始化")
    _validate_custom_model(body)
    cfg = _model_registry.register_temporary({
        "name": body.name,
        "provider": body.provider,
        "api_key": body.api_key,
        "base_url": body.base_url,
        "model_id": body.model_id,
        "context_window": body.context_window,
        "max_output_tokens": body.max_output_tokens,
        "capabilities": body.capabilities,
    })
    return {
        "model": {
            "name": cfg.name,
            "provider": cfg.provider,
            "model_id": cfg.model_id,
            "cost_ratio": cfg.cost_ratio,
            "capabilities": cfg.capabilities,
            "max_tokens": cfg.max_tokens,
            "context_window": cfg.max_tokens,
            "max_output_tokens": cfg.max_output_tokens,
            "tags": cfg.tags,
        }
    }


def _validate_custom_model(model: CustomModelInput) -> None:
    parsed = urlparse(model.base_url)
    if parsed.scheme != "https":
        raise HTTPException(400, "自定义模型必须使用 HTTPS")
    if not parsed.hostname:
        raise HTTPException(400, "自定义模型 base_url 无效")
    host = parsed.hostname.lower()
    if host in {"localhost", "0.0.0.0"} or host.endswith(".local") or "internal" in host:
        raise HTTPException(400, "自定义模型不允许使用本地或内网地址")
    if _is_private_url(model.base_url):
        raise HTTPException(400, "自定义模型不允许使用内网地址")


def _is_private_url(url: str) -> bool:
    host = urlparse(url).hostname or ""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


@app.post("/documents/chat", tags=["文档处理"])
async def document_chat(req: DocumentChatRequest, principal: Principal = Depends(require_user)):
    """
    围绕文档进行多轮问答。

    上下文由 Redis 最近对话、文档状态和 ChromaDB Top-K 文档片段组成。
    """
    if _orchestrator is None or _memory is None or _tool_manager is None:
        raise HTTPException(503, "服务未就绪")

    try:
        principal = _principal_for_direct_call(req, principal)
        bind_principal_user_and_permission(req, principal)
        request_id = str(uuid.uuid4())[:8]
        return await _document_chat_impl(req, request_id=request_id)
    except HTTPException:
        raise
    except Exception as ex:
        logger.exception("document_chat 未处理异常: %s", ex)
        raise HTTPException(
            status_code=500,
            detail="处理请求时发生内部错误，请稍后重试。如持续出现，请检查 LLM API 配置（DEEPSEEK_API_KEY / DEEPSEEK_MODEL / DEEPSEEK_BASE_URL）是否正确。",
        )


async def _document_chat_impl(req: DocumentChatRequest, *, channel_session: Any = None, request_id: Optional[str] = None):
    """document_chat 的实际实现，由 document_chat 包裹异常处理。"""
    from agents.base import Request as OrcReq
    from memory.conversation_memory import MsgRole

    conv_id = (
        getattr(channel_session, "conv_id", None)
        or req.conv_id
        or str(uuid.uuid4())
    )
    request_has_session = bool(getattr(channel_session, "conv_id", None) or req.conv_id)
    if req.doc_id:
        _assert_document_access(
            req.doc_id,
            user_id=req.user_id,
            tenant_id=getattr(req, "tenant_id", "default"),
            conv_id=conv_id,
            require_session_link=request_has_session,
            allow_legacy=False,
        )
    context_files = _clean_context_files(getattr(req, "context_files", None))
    ide_context = _ide_context_prompt(None, context_files)
    auto_mode = bool(getattr(req, "auto_mode", True))
    requested_model = getattr(req, "model", None)
    auto_policy = getattr(req, "auto_policy", None)
    show_trace = bool(getattr(req, "show_trace", True))
    request_id = request_id or str(uuid.uuid4())[:8]
    mem_ctx = await _get_memory_context(
        _memory,
        user_id=req.user_id,
        conv_id=conv_id,
        query=req.message,
        doc_id=req.doc_id,
        tenant_id=getattr(req, "tenant_id", "default"),
        allowed_doc_ids=[req.doc_id] if req.doc_id else None,
    )
    history = [
        {"role": m.role.value, "content": m.content}
        for m in mem_ctx.short_term_messages[-5:]
    ] if mem_ctx.short_term_messages else None

    # ── MCP 自动连接：会话开始时自动激活已注册但未连接的服务 ──────
    logger.info("MCP auto-connect check: tm=%s enabled=%s", 
                _tool_manager is not None,
                getattr(_tool_manager, '_mcp_enabled', False) if _tool_manager else 'N/A')
    if _tool_manager is not None and getattr(_tool_manager, '_mcp_enabled', False):
        try:
            registry = getattr(_tool_manager, '_mcp_registry', None)
            if registry is not None:
                scope_id = f"{req.user_id}:{conv_id}"
                for server in registry.list():
                    key = (scope_id, server.name)
                    if key not in getattr(_tool_manager, '_mcp_connections', {}):
                        logger.info("MCP auto-connect: %s for session %s", server.name, scope_id)
                        await _tool_manager.connect_mcp_server(
                            server.name,
                            context={"user_id": req.user_id, "conv_id": conv_id},
                        )
        except Exception as ex:
            logger.warning("MCP auto-connect skipped: %s", ex)

    react_result = None
    evidence_list: List[Dict[str, Any]] = []
    repo_root = getattr(req, "repo_root", None)
    full_context = "\n\n".join(part for part in [mem_ctx.to_prompt_text(), ide_context] if part)
    evidence_chunks = _evidence_chunks_from_items(evidence_list)

    # ── R-DP01: 输入 PII 脱敏（在 InputGuard 之前执行）──────────
    message = req.message
    if _pii_sanitizer is not None:
        pii_result = _pii_sanitizer.sanitize(message)
        if pii_result.pii_detected:
            message = pii_result.sanitized_text

    # ── Guardrail L1: 输入内容安全过滤 ──────────────────────────────
    if _input_guard is not None:
        input_result = await _input_guard.check(message, context={
            "user_id": req.user_id,
            "conv_id": conv_id,
        })
        if not input_result.allowed:
            return {
                "conv_id": conv_id,
                "doc_id": req.doc_id,
                "response": "抱歉，您的请求包含不符合内容安全策略的信息，无法处理。",
                "agent_type": "guard",
                "latency_ms": input_result.latency_ms,
            }

    react_result, evidence_list = await _preload_document_evidence(
        query=message,
        top_k=req.top_k,
        candidate_k=getattr(req, "candidate_k", None),
        doc_id=req.doc_id,
        user_id=req.user_id,
        tenant_id=getattr(req, "tenant_id", "default"),
        conv_id=conv_id,
        request_id=request_id,
    )
    evidence_chunks = _evidence_chunks_from_items(evidence_list)
    full_context = _inject_document_evidence_context(
        full_context,
        evidence_chunks,
        require_evidence=_rag_evidence_required(req.doc_id),
    )

    orch_req = OrcReq(
        message=message,
        user_id=req.user_id,
        conv_id=conv_id,
        tenant_id=getattr(req, "tenant_id", "default"),
            context=full_context,
        history=history,
        request_id=request_id,
        answer_mode=getattr(req, "answer_mode", None),
        doc_id=getattr(req, "doc_id", None),
        repo_root=repo_root,
        scratchpad={"context_files": context_files} if context_files else {},
        channel=getattr(channel_session, "channel", ""),
        account_id=getattr(channel_session, "account_id", ""),
        sender_id=getattr(channel_session, "sender_id", ""),
        session_key=getattr(channel_session, "session_key", ""),
        agent_id=getattr(channel_session, "agent_id", ""),
        gateway_entry=channel_session is not None,
        permission_level=getattr(req, "permission_level", "default"),
        web_search_enabled=getattr(req, "web_search_enabled", False),
    )

    setattr(orch_req, "allow_model_fallback", auto_mode)
    orch_req.route_trace["model_auto"] = auto_mode
    if not auto_mode and requested_model:
        orch_req.route_trace["model_requested"] = requested_model

    # Phase D-1: 模型选择。Auto 模式返回结构化 route decision，手动模式保留用户指定模型。
    if _model_registry is not None:
        model_route = None
        if auto_mode and _auto_router is not None:
            try:
                decision = _auto_router.select(
                    orch_req,
                    _model_registry.list_all(),
                    policy=auto_policy,
                )
                model_name = decision.model_name
                model_route = decision.to_public_dict()
                orch_req.route_trace["model_route"] = model_route
            except Exception as ex:
                logger.warning("AutoRouter 决策失败，降级到默认模型: %s", ex)
                model_name = _model_registry.get_default().name
                orch_req.route_trace["model_route"] = {
                    "model_name": model_name,
                    "fallback_chain": [],
                    "reason_codes": ["auto_router:error", "fallback:default"],
                    "policy": auto_policy or os.getenv("AUTO_ROUTE_POLICY", "balanced"),
                    "error": str(ex),
                }
        elif auto_mode:
            model_name = _model_registry.get_default().name
        else:
            model_name = requested_model or _model_registry.get_default().name

        model_cfg = _model_registry.get(model_name)
        if model_cfg is None:
            logger.warning("模型 %s 不存在，降级到默认模型", model_name)
            model_cfg = _model_registry.get_default()
            model_name = model_cfg.name

        orch_req.model = model_name
        orch_req.model_config = model_cfg

    # ── R-DRS01: 领域风险分类 ───────────────────────────────────────
    if _domain_risk_classifier is not None:
        try:
            domain_risk = await _domain_risk_classifier.classify(
                req.message, history=history,
            )
            orch_req.domain_risk = domain_risk
            orch_req.route_trace["domain_risk"] = {
                "domain": domain_risk.domain.value,
                "risk_level": domain_risk.risk_level.value,
                "confidence": domain_risk.confidence,
                "stage": domain_risk.stage,
                "subcategory": domain_risk.subcategory,
            }
        except Exception as ex:
            logger.warning("领域风险分类失败，跳过风险判定: %s", ex)

    result = await _run_orchestrator_request(
        orch_req,
        use_router=_should_use_execution_router(getattr(req, "use_router", None)),
        evidence_chunks=evidence_chunks,
    )
    hitl_payload = _hitl_result_payload(result)
    if hitl_payload is not None:
        return {
            "conv_id": conv_id,
            "doc_id": req.doc_id,
            "response": str(result.response),
            "agent_type": result.agent_type.value,
            "latency_ms": round(result.latency_ms, 1),
            "sources": evidence_list,
            "tool_traces": [],
            "request_id": request_id,
            **hitl_payload,
        }
    response_text = str(result.response)
    if _agent_outputs_all_failed(result) and react_result:
        fallback_response = _document_evidence_fallback(
            req.message,
            evidence_list,
            error=_agent_failure_summary(result),
        )
        if fallback_response:
            logger.warning(
                "Document chat agent failed; returning evidence fallback for request %s",
                request_id,
            )
            response_text = fallback_response

    response_text, refused_without_evidence = _apply_no_evidence_refusal(
        response_text,
        doc_id=req.doc_id,
        evidence_items=evidence_list,
        result=result,
    )
    if refused_without_evidence:
        orch_req.route_trace["no_evidence_refusal"] = True

    response_answerability = _response_answerability(
        getattr(orch_req, "route_trace", {}) or {},
        list(react_result.traces if react_result else [])
        + list(getattr(result, "react_traces", None) or []),
        evidence_list,
        query=req.message,
    )
    response_text, conflict_guarded = _apply_conflict_answerability_guard(
        response_text,
        answerability=response_answerability,
        query=req.message,
    )
    if conflict_guarded:
        orch_req.route_trace["conflict_answerability_guard"] = True

    response_text, video_evidence_validation = _apply_video_evidence_guard(
        response_text,
        evidence_list,
    )
    if video_evidence_validation.get("applies"):
        orch_req.route_trace["video_evidence_validation"] = video_evidence_validation

    memory_metadata = {"doc_id": req.doc_id} if req.doc_id else None
    await _add_memory_message(_memory, req.user_id, conv_id, MsgRole.USER, req.message,
                              metadata=memory_metadata, tenant_id=getattr(req, "tenant_id", "default"))
    await _add_memory_message(_memory, req.user_id, conv_id, MsgRole.ASSISTANT, response_text,
                              metadata=memory_metadata, tenant_id=getattr(req, "tenant_id", "default"))
    _record_agent_memories(
        user_id=req.user_id,
        conv_id=conv_id,
        message=req.message,
        result=result,
        doc_id=req.doc_id,
        evidence=evidence_list,
        tool_trace_ids=react_result.trace_ids() if react_result else [],
        tenant_id=getattr(req, "tenant_id", "default"),
    )

    # 提交归档任务到可靠队列（Phase I: R-MDQ05）
    if _agent_memory and _archive_queue:
        await _enqueue_memory_archive(
            _archive_queue, req.user_id, conv_id, req.doc_id or "",
            tenant_id=getattr(req, "tenant_id", "default"),
        )
    elif _agent_memory:
        asyncio.create_task(
            _memory.archive_session_to_agent_memory(
                _agent_memory, req.user_id, conv_id, doc_id=req.doc_id,
                tenant_id=getattr(req, "tenant_id", "default"),
            )
        )

    # ReAct 模式下从 Agent 内部 function calling trace 收集。
    trace_list = list(react_result.traces if react_result else [])
    trace_list.extend(list(getattr(result, 'react_traces', None) or []))

    # ── Guardrail L3: 输出内容安全过滤 ──────────────────────────────
    if _output_guard is not None:
        try:
            output_result = await _output_guard.check(
                response_text=response_text,
                tool_traces=trace_list,
                user_id=req.user_id,
                conv_id=conv_id,
            )
            if output_result.pii_findings:
                response_text = output_result.sanitized_text or response_text
            if output_result.moderated:
                if _output_guard.policy == "block":
                    response_text = (
                        "抱歉，生成的回答包含不符合内容安全策略的信息，已被拦截。"
                    )
            if output_result.consistency_findings:
                response_text = output_result.corrected_text or response_text
        except Exception as ex:
            logger.warning("OutputGuard check failed (fail-open): %s", ex)

    route_trace = getattr(orch_req, "route_trace", {}) or {}
    fallback_trace = route_trace.get("model_fallback") or {}
    model_route = route_trace.get("model_route")
    execution_route = route_trace.get("execution_route")
    generation = route_trace.get("generation")
    model_used = (
        fallback_trace.get("to")
        or route_trace.get("model_used")
        or (model_route or {}).get("model_name")
        or getattr(orch_req, "model", None)
        or (_model_registry.get_default().name if _model_registry else None)
    )

    response_body = {
        "conv_id": conv_id,
        "doc_id": req.doc_id,
        "response": response_text,
        "agent_type": result.agent_type.value,
        "latency_ms": round(result.latency_ms, 1),
        "sources": evidence_list,
        "tool_traces": [trace.to_dict() for trace in trace_list],
        "model_used": model_used,
        "model_auto": auto_mode if _model_registry else None,
        "model_fallback": bool(fallback_trace),
        "model_route": model_route,
        "execution_route": execution_route,
        "run_id": getattr(result, "run_id", None),
        "model_fallback_from": fallback_trace.get("from"),
        "model_fallback_reason": fallback_trace.get("reason"),
        "generation": generation,
        "answerability": response_answerability,
        "video_evidence_validation": route_trace.get("video_evidence_validation"),
        "reasoning_content": _collect_reasoning_content(result, trace_list),
        "generated_file": await _generated_file_for_response(
            response_text, trace_list, req.message,
        ),
        "channel": getattr(channel_session, "channel", None),
        "session_key": getattr(channel_session, "session_key", None),
        "request_id": request_id,
        # R-RF06: 追问建议
        "need_clarification": getattr(getattr(result, 'clarification', None), 'needed', False),
        "clarification_reason": getattr(getattr(result, 'clarification', None), 'reason', ''),
        "clarification_questions": getattr(getattr(result, 'clarification', None), 'questions', []),
        "missing_slots": getattr(getattr(result, 'clarification', None), 'missing_slots', []),
    }
    if show_trace:
        response_body["trace_summary"] = _build_trace_summary(
            traces=trace_list,
            evidence_items=evidence_list,
            latency_ms=result.latency_ms,
            generation=generation,
            retrieval_trace=getattr(react_result, "retrieval_trace", None),
        )
    return response_body


def _response_answerability(
    route_trace: Dict[str, Any],
    traces: Sequence[Any],
    evidence_items: Sequence[Any],
    *,
    query: str = "",
) -> str:
    evidence_answerability = ""
    if evidence_items:
        try:
            from mcp.rag_retrieval_policy import classify_answerability

            evidence_answerability, _ = classify_answerability(
                [dict(item) for item in evidence_items if isinstance(item, dict)],
                query=query,
            )
        except Exception:
            logger.warning("answerability evidence classification failed", exc_info=True)
    if evidence_answerability == "conflict":
        return "conflict"
    retrieval = route_trace.get("rag_retrieval") or {}
    value = str(retrieval.get("answerability") or "")
    if value in {"sufficient", "insufficient", "conflict", "unsupported_scope"}:
        return value
    for trace in reversed(list(traces or [])):
        data = getattr(trace, "result_data", None)
        if isinstance(data, dict):
            value = str(data.get("answerability") or "")
            if value in {"sufficient", "insufficient", "conflict", "unsupported_scope"}:
                return value
    if route_trace.get("no_evidence_refusal"):
        return "insufficient"
    if evidence_answerability in {"sufficient", "insufficient", "unsupported_scope"}:
        return evidence_answerability
    return "sufficient" if evidence_items else "insufficient"


def _agent_outputs_all_failed(result: Any) -> bool:
    outputs = list(getattr(result, "agent_outputs", None) or [])
    return bool(outputs) and not any(bool(getattr(output, "success", False)) for output in outputs)


def _agent_failure_summary(result: Any) -> str:
    outputs = list(getattr(result, "agent_outputs", None) or [])
    errors = [str(getattr(output, "error", "") or "") for output in outputs]
    return "\n".join(error for error in errors if error)


def _document_evidence_fallback(message: str, evidence_items: List[Dict[str, Any]], error: str = "") -> str:
    snippets = []
    seen = set()
    for item in evidence_items:
        content = str(item.get("content_preview") or item.get("content") or "").strip()
        if not content:
            continue
        content = " ".join(content.split())
        key = content[:120]
        if key in seen:
            continue
        seen.add(key)
        chunk = item.get("chunk", "")
        label = f"片段 {chunk}" if chunk != "" else "检索片段"
        snippets.append((label, content[:420]))
        if len(snippets) >= 3:
            break

    if not snippets:
        return ""

    lower_message = (message or "").lower()
    wants_summary = any(
        keyword in lower_message
        for keyword in ("总结", "摘要", "概括", "核心内容", "关键结论", "待办", "summary", "summarize")
    )
    if "401" in error or "Authentication" in error or "authentication" in error:
        reason = "DeepSeek API 认证失败"
    else:
        reason = "当前模型生成服务暂时不可用"
    intro = f"{reason}，我先基于已检索到的文档片段给出{'提取式摘要' if wants_summary else '提取式回答'}："

    lines = [intro, ""]
    lines.extend(f"- {label}: {content}" for label, content in snippets)
    if wants_summary and "待办" in message:
        lines.extend(["", "待办事项：当前检索片段未直接给出明确待办清单，建议模型服务恢复后再做完整归纳。"])
    return "\n".join(lines)


@app.get("/documents/{doc_id}", tags=["文档处理"])
async def get_document(
    doc_id: str,
    conv_id: Optional[str] = None,
    principal: Principal = Depends(require_user),
):
    """查询文档元信息、处理状态和 chunk 记录。"""
    if _document_store is None:
        raise HTTPException(503, "文档服务未初始化")
    _assert_document_access(
        doc_id,
        user_id=principal.user_id,
        tenant_id=principal.tenant_id,
        conv_id=conv_id,
        require_session_link=False,
        allow_legacy=True,
    )
    doc = _document_store.get_document(doc_id)
    if not doc:
        raise HTTPException(404, "文档不存在")
    return {"document": doc, "chunks": _document_store.list_chunks(doc_id)}


@app.delete("/documents/{doc_id}", tags=["文档处理"])
async def delete_document(
    doc_id: str,
    principal: Principal = Depends(require_user),
):
    """Delete an owned document and every server-managed derivative."""
    if _document_store is None or _document_kb is None:
        raise HTTPException(503, "文档服务未初始化")
    _assert_document_access(
        doc_id,
        user_id=principal.user_id,
        tenant_id=principal.tenant_id,
        require_session_link=False,
        allow_legacy=False,
    )
    doc = _document_store.get_document(doc_id)
    if not doc:
        raise HTTPException(404, "Document does not exist")
    sag_deleted = False
    sag_client = _sag_retrieval_client()
    if sag_client is not None and getattr(sag_client.config, "mode", "disabled") != "disabled":
        try:
            sag_deleted = await sag_client.delete_document(
                tenant_id=str(doc.get("tenant_id") or principal.tenant_id or "default"),
                doc_id=doc_id,
            )
        except Exception as ex:
            logger.warning("SAG document deletion failed doc_id=%s", doc_id, exc_info=True)
            if _sag_index_is_required():
                raise HTTPException(503, "SAG document cleanup failed") from ex
    _document_kb.delete_document(doc_id)
    if not _document_store.delete_document(doc_id, delete_original=True):
        raise HTTPException(404, "文档不存在")
    refresh_hybrid_index = getattr(_document_skill_service, "refresh_hybrid_index", None)
    if callable(refresh_hybrid_index):
        refresh_hybrid_index()
    _invalidate_doc_search_cache()
    return {"doc_id": doc_id, "deleted": True, "sag_deleted": sag_deleted}


async def _call_document_skill(skill_name: str, body: DocumentSkillInput):
    if _tool_manager is None:
        raise HTTPException(503, "Skill 管理器未初始化")
    params = body.model_dump(exclude_none=True)
    if not params.get("doc_id") and not params.get("content"):
        raise HTTPException(400, "doc_id 和 content 至少需要提供一个")
    result = await _tool_manager.call(skill_name, params, use_cache=False)
    if not result.success:
        raise HTTPException(500, result.error or f"{skill_name} 执行失败")
    return result.data


def _file_type(filename: str) -> str:
    if "." not in filename:
        return "txt"
    return filename.rsplit(".", 1)[-1].lower()


def _title_from_filename(filename: str) -> str:
    return filename.rsplit(".", 1)[0] if "." in filename else filename


def _document_status_for_client(status: str) -> str:
    normalized = (status or "").strip().lower()
    if normalized in {"queued", "ready", "failed"}:
        return normalized
    if normalized == "uploaded":
        return "queued"
    if normalized in {"parsing", "indexing", "running", "retrying", "processing"}:
        return "processing"
    return "processing"


def _save_uploaded_document(
    doc_id: str,
    file_type: str,
    content: bytes,
    *,
    tenant_id: str = "default",
) -> pathlib.Path:
    from storage.document_paths import document_original_path

    path = document_original_path(
        tenant_id=tenant_id,
        doc_id=doc_id,
        file_type=file_type,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def _media_max_bytes() -> int:
    return _parse_byte_limit(os.getenv("DOCFLOW_MEDIA_MAX_BYTES", "500MB"), 500 * 1024 * 1024)


async def _ingest_video_upload_stream(
    *,
    file: UploadFile,
    filename: str,
    content_type: str,
    user_id: str,
    tenant_id: str,
    conv_id: str,
    doc_id: Optional[str],
) -> Dict[str, Any]:
    """Persist a potentially large video without materializing it in Python memory."""
    if _media_store is None or _video_worker is None:
        raise HTTPException(503, "视频异步处理服务未启用")
    if doc_id and _document_store is not None:
        _assert_document_access(
            doc_id,
            user_id=user_id,
            tenant_id=tenant_id,
            conv_id=conv_id,
            require_session_link=False,
            allow_legacy=False,
        )

    from core.media_coordination import media_stream_digests, scoped_media_key

    max_bytes = _media_max_bytes()
    try:
        digests, size_bytes = await asyncio.to_thread(
            media_stream_digests,
            file.file,
            max_bytes=max_bytes,
        )
    except ValueError as ex:
        raise HTTPException(413, f"媒体文件大小超过 {_format_bytes(max_bytes)} 限制") from ex

    pipeline_version = os.getenv("VIDEO_PIPELINE_VERSION", "v1")
    coordination_key = scoped_media_key(
        tenant_id=tenant_id,
        user_id=user_id,
        md5=digests.md5,
        pipeline_version=pipeline_version,
    )
    reservation_owner = str(uuid.uuid4())
    if _media_task_coordinator is not None:
        acquired = await _media_task_coordinator.reserve(
            coordination_key,
            reservation_owner,
            ttl_seconds=int(os.getenv("MEDIA_UPLOAD_LOCK_TTL_SECONDS", "120")),
        )
        if not acquired:
            for _ in range(10):
                known_task_id = await _media_task_coordinator.get_task(coordination_key)
                known_task = _media_store.get_media_task(known_task_id) if known_task_id else None
                if known_task is not None:
                    known_asset = _media_store.get_media_asset(str(known_task["media_id"]))
                    if known_asset is not None:
                        asset = _media_store.link_media_to_session(
                            media_id=str(known_asset["media_id"]),
                            user_id=user_id,
                            tenant_id=tenant_id,
                            conv_id=conv_id,
                            source="redis-md5-dedup",
                        ) or known_asset
                        return _video_upload_response(asset, known_task, deduplicated=True)
                await asyncio.sleep(0.05)
            raise HTTPException(409, "相同视频正在创建处理任务，请稍后重试", headers={"Retry-After": "1"})

    existing = _media_store.find_media_by_digest(
        digests.sha256,
        user_id=user_id,
        tenant_id=tenant_id,
        modality="video",
    )
    if existing is not None:
        asset = _media_store.link_media_to_session(
            media_id=str(existing["media_id"]),
            user_id=user_id,
            tenant_id=tenant_id,
            conv_id=conv_id,
            source="digest-dedup",
        ) or existing
        tasks = _media_store.list_media_tasks(media_id=str(asset["media_id"]), limit=1)
        if tasks:
            task = tasks[0]
            if _media_task_coordinator is not None:
                await _media_task_coordinator.remember_task(coordination_key, str(task["task_id"]))
                await _media_task_coordinator.release(coordination_key, reservation_owner)
            return _video_upload_response(asset, task, deduplicated=True)

    try:
        asset = await asyncio.to_thread(
            _media_store.save_original_stream,
            filename=filename,
            content_type=content_type,
            modality="video",
            stream=file.file,
            size_bytes=size_bytes,
            digest=digests.sha256,
            doc_id=doc_id,
            user_id=user_id,
            tenant_id=tenant_id,
            conv_id=conv_id,
        )
        if _object_store is not None:
            suffix = Path(filename).suffix.lower()
            object_uri = await _object_store.put_file(
                f"media/{asset['media_id']}/original{suffix}",
                Path(str(asset["storage_path"])),
                content_type=content_type or "application/octet-stream",
            )
            asset = _media_store.set_media_object_uri(str(asset["media_id"]), object_uri) or asset
    except Exception as ex:
        if "asset" in locals():
            _remove_local_media_original(asset)
            _media_store.delete_media_asset(str(asset["media_id"]))
        if _media_task_coordinator is not None:
            await _media_task_coordinator.release(coordination_key, reservation_owner)
        logger.exception("Streaming video persistence failed")
        raise HTTPException(503, "视频原文件持久化失败") from ex

    task = _media_store.create_media_task(
        media_id=str(asset["media_id"]),
        idempotency_key=f"{tenant_id}:{user_id}:{digests.sha256}:video_ingest:{pipeline_version}",
        max_attempts=int(os.getenv("VIDEO_TASK_MAX_ATTEMPTS", "3")),
    )
    try:
        await _video_worker.enqueue(task, trace_id=str(uuid.uuid4()))
    except Exception as ex:
        task = _media_store.update_media_task(
            str(task["task_id"]),
            status="failed",
            stage="failed",
            progress=1.0,
            error=f"queue publish failed: {ex}",
        ) or task
        if _media_task_coordinator is not None:
            await _media_task_coordinator.release(coordination_key, reservation_owner)
        raise HTTPException(503, "视频任务入队失败，可在媒体库重试") from ex
    if _media_task_coordinator is not None:
        await _media_task_coordinator.remember_task(coordination_key, str(task["task_id"]))
        await _media_task_coordinator.release(coordination_key, reservation_owner)
    return _video_upload_response(asset, task, deduplicated=False)


def _video_upload_response(
    asset: Dict[str, Any],
    task: Dict[str, Any],
    *,
    deduplicated: bool,
) -> Dict[str, Any]:
    return {
        "media_id": asset["media_id"],
        "task_id": task["task_id"],
        "status": task["status"],
        "stage": task["stage"],
        "progress": task["progress"],
        "modality": "video",
        "deduplicated": deduplicated,
        "media": asset,
    }


def _remove_local_media_original(asset: Dict[str, Any]) -> None:
    """Best-effort cleanup limited to the one server-managed media directory."""
    path = Path(str(asset.get("storage_path") or ""))
    media_id = str(asset.get("media_id") or "")
    if not media_id or path.parent.name != media_id:
        return
    try:
        path.unlink(missing_ok=True)
        path.parent.rmdir()
    except OSError:
        logger.warning("Unable to remove local media original: %s", path, exc_info=True)


def _parse_byte_limit(value: str, default: int) -> int:
    clean = (value or "").strip().lower().replace(" ", "")
    if not clean:
        return default
    units = [
        ("gb", 1024 * 1024 * 1024),
        ("g", 1024 * 1024 * 1024),
        ("mb", 1024 * 1024),
        ("m", 1024 * 1024),
        ("kb", 1024),
        ("k", 1024),
        ("b", 1),
    ]
    for suffix, multiplier in units:
        if clean.endswith(suffix):
            number = clean[: -len(suffix)]
            try:
                return max(1, int(float(number) * multiplier))
            except ValueError:
                return default
    try:
        return max(1, int(clean))
    except ValueError:
        return default


def _format_bytes(value: int) -> str:
    if value % (1024 * 1024) == 0:
        return f"{value // (1024 * 1024)}MB"
    if value % 1024 == 0:
        return f"{value // 1024}KB"
    return f"{value} bytes"


def _extraction_status_value(status: Any) -> str:
    return getattr(status, "value", str(status))


def _index_media_extraction_for_rag(
    *,
    asset: Dict[str, Any],
    extraction_row: Dict[str, Any],
) -> List[Dict[str, Any]]:
    if _document_kb is None:
        logger.warning("Document knowledge base is not initialized; media extraction was not indexed")
        return []

    # MM-RAG01: 获取文档标题作为上下文锚点
    doc_title = ""
    doc_id = str(asset.get("doc_id") or "")
    if doc_id and _document_store is not None:
        try:
            doc = _document_store.get_document(doc_id)
            if doc:
                doc_title = str(doc.get("title") or doc.get("filename") or "")
        except Exception:
            pass

    common = {
        "media_id": str(asset.get("media_id") or ""),
        "extraction_id": str(extraction_row.get("extraction_id") or ""),
        "doc_id": asset.get("doc_id") or "",
        "user_id": str(asset.get("user_id") or "anonymous"),
        "tenant_id": str(asset.get("tenant_id") or "default"),
        "conv_id": "",
        "pipeline": str(extraction_row.get("pipeline") or ""),
        "provider": str(extraction_row.get("provider") or ""),
        "model": str(extraction_row.get("model") or ""),
        "filename": str(asset.get("filename") or ""),
        "document_title": doc_title,
    }
    metadata_value = extraction_row.get("metadata")
    if not isinstance(metadata_value, dict):
        try:
            metadata_value = json.loads(str(extraction_row.get("metadata_json") or "{}"))
        except (TypeError, json.JSONDecodeError):
            metadata_value = {}
    video_context = metadata_value.get("video_context") if isinstance(metadata_value, dict) else None
    video_indexer = getattr(_document_kb, "index_video_context", None)
    if str(asset.get("modality") or "") == "video" and isinstance(video_context, dict) and callable(video_indexer):
        records = video_indexer(context=video_context, **common)
    else:
        records = _document_kb.index_media_extraction(
            modality=str(asset.get("modality") or ""),
            text=str(extraction_row.get("text") or ""),
            **common,
        )
    refresh_hybrid_index = getattr(_document_skill_service, "refresh_hybrid_index", None)
    if callable(refresh_hybrid_index):
        refresh_hybrid_index()
    _invalidate_doc_search_cache()
    return records


def _sag_retrieval_client() -> Any:
    return getattr(_document_skill_service, "_sag_retrieval", None)


def _sag_index_is_required() -> bool:
    client = _sag_retrieval_client()
    mode = str(getattr(getattr(client, "config", None), "mode", "disabled"))
    configured = os.getenv("SAG_RAG_INDEX_REQUIRED", "0").strip().lower() in {
        "1", "true", "yes", "on",
    }
    return configured or mode == "enforce"


async def _publish_media_extraction_to_sag(
    *,
    asset: Dict[str, Any],
    extraction_row: Dict[str, Any],
) -> bool:
    client = _sag_retrieval_client()
    if client is None or getattr(client.config, "mode", "disabled") == "disabled":
        return False
    export = getattr(_document_kb, "get_media_chunks_for_sag", None)
    if not callable(export):
        return False
    tenant_id = str(asset.get("tenant_id") or "default")
    user_id = str(asset.get("user_id") or "anonymous")
    extraction_id = str(extraction_row.get("extraction_id") or "")
    chunks = export(
        extraction_id=extraction_id,
        tenant_id=tenant_id,
        user_id=user_id,
    )
    if not chunks:
        return False
    media_id = str(asset.get("media_id") or "")
    resource_id = f"media:{media_id}:{extraction_id}"
    result = await client.index_document(
        tenant_id=tenant_id,
        user_id=user_id,
        doc_id=resource_id,
        title=str(asset.get("filename") or media_id or resource_id),
        file_type=str(asset.get("modality") or "media"),
        chunks=chunks,
    )
    return int(result.get("chunk_count") or 0) == len(chunks)


def _invalidate_doc_search_cache() -> int:
    if _tool_manager is None:
        return 0
    invalidate = getattr(_tool_manager, "invalidate_cache", None)
    if callable(invalidate):
        return int(invalidate("doc_search") or 0) + int(invalidate("doc_table_query") or 0)

    cache = getattr(_tool_manager, "_cache", None)
    if not isinstance(cache, dict):
        return 0
    keys = [
        key for key in cache
        if str(key).startswith("doc_search:") or str(key).startswith("doc_table_query:")
    ]
    for key in keys:
        del cache[key]
    return len(keys)


def _failed_multimodal_extraction(
    *,
    filename: str,
    content_type: str,
    content: bytes,
    metadata: Dict[str, Any],
    error: str,
):
    from core.multimodal_extraction import ExtractionResult, ExtractionStatus, MultimodalExtractionService
    from core.multimodal_input import MultimodalInputNormalizer

    normalizer = MultimodalInputNormalizer()
    block = normalizer.from_upload(
        filename=filename,
        content_type=content_type,
        content=content,
        metadata=metadata,
    )
    result = ExtractionResult(
        modality=block.modality,
        pipeline=block.metadata.get("required_pipeline") or "unsupported",
        provider="api",
        status=ExtractionStatus.FAILED,
        error=error,
        metadata={**metadata, "source": "api_exception"},
    )
    return MultimodalExtractionService._block_with_extraction(block, result), result


def _build_trace_summary(
    traces: List[Any],
    evidence_items: List[Dict[str, Any]],
    latency_ms: float,
    generation: Optional[Dict[str, Any]] = None,
    retrieval_trace: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """从 ReAct traces 构建前端友好的 trace_summary。"""
    steps = []
    for trace in traces:
        params = getattr(trace, "params", {}) or {}
        # 过滤敏感/过长参数
        safe_params = {
            k: v for k, v in params.items()
            if k not in {"api_key", "token", "password"}
        }
        params_text = ", ".join(
            f"{k}={_truncate(str(v), 40)}"
            for k, v in list(safe_params.items())[:3]
        )

        # 结果摘要
        items = _count_result_items(getattr(trace, "result_data", None))
        result_summary = f"命中 {items} 条结果" if items else "无结果"

        steps.append({
            "tool_name": getattr(trace, "tool_name", "unknown"),
            "status": "success" if getattr(trace, "success", False) else "failed",
            "params_summary": params_text,
            "result_summary": result_summary,
            "cached": bool(getattr(trace, "cached", False)),
        })

    return {
        "tool_count": len(traces),
        "source_count": len(evidence_items),
        "latency_ms": round(latency_ms, 1),
        "steps": steps,
        "generation": generation,
        "retrieval": _compact_retrieval_trace(retrieval_trace),
    }


def _compact_retrieval_trace(trace: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not isinstance(trace, dict) or not trace:
        return {}
    final = trace.get("final") if isinstance(trace.get("final"), list) else []
    final_ids = [str(item.get("chunk_id") or "") for item in final]
    if not final_ids and isinstance(trace.get("control_chunk_ids"), list):
        final_ids = [str(value or "") for value in trace["control_chunk_ids"]]
    return {
        key: trace.get(key)
        for key in (
            "schema_version",
            "policy_version",
            "policy_config_hash",
            "alignment_mode",
            "selected_path",
            "selected_mode",
            "requested_top_k",
            "candidate_k",
            "candidate_pool_count",
            "single_document_scope",
            "effective_max_per_document",
            "decomposed_queries",
            "facet_priority_ids",
            "answerability",
            "answerability_reason",
            "duration_ms",
        )
        if trace.get(key) is not None
    } | {
        "returned_count": len(final_ids),
        "final_chunk_ids": final_ids,
        "excluded_count": len(trace.get("excluded") or []),
    }


def _truncate(text: str, max_len: int) -> str:
    """截断文本，超出加 …"""
    if len(text) <= max_len:
        return text
    return text[:max_len] + "…"


def _count_result_items(result_data: Any) -> int:
    """计算工具返回的结果条数。"""
    if isinstance(result_data, list):
        return len(result_data)
    if isinstance(result_data, dict):
        if result_data.get("persisted") is True:
            return int(result_data.get("item_count") or 0)
        nested_data = result_data.get("data")
        if isinstance(nested_data, dict) and nested_data.get("persisted") is True:
            return int(nested_data.get("item_count") or 0)
        results = result_data.get("results")
        if isinstance(results, list):
            return len(results)
    return 0


def _available_tool_names() -> List[str]:
    if _tool_manager is None:
        return []
    return list(getattr(_tool_manager, "_tools", {}).keys())

    names = _available_tool_names()
    if not web_search_enabled:
        names = [name for name in names if name != "web_search"]
    return names


def _get_channel_gateway():
    global _channel_gateway
    global _task_manager
    global _background_runner
    global _workspace_manager
    global _scheduler
    if _channel_gateway is None:
        from gateway.router import ChannelGateway
        _channel_gateway = ChannelGateway(db_path=None)
    return _channel_gateway


def _normalize_file_tool_params(tool_name: str, params: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize parameter names, supporting legacy aliases (R-TIS07)."""
    normalized = dict(params)
    if tool_name == "export_document" and "format" in normalized and "fmt" not in normalized:
        normalized["fmt"] = normalized.pop("format")
    if tool_name == "read_document":
        if "max_lines" not in normalized and "limit" in normalized:
            normalized["max_lines"] = normalized.pop("limit")
    if tool_name == "list_documents":
        if "glob_pattern" not in normalized and "pattern" in normalized:
            normalized["glob_pattern"] = normalized.pop("pattern")
    return normalized
def _record_agent_memories(
    *,
    user_id: str,
    conv_id: str,
    message: str,
    result: Any,
    doc_id: Optional[str] = None,
    evidence: Optional[List[Dict[str, Any]]] = None,
    tool_trace_ids: Optional[List[str]] = None,
    tenant_id: str = "default",
) -> None:
    if _agent_memory is None:
        return

    outputs = getattr(result, "agent_outputs", None) or []
    for output in outputs:
        if not getattr(output, "success", False):
            continue
        try:
            _agent_memory.add_agent_output(
                trace_id=str(getattr(result, "request_id", "")),
                user_id=user_id,
                tenant_id=tenant_id,
                conv_id=conv_id,
                doc_id=doc_id,
                question=message,
                agent_type=getattr(output.agent_type, "value", str(output.agent_type)),
                answer=str(getattr(output, "content", "")),
                confidence=float(getattr(output, "confidence", 1.0)),
                evidence=evidence or [],
                tool_trace_ids=tool_trace_ids or [],
            )
        except Exception as ex:
            logger.warning("Agent memory write failed: %s", ex)


class DocInput(BaseModel):
    """单篇文档输入。"""
    title:   str
    content: str


class BatchDocInput(BaseModel):
    """批量文档导入请求体。"""
    documents: List[DocInput]


class EvalIntentInput(BaseModel):
    """意图识别评测用例。"""
    message: str
    expected_intent: str
    context: Optional[Dict[str, Any]] = None


class EvalDialogInput(BaseModel):
    """对话质量评测用例。question 单轮，turns 多轮。"""
    question: Optional[str] = None
    turns: Optional[List[str]] = None
    user_id: Optional[str] = None
    conv_id: Optional[str] = None


class EvalRunInput(BaseModel):
    """评测请求。为空时使用内置默认用例。"""
    intent_cases: Optional[List[EvalIntentInput]] = None
    dialog_cases: Optional[List[EvalDialogInput]] = None


@app.post("/knowledge/add", tags=["知识库"], dependencies=[Depends(require_admin)])
async def add_knowledge(body: BatchDocInput):
    """
    批量导入文档到知识库。

    文档会自动切片（每片 500 字）并存入 ChromaDB，ChromaDB 内置 Embedding 模型自动向量化。

    示例请求体：
    ```json
    {
      "documents": [
        {"title": "项目复盘", "content": "本次项目完成了文档上传、异步解析和检索问答..."},
        {"title": "制度说明", "content": "本制度适用于所有文档处理流程..."}
      ]
    }
    ```
    """
    tool = _tool_manager._tools.get("knowledge_search") if _tool_manager else None
    if tool is None:
        raise HTTPException(503, "知识库未初始化")
    kb = tool.handler.__self__
    count = kb.add_documents([{"title": d.title, "content": d.content} for d in body.documents])
    return {"message": f"成功导入 {count} 个文档片段", "added_chunks": count, "total_chunks": kb.doc_count}


@app.post("/knowledge/upload", tags=["知识库"], dependencies=[Depends(require_admin)])
async def upload_knowledge(file: UploadFile = File(...)):
    """
    上传文件导入知识库。

    支持格式：
    - `.txt` / `.md`：整个文件作为一篇文档，文件名作为标题
    - `.json`：JSON 数组格式 `[{"title": "...", "content": "..."}, ...]`

    文件大小限制：10MB
    """
    tool = _tool_manager._tools.get("knowledge_search") if _tool_manager else None
    if tool is None:
        raise HTTPException(503, "知识库未初始化")
    kb = tool.handler.__self__

    content = await file.read()
    if len(content) > 10 * 1024 * 1024:
        raise HTTPException(413, "文件大小超过 10MB 限制")

    text = content.decode("utf-8", errors="ignore")
    filename = file.filename or "unknown"

    if filename.endswith(".json"):
        import json as _json
        try:
            docs = _json.loads(text)
            if not isinstance(docs, list):
                raise HTTPException(400, "JSON 文件应为数组格式: [{title, content}, ...]")
        except _json.JSONDecodeError as e:
            raise HTTPException(400, f"JSON 解析失败: {e}")
    else:
        # txt / md：整个文件作为一篇文档
        title = filename.rsplit(".", 1)[0] if "." in filename else filename
        docs = [{"title": title, "content": text}]

    count = kb.add_documents(docs)
    return {
        "message": f"文件 {filename} 导入成功",
        "added_chunks": count,
        "total_chunks": kb.doc_count,
    }


@app.get("/knowledge/stats", tags=["知识库"], dependencies=[Depends(require_admin)])
async def knowledge_stats():
    """查看知识库统计信息（文档片段总数）。"""
    tool = _tool_manager._tools.get("knowledge_search") if _tool_manager else None
    if tool is None:
        raise HTTPException(503, "知识库未初始化")
    kb = tool.handler.__self__
    return {"total_chunks": kb.doc_count}


@app.post("/eval/run", dependencies=[Depends(require_admin)])
async def run_eval(body: Optional[EvalRunInput] = None):
    """运行内置评测用例，返回评测报告。"""
    if _evaluator is None:
        raise HTTPException(503, "服务未就绪")
    from evaluation.evaluator import DEFAULT_DIALOG_CASES, DEFAULT_INTENT_CASES, IntentTestCase

    if body and body.intent_cases is not None:
        intent_cases = [
            IntentTestCase(
                message=c.message,
                expected_intent=c.expected_intent,
                context=c.context,
            )
            for c in body.intent_cases
        ]
    else:
        intent_cases = DEFAULT_INTENT_CASES

    if body and body.dialog_cases is not None:
        dialog_cases = [
            c.model_dump(exclude_none=True)
            for c in body.dialog_cases
        ]
    else:
        dialog_cases = DEFAULT_DIALOG_CASES

    report = await _evaluator.run(
        intent_cases=intent_cases,
        dialog_cases=dialog_cases,
    )
    return {
        "pass_rate":       report.pass_rate,
        "total":           report.total,
        "passed":          report.passed,
        "avg_scores":      report.avg_scores,
        "regressions":     report.regressions,
        "recommendations": report.recommendations,
        "results": [
            {
                "test_id": r.test_id,
                "passed": r.passed,
                "scores": r.scores,
                "detail": r.detail,
                "metadata": r.metadata,
            }
            for r in report.results
        ],
    }


# ── 交互式 CLI ────────────────────────────────────────────────────────────────
async def _cli():
    print(BANNER)
    print("DocFlow CLI — 输入 quit 退出\n")

    from agents.harness import AgentHarness
    from agents.base import Request
    from memory.conversation_memory import MemoryManager, MsgRole

    cfg = _llm_cfg()
    orch = AgentHarness(api_key=cfg["api_key"], base_url=cfg.get("base_url"), model=cfg["model"])
    mem  = MemoryManager(
        redis_url=os.getenv("REDIS_URL", "redis://localhost:6379/0"),
        chroma_host=os.getenv("CHROMA_HOST", "localhost"),
        chroma_port=int(os.getenv("CHROMA_PORT", "8000")),
        chroma_path=os.getenv("CHROMA_PERSIST_DIRECTORY", "/tmp/chroma"),
        api_key=cfg["api_key"],
        base_url=cfg.get("base_url"),
        model=cfg["model"],
    )

    user_id, conv_id = "cli_user", str(uuid.uuid4())

    while True:
        try:
            msg = input("你: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n再见 ʕ•ᴥ•ʔ")
            break
        if not msg or msg.lower() in ("quit", "exit", "退出"):
            print("再见 ʕ•ᴥ•ʔ")
            break

        ctx = await mem.get_context(user_id, conv_id, query=msg)
        history = [
            {"role": m.role.value, "content": m.content}
            for m in ctx.short_term_messages[-5:]
        ] if ctx.short_term_messages else None
        req = Request(message=msg, user_id=user_id, conv_id=conv_id, context=ctx.to_prompt_text(), history=history)
        result = await orch.run(req)

        await mem.add_message(user_id, conv_id, MsgRole.USER, msg)
        await mem.add_message(user_id, conv_id, MsgRole.ASSISTANT, result.response)

        print(f"\nDocFlow [{result.agent_type.value}]: {result.response}\n")


# ── OpenClaw Phase 5: 飞书 Channel Webhook ──

@app.api_route("/feishu/webhook", methods=["POST"], tags=["飞书"])
async def feishu_webhook(request: FastAPIRequest):
    """飞书事件订阅端点。"""
    if _orchestrator is None or _channel_gateway is None:
        raise HTTPException(503, "服务未就绪")
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(400, "无法解析请求体")
    from gateway.adapters.feishu import feishu_adapter_from_env
    adapter = feishu_adapter_from_env()
    challenge_resp = adapter.handle_challenge(body)
    if challenge_resp:
        return challenge_resp
    message = adapter.parse_event(body)
    if message is None:
        return {"code": 0, "msg": "non-message event ignored"}
    from gateway.router import GatewayRejected
    try:
        reply = await _channel_gateway.handle(
            message,
            lambda session: _document_chat_impl(
                DocumentChatRequest(message=message.text, user_id=message.sender_id, conv_id=session.conv_id),
                channel_session=session,
            ),
        )
        receive_id = message.raw.get("chat_id", "") or message.sender_id
        reply_text = reply.get("response", "") if isinstance(reply, dict) else str(reply)
        if reply_text:
            asyncio.create_task(
                adapter.send_message(
                    receive_id_type="chat_id" if message.group_id else "open_id",
                    receive_id=receive_id,
                    content=adapter.format_reply(reply_text),
                )
            )
        return {"code": 0, "msg": "success"}
    except GatewayRejected as ex:
        logger.warning("飞书消息被Gateway拒绝: %s", ex.reason)
        return {"code": 0, "msg": "rejected: " + ex.reason}


@app.get("/feishu/health", tags=["飞书"])
async def feishu_health():
    from gateway.adapters.feishu import feishu_adapter_from_env
    adapter = feishu_adapter_from_env()
    return {"channel": "feishu", "app_id": adapter.app_id[:8] + "***" if adapter.app_id else "未配置", "configured": bool(adapter.app_id and adapter._app_secret)}


# ── OpenClaw Phase 3: 任务 API ──

@app.get("/agent-tasks", tags=["后台任务"], dependencies=[Depends(require_admin)])
async def list_agent_tasks(conv_id: str = "", status: str = "", limit: int = 50, offset: int = 0):
    if _task_manager is None: raise HTTPException(503, "任务系统未初始化")
    tasks = _task_manager.query_tasks(conv_id=conv_id or None, status=status or None, limit=limit, offset=offset)
    return {"tasks": [t.to_dict() for t in tasks]}

@app.get("/agent-tasks/{task_id}", tags=["后台任务"], dependencies=[Depends(require_admin)])
async def get_agent_task(task_id: str):
    if _task_manager is None: raise HTTPException(503, "任务系统未初始化")
    task = _task_manager.get_task(task_id)
    if task is None: raise HTTPException(404, "任务不存在")
    return {"task": task.to_dict()}

@app.post("/agent-tasks/{task_id}/cancel", tags=["后台任务"], dependencies=[Depends(require_admin)])
async def cancel_agent_task(task_id: str):
    if _task_manager is None: raise HTTPException(503, "任务系统未初始化")
    task = _task_manager.cancel_task(task_id)
    if task is None: raise HTTPException(404, "任务不存在")
    return {"task": task.to_dict()}

@app.post("/agent-tasks/{task_id}/retry", tags=["后台任务"], dependencies=[Depends(require_admin)])
async def retry_agent_task(task_id: str):
    if _task_manager is None: raise HTTPException(503, "任务系统未初始化")
    task = _task_manager.retry_task(task_id)
    if task is None: raise HTTPException(404, "任务不存在")
    return {"task": task.to_dict()}

@app.get("/agent-tasks/stats", tags=["后台任务"], dependencies=[Depends(require_admin)])
async def task_stats():
    if _task_manager is None: raise HTTPException(503, "任务系统未初始化")
    return {"stats": _task_manager.get_stats()}


# ── OpenClaw Phase 6: 调度 API ──

@app.get("/schedules", tags=["调度"], dependencies=[Depends(require_admin)])
async def list_schedules(enabled_only: bool = True):
    if _scheduler is None: raise HTTPException(503, "调度系统未初始化")
    entries = _scheduler.list_schedules(enabled_only=enabled_only)
    return {"schedules": [{"schedule_id": e.schedule_id, "schedule_type": e.schedule_type.value, "name": e.name, "agent_id": e.agent_id, "cron_expression": e.cron_expression, "message": e.message, "enabled": e.enabled, "last_run_at": e.last_run_at, "next_run_at": e.next_run_at} for e in entries]}

@app.post("/schedules", tags=["调度"], dependencies=[Depends(require_admin)])
async def add_schedule(body: Dict[str, Any]):
    if _scheduler is None: raise HTTPException(503, "调度系统未初始化")
    from agents.scheduler import ScheduleType
    entry = _scheduler.add_schedule(
        schedule_type=ScheduleType(body.get("schedule_type", "cron")), name=body.get("name", ""),
        agent_id=body.get("agent_id", "general"), conv_id=body.get("conv_id", ""),
        user_id=body.get("user_id", ""), channel=body.get("channel", "feishu"),
        session_key=body.get("session_key", ""), cron_expression=body.get("cron_expression", ""),
        message=body.get("message", ""),
    )
    return {"schedule_id": entry.schedule_id, "name": entry.name, "next_run_at": entry.next_run_at}

@app.post("/schedules/{schedule_id}/enable", tags=["调度"], dependencies=[Depends(require_admin)])
async def enable_schedule(schedule_id: str):
    if _scheduler is None: raise HTTPException(503, "调度系统未初始化")
    _scheduler.enable_schedule(schedule_id); return {"ok": True}

@app.post("/schedules/{schedule_id}/disable", tags=["调度"], dependencies=[Depends(require_admin)])
async def disable_schedule(schedule_id: str):
    if _scheduler is None: raise HTTPException(503, "调度系统未初始化")
    _scheduler.disable_schedule(schedule_id); return {"ok": True}

@app.delete("/schedules/{schedule_id}", tags=["调度"], dependencies=[Depends(require_admin)])
async def delete_schedule(schedule_id: str):
    if _scheduler is None: raise HTTPException(503, "调度系统未初始化")
    _scheduler.delete_schedule(schedule_id); return {"ok": True}


# ── OpenClaw Phase 4: Agent Workspace API ──

@app.get("/agents/workspaces", tags=["Agent Workspace"], dependencies=[Depends(require_admin)])
async def list_agent_workspaces():
    if _workspace_manager is None: raise HTTPException(503, "Workspace服务未初始化")
    return {"agents": _workspace_manager.list_agents()}

@app.get("/agents/workspaces/{agent_id}/files", tags=["Agent Workspace"], dependencies=[Depends(require_admin)])
async def list_workspace_files(agent_id: str, subdir: str = ""):
    if _workspace_manager is None: raise HTTPException(503, "Workspace服务未初始化")
    ws = _workspace_manager.get(agent_id)
    if ws is None: raise HTTPException(404, f"Agent {agent_id} 不存在")
    try:
        files = ws.safe_list(subdir)
        return {"files": [{"name": f.name, "is_dir": f.is_dir(), "size": f.stat().st_size if f.is_file() else 0} for f in files]}
    except Exception as e:
        raise HTTPException(400, str(e))


# ── OpenClaw Phase 2: 审批生命周期 API ──

# ── R-AUD01: 审计 API ─────────────────────────────────────────────────────

def _apply_audit_access_control(record: Dict[str, Any], principal: Any) -> Dict[str, Any]:
    """Phase 1 透传桩函数。Phase 3 接入 AuditAccessControl.filter_record()。"""
    return record


@app.get("/audit/records", tags=["审计"], dependencies=[Depends(require_user)])
async def list_audit_records(
    trace_id: Optional[str] = None,
    user_id: Optional[str] = None,
    session_id: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    tier: str = "hot",
    limit: int = 50,
    offset: int = 0,
    principal: Principal = Depends(require_user),
):
    """查询决策审计记录。普通用户只能查自己的记录，审计员/管理员可查全部。"""
    if _document_store is None:
        raise HTTPException(503, "审计服务未初始化")

    target_user_id = user_id
    if principal.is_admin or "auditor" in getattr(principal, "roles", ()):
        target_user_id = user_id
    else:
        target_user_id = principal.user_id

    if trace_id:
        record = _document_store.get_decision_record(trace_id)
        if record is None:
            raise HTTPException(404, "决策记录不存在")
        return _apply_audit_access_control(record, principal)

    records = _document_store.list_decision_records(
        user_id=target_user_id,
        session_id=session_id,
        date_from=date_from,
        date_to=date_to,
        tier=tier,
        limit=limit,
        offset=offset,
    )
    return {
        "records": [_apply_audit_access_control(r, principal) for r in records],
        "total": len(records),
    }


@app.get("/audit/verify-chain", tags=["审计"], dependencies=[Depends(require_admin)])
async def verify_audit_chain(
    from_trace_id: str,
    to_trace_id: str = "",
):
    """验证审计记录的哈希链完整性（管理员专用）。"""
    if _document_store is None:
        raise HTTPException(503, "审计服务未初始化")
    result = _document_store.verify_hash_chain(from_trace_id, to_trace_id or from_trace_id)
    return result


@app.put("/audit/records/{trace_id}", tags=["审计"], dependencies=[Depends(require_admin)])
async def update_audit_record(trace_id: str):
    """禁止修改已 finalize 的审计记录。"""
    if _document_store is None:
        raise HTTPException(503, "审计服务未初始化")
    if _document_store.is_record_finalized(trace_id):
        raise HTTPException(403, "审计记录已 finalize，不可修改")
    raise HTTPException(404, "审计记录不存在或未 finalize")


@app.delete("/audit/records/{trace_id}", tags=["审计"], dependencies=[Depends(require_admin)])
async def delete_audit_record(trace_id: str):
    """禁止删除已 finalize 的审计记录。"""
    if _document_store is None:
        raise HTTPException(503, "审计服务未初始化")
    if _document_store.is_record_finalized(trace_id):
        raise HTTPException(403, "审计记录已 finalize，不可删除")
    raise HTTPException(404, "审计记录不存在或未 finalize")


# Durable HITL routes are kept separate from the application bootstrap so the
# state machine and storage layer remain independently testable.
from api.hitl_routes import router as hitl_router
from api.coordination_routes import router as coordination_router
from api.knowledge_evolution_routes import router as knowledge_evolution_router

app.include_router(coordination_router)
app.include_router(hitl_router)
app.include_router(knowledge_evolution_router)


if __name__ == "__main__":
    if "--cli" in sys.argv:
        asyncio.run(_cli())
    else:
        uvicorn.run(
            "api.main:app",
            host=os.getenv("API_HOST", "0.0.0.0"),
            port=int(os.getenv("API_PORT", "8000")),
            reload=os.getenv("APP_ENV") == "development",
        )
