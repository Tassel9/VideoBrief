"""Process-local facade over the durable HITL store.

Only caches service objects; all domain state remains in the relational store
(MySQL in production, explicit SQLite adapter in hermetic tests).
"""

from __future__ import annotations

import os
import asyncio
import json
import threading
from pathlib import Path
from typing import Any, Callable, Optional

from agents.hitl.service import HumanDecisionService
from agents.hitl.sqlite_store import HITLStore
from agents.hitl.types import LedgerStatus, RunStatus, canonical_hash, canonical_json

_lock = threading.Lock()
_service: Optional[HumanDecisionService] = None


def _enabled(name: str, default: str = "0") -> bool:
    return os.getenv(name, default).strip().lower() in {"1", "true", "yes", "on"}


def validate_hitl_configuration() -> dict[str, Any]:
    """Fail startup on unsafe or internally inconsistent HITL settings."""
    mode = os.getenv("HITL_RISK_MODE", "disabled").strip().lower()
    if mode not in {"disabled", "shadow", "enforce"}:
        raise RuntimeError("HITL_RISK_MODE must be disabled, shadow, or enforce")

    numeric = {
        "HITL_CHECKPOINT_MAX_BYTES": int(os.getenv("HITL_CHECKPOINT_MAX_BYTES", "1048576")),
        "HITL_PUBLIC_EVENT_MAX_BYTES": int(os.getenv("HITL_PUBLIC_EVENT_MAX_BYTES", "65536")),
        "HITL_RUN_LEASE_SECONDS": int(os.getenv("HITL_RUN_LEASE_SECONDS", "60")),
        "HITL_RUN_HEARTBEAT_SECONDS": int(os.getenv("HITL_RUN_HEARTBEAT_SECONDS", "20")),
        "HITL_GATE_DEFAULT_TTL_SECONDS": int(os.getenv("HITL_GATE_DEFAULT_TTL_SECONDS", "86400")),
        "HITL_EVENT_RETENTION_DAYS": int(os.getenv("HITL_EVENT_RETENTION_DAYS", "30")),
    }
    invalid = [name for name, value in numeric.items() if value <= 0]
    if invalid:
        raise RuntimeError(f"HITL numeric settings must be positive: {', '.join(invalid)}")
    if numeric["HITL_RUN_HEARTBEAT_SECONDS"] * 2 >= numeric["HITL_RUN_LEASE_SECONDS"]:
        raise RuntimeError("HITL_RUN_HEARTBEAT_SECONDS must be less than half the run lease")

    checkpoint = _enabled("HITL_CHECKPOINT_ENABLED")
    unified = _enabled("HITL_UNIFIED_API_ENABLED")
    if mode == "enforce" and not (checkpoint and unified):
        raise RuntimeError("HITL enforce mode requires checkpoint and unified API")
    if unified and mode != "disabled" and not os.getenv("HITL_CURSOR_SIGNING_KEY", "").strip():
        raise RuntimeError("enabled unified HITL API requires HITL_CURSOR_SIGNING_KEY")

    data_root = Path(os.getenv("HITL_DATA_VOLUME_ROOT", "./data")).resolve()
    artifact_dir = Path(os.getenv("HITL_ARTIFACT_DIR", "./data/hitl_artifacts")).resolve()
    try:
        artifact_dir.relative_to(data_root)
    except ValueError as exc:
        raise RuntimeError("HITL_ARTIFACT_DIR must be inside HITL_DATA_VOLUME_ROOT") from exc

    if checkpoint:
        from agents.hitl.checkpoint_codec import load_keyring

        load_keyring()
        if os.getenv("DOCFLOW_ENV", "development").lower() in {"prod", "production"}:
            if not _enabled("DOCFLOW_ENCRYPTION_ENABLED", "1"):
                raise RuntimeError("checkpoint encryption cannot be disabled in production")
            if not os.getenv("DOCFLOW_DATA_ENCRYPTION_KEYS_PATH", "").strip():
                raise RuntimeError("production checkpointing requires a file-mounted keyring")

    feedback = _enabled("HITL_FEEDBACK_LEARNING_ENABLED")
    promotion = _enabled("HITL_KNOWLEDGE_PROMOTION_ENABLED")
    if feedback and not (
        _enabled("AGENT_EVOLUTION_EVENT_COLLECTION_ENABLED")
        and _enabled("AGENT_EVOLUTION_CANDIDATE_STORE_ENABLED")
    ):
        raise RuntimeError("HITL feedback learning requires the shared evolution event and candidate stores")
    if promotion and not (
        feedback
        and _enabled("AGENT_EVOLUTION_VALIDATION_PROMOTION_ENABLED")
        and os.getenv("AGENT_EVOLUTION_MODE", "disabled").lower() in {"candidate_only", "manual"}
    ):
        raise RuntimeError("HITL knowledge promotion requires governed shared evolution services")
    if promotion and _enabled("AGENT_EVOLUTION_AUTO_PROMOTION_ENABLED"):
        raise RuntimeError("automatic knowledge promotion is forbidden for the HITL MVP")

    return {
        "risk_mode": mode,
        "checkpoint_enabled": checkpoint,
        "unified_api_enabled": unified,
        "artifact_dir": str(artifact_dir),
        **numeric,
    }


def hitl_enabled() -> bool:
    return _enabled("HITL_CHECKPOINT_ENABLED")


def unified_api_enabled() -> bool:
    return _enabled("HITL_UNIFIED_API_ENABLED")


def get_hitl_service(*, force: bool = False) -> HumanDecisionService | None:
    global _service
    if not force and not (hitl_enabled() or unified_api_enabled()):
        return None
    if _service is None:
        with _lock:
            if _service is None:
                _service = HumanDecisionService(HITLStore())
    return _service


def reset_hitl_service_for_tests() -> None:
    global _service
    with _lock:
        _service = None


class HITLResumeWorker:
    """Crash-aware worker that resumes the original Agent from a checkpoint."""

    def __init__(
        self,
        service: HumanDecisionService,
        agent_resolver: Callable[[str], Any],
        *,
        poll_seconds: float = 0.5,
        worker_id: str | None = None,
    ):
        self.service = service
        self.agent_resolver = agent_resolver
        self.poll_seconds = poll_seconds
        self.worker_id = worker_id or f"hitl-worker-{os.getpid()}"
        self._task: asyncio.Task | None = None
        self._stopping = asyncio.Event()
        self._active: set[str] = set()

    async def start(self) -> None:
        if self._task is None or self._task.done():
            self._stopping.clear()
            self._task = asyncio.create_task(self._run_loop(), name="hitl-resume-worker")

    async def stop(self) -> None:
        self._stopping.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _run_loop(self) -> None:
        while not self._stopping.is_set():
            runs = self.service.store.list_runs_for_worker(status=RunStatus.RESUMING, limit=100)
            for run in runs:
                if run["run_id"] in self._active:
                    continue
                self._active.add(run["run_id"])
                asyncio.create_task(self._resume_and_release(run["run_id"]))
            cancelling = self.service.store.list_runs_for_worker(
                status=RunStatus.CANCELLING, limit=100
            )
            for run in cancelling:
                if self.service.store.has_executing_ledger(run["run_id"]):
                    continue
                try:
                    self.service.store.transition_run(
                        run["run_id"],
                        expected_run_version=run["run_version"],
                        target=RunStatus.CANCELLED,
                        event_type="run_cancelled",
                    )
                except Exception:
                    pass
            await asyncio.sleep(self.poll_seconds)

    async def _resume_and_release(self, run_id: str) -> None:
        try:
            await self.resume_run(run_id)
        finally:
            self._active.discard(run_id)

    async def resume_run(self, run_id: str) -> Any:
        from agents.hitl.metrics import RESUME_ATTEMPTS

        run = self.service.store.get_run(run_id)
        if run["status"] != RunStatus.RESUMING.value:
            return None
        pending = self.service.store.list_gates(
            tenant_id=run["tenant_id"], status="pending", run_id=run_id, limit=1
        )
        if pending:
            return None
        checkpoint = self.service.store.latest_checkpoint(run_id)
        if checkpoint is None:
            self.service.store.transition_run(
                run_id,
                expected_run_version=run["run_version"],
                target=RunStatus.FAILED,
                error="resume checkpoint is missing",
            )
            return None
        claimed = self.service.store.claim_run(
            run_id,
            owner=self.worker_id,
            lease_seconds=int(os.getenv("HITL_RUN_LEASE_SECONDS", "60")),
        )
        running = self.service.store.transition_run(
            run_id,
            expected_run_version=claimed["run_version"],
            target=RunStatus.RUNNING,
            lease_epoch=claimed["lease_epoch"],
            event_type="run_resuming",
        )
        lease_seconds = int(os.getenv("HITL_RUN_LEASE_SECONDS", "60"))
        heartbeat_seconds = int(os.getenv("HITL_RUN_HEARTBEAT_SECONDS", "20"))

        async def heartbeat() -> None:
            while True:
                await asyncio.sleep(heartbeat_seconds)
                self.service.store.heartbeat_run(
                    run_id,
                    owner=self.worker_id,
                    lease_epoch=claimed["lease_epoch"],
                    lease_seconds=lease_seconds,
                )

        heartbeat_task = asyncio.create_task(heartbeat(), name=f"hitl-heartbeat-{run_id}")
        state = self.service.get_checkpoint_state(
            checkpoint["checkpoint_id"], tenant_id=run["tenant_id"], run_id=run_id
        )
        gates = self.service.store.list_gates(
            tenant_id=run["tenant_id"], status=None, run_id=run_id, limit=500
        )
        gate_by_call: dict[str, dict[str, Any]] = {}
        for gate in gates:
            call_id = str(gate.get("tool_call_id") or "")
            if gate.get("checkpoint_id") != checkpoint["checkpoint_id"] or not call_id:
                continue
            current = gate_by_call.get(call_id)
            if current is None or int(gate["review_stage"]) > int(current["review_stage"]):
                gate_by_call[call_id] = gate
        messages = [dict(message) for message in state.get("messages", [])]
        current_ledger: dict[str, Any] | None = None
        try:
            from agents.base import Request

            snapshot = state.get("request_snapshot", {})
            request = Request(
                message=str(snapshot.get("message") or ""),
                user_id=run["user_id"],
                tenant_id=run["tenant_id"],
                conv_id=str(snapshot.get("conv_id") or ""),
                request_id=run["request_id"],
                answer_mode=str(snapshot.get("answer_mode") or "standard"),
                doc_id=snapshot.get("doc_id"),
                run_id=run_id,
                execution_id=checkpoint["execution_id"],
                run_owner=False,
                scratchpad=dict(state.get("scratchpad") or {}),
            )
            manager = None
            agent_type = str(state.get("entrypoint", {}).get("agent_type") or "general")
            agent = self.agent_resolver(agent_type)
            if agent is None:
                raise RuntimeError(f"resume agent is unavailable: {agent_type}")
            manager = getattr(agent, "_tool_manager", None)
            if manager is None:
                raise RuntimeError("resume agent has no tool manager")
            for call in state.get("pending_tool_calls", []):
                tool_call_id = str(call.get("id") or call.get("tool_call_id") or "")
                gate = gate_by_call.get(tool_call_id)
                if gate is None:
                    raise RuntimeError(f"gate is missing for pending tool call {tool_call_id}")
                if gate["status"] in {"rejected", "replan_requested", "cancelled", "revoked", "expired"}:
                    if gate["status"] == "replan_requested":
                        previous_plan_version = int(request.scratchpad.get("plan_version", 1))
                        request.scratchpad.update(
                            {
                                "superseded_plan_version": previous_plan_version,
                                "plan_version": previous_plan_version + 1,
                                "replan_instruction": gate.get("reason_text") or "human requested replan",
                            }
                        )
                    observation = canonical_json(
                        {
                            "human_decision": gate["status"],
                            "reason_code": gate.get("reason_code"),
                            "reason_text": gate.get("reason_text"),
                            "plan_version": request.scratchpad.get("plan_version"),
                        }
                    )
                    messages.append({"role": "tool", "tool_call_id": tool_call_id, "content": observation})
                    continue
                if gate["status"] not in {"approved", "modified"}:
                    raise RuntimeError(f"gate {gate['gate_id']} is not resumable: {gate['status']}")
                if (
                    gate["gate_type"] == "recovery_confirmation"
                    and gate.get("resolution_code") == "confirm_executed_and_skip"
                ):
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tool_call_id,
                            "content": canonical_json(
                                {
                                    "human_decision": "confirmed_executed",
                                    "recovery_action": "skip_retry",
                                }
                            ),
                        }
                    )
                    continue
                params = self.service.get_gate_payload(gate)
                params_hash = canonical_hash(params)
                idempotency_key = canonical_hash(
                    {
                        "version": 1,
                        "tenant_id": run["tenant_id"],
                        "run_id": run_id,
                        "execution_id": checkpoint["execution_id"],
                        "step_id": str(call.get("step_id") or checkpoint["version"]),
                        "tool_call_id": tool_call_id,
                        "tool_name": str(call.get("name") or call.get("tool_name") or ""),
                        "tool_version": "1",
                        "canonical_params": params,
                    }
                )
                current_ledger = self.service.store.consume_grant(
                    gate_id=gate["gate_id"],
                    tenant_id=run["tenant_id"],
                    run_id=run_id,
                    execution_id=checkpoint["execution_id"],
                    step_id=str(call.get("step_id") or checkpoint["version"]),
                    tool_call_id=tool_call_id,
                    tool_name=str(call.get("name") or call.get("tool_name") or ""),
                    tool_version="1",
                    canonical_params_hash=params_hash,
                    idempotency_key=idempotency_key,
                    lease_epoch=claimed["lease_epoch"],
                )
                if current_ledger["status"] == LedgerStatus.COMMITTED.value:
                    observation = current_ledger.get("result_ref") or "tool already committed"
                else:
                    if current_ledger["status"] == LedgerStatus.PREPARED.value:
                        current_ledger = self.service.store.transition_ledger(
                            current_ledger["ledger_id"],
                            expected=LedgerStatus.PREPARED,
                            target=LedgerStatus.EXECUTING,
                            lease_epoch=claimed["lease_epoch"],
                        )
                    context = {
                        "request_id": request.request_id,
                        "run_id": run_id,
                        "execution_id": checkpoint["execution_id"],
                        "trace_id": request.trace_id,
                        "user_id": run["user_id"],
                        "tenant_id": run["tenant_id"],
                        "conv_id": request.conv_id,
                        "agent_type": agent_type,
                        "permission_level": "default",
                        "hitl_ledger_id": current_ledger["ledger_id"],
                    }
                    result = await manager.call(
                        str(call.get("name") or call.get("tool_name") or ""),
                        params,
                        context=context,
                        request=request,
                        use_cache=False,
                    )
                    observation = canonical_json(
                        {
                            "success": bool(getattr(result, "success", False)),
                            "data": getattr(result, "data", None),
                            "error": getattr(result, "error", None),
                        }
                    )
                    target = LedgerStatus.COMMITTED if getattr(result, "success", False) else LedgerStatus.FAILED
                    current_ledger = self.service.store.transition_ledger(
                        current_ledger["ledger_id"],
                        expected=LedgerStatus.EXECUTING,
                        target=target,
                        lease_epoch=claimed["lease_epoch"],
                        result_ref=observation if target == LedgerStatus.COMMITTED else None,
                        error=getattr(result, "error", None),
                    )
                messages.append({"role": "tool", "tool_call_id": tool_call_id, "content": observation})
                current_ledger = None
            request.hitl_resume_messages = messages
            response = await agent.handle(request)
            if getattr(response, "interrupted", None) is not None:
                RESUME_ATTEMPTS.labels(outcome="interrupted_again").inc()
                return response
            current_run = self.service.store.get_run(run_id)
            if current_run["status"] == RunStatus.RUNNING.value:
                durable_result = {"content": response.content, "agent_type": response.agent_type.value}
                result_ref = None
                if len(canonical_json(durable_result).encode("utf-8")) > int(
                    os.getenv("HITL_INLINE_RESULT_MAX_BYTES", "65536")
                ):
                    from agents.hitl.artifact_store import HITLArtifactStore

                    result_ref = HITLArtifactStore(self.service.store).put_json(
                        durable_result,
                        tenant_id=run["tenant_id"],
                        user_id=run["user_id"],
                        run_id=run_id,
                        artifact_type="run_result",
                    )
                    durable_result = {"artifact_ref": result_ref}
                self.service.store.transition_run(
                    run_id,
                    expected_run_version=current_run["run_version"],
                    target=RunStatus.SUCCEEDED if response.success else RunStatus.FAILED,
                    lease_epoch=claimed["lease_epoch"],
                    result=durable_result,
                    result_ref=result_ref,
                    error=response.error,
                    event_type="run_completed" if response.success else "run_failed",
                )
            RESUME_ATTEMPTS.labels(outcome="succeeded" if response.success else "failed").inc()
            return response
        except Exception as exc:
            RESUME_ATTEMPTS.labels(outcome="crashed").inc()
            if current_ledger and current_ledger.get("status") == LedgerStatus.EXECUTING.value:
                try:
                    self.service.store.transition_ledger(
                        current_ledger["ledger_id"],
                        expected=LedgerStatus.EXECUTING,
                        target=LedgerStatus.UNKNOWN,
                        lease_epoch=claimed["lease_epoch"],
                        error=str(exc),
                    )
                except Exception:
                    pass
            current_run = self.service.store.get_run(run_id)
            if current_run["status"] == RunStatus.RUNNING.value:
                self.service.store.transition_run(
                    run_id,
                    expected_run_version=current_run["run_version"],
                    target=RunStatus.FAILED,
                    lease_epoch=claimed["lease_epoch"],
                    error=str(exc),
                    event_type="run_failed",
                )
            raise
        finally:
            heartbeat_task.cancel()
            try:
                await heartbeat_task
            except asyncio.CancelledError:
                pass


class HITLOutboxWorker:
    """Lease/fencing-aware dispatcher for optional webhook notifications."""

    def __init__(self, service: HumanDecisionService, *, poll_seconds: float = 1.0):
        self.service = service
        self.poll_seconds = poll_seconds
        self.worker_id = f"hitl-outbox-{os.getpid()}"
        self.webhook_url = os.getenv("HITL_NOTIFICATION_WEBHOOK_URL", "").strip()
        self._task: asyncio.Task | None = None
        self._stopping = asyncio.Event()

    async def start(self) -> None:
        if self._task is None or self._task.done():
            self._stopping.clear()
            self._task = asyncio.create_task(self._run_loop(), name="hitl-outbox-worker")

    async def stop(self) -> None:
        self._stopping.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _run_loop(self) -> None:
        while not self._stopping.is_set():
            self.service.store.expire_due_gates()
            await self.deliver_once()
            await asyncio.sleep(self.poll_seconds)

    async def deliver_once(self) -> int:
        from agents.hitl.metrics import OUTBOX_BACKLOG

        events = self.service.store.claim_events(worker_id=self.worker_id, limit=100)
        OUTBOX_BACKLOG.set(len(events))
        for event in events:
            try:
                if self.webhook_url and event["event_type"] in {
                    "gate_created",
                    "gate_expired",
                    "run_completed",
                    "run_failed",
                }:
                    await self._send(event)
                self.service.store.complete_event(event["event_id"], worker_id=self.worker_id)
            except Exception as exc:
                self.service.store.fail_event(
                    event["event_id"], worker_id=self.worker_id, error=str(exc)
                )
        return len(events)

    async def _send(self, event: dict[str, Any]) -> None:
        import httpx

        headers = {"Content-Type": "application/json"}
        token = os.getenv("HITL_NOTIFICATION_WEBHOOK_TOKEN", "").strip()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        payload = {
            "event_id": event["event_id"],
            "event_type": event["event_type"],
            "run_id": event["run_id"],
            "gate_id": event.get("gate_id"),
            "event_seq": event["event_seq"],
            "payload": event.get("public_payload", {}),
        }
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(self.webhook_url, json=payload, headers=headers)
            response.raise_for_status()
