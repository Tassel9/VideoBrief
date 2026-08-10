"""PreExecutionPipeline — 统一的工具执行前检查管道（R-STC01）

四层顺序（任一层拒绝即短路）：
  第1层 Guardrails  — 安全护栏（不可绕过）
  第2层 Policy      — 策略引擎（上下文条件评估 + 参数约束）
  第3层 Permission  — 审批检查（需要人工确认时）
  第4层 Middleware  — 类型化业务扩展（安全策略默认 fail-closed）

用法:
    pipeline = PreExecutionPipeline(
        tool_manager=tool_manager,
        approval_lifecycle=approval_lifecycle,
        permission_gate=permission_gate,
        middleware=middleware,
        audit_logger=audit_logger,
    )
    decision = await pipeline.evaluate(
        tool_name="write_document",
        params={"path": "report.md", "content": "..."},
        context=tool_context,
    )
    if not decision.allowed:
        return decision  # 短路，返回拒绝原因
    # 使用 decision.rewritten_params or params 继续执行
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, TYPE_CHECKING

from agents.guardrails import get_guardrails_for_tool
from mcp.tool_manifest import ToolManifest, manifest_for_tool
from mcp.structured_error import StructuredToolError, SuggestedAction  # R-TRE02

if TYPE_CHECKING:
    from agents.approval_lifecycle import ApprovalLifecycleManager
    from agents.harness.middleware import MiddlewarePipeline
    from agents.permission import PermissionGate
    from mcp.action_audit import ActionAuditLogger
    from mcp.tool_manager import MCPToolManager

logger = logging.getLogger(__name__)


@dataclass
class PreExecDecision:
    """统一的执行前检查决策"""
    allowed: bool
    reason: str = ""
    # 审批相关
    requires_approval: bool = False
    approval_id: str = ""
    approval_message: str = ""
    approval_status: str = ""       # "pending" | "approved" | "denied" | "expired"
    # 策略相关
    matched_rule: Optional[str] = None
    policy_decision: str = ""       # 审计用："auto" | "policy_passed" | "denied" | "pending_approval" | "approved" | "escalated"
    # 参数级约束结果
    rewritten_params: Optional[dict] = None
    # 调试：哪一层做的决定 + 详细 trace
    pipeline_layer: str = ""        # "guardrails" | "policy" | "permission" | "hooks"
    check_trace: List[str] = field(default_factory=list)
    # R-TRE02: 结构化错误信息
    structured_error: Optional["StructuredToolError"] = None
    # HITL shadow/enforce decision. It is informational in shadow mode.
    risk_snapshot: Optional[Dict[str, Any]] = None


def _effective_risk_action(manifest) -> str:
    """返回 'auto' | 'policy_check' | 'human_confirm' | 'human_escalate'

    Phase 1 简单实现：
      - requires_approval=True → human_confirm
      - risk_level=high/critical → human_confirm
      - risk_level=medium → policy_check
      - otherwise → auto
    
    Phase 3 将升级为从 ToolManifest.effective_action() 读取 RiskAction 枚举。
    """
    if getattr(manifest, 'requires_approval', False):
        return "human_confirm"
    risk = getattr(manifest, 'risk_level', 'low') or 'low'
    if risk in ('high', 'critical'):
        return "human_confirm"
    if risk == 'medium':
        return "policy_check"
    return "auto"


class PreExecutionPipeline:
    """统一的工具执行前检查管道"""

    def __init__(
        self,
        *,
        tool_manager: "MCPToolManager",
        approval_lifecycle: Optional["ApprovalLifecycleManager"] = None,
        permission_gate: Optional["PermissionGate"] = None,
        middleware: Optional["MiddlewarePipeline"] = None,
        audit_logger: Optional["ActionAuditLogger"] = None,
    ):
        self._tool_manager = tool_manager
        self._approval_lifecycle = approval_lifecycle
        self._permission_gate = permission_gate
        self._middleware = middleware
        self._audit_logger = audit_logger
        self._policy_engine: Any = None  # Phase 2 注入 PolicyEngine

    async def evaluate(
        self,
        tool_name: str,
        params: dict,
        context: dict,
    ) -> PreExecDecision:
        """执行四层检查，任一层拒绝即短路返回。"""
        trace: List[str] = []

        # ── 第1层：安全护栏（不可绕过） ──────────────────────
        for guardrail in get_guardrails_for_tool(tool_name):
            result = guardrail.check(params, context)
            if not result.allowed:
                trace.append(f"guardrail:{guardrail.name}=denied")
                decision = PreExecDecision(
                    allowed=False,
                    reason=f"护栏触发 [{guardrail.name}]: {result.reason}",
                    pipeline_layer="guardrails",
                    check_trace=trace,
                    policy_decision="denied",
                    structured_error=StructuredToolError.pre_exec(
                        error_type="policy_blocked",
                        error_code="GUARDRAIL_TRIGGERED",
                        suggested_action=SuggestedAction.ABORT,
                        detail=f"guardrail={guardrail.name} reason={result.reason}",
                    ),
                )
                self._audit_denial(decision, tool_name, params, context)
                return decision
            trace.append(f"guardrail:{guardrail.name}=passed")

        # ── 第2层：策略引擎 ──────────────────────────────────
        if self._policy_engine is not None:
            policy_decision = self._policy_engine.evaluate(
                tool_name, params, context,
            )
            trace.append(f"policy:{policy_decision.policy_decision}")
            if not policy_decision.allowed:
                decision = PreExecDecision(
                    allowed=False,
                    reason=policy_decision.reason,
                    pipeline_layer="policy",
                    check_trace=trace,
                    policy_decision="denied",
                    matched_rule=policy_decision.matched_rule,
                    structured_error=StructuredToolError.pre_exec(
                        error_type="policy_blocked",
                        error_code="POLICY_DENIED",
                        suggested_action=SuggestedAction.ABORT,
                        detail=policy_decision.reason,
                    ),
                )
                self._audit_denial(decision, tool_name, params, context)
                return decision
            if policy_decision.rewritten_params:
                params = policy_decision.rewritten_params
        else:
            # Phase 2 前：降级到现有的 is_tool_allowed() 检查
            if not self._tool_manager.is_tool_allowed(
                tool_name, context=context,
                agent_type=context.get("agent_type"),
            ):
                trace.append("policy:is_tool_allowed=denied")
                decision = PreExecDecision(
                    allowed=False,
                    reason="tool not allowed by manifest/tenant policy",
                    pipeline_layer="policy",
                    check_trace=trace,
                    policy_decision="denied",
                    structured_error=StructuredToolError.pre_exec(
                        error_type="policy_blocked",
                        error_code="POLICY_DENIED",
                        suggested_action=SuggestedAction.ABORT,
                        detail="tool not allowed by manifest/tenant policy",
                    ),
                )
                self._audit_denial(decision, tool_name, params, context)
                return decision
            trace.append("policy:is_tool_allowed=passed")

        # ── Phase 5 (R-GD06): 业务参数值域约束 ──────────────────
        param_constraint_result = self._evaluate_param_constraints(tool_name, params)
        if not param_constraint_result.allowed:
            trace.append(f"policy:param_constraint=denied")
            decision = PreExecDecision(
                allowed=False,
                reason=param_constraint_result.reason,
                pipeline_layer="policy",
                check_trace=trace,
                policy_decision="denied",
                structured_error=StructuredToolError.pre_exec(
                    error_type="policy_blocked",
                    error_code="PARAM_CONSTRAINT_VIOLATED",
                    suggested_action=SuggestedAction.ABORT,
                    detail=param_constraint_result.reason,
                ),
            )
            self._audit_denial(decision, tool_name, params, context)
            return decision
        trace.append("policy:param_constraint=passed")

        # ── 第3层：审批检查 ──────────────────────────────────
        # 获取 tool 对象以查询 manifest
        tool = self._tool_manager._tools.get(tool_name)
        manifest = manifest_for_tool(tool) if tool else ToolManifest(tool_name=tool_name)
        risk_action = _effective_risk_action(manifest)

        # Dynamic HITL risk is shadow-only by default and never weakens static
        # requires_approval/guardrail decisions. Invalid shadow policy must not
        # change legacy execution behaviour.
        risk_snapshot = None
        try:
            from agents.hitl.risk_engine import RiskEngine

            engine = getattr(self, "_hitl_risk_engine", None)
            if engine is None:
                engine = RiskEngine()
                self._hitl_risk_engine = engine
            evaluation = engine.evaluate(manifest, params, context)
            from agents.hitl.metrics import observe_risk

            observe_risk(evaluation.snapshot.mode, evaluation.snapshot.action.value)
            risk_snapshot = {
                "action": evaluation.snapshot.action.value,
                "score": evaluation.snapshot.score,
                "rule_id": evaluation.snapshot.rule_id,
                "policy_version": evaluation.snapshot.policy_version,
                "policy_hash": evaluation.snapshot.policy_hash,
                "breakdown": evaluation.snapshot.breakdown,
                "mode": evaluation.snapshot.mode,
                "reason_code": evaluation.snapshot.reason_code,
            }
            trace.append(f"hitl_risk:{evaluation.snapshot.action.value}:{evaluation.snapshot.mode}")
            if evaluation.should_interrupt and evaluation.snapshot.action.value == "deny":
                decision = PreExecDecision(
                    allowed=False,
                    reason="dynamic HITL risk policy denied the tool call",
                    pipeline_layer="policy",
                    check_trace=trace,
                    policy_decision="denied",
                    matched_rule=evaluation.snapshot.rule_id,
                    risk_snapshot=risk_snapshot,
                    structured_error=StructuredToolError.pre_exec(
                        error_type="policy_blocked",
                        error_code="HITL_RISK_DENIED",
                        suggested_action=SuggestedAction.ABORT,
                        detail=evaluation.snapshot.rule_id,
                    ),
                )
                self._audit_denial(decision, tool_name, params, context)
                return decision
            if evaluation.should_interrupt and evaluation.snapshot.action.value == "require_approval":
                risk_action = "human_confirm"
        except Exception as exc:
            logger.warning("hitl risk evaluation unavailable: %s", exc)

        if risk_action in ("human_confirm", "human_escalate"):
            approval_result = await self._check_approval(
                tool_name, params, context, manifest,
            )
            trace.append(f"permission:{approval_result.policy_decision}")
            if not approval_result.allowed:
                self._audit_denial(approval_result, tool_name, params, context)
            approval_result.risk_snapshot = risk_snapshot
            return approval_result

        # Phase 3 前降级：兼容现有的 _requires_runtime_approval 逻辑
        if tool is not None and self._tool_manager._requires_runtime_approval(
            tool, manifest, context,
        ):
            approval_result = await self._check_approval(
                tool_name, params, context, manifest,
            )
            trace.append(f"permission:{approval_result.policy_decision}")
            if not approval_result.allowed:
                self._audit_denial(approval_result, tool_name, params, context)
            approval_result.risk_snapshot = risk_snapshot
            return approval_result

        trace.append("permission:auto_passed")

        # ── 第4层：类型化业务 Middleware ───────────────────────
        if self._middleware is not None:
            from agents.harness.middleware import LifecycleEvent

            middleware_result = await self._middleware.dispatch(
                LifecycleEvent.PRE_TOOL,
                tool_name=tool_name,
                params=params,
                context=context,
            )
            if middleware_result is False or (
                hasattr(middleware_result, 'allowed') and not middleware_result.allowed
            ):
                trace.append("middleware:blocked")
                decision = PreExecDecision(
                    allowed=False,
                    reason=str(getattr(middleware_result, 'denied_reason', 'blocked by middleware')),
                    pipeline_layer="middleware",
                    check_trace=trace,
                    policy_decision="denied",
                    structured_error=StructuredToolError.pre_exec(
                        error_type="policy_blocked",
                        error_code="MIDDLEWARE_BLOCKED",
                        suggested_action=SuggestedAction.ABORT,
                        detail=str(getattr(middleware_result, 'denied_reason', 'blocked by middleware')),
                    ),
                )
                self._audit_denial(decision, tool_name, params, context)
                return decision
            trace.append("middleware:passed")

        return PreExecDecision(
            allowed=True,
            pipeline_layer="middleware",
            check_trace=trace,
            policy_decision="auto",
            rewritten_params=params,
            risk_snapshot=risk_snapshot,
        )

    async def _check_approval(
        self,
        tool_name: str,
        params: dict,
        context: dict,
        manifest: ToolManifest,
    ) -> PreExecDecision:
        """统一的审批检查，内部根据工具类别分派到不同审批管线。

        文件工具 → PermissionGate.check() → /permissions/* 存储
        MCP management/external → ApprovalLifecycleManager → /approvals/* 存储
        """
        from agents.harness.permission_middleware import FILE_PERMISSION_TOOLS

        ledger_id = str(context.get("hitl_ledger_id") or "")
        if ledger_id:
            try:
                from agents.hitl.runtime import get_hitl_service
                from agents.hitl.types import canonical_hash

                service = get_hitl_service(force=True)
                ledger = service.store.get_ledger(ledger_id) if service is not None else None
                if (
                    ledger
                    and ledger["status"] == "executing"
                    and ledger["run_id"] == context.get("run_id")
                    and ledger["execution_id"] == context.get("execution_id")
                    and ledger["tool_name"] == tool_name
                    and ledger["canonical_params_hash"] == canonical_hash(params)
                ):
                    return PreExecDecision(
                        allowed=True,
                        reason="exact durable approval grant consumed",
                        approval_status="approved",
                        pipeline_layer="permission",
                        policy_decision="approved",
                        rewritten_params=params,
                    )
                logger.error("HITL ledger binding mismatch for %s", ledger_id)
            except Exception:
                logger.exception("HITL ledger validation failed")
            return PreExecDecision(
                allowed=False,
                reason="invalid or stale HITL execution ledger",
                pipeline_layer="permission",
                policy_decision="denied",
            )

        # Only a durable side-effect ledger may authorize replay.  Boolean
        # approval flags and records from retired approval APIs fail closed.
        if context.get("approval_granted"):
            return PreExecDecision(
                allowed=False,
                reason="approval_granted is retired; a bound HITL ledger is required",
                pipeline_layer="permission",
                policy_decision="denied",
                structured_error=StructuredToolError.pre_exec(
                    error_type="approval_mismatch",
                    error_code="TOOL_APPROVAL_MISMATCH",
                    suggested_action=SuggestedAction.ABORT,
                    detail="missing hitl_ledger_id",
                ),
            )

        # File permission rules still provide deterministic path/policy denial,
        # but they no longer create a second pending-approval store.
        if self._permission_gate is not None and tool_name in FILE_PERMISSION_TOOLS:
            permission_level = str(context.get("permission_level") or "default")
            result = self._permission_gate.check(
                tool_name, params, permission_level=permission_level,
            )
            if not result.allowed:
                return PreExecDecision(
                    allowed=False,
                    reason=result.denied_reason,
                    pipeline_layer="permission",
                    policy_decision="denied",
                    matched_rule=result.matched_rule,
                    structured_error=StructuredToolError.pre_exec(
                        error_type="permission_denied",
                        error_code="TOOL_PERMISSION_DENIED",
                        suggested_action=SuggestedAction.ABORT,
                        detail=result.denied_reason,
                    ),
                )

        # The Agent loop creates the durable checkpoint and Human Gate, then
        # exits.  Missing unified HITL or run identity is a hard denial.
        try:
            from agents.hitl.runtime import hitl_enabled, unified_api_enabled

            if hitl_enabled() and unified_api_enabled() and context.get("run_id"):
                return PreExecDecision(
                    allowed=False,
                    reason=f"Tool {tool_name} requires durable human approval",
                    requires_approval=True,
                    approval_message=f"Review required before executing {tool_name}",
                    approval_status="pending",
                    pipeline_layer="permission",
                    policy_decision="pending_approval",
                    structured_error=StructuredToolError.pre_exec(
                        error_type="approval_pending",
                        error_code="TOOL_APPROVAL_PENDING",
                        suggested_action=SuggestedAction.ASK_USER,
                        detail="durable human gate will be created by the Agent loop",
                    ),
                )
        except Exception:
            logger.exception("durable HITL approval check failed closed")
            return PreExecDecision(
                allowed=False,
                reason="durable approval service unavailable",
                pipeline_layer="permission",
                policy_decision="denied",
            )
        return PreExecDecision(
            allowed=False,
            reason="Tool requires durable HITL with a bound run_id",
            pipeline_layer="permission",
            policy_decision="denied",
        )

    def _audit_denial(
        self,
        decision: PreExecDecision,
        tool_name: str,
        params: dict,
        context: dict,
    ) -> None:
        """记录拒绝审计事件（Phase 5 将替换为 record_full）。"""
        if self._audit_logger is None:
            return
        try:
            import json
            self._audit_logger.record(
                tool_name=tool_name,
                risk_level="",
                params={"blocked_reason": decision.reason},
                status="blocked",
                result_summary=json.dumps({
                    "policy_decision": decision.policy_decision,
                    "pipeline_layer": decision.pipeline_layer,
                    "check_trace": decision.check_trace,
                }, ensure_ascii=False),
            )
        except Exception:
            pass

    def _evaluate_param_constraints(self, tool_name: str, params: dict) -> PreExecDecision:
        """Phase 5 (R-GD06): 从 YAML 加载约束规则并逐一评估。"""
        import os
        from pathlib import Path

        try:
            import yaml
        except ImportError:
            return PreExecDecision(allowed=True)

        constraints_path = os.getenv(
            "PARAM_CONSTRAINTS_PATH",
            str(Path(__file__).resolve().parent.parent / "config" / "param_constraints.yaml"),
        )

        try:
            path = Path(constraints_path)
            if not path.exists():
                return PreExecDecision(allowed=True)

            with open(path, "r", encoding="utf-8") as f:
                config = yaml.safe_load(f)

            constraints = config.get("constraints", []) if config else []
            for rule in constraints:
                if rule.get("tool_name") != tool_name:
                    continue

                param_name = rule.get("param_name", "")
                constraint_type = rule.get("constraint_type", "")
                constraint_value = rule.get("constraint_value")
                error_message = rule.get("error_message", "参数违反约束")

                param_value = params.get(param_name)
                if param_value is None:
                    continue

                if constraint_type == "max_length":
                    if isinstance(param_value, str) and len(param_value) > int(constraint_value):
                        return PreExecDecision(
                            allowed=False,
                            reason=error_message,
                            pipeline_layer="policy",
                            policy_decision="denied",
                        )

                elif constraint_type == "max_value":
                    if isinstance(param_value, (int, float)) and param_value > constraint_value:
                        return PreExecDecision(
                            allowed=False,
                            reason=error_message,
                            pipeline_layer="policy",
                            policy_decision="denied",
                        )

                elif constraint_type == "enum":
                    allowed_values = constraint_value if isinstance(constraint_value, list) else []
                    if param_value not in allowed_values:
                        return PreExecDecision(
                            allowed=False,
                            reason=error_message,
                            pipeline_layer="policy",
                            policy_decision="denied",
                        )

                elif constraint_type == "pattern":
                    import re
                    if isinstance(param_value, str) and not re.match(str(constraint_value), param_value):
                        return PreExecDecision(
                            allowed=False,
                            reason=error_message,
                            pipeline_layer="policy",
                            policy_decision="denied",
                        )

            return PreExecDecision(allowed=True)

        except Exception as ex:
            logger.warning("Param constraints evaluation failed (fail-open): %s", ex)
            return PreExecDecision(allowed=True)
