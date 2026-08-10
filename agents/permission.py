"""权限管线（DG Phase 0 / R-DG02）

三道闸门权限系统：
1. 拒绝列表 — 硬编码禁止操作
2. 规则匹配 — 可配置条件触发审批
3. 用户审批 — 暂停等待确认

所有文件操作工具在执行前须通过权限检查。
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

DOCUMENT_READ_TOOLS = frozenset({"read_document", "list_documents"})
DOCUMENT_WRITE_TOOLS = frozenset({"write_document", "edit_document", "export_document"})

CODE_READ_TOOLS = frozenset({
    "list_files",
    "search_text",
    "read_file",
    "git_status",
    "git_diff",
    "todo_write",
    "read_tool_result",
    "read_compressed_content",
    "load_skill",
    "unload_skill",
})
CODE_WRITE_TOOLS = frozenset({
    "create_directory",
    "write_file",
    "replace_in_file",
    "apply_patch",
})
CODE_COMMAND_TOOLS = frozenset({"run_command", "run_tests"})

READONLY_ALLOWED_TOOLS = DOCUMENT_READ_TOOLS | CODE_READ_TOOLS
DEFAULT_APPROVAL_TOOLS = CODE_WRITE_TOOLS | CODE_COMMAND_TOOLS
ADMIN_APPROVAL_TOOLS = frozenset({"run_command"})


def _admin_requires_code_approval(tool_name: str, params: Dict[str, Any]) -> bool:
    if tool_name in ADMIN_APPROVAL_TOOLS:
        return True
    if tool_name == "run_tests" and params.get("command"):
        return True
    return False


@dataclass
class PermissionRule:
    """权限规则定义。"""
    tools: List[str]                          # 适用的工具名列表
    condition: Callable[[Dict[str, Any]], bool]  # 参数 → 是否需要审批
    message: str                              # 审批提示消息
    require_approval: bool = True             # 是否需要用户审批


@dataclass
class PermissionResult:
    """权限检查结果。"""
    allowed: bool
    denied_reason: str = ""
    requires_approval: bool = False
    approval_message: str = ""
    matched_rule: Optional[str] = None
    approval_id: str = ""
    approval_status: str = ""


@dataclass
class PendingApproval:
    """可恢复的审批记录。"""
    approval_id: str
    tool_name: str
    params: Dict[str, Any]
    context: Dict[str, Any]
    request_id: str = ""
    user_id: str = ""
    tenant_id: str = "default"
    conv_id: str = ""
    approval_message: str = ""
    matched_rule: Optional[str] = None
    status: str = "pending"
    denied_reason: str = ""
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    expires_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "approval_id": self.approval_id,
            "tool_name": self.tool_name,
            "params": self.params,
            "context": self.context,
            "request_id": self.request_id,
            "user_id": self.user_id,
            "tenant_id": self.tenant_id,
            "conv_id": self.conv_id,
            "approval_message": self.approval_message,
            "matched_rule": self.matched_rule,
            "status": self.status,
            "denied_reason": self.denied_reason,
            "created_at": self.created_at.isoformat(),
            "expires_at": self.expires_at.isoformat(),
        }


# 预置拒绝列表
_DENY_PATTERNS = [
    # 系统路径
    "/etc/", "/sys/", "/proc/", "/dev/",
    "C:\\Windows\\", "C:\\Program Files\\", "C:\\Program Files (x86)\\",
    # 敏感路径
    "/root/", "/home/*/.ssh/", "C:\\Users\\*\\.ssh\\",
    # 项目内部敏感文件
    ".env", ".git/", "node_modules/", "__pycache__/",
]


def _is_denied_path(filepath: str) -> Optional[str]:
    """检查路径是否命中拒绝列表。"""
    import fnmatch

    normalized = str(Path(filepath).resolve())
    for pattern in _DENY_PATTERNS:
        if fnmatch.fnmatch(normalized, f"*{pattern}*") or pattern in normalized:
            return f"禁止访问路径: {pattern}"
    return None


def _is_relative_to(child: Path, parent: Path) -> bool:
    """Return True when child is contained by parent after path resolution."""
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


class PermissionGate:
    """三道闸门权限门。

    用法:
        gate = PermissionGate("./output")
        result = gate.check("write_document", {"path": "report.md", "content": "..."})
        if result.requires_approval:
            # 推送审批请求给用户
            request_id = gate.request_approval(result)
        elif not result.allowed:
            raise PermissionError(result.denied_reason)
    """

    def __init__(self, output_dir: Optional[str] = None):
        self._output_dir = Path(output_dir or os.getenv("DOCFLOW_OUTPUT_DIR", "./output")).resolve()
        self._rules: List[PermissionRule] = self._default_rules()
        self._pending_approvals: Dict[str, PendingApproval] = {}
        self._approval_timeout_s = int(os.getenv("PERMISSION_APPROVAL_TIMEOUT_SECONDS", "900"))

    # ── 闸门 1：拒绝列表 ──────────────────────────────────────────────

    def _check_deny_list(self, tool_name: str, params: Dict[str, Any]) -> Optional[str]:
        """检查硬编码禁止操作。"""
        if "output_dir" in params and params.get("output_dir") not in (None, ""):
            return "禁止通过公开工具参数覆盖输出目录"

        # 删除操作只能在输出目录内
        if tool_name in ("write_document", "edit_document"):
            path = params.get("path", "")
            deny_reason = _is_denied_path(path)
            if deny_reason:
                return deny_reason

        # 禁止删除输出目录外的文件
        if tool_name == "delete_document":
            # 暂不实现 delete，如未来添加则在此拦截
            return "删除操作暂不支持"

        return None

    # ── 闸门 2：规则匹配 ──────────────────────────────────────────────

    def _check_rules(self, tool_name: str, params: Dict[str, Any]) -> Optional[PermissionRule]:
        """匹配可配置权限规则。"""
        for rule in self._rules:
            if tool_name not in rule.tools:
                continue
            try:
                if rule.condition(params):
                    return rule
            except Exception as e:
                logger.warning(f"权限规则检查异常: {e}")
        return None

    # ── 闸门 3：用户审批 ──────────────────────────────────────────────

    def request_approval(
        self,
        result: PermissionResult,
        *,
        tool_name: str = "",
        params: Optional[Dict[str, Any]] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> str:
        """发起用户审批请求，返回 request_id。"""
        import uuid
        approval_id = str(uuid.uuid4())[:8]
        safe_context = dict(context or {})
        now = datetime.now(timezone.utc)
        approval = PendingApproval(
            approval_id=approval_id,
            tool_name=tool_name,
            params=dict(params or {}),
            context=safe_context,
            request_id=str(safe_context.get("request_id", "")),
            user_id=str(safe_context.get("user_id", "")),
            tenant_id=str(safe_context.get("tenant_id", "default") or "default"),
            conv_id=str(safe_context.get("conv_id", "")),
            approval_message=result.approval_message,
            matched_rule=result.matched_rule,
            created_at=now,
            expires_at=now + timedelta(seconds=self._approval_timeout_s),
        )
        self._pending_approvals[approval_id] = approval
        logger.info("权限审批请求: %s — %s", approval_id, result.approval_message)
        return approval_id

    def approve(self, approval_id: str) -> Optional[PendingApproval]:
        """批准权限请求，返回原审批记录供调用方重放工具动作。"""
        approval = self._pending_approvals.pop(approval_id, None)
        if approval is None:
            return None
        if self._is_expired(approval):
            approval.status = "expired"
            approval.denied_reason = "审批已超时"
            logger.info("权限审批已过期: %s", approval_id)
            return approval
        approval.status = "approved"
        logger.info("权限审批已批准: %s", approval_id)
        return approval

    def approve_for(
        self,
        approval_id: str,
        *,
        user_id: str,
        tenant_id: str = "default",
        is_admin: bool = False,
    ) -> Optional[PendingApproval]:
        """批准当前 principal 可见的权限请求。"""
        approval = self._pending_approvals.get(approval_id)
        if approval is None or not self._can_access(approval, user_id=user_id, tenant_id=tenant_id, is_admin=is_admin):
            return None
        return self.approve(approval_id)

    def deny(self, approval_id: str, reason: str = "") -> Optional[PendingApproval]:
        """拒绝权限请求。"""
        approval = self._pending_approvals.pop(approval_id, None)
        if approval is None:
            return None
        approval.status = "denied"
        approval.denied_reason = reason or "用户拒绝"
        logger.info("权限审批已拒绝: %s", approval_id)
        return approval

    def deny_for(
        self,
        approval_id: str,
        *,
        user_id: str,
        tenant_id: str = "default",
        is_admin: bool = False,
        reason: str = "",
    ) -> Optional[PendingApproval]:
        """拒绝当前 principal 可见的权限请求。"""
        approval = self._pending_approvals.get(approval_id)
        if approval is None or not self._can_access(approval, user_id=user_id, tenant_id=tenant_id, is_admin=is_admin):
            return None
        return self.deny(approval_id, reason=reason)

    def pending(self) -> List[PendingApproval]:
        """返回未过期 pending 审批；过期项按 PERMISSION_APPROVAL_TIMEOUT_POLICY 处理。

        环境变量 PERMISSION_APPROVAL_TIMEOUT_POLICY:
          - "deny"（默认）：超时自动拒绝
          - "approve"：超时自动批准（仅建议开发环境使用）
        """
        now = datetime.now(timezone.utc)
        timeout_policy = os.getenv("PERMISSION_APPROVAL_TIMEOUT_POLICY", "deny").lower()
        expired = [
            approval_id for approval_id, approval in self._pending_approvals.items()
            if approval.expires_at <= now
        ]
        for approval_id in expired:
            approval = self._pending_approvals.pop(approval_id)
            if timeout_policy == "approve":
                approval.status = "approved"
                logger.info("审批超时自动批准: %s", approval_id)
            else:
                approval.status = "expired"
                approval.denied_reason = "审批已超时"
                logger.info("权限审批超时自动拒绝: %s", approval_id)
        return list(self._pending_approvals.values())

    def pending_for(
        self,
        *,
        user_id: str,
        tenant_id: str = "default",
        is_admin: bool = False,
    ) -> List[PendingApproval]:
        """返回当前 principal 有权查看的 pending 审批。"""
        return [
            approval
            for approval in self.pending()
            if self._can_access(approval, user_id=user_id, tenant_id=tenant_id, is_admin=is_admin)
        ]

    @property
    def pending_count(self) -> int:
        return len(self.pending())

    # ── 主检查方法 ────────────────────────────────────────────────────

    def check(
        self,
        tool_name: str,
        params: Dict[str, Any],
        *,
        permission_level: str = "default",
    ) -> PermissionResult:
        """执行三道闸门权限检查。

        Returns:
            PermissionResult: allowed=False 表示被拒绝；
                             requires_approval=True 表示需要用户审批；
                             allowed=True 且 requires_approval=False 表示直接放行。
        """
        level = (permission_level or "default").lower()

        # 闸门 1：拒绝列表
        deny_reason = self._check_deny_list(tool_name, params)
        if deny_reason:
            return PermissionResult(allowed=False, denied_reason=deny_reason)

        if level == "readonly" and tool_name not in READONLY_ALLOWED_TOOLS:
            return PermissionResult(
                allowed=False,
                denied_reason="Readonly permission only allows repository and document read/analyze tools.",
            )

        if level == "admin":
            skip_cmd_approval = os.getenv("PERMISSION_ADMIN_SKIP_COMMAND_APPROVAL", "").lower() in ("1", "true", "yes")
            if not skip_cmd_approval and _admin_requires_code_approval(tool_name, params):
                return PermissionResult(
                    allowed=True,
                    requires_approval=True,
                    approval_message="需要审批后才能执行此操作。",
                    matched_rule="admin_approval",
                )
            return PermissionResult(allowed=True)

        if tool_name in DEFAULT_APPROVAL_TOOLS:
            return PermissionResult(
                allowed=True,
                requires_approval=True,
                approval_message="需要审批后才能修改文件。",
                matched_rule=f"default_write_approval",
            )

        # 闸门 2：规则匹配
        matched = self._check_rules(tool_name, params)
        if matched and matched.require_approval:
            return PermissionResult(
                allowed=True,
                requires_approval=True,
                approval_message=matched.message,
                matched_rule=str(matched),
            )

        # 闸门 3：通过（无需审批）
        return PermissionResult(allowed=True)

    @staticmethod
    def _is_expired(approval: PendingApproval) -> bool:
        return approval.expires_at <= datetime.now(timezone.utc)

    @staticmethod
    def _can_access(
        approval: PendingApproval,
        *,
        user_id: str,
        tenant_id: str = "default",
        is_admin: bool = False,
    ) -> bool:
        if is_admin:
            return True
        if approval.user_id and approval.user_id != user_id:
            return False
        if approval.tenant_id and approval.tenant_id != tenant_id:
            return False
        return bool(approval.user_id or approval.tenant_id)

    # ── 默认规则 ──────────────────────────────────────────────────────

    def _default_rules(self) -> List[PermissionRule]:
        """默认权限规则集。"""
        def _outside_output(params: Dict[str, Any]) -> bool:
            path = params.get("path", "")
            resolved = (self._output_dir / path).resolve()
            return not _is_relative_to(resolved, self._output_dir)

        def _overwrite_existing(params: Dict[str, Any]) -> bool:
            path = params.get("path", "")
            target = self._output_dir / path
            # 追加模式不覆盖已有文件，无需审批
            if params.get("mode", "") == "append":
                return False
            # 覆盖模式是用户主动行为（文档生成等），默认允许
            if params.get("mode", "") in ("overwrite", ""):
                return False
            return target.exists()

        def _large_file(params: Dict[str, Any]) -> bool:
            content = params.get("content", "")
            max_size = int(os.getenv("DOCFLOW_MAX_WRITE_BYTES", "524288"))  # 512KB
            return len(content.encode("utf-8")) > max_size

        return [
            PermissionRule(
                tools=["write_document", "edit_document", "export_document"],
                condition=_outside_output,
                message="尝试写入输出目录外的文件，需要审批",
                require_approval=True,
            ),
            PermissionRule(
                tools=["write_document"],
                condition=_overwrite_existing,
                message="文件已存在，使用 mode='append' 追加内容，或更换文件名",
                require_approval=True,
            ),
            PermissionRule(
                tools=["write_document"],
                condition=_large_file,
                message="文档大小超出限制",
                require_approval=True,
            ),
        ]
