"""跨服务健康检查（R-EH05）

暴露 ChromaDB、Redis、LLM API、Worker 等依赖服务的实时健康状态。
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)


class HealthChecker:
    """检查各依赖服务的健康状态。

    P1.4 扩展：新增 Qwen 多模态 Provider、Media Worker 检查。
    """

    _CHECK_TIMEOUT_S = 5.0

    def __init__(
        self,
        chroma_client: Any = None,
        redis_client: Any = None,
        llm_client: Any = None,
        document_worker: Any = None,
        qwen_client: Any = None,
        media_worker: Any = None,
        object_store: Any = None,
    ):
        self._chroma = chroma_client
        self._redis = redis_client
        self._llm = llm_client
        self._worker = document_worker
        self._qwen = qwen_client
        self._media_worker = media_worker
        self._object_store = object_store

    async def check_all(self) -> Dict[str, Any]:
        """并行检查所有组件，返回结构化健康报告。"""
        results = await asyncio.gather(
            self._check_chromadb(),
            self._check_redis(),
            self._check_llm_api(),
            self._check_worker(),
            self._check_qwen_provider(),
            self._check_media_worker(),
            self._check_object_store(),
            return_exceptions=True,
        )

        components = {
            "chromadb": _safe_result(results[0], "chromadb"),
            "redis": _safe_result(results[1], "redis"),
            "llm_api": _safe_result(results[2], "llm_api"),
            "worker": _safe_result(results[3], "worker"),
            "qwen_provider": _safe_result(results[4], "qwen_provider"),
            "media_worker": _safe_result(results[5], "media_worker"),
            "object_store": _safe_result(results[6], "object_store"),
        }

        statuses = [c["status"] for c in components.values()]
        if "unhealthy" in statuses:
            overall = "unhealthy"
        elif "degraded" in statuses:
            overall = "degraded"
        else:
            overall = "healthy"

        return {
            "status": overall,
            "components": components,
            "checked_at": datetime.now(timezone.utc).isoformat(),
        }

    async def _check_chromadb(self) -> Dict[str, Any]:
        try:
            t0 = time.monotonic()
            await asyncio.wait_for(
                asyncio.to_thread(self._chroma.heartbeat)
                if self._chroma else asyncio.sleep(0),
                timeout=self._CHECK_TIMEOUT_S,
            )
            latency = (time.monotonic() - t0) * 1000
            return {"status": "healthy", "latency_ms": round(latency, 1)}
        except Exception as ex:
            return {"status": "unhealthy", "error": str(ex)}

    async def _check_redis(self) -> Dict[str, Any]:
        if self._redis is None:
            return {"status": "unhealthy", "error": "not configured"}
        try:
            t0 = time.monotonic()
            await asyncio.wait_for(
                self._redis.ping(),
                timeout=self._CHECK_TIMEOUT_S,
            )
            latency = (time.monotonic() - t0) * 1000
            return {"status": "healthy", "latency_ms": round(latency, 1)}
        except Exception as ex:
            return {"status": "unhealthy", "error": str(ex)}

    async def _check_llm_api(self) -> Dict[str, Any]:
        if self._llm is None:
            return {"status": "unhealthy", "error": "not configured"}
        try:
            t0 = time.monotonic()
            await asyncio.wait_for(
                self._llm.messages.create(
                    model="deepseek-v4-flash",
                    messages=[{"role": "user", "content": "ping"}],
                    max_tokens=1,
                    temperature=0.0,
                    max_retries=0,
                ),
                timeout=self._CHECK_TIMEOUT_S,
            )
            latency = (time.monotonic() - t0) * 1000
            return {"status": "healthy", "latency_ms": round(latency, 1)}
        except Exception as ex:
            return {"status": "degraded", "error": str(ex)}

    async def _check_worker(self) -> Dict[str, Any]:
        if self._worker is None:
            return {"status": "unhealthy", "error": "not configured"}
        try:
            t0 = time.monotonic()
            dead = await asyncio.wait_for(
                self._worker.list_dead_letters(limit=1),
                timeout=self._CHECK_TIMEOUT_S,
            )
            latency = (time.monotonic() - t0) * 1000
            return {
                "status": "healthy",
                "latency_ms": round(latency, 1),
                "dead_letter_count": len(dead),
            }
        except Exception as ex:
            return {"status": "degraded", "error": str(ex)}

    async def _check_qwen_provider(self) -> Dict[str, Any]:
        """检查 Qwen 多模态 Provider 健康状态（P1.4 新增）。"""
        if self._qwen is None:
            return {"status": "unknown", "error": "not configured"}
        try:
            t0 = time.monotonic()
            await asyncio.wait_for(
                self._qwen.messages.create(
                    model="qwen-plus",
                    messages=[{"role": "user", "content": "ping"}],
                    max_tokens=1,
                    temperature=0.0,
                ),
                timeout=self._CHECK_TIMEOUT_S,
            )
            latency = (time.monotonic() - t0) * 1000
            return {"status": "healthy", "latency_ms": round(latency, 1)}
        except Exception as ex:
            return {"status": "degraded", "error": str(ex)}

    async def _check_media_worker(self) -> Dict[str, Any]:
        """检查媒体处理 Worker 健康状态（P1.4 新增）。"""
        if self._media_worker is None:
            return {"status": "unknown", "error": "not configured"}
        try:
            t0 = time.monotonic()
            if hasattr(self._media_worker, "health_check"):
                details = await asyncio.wait_for(
                    self._media_worker.health_check(), timeout=self._CHECK_TIMEOUT_S
                )
            else:
                queue_len = await asyncio.wait_for(
                    self._media_worker.get_queue_length(), timeout=self._CHECK_TIMEOUT_S
                )
                details = {"status": "healthy", "queue_length": queue_len}
            latency = (time.monotonic() - t0) * 1000
            return {**details, "latency_ms": round(latency, 1)}
        except Exception as ex:
            return {"status": "degraded", "error": str(ex)}

    async def _check_object_store(self) -> Dict[str, Any]:
        if self._object_store is None:
            return {"status": "unknown", "error": "not configured"}
        try:
            t0 = time.monotonic()
            details = await asyncio.wait_for(
                self._object_store.health_check(), timeout=self._CHECK_TIMEOUT_S
            )
            latency = (time.monotonic() - t0) * 1000
            return {
                **details,
                "status": "healthy" if details.get("available") else "degraded",
                "latency_ms": round(latency, 1),
            }
        except Exception as ex:
            return {"status": "degraded", "error": str(ex)}


def _safe_result(result: Any, name: str) -> Dict[str, Any]:
    """安全解包并行检查结果。"""
    if isinstance(result, Exception):
        return _error_component(name, str(result))
    return result


def _error_component(name: str, error: str) -> Dict[str, Any]:
    return {"status": "unhealthy", "error": f"{name}: {error}"}
