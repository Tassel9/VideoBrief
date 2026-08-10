"""Relational EvidenceBoard store built on the durable HITL database."""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Optional, Sequence

from agents.coordination.errors import (
    CoordinationAuthorizationError,
    CoordinationNotFoundError,
    CoordinationVersionConflictError,
    InvalidCoordinationTransitionError,
    ReviewUnavailableError,
    StaleLeaseError,
)
from agents.coordination.migrations import apply_coordination_migrations
from agents.coordination.state_machine import (
    validate_adoption_transition,
    validate_completion_gate,
    validate_review_transition,
    validate_work_item_transition,
)
from agents.coordination.types import (
    ArtifactAdoptionState,
    ArtifactReviewState,
    ArtifactRevision,
    ArtifactRevisionState,
    ClaimDecline,
    EvidenceRef,
    EventDeliveryStatus,
    PrincipalScope,
    ProgressDecision,
    ReviewDecision,
    ReviewDecisionType,
    RunGoal,
    WorkItem,
    WorkItemStatus,
    canonical_hash,
    canonical_json,
    new_coordination_id,
    to_dict,
    utc_now,
)
from agents.hitl.sqlite_store import HITLStore
from agents.hitl.types import RunStatus, new_id
from core.relational_db import relational_hint_path

ConsumerSpec = tuple[str, str, bool]


class CoordinationStore:
    """Owns coordination tables while reusing HITL Run/Event/Artifact primitives."""

    def __init__(self, db_path: str | None = None):
        self.hitl = HITLStore(db_path or relational_hint_path())
        self.db_path = self.hitl.db_path
        with self.hitl.transaction() as conn:
            apply_coordination_migrations(conn)

    @staticmethod
    def _dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        result = dict(row)
        for key in tuple(result):
            if key.endswith("_json") and result[key] is not None:
                target = key[:-5]
                if target in result:
                    target = f"{target}_payload"
                result[target] = json.loads(result[key])
        return result

    @staticmethod
    def _scope_allows(row: sqlite3.Row | dict[str, Any], scope: PrincipalScope) -> bool:
        return scope.is_admin or (
            str(row["tenant_id"]) == scope.tenant_id and str(row["user_id"]) == scope.user_id
        )

    def _require_run(self, conn: sqlite3.Connection, run_id: str, scope: PrincipalScope) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM agent_runs WHERE run_id=? AND tenant_id=?", (run_id, scope.tenant_id)).fetchone()
        if row is None:
            raise CoordinationNotFoundError("run not found")
        if not self._scope_allows(row, scope):
            raise CoordinationAuthorizationError("run is not visible to this principal")
        return row

    def _append_event(
        self,
        conn: sqlite3.Connection,
        *,
        run_id: str,
        event_key: str,
        event_type: str,
        actor_id: str,
        aggregate_type: str,
        aggregate_id: str,
        aggregate_version: int,
        payload: dict[str, Any],
        public_payload: dict[str, Any],
        consumers: Sequence[ConsumerSpec] = (),
    ) -> dict[str, Any]:
        full_payload = {
            "actor_id": actor_id,
            "aggregate_type": aggregate_type,
            "aggregate_id": aggregate_id,
            "aggregate_version": aggregate_version,
            **payload,
        }
        event = self.hitl._append_event(
            conn,
            run_id=run_id,
            event_key=event_key,
            event_type=event_type,
            payload=full_payload,
            public_payload=public_payload,
        )
        now = utc_now()
        for consumer_group, handler_version, required in consumers:
            conn.execute(
                """INSERT OR IGNORE INTO agent_event_deliveries(
                       event_id,consumer_group,handler_version,required,status,available_at,updated_at
                   ) VALUES(?,?,?,?,?,?,?)""",
                (
                    event["event_id"],
                    consumer_group,
                    handler_version,
                    int(required),
                    EventDeliveryStatus.PENDING.value,
                    now,
                    now,
                ),
            )
        return event

    def create_run(
        self,
        *,
        scope: PrincipalScope,
        request_id: str,
        goal: str,
        completion_criteria: Sequence[str] = (),
        non_goals: Sequence[str] = (),
        constraints: Optional[dict[str, Any]] = None,
        budget: Optional[dict[str, Any]] = None,
        risk_level: str = "normal",
        data_classification: str = "private",
        deadline_at: str | None = None,
        run_id: str | None = None,
        created_by: str = "coordinator",
    ) -> dict[str, Any]:
        run_id = run_id or new_id("run")
        now = utc_now()
        goal_contract = RunGoal(
            run_id=run_id,
            goal_version=1,
            goal=goal,
            non_goals=tuple(non_goals),
            constraints=constraints or {},
            completion_criteria=tuple(completion_criteria),
            risk_level=risk_level,
            data_classification=data_classification,
            budget=budget or {},
            deadline_at=deadline_at,
            source_request_id=request_id,
        )
        goal_payload = to_dict(goal_contract)
        with self.hitl.transaction() as conn:
            conn.execute(
                """INSERT INTO agent_runs(
                       run_id,tenant_id,user_id,request_id,entrypoint,status,run_version,
                       created_at,updated_at,started_at
                   ) VALUES(?,?,?,?,?,'running',1,?,?,?)""",
                (run_id, scope.tenant_id, scope.user_id, request_id, "evidence_board", now, now, now),
            )
            conn.execute(
                """INSERT INTO agent_run_goal_versions(
                       run_id,goal_version,tenant_id,user_id,goal_json,goal_hash,created_by,created_at
                   ) VALUES(?,?,?,?,?,?,?,?)""",
                (
                    run_id,
                    1,
                    scope.tenant_id,
                    scope.user_id,
                    canonical_json(goal_payload),
                    canonical_hash(goal_payload),
                    created_by,
                    now,
                ),
            )
            self._append_event(
                conn,
                run_id=run_id,
                event_key=f"coordination:{run_id}:started",
                event_type="run_started",
                actor_id=created_by,
                aggregate_type="run",
                aggregate_id=run_id,
                aggregate_version=1,
                payload={"goal_version": 1},
                public_payload={"run_id": run_id, "status": "running", "goal_version": 1},
                consumers=(("coordinator", "v1", True),),
            )
        return self.get_board_snapshot(run_id, scope=scope)

    def get_run(self, run_id: str, *, scope: PrincipalScope) -> dict[str, Any]:
        with self.hitl._connect() as conn:
            row = self._require_run(conn, run_id, scope)
        return self._dict(row) or {}

    def current_goal(self, run_id: str, *, scope: PrincipalScope) -> dict[str, Any]:
        with self.hitl._connect() as conn:
            self._require_run(conn, run_id, scope)
            row = conn.execute(
                "SELECT * FROM agent_run_goal_versions WHERE run_id=? ORDER BY goal_version DESC LIMIT 1",
                (run_id,),
            ).fetchone()
        result = self._dict(row)
        if result is None:
            raise CoordinationNotFoundError("run goal not found")
        return result

    def update_goal(
        self,
        run_id: str,
        *,
        scope: PrincipalScope,
        expected_run_version: int,
        lease_epoch: int,
        goal: str,
        completion_criteria: Sequence[str],
        keep_work_item_ids: Sequence[str] = (),
        changed_by: str,
    ) -> dict[str, Any]:
        keep = set(keep_work_item_ids)
        now = utc_now()
        with self.hitl.transaction() as conn:
            run = self._require_run(conn, run_id, scope)
            self._require_run_fence(run, expected_run_version=expected_run_version, lease_epoch=lease_epoch)
            current = conn.execute(
                "SELECT COALESCE(MAX(goal_version),0) AS version FROM agent_run_goal_versions WHERE run_id=?",
                (run_id,),
            ).fetchone()
            goal_version = int(current["version"]) + 1
            payload = to_dict(
                RunGoal(
                    run_id=run_id,
                    goal_version=goal_version,
                    goal=goal,
                    completion_criteria=tuple(completion_criteria),
                    source_request_id=run["request_id"],
                )
            )
            conn.execute(
                """INSERT INTO agent_run_goal_versions(
                       run_id,goal_version,tenant_id,user_id,goal_json,goal_hash,created_by,created_at
                   ) VALUES(?,?,?,?,?,?,?,?)""",
                (run_id, goal_version, scope.tenant_id, scope.user_id, canonical_json(payload), canonical_hash(payload), changed_by, now),
            )
            rows = conn.execute(
                "SELECT work_item_id,status,version FROM agent_work_items WHERE run_id=? AND goal_version<?",
                (run_id, goal_version),
            ).fetchall()
            for row in rows:
                if row["work_item_id"] in keep or row["status"] in {"accepted", "rejected", "failed", "cancelled"}:
                    continue
                conn.execute(
                    """UPDATE agent_work_items SET status='cancelled',wait_reason='goal_updated',
                           owner_agent_id=NULL,owner_agent_version=NULL,lease_expires_at=NULL,
                           version=version+1,updated_at=? WHERE work_item_id=? AND version=?""",
                    (now, row["work_item_id"], row["version"]),
                )
            conn.execute(
                "UPDATE agent_runs SET run_version=run_version+1,updated_at=? WHERE run_id=? AND run_version=? AND lease_epoch=?",
                (now, run_id, expected_run_version, lease_epoch),
            )
            self._append_event(
                conn,
                run_id=run_id,
                event_key=f"coordination:{run_id}:goal:{goal_version}",
                event_type="goal_updated",
                actor_id=changed_by,
                aggregate_type="run_goal",
                aggregate_id=run_id,
                aggregate_version=goal_version,
                payload={"goal_version": goal_version, "kept_work_item_ids": sorted(keep)},
                public_payload={"run_id": run_id, "goal_version": goal_version},
                consumers=(("coordinator", "v1", True),),
            )
        return self.current_goal(run_id, scope=scope)

    @staticmethod
    def _require_run_fence(run: sqlite3.Row, *, expected_run_version: int, lease_epoch: int) -> None:
        if int(run["run_version"]) != expected_run_version:
            raise CoordinationVersionConflictError("stale run_version")
        if int(run["lease_epoch"]) != lease_epoch:
            raise StaleLeaseError("stale coordinator lease_epoch")
        if run["lease_expires_at"] and run["lease_expires_at"] <= utc_now():
            raise StaleLeaseError("coordinator lease expired")

    def claim_run(self, run_id: str, *, scope: PrincipalScope, owner: str, lease_seconds: int) -> dict[str, Any]:
        self.get_run(run_id, scope=scope)
        try:
            return self.hitl.claim_run(run_id, owner=owner, lease_seconds=lease_seconds)
        except Exception as exc:
            raise CoordinationVersionConflictError(str(exc)) from exc

    def heartbeat_run(
        self,
        run_id: str,
        *,
        scope: PrincipalScope,
        owner: str,
        lease_epoch: int,
        lease_seconds: int,
    ) -> dict[str, Any]:
        self.get_run(run_id, scope=scope)
        try:
            return self.hitl.heartbeat_run(
                run_id,
                owner=owner,
                lease_epoch=lease_epoch,
                lease_seconds=lease_seconds,
            )
        except Exception as exc:
            raise StaleLeaseError(str(exc)) from exc

    def create_work_item(
        self,
        item: WorkItem,
        *,
        scope: PrincipalScope,
        created_by: str,
        required: bool = True,
    ) -> dict[str, Any]:
        if item.tenant_id != scope.tenant_id or item.user_id != scope.user_id:
            raise CoordinationAuthorizationError("work item scope mismatch")
        now = utc_now()
        with self.hitl.transaction() as conn:
            run = self._require_run(conn, item.run_id, scope)
            if run["status"] != RunStatus.RUNNING.value:
                raise InvalidCoordinationTransitionError("work item can only be created for a running run")
            current_goal = conn.execute(
                "SELECT MAX(goal_version) AS version FROM agent_run_goal_versions WHERE run_id=?",
                (item.run_id,),
            ).fetchone()["version"]
            if int(current_goal or 0) != item.goal_version:
                raise CoordinationVersionConflictError("work item goal_version is stale")
            conn.execute(
                """INSERT INTO agent_work_items(
                       work_item_id,run_id,tenant_id,user_id,session_id,workspace_id,parent_work_item_id,
                       goal_version,creation_key,goal_json,acceptance_criteria_json,required_capabilities_json,
                       required_artifacts_json,required_evidence_refs_json,output_schema_ref,side_effect_class,budget_json,deadline_at,
                       status,wait_reason,priority,required,owner_agent_id,owner_agent_version,
                       routing_policy_version,registry_snapshot_hash,lease_epoch,lease_expires_at,
                       heartbeat_at,attempt,max_attempts,version,created_by,created_at,updated_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    item.work_item_id,
                    item.run_id,
                    item.tenant_id,
                    item.user_id,
                    item.session_id or None,
                    item.workspace_id or None,
                    item.parent_work_item_id,
                    item.goal_version,
                    item.creation_key,
                    canonical_json({"goal": item.goal, "non_goals": list(item.non_goals)}),
                    canonical_json(list(item.acceptance_criteria)),
                    canonical_json(list(item.required_capabilities)),
                    canonical_json([to_dict(value) for value in item.required_artifacts]),
                    canonical_json(list(item.required_evidence_refs)),
                    item.output_schema_ref or None,
                    item.side_effect_class.value,
                    canonical_json(dict(item.budget)),
                    item.deadline_at,
                    item.status.value,
                    item.wait_reason or None,
                    item.priority,
                    int(required),
                    item.owner_agent_id,
                    item.owner_agent_version,
                    item.routing_policy_version,
                    item.registry_snapshot_hash,
                    item.lease_epoch,
                    item.lease_expires_at,
                    item.heartbeat_at,
                    item.attempt,
                    item.max_attempts,
                    item.version,
                    created_by,
                    now,
                    now,
                ),
            )
            self._append_event(
                conn,
                run_id=item.run_id,
                event_key=f"work-item:{item.work_item_id}:created:v{item.version}",
                event_type="work_item_created",
                actor_id=created_by,
                aggregate_type="work_item",
                aggregate_id=item.work_item_id,
                aggregate_version=item.version,
                payload={"status": item.status.value, "goal_version": item.goal_version},
                public_payload={"work_item_id": item.work_item_id, "status": item.status.value},
                consumers=(("coordinator", "v1", True),),
            )
            if item.status == WorkItemStatus.READY:
                self._append_event(
                    conn,
                    run_id=item.run_id,
                    event_key=f"work-item:{item.work_item_id}:ready:v{item.version}",
                    event_type="work_item_ready",
                    actor_id=created_by,
                    aggregate_type="work_item",
                    aggregate_id=item.work_item_id,
                    aggregate_version=item.version,
                    payload={"required_capabilities": list(item.required_capabilities)},
                    public_payload={"work_item_id": item.work_item_id, "status": "ready"},
                    consumers=(("specialist", "v1", True),),
                )
        return self.get_work_item(item.work_item_id, scope=scope)

    def get_work_item(self, work_item_id: str, *, scope: PrincipalScope) -> dict[str, Any]:
        with self.hitl._connect() as conn:
            row = conn.execute(
                """SELECT w.* FROM agent_work_items w JOIN agent_runs r ON r.run_id=w.run_id
                   WHERE w.work_item_id=? AND r.tenant_id=?""",
                (work_item_id, scope.tenant_id),
            ).fetchone()
            if row is None:
                raise CoordinationNotFoundError("work item not found")
            if not self._scope_allows(row, scope):
                raise CoordinationAuthorizationError("work item is not visible to this principal")
        return self._dict(row) or {}

    def list_work_items(
        self,
        run_id: str,
        *,
        scope: PrincipalScope,
        status: WorkItemStatus | str | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        with self.hitl._connect() as conn:
            self._require_run(conn, run_id, scope)
            params: list[Any] = [run_id]
            query = "SELECT * FROM agent_work_items WHERE run_id=?"
            if status is not None:
                query += " AND status=?"
                params.append(WorkItemStatus(status).value)
            query += " ORDER BY priority DESC,created_at LIMIT ?"
            params.append(min(max(limit, 1), 1000))
            rows = conn.execute(query, params).fetchall()
        return [self._dict(row) or {} for row in rows]

    def list_claimable_work_items(
        self,
        *,
        scope: PrincipalScope,
        capabilities: Iterable[str],
        run_id: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        available = set(capabilities)
        now = utc_now()
        with self.hitl._connect() as conn:
            run_clause = " AND w.run_id=?" if run_id else ""
            params: list[Any] = [scope.tenant_id, scope.user_id, now]
            if run_id:
                params.append(run_id)
            params.append(min(max(limit * 4, 1), 500))
            rows = conn.execute(
                f"""SELECT w.* FROM agent_work_items w JOIN agent_runs r ON r.run_id=w.run_id
                   WHERE w.tenant_id=? AND w.user_id=? AND w.status='ready' AND r.status='running'
                   AND r.request_id NOT LIKE 'shadow:%'
                   AND (w.deadline_at IS NULL OR w.deadline_at>?)
                   {run_clause}
                   ORDER BY w.priority DESC,w.created_at LIMIT ?""",
                tuple(params),
            ).fetchall()
        result = []
        for row in rows:
            item = self._dict(row) or {}
            required = set(item.get("required_capabilities", []))
            if required.issubset(available):
                result.append(item)
            if len(result) >= limit:
                break
        return result

    def claim_work_item(
        self,
        work_item_id: str,
        *,
        scope: PrincipalScope,
        agent_id: str,
        agent_version: str,
        registry_snapshot_hash: str,
        routing_policy_version: str,
        expected_version: int,
        lease_seconds: int,
    ) -> dict[str, Any]:
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        expires = (now_dt + timedelta(seconds=lease_seconds)).isoformat()
        with self.hitl.transaction() as conn:
            row = conn.execute("SELECT * FROM agent_work_items WHERE work_item_id=?", (work_item_id,)).fetchone()
            if row is None:
                raise CoordinationNotFoundError("work item not found")
            self._require_run(conn, row["run_id"], scope)
            if not self._scope_allows(row, scope):
                raise CoordinationAuthorizationError("work item scope mismatch")
            run = conn.execute("SELECT * FROM agent_runs WHERE run_id=?", (row["run_id"],)).fetchone()
            if run["status"] != RunStatus.RUNNING.value:
                raise InvalidCoordinationTransitionError("run is not running")
            if str(run["request_id"]).startswith("shadow:"):
                raise InvalidCoordinationTransitionError("shadow work items cannot be claimed")
            current_goal = conn.execute(
                "SELECT MAX(goal_version) AS version FROM agent_run_goal_versions WHERE run_id=?",
                (row["run_id"],),
            ).fetchone()["version"]
            if int(row["goal_version"]) != int(current_goal or 0):
                raise CoordinationVersionConflictError("work item goal_version is stale")
            if row["status"] != WorkItemStatus.READY.value or int(row["version"]) != expected_version:
                raise CoordinationVersionConflictError("work item is no longer claimable")
            self._validate_required_artifacts(conn, row)
            updated = conn.execute(
                """UPDATE agent_work_items SET status='claimed',owner_agent_id=?,owner_agent_version=?,
                       registry_snapshot_hash=?,routing_policy_version=?,lease_epoch=lease_epoch+1,
                       lease_expires_at=?,heartbeat_at=?,version=version+1,updated_at=?
                   WHERE work_item_id=? AND status='ready' AND version=?""",
                (
                    agent_id,
                    agent_version,
                    registry_snapshot_hash,
                    routing_policy_version,
                    expires,
                    now,
                    now,
                    work_item_id,
                    expected_version,
                ),
            )
            if updated.rowcount != 1:
                raise CoordinationVersionConflictError("work item claim CAS failed")
            lease_epoch = int(row["lease_epoch"]) + 1
            version = expected_version + 1
            self._append_event(
                conn,
                run_id=row["run_id"],
                event_key=f"work-item:{work_item_id}:claimed:e{lease_epoch}",
                event_type="work_item_claimed",
                actor_id=agent_id,
                aggregate_type="work_item",
                aggregate_id=work_item_id,
                aggregate_version=version,
                payload={"agent_version": agent_version, "lease_epoch": lease_epoch},
                public_payload={"work_item_id": work_item_id, "owner_agent_id": agent_id, "status": "claimed"},
                consumers=(("coordinator", "v1", True),),
            )
        return self.get_work_item(work_item_id, scope=scope)

    def _validate_required_artifacts(self, conn: sqlite3.Connection, row: sqlite3.Row) -> None:
        for requirement in json.loads(row["required_artifacts_json"]):
            artifact = conn.execute(
                """SELECT a.*,p.status AS storage_status,p.expires_at AS storage_expires_at
                   FROM agent_artifact_revisions a JOIN agent_run_artifacts p
                   ON p.artifact_id=a.storage_artifact_id
                   WHERE a.artifact_id=? AND a.artifact_version=? AND a.run_id=?""",
                (requirement["artifact_id"], requirement["artifact_version"], row["run_id"]),
            ).fetchone()
            if artifact is None or artifact["revision_state"] == ArtifactRevisionState.WITHDRAWN.value:
                raise CoordinationVersionConflictError("required artifact version is unavailable")
            if artifact["storage_status"] != "active":
                raise CoordinationVersionConflictError("required artifact storage is not ready")
            if artifact["storage_expires_at"] and artifact["storage_expires_at"] <= utc_now():
                raise CoordinationVersionConflictError("required artifact storage has expired")

    def decline_claim(self, decline: ClaimDecline, *, scope: PrincipalScope) -> dict[str, Any]:
        decision_key = decline.decision_key or canonical_hash(to_dict(decline))
        with self.hitl.transaction() as conn:
            item = conn.execute("SELECT * FROM agent_work_items WHERE work_item_id=?", (decline.work_item_id,)).fetchone()
            if item is None:
                raise CoordinationNotFoundError("work item not found")
            self._require_run(conn, item["run_id"], scope)
            conn.execute(
                """INSERT OR IGNORE INTO agent_claim_declines(
                       decision_key,run_id,work_item_id,agent_id,agent_version,reason_code,reason_text,created_at
                   ) VALUES(?,?,?,?,?,?,?,?)""",
                (
                    decision_key,
                    item["run_id"],
                    decline.work_item_id,
                    decline.agent_id,
                    decline.agent_version,
                    decline.reason_code,
                    decline.reason_text,
                    decline.created_at,
                ),
            )
            event = self._append_event(
                conn,
                run_id=item["run_id"],
                event_key=f"claim-declined:{decision_key}",
                event_type="work_item_claim_declined",
                actor_id=decline.agent_id,
                aggregate_type="work_item",
                aggregate_id=decline.work_item_id,
                aggregate_version=int(item["version"]),
                payload={"reason_code": decline.reason_code, "reason_text": decline.reason_text},
                public_payload={"work_item_id": decline.work_item_id, "reason_code": decline.reason_code},
                consumers=(("coordinator", "v1", True),),
            )
        return event

    def heartbeat_work_item(
        self,
        work_item_id: str,
        *,
        scope: PrincipalScope,
        agent_id: str,
        agent_version: str,
        lease_epoch: int,
        lease_seconds: int,
    ) -> dict[str, Any]:
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        expires = (now_dt + timedelta(seconds=lease_seconds)).isoformat()
        with self.hitl.transaction() as conn:
            item = conn.execute("SELECT * FROM agent_work_items WHERE work_item_id=?", (work_item_id,)).fetchone()
            if item is None:
                raise CoordinationNotFoundError("work item not found")
            self._require_run(conn, item["run_id"], scope)
            updated = conn.execute(
                """UPDATE agent_work_items SET lease_expires_at=?,heartbeat_at=?,updated_at=?
                   WHERE work_item_id=? AND owner_agent_id=? AND owner_agent_version=? AND lease_epoch=?
                   AND status IN ('claimed','running') AND lease_expires_at>?""",
                (expires, now, now, work_item_id, agent_id, agent_version, lease_epoch, now),
            )
            if updated.rowcount != 1:
                raise StaleLeaseError("work item heartbeat lost its lease fence")
        return self.get_work_item(work_item_id, scope=scope)

    def record_execution_failure(
        self,
        work_item_id: str,
        *,
        scope: PrincipalScope,
        agent_id: str,
        lease_epoch: int,
        expected_version: int,
        error: str,
    ) -> dict[str, Any]:
        """Bound execution retries and fence stale workers from requeueing."""

        now = utc_now()
        with self.hitl.transaction() as conn:
            item = conn.execute(
                "SELECT * FROM agent_work_items WHERE work_item_id=?", (work_item_id,)
            ).fetchone()
            if item is None:
                raise CoordinationNotFoundError("work item not found")
            self._require_run(conn, item["run_id"], scope)
            if int(item["version"]) != expected_version:
                raise CoordinationVersionConflictError("stale work item version")
            if int(item["lease_epoch"]) != lease_epoch or item["owner_agent_id"] != agent_id:
                raise StaleLeaseError("stale work item lease")
            if item["status"] not in {WorkItemStatus.CLAIMED.value, WorkItemStatus.RUNNING.value}:
                raise InvalidCoordinationTransitionError("work item is not executing")
            next_attempt = int(item["attempt"]) + 1
            retry = next_attempt < int(item["max_attempts"])
            target = WorkItemStatus.READY if retry else WorkItemStatus.FAILED
            validate_work_item_transition(item["status"], target)
            updated = conn.execute(
                """UPDATE agent_work_items SET status=?,attempt=?,wait_reason=?,version=version+1,
                       owner_agent_id=NULL,owner_agent_version=NULL,lease_expires_at=NULL,updated_at=?
                   WHERE work_item_id=? AND version=? AND lease_epoch=?""",
                (
                    target.value,
                    next_attempt,
                    (error or "execution_failed")[:500],
                    now,
                    work_item_id,
                    expected_version,
                    lease_epoch,
                ),
            )
            if updated.rowcount != 1:
                raise CoordinationVersionConflictError("execution failure update lost CAS")
            version = expected_version + 1
            self._append_event(
                conn,
                run_id=item["run_id"],
                event_key=f"work-item:{work_item_id}:execution-failed:a{next_attempt}:v{version}",
                event_type="work_item_requeued" if retry else "work_item_failed",
                actor_id=agent_id,
                aggregate_type="work_item",
                aggregate_id=work_item_id,
                aggregate_version=version,
                payload={"attempt": next_attempt, "error": (error or "execution_failed")[:500]},
                public_payload={"work_item_id": work_item_id, "status": target.value, "attempt": next_attempt},
                consumers=(
                    (("specialist", "v1", True), ("coordinator", "v1", True))
                    if retry
                    else (("coordinator", "v1", True),)
                ),
            )
        return self.get_work_item(work_item_id, scope=scope)

    def transition_work_item(
        self,
        work_item_id: str,
        *,
        scope: PrincipalScope,
        expected_version: int,
        target: WorkItemStatus,
        actor_id: str,
        lease_epoch: int | None = None,
        wait_reason: str = "",
        event_type: str | None = None,
    ) -> dict[str, Any]:
        now = utc_now()
        with self.hitl.transaction() as conn:
            item = conn.execute("SELECT * FROM agent_work_items WHERE work_item_id=?", (work_item_id,)).fetchone()
            if item is None:
                raise CoordinationNotFoundError("work item not found")
            self._require_run(conn, item["run_id"], scope)
            if int(item["version"]) != expected_version:
                raise CoordinationVersionConflictError("stale work item version")
            if lease_epoch is not None:
                if int(item["lease_epoch"]) != lease_epoch or item["owner_agent_id"] != actor_id:
                    raise StaleLeaseError("stale work item lease")
                if item["lease_expires_at"] and item["lease_expires_at"] <= now:
                    raise StaleLeaseError("work item lease expired")
            validate_work_item_transition(item["status"], target)
            release_owner = target in {
                WorkItemStatus.READY,
                WorkItemStatus.REWORK,
                WorkItemStatus.BLOCKED,
                WorkItemStatus.WAITING_HUMAN,
                WorkItemStatus.ACCEPTED,
                WorkItemStatus.REJECTED,
                WorkItemStatus.FAILED,
                WorkItemStatus.CANCELLED,
            }
            updated = conn.execute(
                """UPDATE agent_work_items SET status=?,wait_reason=?,version=version+1,updated_at=?,
                       owner_agent_id=CASE WHEN ? THEN NULL ELSE owner_agent_id END,
                       owner_agent_version=CASE WHEN ? THEN NULL ELSE owner_agent_version END,
                       lease_expires_at=CASE WHEN ? THEN NULL ELSE lease_expires_at END
                   WHERE work_item_id=? AND version=?""",
                (
                    target.value,
                    wait_reason or None,
                    now,
                    int(release_owner),
                    int(release_owner),
                    int(release_owner),
                    work_item_id,
                    expected_version,
                ),
            )
            if updated.rowcount != 1:
                raise CoordinationVersionConflictError("work item transition CAS failed")
            version = expected_version + 1
            consumers: tuple[ConsumerSpec, ...] = (("coordinator", "v1", True),)
            if target == WorkItemStatus.READY:
                consumers += (("specialist", "v1", True),)
            self._append_event(
                conn,
                run_id=item["run_id"],
                event_key=f"work-item:{work_item_id}:{target.value}:v{version}",
                event_type=event_type or f"work_item_{target.value}",
                actor_id=actor_id,
                aggregate_type="work_item",
                aggregate_id=work_item_id,
                aggregate_version=version,
                payload={"status": target.value, "wait_reason": wait_reason},
                public_payload={"work_item_id": work_item_id, "status": target.value, "wait_reason": wait_reason},
                consumers=consumers,
            )
        return self.get_work_item(work_item_id, scope=scope)

    def requeue_expired_work_items(self, *, limit: int = 100) -> int:
        now = utc_now()
        count = 0
        with self.hitl.transaction() as conn:
            rows = conn.execute(
                """SELECT * FROM agent_work_items WHERE status IN ('claimed','running')
                   AND lease_expires_at IS NOT NULL AND lease_expires_at<=? LIMIT ?""",
                (now, min(max(limit, 1), 500)),
            ).fetchall()
            for item in rows:
                version = int(item["version"]) + 1
                conn.execute(
                    """UPDATE agent_work_items SET status='ready',wait_reason='lease_expired',
                           owner_agent_id=NULL,owner_agent_version=NULL,lease_expires_at=NULL,
                           version=?,updated_at=? WHERE work_item_id=? AND version=?""",
                    (version, now, item["work_item_id"], item["version"]),
                )
                self._append_event(
                    conn,
                    run_id=item["run_id"],
                    event_key=f"work-item:{item['work_item_id']}:lease-expired:e{item['lease_epoch']}",
                    event_type="work_item_lease_expired",
                    actor_id="coordination-runtime",
                    aggregate_type="work_item",
                    aggregate_id=item["work_item_id"],
                    aggregate_version=version,
                    payload={"lease_epoch": item["lease_epoch"]},
                    public_payload={"work_item_id": item["work_item_id"], "status": "ready"},
                    consumers=(("specialist", "v1", True), ("coordinator", "v1", True)),
                )
                count += 1
        if count:
            from agents.coordination.metrics import LEASE_EXPIRED

            LEASE_EXPIRED.labels(phase="work_item").inc(count)
        return count

    def save_review_policy_snapshot(self, *, version: str, policy: dict[str, Any]) -> str:
        digest = canonical_hash(policy)
        with self.hitl.transaction() as conn:
            conn.execute(
                """INSERT OR IGNORE INTO agent_review_policy_snapshots(
                       policy_version,policy_hash,policy_json,created_at
                   ) VALUES(?,?,?,?)""",
                (version, digest, canonical_json(policy), utc_now()),
            )
        return digest

    def get_review_policy_snapshot(self, *, version: str, policy_hash: str) -> dict[str, Any]:
        with self.hitl._connect() as conn:
            row = conn.execute(
                "SELECT policy_json FROM agent_review_policy_snapshots WHERE policy_version=? AND policy_hash=?",
                (version, policy_hash),
            ).fetchone()
        if row is None:
            raise CoordinationNotFoundError("review policy snapshot not found")
        return json.loads(row["policy_json"])

    def save_registry_snapshot(self, *, version: str, payload: dict[str, Any]) -> str:
        digest = canonical_hash(payload)
        with self.hitl.transaction() as conn:
            conn.execute(
                """INSERT OR IGNORE INTO agent_registry_snapshots(
                       snapshot_hash,registry_version,registry_json,created_at
                   ) VALUES(?,?,?,?)""",
                (digest, version, canonical_json(payload), utc_now()),
            )
        return digest

    def add_evidence(self, evidence: EvidenceRef, *, scope: PrincipalScope) -> dict[str, Any]:
        if evidence.tenant_id != scope.tenant_id or evidence.user_id != scope.user_id:
            raise CoordinationAuthorizationError("evidence scope mismatch")
        with self.hitl.transaction() as conn:
            self._require_run(conn, evidence.run_id, scope)
            conn.execute(
                """INSERT OR IGNORE INTO agent_evidence_refs(
                       evidence_id,tenant_id,user_id,run_id,source_type,source_ref,source_hash,
                       locator_json,trust_level,data_classification,retrieval_trace_id,captured_at,expires_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    evidence.evidence_id,
                    evidence.tenant_id,
                    evidence.user_id,
                    evidence.run_id,
                    evidence.source_type,
                    evidence.source_ref,
                    evidence.source_hash,
                    canonical_json(dict(evidence.locator)),
                    evidence.trust_level,
                    evidence.data_classification,
                    evidence.retrieval_trace_id or None,
                    evidence.captured_at,
                    evidence.expires_at,
                ),
            )
        return self.get_evidence(evidence.evidence_id, scope=scope)

    def get_evidence(self, evidence_id: str, *, scope: PrincipalScope) -> dict[str, Any]:
        with self.hitl._connect() as conn:
            row = conn.execute("SELECT * FROM agent_evidence_refs WHERE evidence_id=?", (evidence_id,)).fetchone()
            if row is None:
                raise CoordinationNotFoundError("evidence not found")
            if not self._scope_allows(row, scope):
                raise CoordinationAuthorizationError("evidence is not visible to this principal")
        return self._dict(row) or {}

    def list_evidence(self, run_id: str, *, scope: PrincipalScope, limit: int = 1000) -> list[dict[str, Any]]:
        with self.hitl._connect() as conn:
            self._require_run(conn, run_id, scope)
            rows = conn.execute(
                "SELECT * FROM agent_evidence_refs WHERE run_id=? ORDER BY captured_at LIMIT ?",
                (run_id, min(max(limit, 1), 5000)),
            ).fetchall()
        return [self._dict(row) or {} for row in rows]

    def publish_artifact_revision(
        self,
        revision: ArtifactRevision,
        *,
        scope: PrincipalScope,
        expected_work_item_version: int,
        lease_epoch: int,
        reviewer_consumers: Sequence[ConsumerSpec] = (("reviewer", "v1", True),),
    ) -> dict[str, Any]:
        now = utc_now()
        with self.hitl.transaction() as conn:
            item = conn.execute("SELECT * FROM agent_work_items WHERE work_item_id=?", (revision.work_item_id,)).fetchone()
            if item is None:
                raise CoordinationNotFoundError("work item not found")
            self._require_run(conn, revision.run_id, scope)
            if not self._scope_allows(item, scope) or revision.tenant_id != scope.tenant_id or revision.user_id != scope.user_id:
                raise CoordinationAuthorizationError("artifact scope mismatch")
            if item["run_id"] != revision.run_id:
                raise CoordinationVersionConflictError("artifact/work item run mismatch")
            if int(item["version"]) != expected_work_item_version:
                raise CoordinationVersionConflictError("stale work item version")
            if item["status"] != WorkItemStatus.RUNNING.value:
                raise InvalidCoordinationTransitionError("only a running work item can publish")
            if int(item["lease_epoch"]) != lease_epoch or item["owner_agent_id"] != revision.owner_agent_id:
                raise StaleLeaseError("artifact publisher does not own the work item")
            if item["lease_expires_at"] and item["lease_expires_at"] <= now:
                raise StaleLeaseError("artifact publisher lease expired")
            current_goal = conn.execute(
                "SELECT MAX(goal_version) AS version FROM agent_run_goal_versions WHERE run_id=?",
                (revision.run_id,),
            ).fetchone()["version"]
            if int(item["goal_version"]) != int(current_goal or 0):
                raise CoordinationVersionConflictError("work item goal_version is stale")
            physical = conn.execute(
                "SELECT * FROM agent_run_artifacts WHERE artifact_id=? AND run_id=? AND tenant_id=? AND user_id=?",
                (revision.storage.storage_artifact_id, revision.run_id, scope.tenant_id, scope.user_id),
            ).fetchone()
            if physical is None or physical["status"] != "active":
                raise CoordinationVersionConflictError("physical artifact is not storage-ready")
            if physical["content_hash"] != revision.storage.content_hash:
                raise CoordinationVersionConflictError("physical artifact hash mismatch")
            policy = conn.execute(
                """SELECT 1 FROM agent_review_policy_snapshots
                   WHERE policy_version=? AND policy_hash=?""",
                (revision.review_policy_version, revision.review_policy_hash),
            ).fetchone()
            if policy is None:
                raise CoordinationVersionConflictError("review policy snapshot is unavailable")
            latest = conn.execute(
                """SELECT COALESCE(MAX(artifact_version),0) AS version FROM agent_artifact_revisions
                   WHERE run_id=? AND artifact_series_id=?""",
                (revision.run_id, revision.artifact_series_id),
            ).fetchone()["version"]
            if revision.artifact_version != int(latest) + 1:
                raise CoordinationVersionConflictError("artifact series version is not monotonic")
            for evidence_id in revision.evidence_refs:
                evidence = conn.execute(
                    "SELECT * FROM agent_evidence_refs WHERE evidence_id=? AND run_id=?",
                    (evidence_id, revision.run_id),
                ).fetchone()
                if evidence is None or not self._scope_allows(evidence, scope):
                    raise CoordinationAuthorizationError("artifact evidence is unavailable")
                if evidence["expires_at"] and evidence["expires_at"] <= now:
                    raise CoordinationVersionConflictError("artifact evidence has expired")
            conn.execute(
                """INSERT INTO agent_artifact_revisions(
                       artifact_id,artifact_series_id,artifact_version,tenant_id,user_id,run_id,work_item_id,
                       storage_artifact_id,artifact_type,media_type,owner_agent_id,owner_agent_version,
                       schema_version,content_hash,provenance_json,review_policy_version,review_policy_hash,
                       revision_state,review_state,adoption_state,supersedes_artifact_id,version,created_at,updated_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    revision.artifact_id,
                    revision.artifact_series_id,
                    revision.artifact_version,
                    revision.tenant_id,
                    revision.user_id,
                    revision.run_id,
                    revision.work_item_id,
                    revision.storage.storage_artifact_id,
                    revision.artifact_type,
                    revision.media_type,
                    revision.owner_agent_id,
                    revision.owner_agent_version,
                    revision.schema_version,
                    revision.storage.content_hash,
                    canonical_json(dict(revision.provenance)),
                    revision.review_policy_version,
                    revision.review_policy_hash,
                    revision.revision_state.value,
                    revision.review_state.value,
                    revision.adoption_state.value,
                    revision.supersedes_artifact_id,
                    revision.version,
                    now,
                    now,
                ),
            )
            for evidence_id in revision.evidence_refs:
                conn.execute(
                    "INSERT INTO agent_artifact_evidence_refs(artifact_id,evidence_id) VALUES(?,?)",
                    (revision.artifact_id, evidence_id),
                )
            if revision.supersedes_artifact_id:
                conn.execute(
                    """UPDATE agent_artifact_revisions SET revision_state='superseded',version=version+1,updated_at=?
                       WHERE artifact_id=? AND run_id=? AND revision_state='published'""",
                    (now, revision.supersedes_artifact_id, revision.run_id),
                )
            validate_work_item_transition(WorkItemStatus.RUNNING, WorkItemStatus.SUBMITTED)
            validate_work_item_transition(WorkItemStatus.SUBMITTED, WorkItemStatus.REVIEWING)
            submitted = conn.execute(
                """UPDATE agent_work_items SET status='submitted',version=version+1,updated_at=?
                   WHERE work_item_id=? AND version=?""",
                (now, revision.work_item_id, expected_work_item_version),
            )
            if submitted.rowcount != 1:
                raise CoordinationVersionConflictError("artifact publication lost work item CAS")
            submitted_version = expected_work_item_version + 1
            self._append_event(
                conn,
                run_id=revision.run_id,
                event_key=f"work-item:{revision.work_item_id}:submitted:v{submitted_version}",
                event_type="work_item_submitted",
                actor_id=revision.owner_agent_id,
                aggregate_type="work_item",
                aggregate_id=revision.work_item_id,
                aggregate_version=submitted_version,
                payload={"artifact_id": revision.artifact_id, "status": "submitted"},
                public_payload={"work_item_id": revision.work_item_id, "status": "submitted"},
                consumers=(("coordinator", "v1", True),),
            )
            updated = conn.execute(
                """UPDATE agent_work_items SET status='reviewing',version=version+1,updated_at=?,
                       owner_agent_id=NULL,owner_agent_version=NULL,lease_expires_at=NULL
                   WHERE work_item_id=? AND version=?""",
                (now, revision.work_item_id, submitted_version),
            )
            if updated.rowcount != 1:
                raise CoordinationVersionConflictError("artifact publication lost work item CAS")
            item_version = submitted_version + 1
            self._append_event(
                conn,
                run_id=revision.run_id,
                event_key=f"work-item:{revision.work_item_id}:reviewing:v{item_version}",
                event_type="work_item_reviewing",
                actor_id=revision.owner_agent_id,
                aggregate_type="work_item",
                aggregate_id=revision.work_item_id,
                aggregate_version=item_version,
                payload={"artifact_id": revision.artifact_id, "status": "reviewing"},
                public_payload={"work_item_id": revision.work_item_id, "status": "reviewing"},
                consumers=(("coordinator", "v1", True),),
            )
            self._append_event(
                conn,
                run_id=revision.run_id,
                event_key=f"artifact:{revision.artifact_id}:published:v{revision.version}",
                event_type="artifact_published",
                actor_id=revision.owner_agent_id,
                aggregate_type="artifact_revision",
                aggregate_id=revision.artifact_id,
                aggregate_version=revision.version,
                payload={"artifact_version": revision.artifact_version, "work_item_id": revision.work_item_id},
                public_payload={"artifact_id": revision.artifact_id, "artifact_version": revision.artifact_version},
                consumers=(("coordinator", "v1", True),),
            )
            self._append_event(
                conn,
                run_id=revision.run_id,
                event_key=f"artifact:{revision.artifact_id}:review-requested:{revision.review_policy_hash}",
                event_type="review_requested",
                actor_id=revision.owner_agent_id,
                aggregate_type="artifact_revision",
                aggregate_id=revision.artifact_id,
                aggregate_version=revision.version,
                payload={
                    "artifact_version": revision.artifact_version,
                    "work_item_id": revision.work_item_id,
                    "review_policy_version": revision.review_policy_version,
                    "review_policy_hash": revision.review_policy_hash,
                    "work_item_version": item_version,
                },
                public_payload={"artifact_id": revision.artifact_id, "status": "pending"},
                consumers=reviewer_consumers,
            )
        return self.get_artifact_revision(revision.artifact_id, scope=scope)

    def get_artifact_revision(self, artifact_id: str, *, scope: PrincipalScope) -> dict[str, Any]:
        with self.hitl._connect() as conn:
            row = conn.execute(
                """SELECT a.*,p.storage_key,p.size_bytes,p.status AS storage_status,p.expires_at AS storage_expires_at
                   FROM agent_artifact_revisions a JOIN agent_run_artifacts p
                   ON p.artifact_id=a.storage_artifact_id WHERE a.artifact_id=?""",
                (artifact_id,),
            ).fetchone()
            if row is None:
                raise CoordinationNotFoundError("artifact revision not found")
            if not self._scope_allows(row, scope):
                raise CoordinationAuthorizationError("artifact revision is not visible to this principal")
            evidence_rows = conn.execute(
                "SELECT evidence_id FROM agent_artifact_evidence_refs WHERE artifact_id=? ORDER BY evidence_id",
                (artifact_id,),
            ).fetchall()
        result = self._dict(row) or {}
        result["evidence_refs"] = [value["evidence_id"] for value in evidence_rows]
        result["content_ref"] = f"artifact:{result['storage_artifact_id']}"
        return result

    def list_artifact_revisions(self, run_id: str, *, scope: PrincipalScope) -> list[dict[str, Any]]:
        with self.hitl._connect() as conn:
            self._require_run(conn, run_id, scope)
            rows = conn.execute(
                "SELECT artifact_id FROM agent_artifact_revisions WHERE run_id=? ORDER BY created_at",
                (run_id,),
            ).fetchall()
        return [self.get_artifact_revision(row["artifact_id"], scope=scope) for row in rows]

    def save_review_decision(
        self,
        decision: ReviewDecision,
        *,
        scope: PrincipalScope,
        expected_artifact_version: int,
        expected_work_item_version: int,
        delivery_claim: tuple[str, str, int, int, str] | None = None,
    ) -> dict[str, Any]:
        now = utc_now()
        with self.hitl.transaction() as conn:
            existing = conn.execute(
                "SELECT * FROM agent_review_decisions WHERE decision_key=?",
                (decision.decision_key,),
            ).fetchone()
            if existing is not None:
                if delivery_claim is not None:
                    self._ack_delivery_in_transaction(conn, *delivery_claim)
                return self._dict(existing) or {}
            artifact = conn.execute("SELECT * FROM agent_artifact_revisions WHERE artifact_id=?", (decision.artifact_id,)).fetchone()
            if artifact is None:
                raise CoordinationNotFoundError("artifact revision not found")
            self._require_run(conn, decision.run_id, scope)
            if not self._scope_allows(artifact, scope):
                raise CoordinationAuthorizationError("artifact is not visible to this principal")
            if artifact["run_id"] != decision.run_id or artifact["work_item_id"] != decision.work_item_id:
                raise CoordinationVersionConflictError("review subject binding mismatch")
            if int(artifact["artifact_version"]) != decision.artifact_version:
                raise CoordinationVersionConflictError("review artifact version mismatch")
            if int(artifact["version"]) != expected_artifact_version:
                raise CoordinationVersionConflictError("stale artifact projection version")
            if artifact["review_policy_version"] != decision.policy_version or artifact["review_policy_hash"] != decision.policy_hash:
                raise CoordinationVersionConflictError("review policy binding mismatch")
            item = conn.execute("SELECT * FROM agent_work_items WHERE work_item_id=?", (decision.work_item_id,)).fetchone()
            if item is None or int(item["version"]) != expected_work_item_version:
                raise CoordinationVersionConflictError("stale review work item version")
            conn.execute(
                """INSERT INTO agent_review_decisions(
                       review_id,run_id,work_item_id,artifact_id,artifact_version,reviewer_id,
                       reviewer_version,decision_key,decision,decision_json,policy_version,policy_hash,created_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    decision.review_id,
                    decision.run_id,
                    decision.work_item_id,
                    decision.artifact_id,
                    decision.artifact_version,
                    decision.reviewer_id,
                    decision.reviewer_version,
                    decision.decision_key,
                    decision.decision.value,
                    canonical_json(to_dict(decision)),
                    decision.policy_version,
                    decision.policy_hash,
                    decision.created_at,
                ),
            )
            review_target, work_target = self._aggregate_review_targets(
                conn,
                artifact=artifact,
                decision=decision,
            )
            if review_target is not None:
                validate_review_transition(artifact["review_state"], review_target)
            if work_target is not None:
                validate_work_item_transition(item["status"], work_target)
            if review_target is not None:
                conn.execute(
                    """UPDATE agent_artifact_revisions SET review_state=?,version=version+1,updated_at=?
                       WHERE artifact_id=? AND version=?""",
                    (review_target.value, now, decision.artifact_id, expected_artifact_version),
                )
            if work_target is not None:
                conn.execute(
                    """UPDATE agent_work_items SET status=?,wait_reason=?,version=version+1,updated_at=?
                       WHERE work_item_id=? AND version=?""",
                    (
                        work_target.value,
                        "review_escalated" if work_target == WorkItemStatus.WAITING_HUMAN else None,
                        now,
                        decision.work_item_id,
                        expected_work_item_version,
                    ),
                )
            self._append_event(
                conn,
                run_id=decision.run_id,
                event_key=f"review:{decision.decision_key}",
                event_type="review_decided",
                actor_id=decision.reviewer_id,
                aggregate_type="artifact_revision",
                aggregate_id=decision.artifact_id,
                aggregate_version=expected_artifact_version + (1 if review_target is not None else 0),
                payload={"decision": decision.decision.value, "work_item_id": decision.work_item_id},
                public_payload={"artifact_id": decision.artifact_id, "decision": decision.decision.value},
                consumers=(("coordinator", "v1", True),),
            )
            if delivery_claim is not None:
                self._ack_delivery_in_transaction(conn, *delivery_claim)
        return self.get_review_decision(decision.review_id, scope=scope)

    @staticmethod
    def _review_targets(
        decision: ReviewDecisionType,
    ) -> tuple[ArtifactReviewState | None, WorkItemStatus | None]:
        return {
            ReviewDecisionType.ACCEPT: (ArtifactReviewState.ACCEPTED, WorkItemStatus.ACCEPTED),
            ReviewDecisionType.REWORK: (ArtifactReviewState.REWORK_REQUESTED, WorkItemStatus.REWORK),
            ReviewDecisionType.ESCALATE: (ArtifactReviewState.ESCALATED, WorkItemStatus.WAITING_HUMAN),
            ReviewDecisionType.REJECT: (ArtifactReviewState.REJECTED, WorkItemStatus.REJECTED),
            ReviewDecisionType.ABSTAIN: (None, None),
        }[decision]

    def _aggregate_review_targets(
        self,
        conn: sqlite3.Connection,
        *,
        artifact: sqlite3.Row,
        decision: ReviewDecision,
    ) -> tuple[ArtifactReviewState | None, WorkItemStatus | None]:
        """Resolve the immutable policy against all decisions for one revision.

        Negative decisions are fail-closed and take effect immediately. An
        accept only takes effect after every required reviewer group has
        accepted the exact artifact revision under the bound policy snapshot.
        """

        immediate = {
            ReviewDecisionType.REWORK,
            ReviewDecisionType.ESCALATE,
            ReviewDecisionType.REJECT,
        }
        if decision.decision in immediate:
            return self._review_targets(decision.decision)
        if decision.decision == ReviewDecisionType.ABSTAIN:
            return (None, None)

        policy_row = conn.execute(
            """SELECT policy_json FROM agent_review_policy_snapshots
               WHERE policy_version=? AND policy_hash=?""",
            (artifact["review_policy_version"], artifact["review_policy_hash"]),
        ).fetchone()
        if policy_row is None:
            raise ReviewUnavailableError("review policy snapshot is unavailable")
        policy = json.loads(policy_row["policy_json"])
        required = {str(value) for value in policy.get("required_reviewers", ()) if str(value)}
        if not required:
            raise ReviewUnavailableError("review policy has no required reviewer groups")
        rows = conn.execute(
            """SELECT reviewer_id,decision FROM agent_review_decisions
               WHERE artifact_id=? AND artifact_version=? AND policy_version=? AND policy_hash=?""",
            (
                decision.artifact_id,
                decision.artifact_version,
                decision.policy_version,
                decision.policy_hash,
            ),
        ).fetchall()
        accepted = {row["reviewer_id"] for row in rows if row["decision"] == ReviewDecisionType.ACCEPT.value}
        if required.issubset(accepted):
            return (ArtifactReviewState.ACCEPTED, WorkItemStatus.ACCEPTED)
        return (None, None)

    def get_review_decision(self, review_id: str, *, scope: PrincipalScope) -> dict[str, Any]:
        with self.hitl._connect() as conn:
            row = conn.execute(
                """SELECT d.*,r.tenant_id,r.user_id FROM agent_review_decisions d
                   JOIN agent_runs r ON r.run_id=d.run_id WHERE d.review_id=?""",
                (review_id,),
            ).fetchone()
            if row is None:
                raise CoordinationNotFoundError("review decision not found")
            if not self._scope_allows(row, scope):
                raise CoordinationAuthorizationError("review is not visible to this principal")
        return self._dict(row) or {}

    def list_review_decisions(self, run_id: str, *, scope: PrincipalScope, limit: int = 1000) -> list[dict[str, Any]]:
        with self.hitl._connect() as conn:
            self._require_run(conn, run_id, scope)
            rows = conn.execute(
                "SELECT * FROM agent_review_decisions WHERE run_id=? ORDER BY created_at LIMIT ?",
                (run_id, min(max(limit, 1), 5000)),
            ).fetchall()
        return [self._dict(row) or {} for row in rows]

    def requeue_rework(
        self,
        work_item_id: str,
        *,
        scope: PrincipalScope,
        expected_version: int,
        actor_id: str,
        human_override: bool = False,
    ) -> dict[str, Any]:
        now = utc_now()
        with self.hitl.transaction() as conn:
            item = conn.execute("SELECT * FROM agent_work_items WHERE work_item_id=?", (work_item_id,)).fetchone()
            if item is None:
                raise CoordinationNotFoundError("work item not found")
            self._require_run(conn, item["run_id"], scope)
            if int(item["version"]) != expected_version:
                raise CoordinationVersionConflictError("stale work item version")
            validate_work_item_transition(item["status"], WorkItemStatus.READY)
            next_attempt = int(item["attempt"]) + 1
            if next_attempt >= int(item["max_attempts"]) and not human_override:
                raise InvalidCoordinationTransitionError("work item retry limit reached")
            conn.execute(
                """UPDATE agent_work_items SET status='ready',attempt=attempt+1,
                       max_attempts=CASE WHEN ? AND ? >= max_attempts THEN ? + 1 ELSE max_attempts END,
                       version=version+1,wait_reason=NULL,updated_at=?
                   WHERE work_item_id=? AND version=?""",
                (
                    int(human_override),
                    next_attempt,
                    next_attempt,
                    now,
                    work_item_id,
                    expected_version,
                ),
            )
            self._append_event(
                conn,
                run_id=item["run_id"],
                event_key=f"work-item:{work_item_id}:requeued:v{expected_version + 1}",
                event_type="work_item_requeued",
                actor_id=actor_id,
                aggregate_type="work_item",
                aggregate_id=work_item_id,
                aggregate_version=expected_version + 1,
                payload={"attempt": next_attempt, "human_override": human_override},
                public_payload={"work_item_id": work_item_id, "status": "ready"},
                consumers=(("specialist", "v1", True), ("coordinator", "v1", True)),
            )
        return self.get_work_item(work_item_id, scope=scope)

    def apply_progress_decision(
        self,
        run_id: str,
        *,
        scope: PrincipalScope,
        lease_epoch: int,
        coordinator_id: str,
        coordinator_version: str,
        policy_version: str,
        decision: ProgressDecision,
        delivery_claim: tuple[str, str, int, int, str] | None = None,
    ) -> dict[str, Any]:
        now = utc_now()
        with self.hitl.transaction() as conn:
            duplicate = conn.execute(
                "SELECT * FROM agent_progress_ledger WHERE run_id=? AND decision_key=?",
                (run_id, decision.decision_key),
            ).fetchone()
            if duplicate is not None:
                if delivery_claim is not None:
                    self._ack_delivery_in_transaction(conn, *delivery_claim)
                return self._dict(duplicate) or {}
            run = self._require_run(conn, run_id, scope)
            self._require_run_fence(run, expected_run_version=decision.expected_run_version, lease_epoch=lease_epoch)
            latest = conn.execute(
                "SELECT COALESCE(MAX(ledger_version),0) AS version FROM agent_progress_ledger WHERE run_id=?",
                (run_id,),
            ).fetchone()["version"]
            if int(latest) != decision.expected_ledger_version:
                raise CoordinationVersionConflictError("stale progress ledger version")
            goal = conn.execute(
                "SELECT MAX(goal_version) AS version FROM agent_run_goal_versions WHERE run_id=?",
                (run_id,),
            ).fetchone()["version"]
            progress_payload = to_dict(decision)
            ledger_version = int(latest) + 1
            conn.execute(
                """INSERT INTO agent_progress_ledger(
                       run_id,ledger_version,goal_version,trigger_event_seq,decision_key,coordinator_id,
                       coordinator_version,policy_version,progress_json,progress_hash,created_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    run_id,
                    ledger_version,
                    int(goal),
                    decision.trigger_event_seq,
                    decision.decision_key,
                    coordinator_id,
                    coordinator_version,
                    policy_version,
                    canonical_json(progress_payload),
                    canonical_hash(progress_payload),
                    now,
                ),
            )
            for item in decision.new_work_items:
                if item.run_id != run_id or item.goal_version != int(goal):
                    raise CoordinationVersionConflictError("progress decision contains stale work item")
                self._insert_work_item_in_transaction(conn, item, created_by=coordinator_id, now=now)
            for work_item_id in decision.cancel_work_item_ids:
                conn.execute(
                    """UPDATE agent_work_items SET status='cancelled',wait_reason='coordinator_replan',
                           owner_agent_id=NULL,owner_agent_version=NULL,lease_expires_at=NULL,
                           version=version+1,updated_at=?
                       WHERE work_item_id=? AND run_id=? AND status NOT IN ('accepted','rejected','failed','cancelled')""",
                    (now, work_item_id, run_id),
                )
            updated = conn.execute(
                "UPDATE agent_runs SET run_version=run_version+1,updated_at=? WHERE run_id=? AND run_version=? AND lease_epoch=?",
                (now, run_id, decision.expected_run_version, lease_epoch),
            )
            if updated.rowcount != 1:
                raise CoordinationVersionConflictError("progress decision lost run CAS")
            self._append_event(
                conn,
                run_id=run_id,
                event_key=f"progress:{decision.decision_key}",
                event_type="progress_assessed",
                actor_id=coordinator_id,
                aggregate_type="progress_ledger",
                aggregate_id=run_id,
                aggregate_version=ledger_version,
                payload={"goal_satisfied": decision.goal_satisfied, "next_action": decision.next_action},
                public_payload={"run_id": run_id, "ledger_version": ledger_version, "next_action": decision.next_action},
            )
            if delivery_claim is not None:
                self._ack_delivery_in_transaction(conn, *delivery_claim)
        return self.latest_progress(run_id, scope=scope)

    def _insert_work_item_in_transaction(
        self,
        conn: sqlite3.Connection,
        item: WorkItem,
        *,
        created_by: str,
        now: str,
    ) -> None:
        conn.execute(
            """INSERT INTO agent_work_items(
                   work_item_id,run_id,tenant_id,user_id,session_id,workspace_id,parent_work_item_id,
                   goal_version,creation_key,goal_json,acceptance_criteria_json,required_capabilities_json,
                   required_artifacts_json,required_evidence_refs_json,output_schema_ref,side_effect_class,budget_json,deadline_at,
                   status,wait_reason,priority,required,attempt,max_attempts,version,created_by,created_at,updated_at
               ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                item.work_item_id,
                item.run_id,
                item.tenant_id,
                item.user_id,
                item.session_id or None,
                item.workspace_id or None,
                item.parent_work_item_id,
                item.goal_version,
                item.creation_key,
                canonical_json({"goal": item.goal, "non_goals": list(item.non_goals)}),
                canonical_json(list(item.acceptance_criteria)),
                canonical_json(list(item.required_capabilities)),
                canonical_json([to_dict(value) for value in item.required_artifacts]),
                canonical_json(list(item.required_evidence_refs)),
                item.output_schema_ref or None,
                item.side_effect_class.value,
                canonical_json(dict(item.budget)),
                item.deadline_at,
                item.status.value,
                item.wait_reason or None,
                item.priority,
                1,
                item.attempt,
                item.max_attempts,
                item.version,
                created_by,
                now,
                now,
            ),
        )
        self._append_event(
            conn,
            run_id=item.run_id,
            event_key=f"work-item:{item.work_item_id}:created:v{item.version}",
            event_type="work_item_created",
            actor_id=created_by,
            aggregate_type="work_item",
            aggregate_id=item.work_item_id,
            aggregate_version=item.version,
            payload={"status": item.status.value, "goal_version": item.goal_version},
            public_payload={"work_item_id": item.work_item_id, "status": item.status.value},
            consumers=(("specialist", "v1", True),) if item.status == WorkItemStatus.READY else (),
        )

    def latest_progress(self, run_id: str, *, scope: PrincipalScope) -> dict[str, Any] | None:
        with self.hitl._connect() as conn:
            self._require_run(conn, run_id, scope)
            row = conn.execute(
                "SELECT * FROM agent_progress_ledger WHERE run_id=? ORDER BY ledger_version DESC LIMIT 1",
                (run_id,),
            ).fetchone()
        return self._dict(row)

    def finalize_run(
        self,
        run_id: str,
        *,
        scope: PrincipalScope,
        expected_run_version: int,
        lease_epoch: int,
        coordinator_id: str,
        final_artifact_ids: Sequence[str],
        result: Any,
    ) -> dict[str, Any]:
        selected = set(final_artifact_ids)
        now = utc_now()
        with self.hitl.transaction() as conn:
            run = self._require_run(conn, run_id, scope)
            self._require_run_fence(run, expected_run_version=expected_run_version, lease_epoch=lease_epoch)
            work_items = [self._dict(row) or {} for row in conn.execute("SELECT * FROM agent_work_items WHERE run_id=?", (run_id,)).fetchall()]
            artifacts = [self._dict(row) or {} for row in conn.execute("SELECT * FROM agent_artifact_revisions WHERE run_id=?", (run_id,)).fetchall()]
            if not selected:
                raise InvalidCoordinationTransitionError("finalization requires at least one artifact")
            for artifact in artifacts:
                artifact["selected_for_final"] = artifact["artifact_id"] in selected
            missing = selected - {item["artifact_id"] for item in artifacts}
            if missing:
                raise CoordinationNotFoundError("final artifacts not found: " + ",".join(sorted(missing)))
            required_dead_letters = conn.execute(
                """SELECT COUNT(*) AS count FROM agent_event_deliveries d JOIN agent_run_events e ON e.event_id=d.event_id
                   WHERE e.run_id=? AND d.required=1 AND d.status='dead_letter'""",
                (run_id,),
            ).fetchone()["count"]
            pending_gates = conn.execute(
                "SELECT COUNT(*) AS count FROM human_gates WHERE run_id=? AND status='pending'",
                (run_id,),
            ).fetchone()["count"]
            validate_completion_gate(
                work_items,
                artifacts,
                pending_recovery_gates=int(pending_gates),
                required_dead_letters=int(required_dead_letters),
            )
            for artifact in artifacts:
                current = ArtifactAdoptionState(artifact["adoption_state"])
                target = ArtifactAdoptionState.ADOPTED if artifact["artifact_id"] in selected else ArtifactAdoptionState.NOT_ADOPTED
                if current == target:
                    continue
                validate_adoption_transition(current, target)
                conn.execute(
                    """UPDATE agent_artifact_revisions SET adoption_state=?,selected_for_final=?,
                           version=version+1,updated_at=? WHERE artifact_id=? AND version=?""",
                    (target.value, int(target == ArtifactAdoptionState.ADOPTED), now, artifact["artifact_id"], artifact["version"]),
                )
                if target == ArtifactAdoptionState.ADOPTED:
                    self._append_event(
                        conn,
                        run_id=run_id,
                        event_key=f"artifact:{artifact['artifact_id']}:adopted",
                        event_type="artifact_adopted",
                        actor_id=coordinator_id,
                        aggregate_type="artifact_revision",
                        aggregate_id=artifact["artifact_id"],
                        aggregate_version=int(artifact["version"]) + 1,
                        payload={"artifact_version": artifact["artifact_version"]},
                        public_payload={"artifact_id": artifact["artifact_id"], "adoption_state": "adopted"},
                    )
            updated = conn.execute(
                """UPDATE agent_runs SET status='succeeded',run_version=run_version+1,result_json=?,
                       updated_at=?,completed_at=? WHERE run_id=? AND run_version=? AND lease_epoch=?
                   AND status='running'""",
                (canonical_json(result), now, now, run_id, expected_run_version, lease_epoch),
            )
            if updated.rowcount != 1:
                raise CoordinationVersionConflictError("run finalization lost CAS")
            self._append_event(
                conn,
                run_id=run_id,
                event_key=f"coordination:{run_id}:completed:v{expected_run_version + 1}",
                event_type="run_completed",
                actor_id=coordinator_id,
                aggregate_type="run",
                aggregate_id=run_id,
                aggregate_version=expected_run_version + 1,
                payload={"final_artifact_ids": sorted(selected)},
                public_payload={"run_id": run_id, "status": "succeeded", "final_artifact_ids": sorted(selected)},
                consumers=(("audit", "v1", True),),
            )
        return self.get_run(run_id, scope=scope)

    def cancel_run(
        self,
        run_id: str,
        *,
        scope: PrincipalScope,
        expected_run_version: int,
        actor_id: str,
        lease_epoch: int | None = None,
    ) -> dict[str, Any]:
        now = utc_now()
        with self.hitl.transaction() as conn:
            run = self._require_run(conn, run_id, scope)
            if int(run["run_version"]) != expected_run_version:
                raise CoordinationVersionConflictError("stale run_version")
            if lease_epoch is not None and int(run["lease_epoch"]) != lease_epoch:
                raise StaleLeaseError("stale run lease")
            conn.execute(
                """UPDATE agent_runs SET status='cancelling',run_version=run_version+1,updated_at=?
                   WHERE run_id=? AND run_version=?""",
                (now, run_id, expected_run_version),
            )
            conn.execute(
                """UPDATE agent_work_items SET status='cancelled',wait_reason='run_cancelled',
                       owner_agent_id=NULL,owner_agent_version=NULL,lease_expires_at=NULL,
                       version=version+1,updated_at=?
                   WHERE run_id=? AND status NOT IN ('accepted','rejected','failed','cancelled')""",
                (now, run_id),
            )
            unknown = conn.execute(
                "SELECT COUNT(*) AS count FROM tool_execution_ledger WHERE run_id=? AND status IN ('executing','unknown')",
                (run_id,),
            ).fetchone()["count"]
            if int(unknown) == 0:
                conn.execute(
                    """UPDATE agent_runs SET status='cancelled',run_version=run_version+1,updated_at=?,completed_at=?
                       WHERE run_id=? AND status='cancelling'""",
                    (now, now, run_id),
                )
                final_version = expected_run_version + 2
                final_status = "cancelled"
            else:
                final_version = expected_run_version + 1
                final_status = "cancelling"
            self._append_event(
                conn,
                run_id=run_id,
                event_key=f"coordination:{run_id}:{final_status}:v{final_version}",
                event_type=f"run_{final_status}",
                actor_id=actor_id,
                aggregate_type="run",
                aggregate_id=run_id,
                aggregate_version=final_version,
                payload={"unknown_side_effects": int(unknown)},
                public_payload={"run_id": run_id, "status": final_status},
                consumers=(("audit", "v1", True),),
            )
        return self.get_run(run_id, scope=scope)

    def claim_deliveries(
        self,
        *,
        consumer_group: str,
        worker_id: str,
        lease_seconds: int,
        run_id: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        expires = (now_dt + timedelta(seconds=lease_seconds)).isoformat()
        claimed: list[dict[str, Any]] = []
        with self.hitl.transaction() as conn:
            run_clause = " AND e.run_id=?" if run_id else ""
            params: list[Any] = [consumer_group, now, now]
            if run_id:
                params.append(run_id)
            params.append(min(max(limit, 1), 500))
            rows = conn.execute(
                f"""SELECT d.*,e.run_id,e.event_seq,e.event_type,e.payload_json,e.public_payload_json
                   FROM agent_event_deliveries d JOIN agent_run_events e ON e.event_id=d.event_id
                   WHERE d.consumer_group=? AND d.available_at<=?
                   AND (d.status='pending' OR (d.status='claimed' AND d.claim_expires_at<=?))
                   {run_clause}
                   ORDER BY e.created_at,e.event_seq LIMIT ?""",
                tuple(params),
            ).fetchall()
            for row in rows:
                updated = conn.execute(
                    """UPDATE agent_event_deliveries SET status='claimed',claimed_by=?,claim_epoch=claim_epoch+1,
                           claim_expires_at=?,version=version+1,updated_at=?
                       WHERE event_id=? AND consumer_group=? AND version=?""",
                    (worker_id, expires, now, row["event_id"], consumer_group, row["version"]),
                )
                if updated.rowcount != 1:
                    continue
                item = self._dict(row) or {}
                item.update(
                    {
                        "status": "claimed",
                        "claimed_by": worker_id,
                        "claim_epoch": int(row["claim_epoch"]) + 1,
                        "version": int(row["version"]) + 1,
                        "claim_expires_at": expires,
                        "payload": json.loads(row["payload_json"]),
                        "public_payload": json.loads(row["public_payload_json"]),
                    }
                )
                claimed.append(item)
        return claimed

    def ack_delivery(
        self,
        event_id: str,
        consumer_group: str,
        claim_epoch: int,
        version: int,
        worker_id: str,
    ) -> dict[str, Any]:
        with self.hitl.transaction() as conn:
            self._ack_delivery_in_transaction(
                conn,
                event_id,
                consumer_group,
                claim_epoch,
                version,
                worker_id=worker_id,
            )
        return self.get_delivery(event_id, consumer_group)

    def _ack_delivery_in_transaction(
        self,
        conn: sqlite3.Connection,
        event_id: str,
        consumer_group: str,
        claim_epoch: int,
        version: int,
        worker_id: str,
    ) -> None:
        now = utc_now()
        updated = conn.execute(
            """UPDATE agent_event_deliveries SET status='processed',processed_at=?,claim_expires_at=NULL,
                   version=version+1,updated_at=? WHERE event_id=? AND consumer_group=? AND claimed_by=?
                   AND claim_epoch=? AND version=? AND status='claimed' AND claim_expires_at>?""",
            (now, now, event_id, consumer_group, worker_id, claim_epoch, version, now),
        )
        if updated.rowcount != 1:
            raise StaleLeaseError("delivery ack lost its claim fence")

    def nack_delivery(
        self,
        event_id: str,
        consumer_group: str,
        claim_epoch: int,
        version: int,
        *,
        worker_id: str,
        error: str,
        max_retries: int,
        retry_delay_seconds: int = 1,
    ) -> dict[str, Any]:
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        with self.hitl.transaction() as conn:
            row = conn.execute(
                """SELECT * FROM agent_event_deliveries WHERE event_id=? AND consumer_group=?
                   AND claimed_by=? AND claim_epoch=? AND version=? AND status='claimed'""",
                (event_id, consumer_group, worker_id, claim_epoch, version),
            ).fetchone()
            if row is None or (row["claim_expires_at"] and row["claim_expires_at"] <= now):
                raise StaleLeaseError("delivery nack lost its claim fence")
            retries = int(row["retry_count"]) + 1
            dead = retries >= max_retries
            status = EventDeliveryStatus.DEAD_LETTER.value if dead else EventDeliveryStatus.PENDING.value
            available = (now_dt + timedelta(seconds=max(retry_delay_seconds, 0))).isoformat()
            conn.execute(
                """UPDATE agent_event_deliveries SET status=?,claimed_by=NULL,claim_expires_at=NULL,
                       retry_count=?,available_at=?,last_error=?,dead_letter_at=?,version=version+1,updated_at=?
                   WHERE event_id=? AND consumer_group=? AND version=?""",
                (status, retries, available, error[:4000], now if dead else None, now, event_id, consumer_group, version),
            )
            if dead and int(row["required"]):
                event = conn.execute("SELECT run_id,event_seq FROM agent_run_events WHERE event_id=?", (event_id,)).fetchone()
                self._append_event(
                    conn,
                    run_id=event["run_id"],
                    event_key=f"delivery:{event_id}:{consumer_group}:dead-letter",
                    event_type="coordination_delivery_dead_lettered",
                    actor_id=worker_id,
                    aggregate_type="event_delivery",
                    aggregate_id=f"{event_id}:{consumer_group}",
                    aggregate_version=version + 1,
                    payload={"consumer_group": consumer_group, "retry_count": retries, "error": error[:1000]},
                    public_payload={"consumer_group": consumer_group, "status": "dead_letter"},
                    consumers=(("coordinator", "v1", True),),
                )
        from agents.coordination.metrics import DEAD_LETTERS, EVENT_RETRIES

        EVENT_RETRIES.labels(event_type="delivery").inc()
        if dead:
            DEAD_LETTERS.labels(event_type="delivery").inc()
        return self.get_delivery(event_id, consumer_group)

    def get_delivery(self, event_id: str, consumer_group: str) -> dict[str, Any]:
        with self.hitl._connect() as conn:
            row = conn.execute(
                "SELECT * FROM agent_event_deliveries WHERE event_id=? AND consumer_group=?",
                (event_id, consumer_group),
            ).fetchone()
        result = self._dict(row)
        if result is None:
            raise CoordinationNotFoundError("event delivery not found")
        return result

    def replay_delivery(
        self,
        *,
        run_id: str,
        consumer_group: str,
        after_seq: int = 0,
        handler_version: str = "v1",
        required: bool = True,
    ) -> int:
        now = utc_now()
        with self.hitl.transaction() as conn:
            events = conn.execute(
                "SELECT event_id FROM agent_run_events WHERE run_id=? AND event_seq>? ORDER BY event_seq",
                (run_id, after_seq),
            ).fetchall()
            for event in events:
                conn.execute(
                    """INSERT INTO agent_event_deliveries(
                           event_id,consumer_group,handler_version,required,status,available_at,updated_at
                       ) VALUES(?,?,?,?,?,?,?)
                       ON CONFLICT(event_id,consumer_group) DO UPDATE SET
                           handler_version=excluded.handler_version,
                           required=excluded.required,
                           status='pending',
                           claimed_by=NULL,
                           claim_expires_at=NULL,
                           available_at=excluded.available_at,
                           processed_at=NULL,
                           last_error=NULL,
                           dead_letter_at=NULL,
                           version=agent_event_deliveries.version+1,
                           updated_at=excluded.updated_at
                       WHERE agent_event_deliveries.status='dead_letter'""",
                    (event["event_id"], consumer_group, handler_version, int(required), "pending", now, now),
                )
        return len(events)

    def list_events(self, run_id: str, *, scope: PrincipalScope, after_seq: int = 0) -> list[dict[str, Any]]:
        with self.hitl._connect() as conn:
            self._require_run(conn, run_id, scope)
            rows = conn.execute(
                "SELECT * FROM agent_run_events WHERE run_id=? AND event_seq>? ORDER BY event_seq",
                (run_id, max(after_seq, 0)),
            ).fetchall()
        return [self._dict(row) or {} for row in rows]

    def get_board_snapshot(self, run_id: str, *, scope: PrincipalScope) -> dict[str, Any]:
        run = self.get_run(run_id, scope=scope)
        goal = self.current_goal(run_id, scope=scope)
        work_items = self.list_work_items(run_id, scope=scope)
        artifacts = self.list_artifact_revisions(run_id, scope=scope)
        evidence = self.list_evidence(run_id, scope=scope)
        progress = self.latest_progress(run_id, scope=scope)
        with self.hitl._connect() as conn:
            reviews = [
                self._dict(row) or {}
                for row in conn.execute(
                    "SELECT * FROM agent_review_decisions WHERE run_id=? ORDER BY created_at", (run_id,)
                ).fetchall()
            ]
            event_cursor = conn.execute(
                "SELECT COALESCE(MAX(event_seq),0) AS seq FROM agent_run_events WHERE run_id=?", (run_id,)
            ).fetchone()["seq"]
        snapshot = {
            "run": run,
            "goal": goal,
            "progress": progress,
            "work_items": work_items,
            "artifacts": artifacts,
            "evidence": evidence,
            "reviews": reviews,
            "event_cursor": int(event_cursor),
        }
        snapshot["snapshot_hash"] = canonical_hash(snapshot)
        return snapshot
