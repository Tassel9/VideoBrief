"""Agent Workspace 隔离 (OA4-1, OA4-2, OA4-3)

每个 agent 有独立 workspace/ sessions/ auth/ artifacts/ 目录。
Windows 路径防护：拒绝 .. 穿越、跨盘符、symlink/junction 绕过。
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# agent_id 安全字符：只允许字母、数字、连字符、下划线
_AGENT_ID_PATTERN = re.compile(r"^[a-zA-Z0-9][-a-zA-Z0-9_]*$")

# Windows 盘符模式
_WIN_DRIVE_PATTERN = re.compile(r"^[a-zA-Z]:[/\\]")

# 拒绝的路径模式（写入操作）
_DENY_PATH_PATTERNS = [
    "C:\\Windows",
    "C:\\Program Files",
    "C:\\Program Files (x86)",
    "/etc/",
    "/sys/",
    "/proc/",
    "/dev/",
    "/root/",
    ".env",
    ".git/",
    "node_modules/",
    "__pycache__/",
    ".ssh/",
]

# 读操作允许的项目元数据路径（从 denylist 中豁免）
_READ_ALLOW_PATTERNS = {".gitignore", ".env.example", "README.md", "AGENTS.md"}


class WorkspaceError(Exception):
    """Workspace 相关错误。"""
    pass


class AgentWorkspace:
    """Agent 隔离工作空间。

    目录结构:
      data/agents/{agent_id}/
        workspace/     ← 文件工具默认写入位置
        sessions/      ← 会话历史
        auth/          ← 凭证配置
        artifacts/     ← 生成的产物
        config.json    ← agent 配置
    """

    def __init__(self, agent_id: str, base_dir: str):
        if not _AGENT_ID_PATTERN.match(agent_id):
            raise WorkspaceError(f"非法 agent_id: {agent_id}（只允许字母数字连字符下划线）")
        self.agent_id = agent_id
        self.base_dir = Path(base_dir).resolve()
        self.agent_dir = self.base_dir / agent_id
        self.workspace_dir = self.agent_dir / "workspace"
        self.sessions_dir = self.agent_dir / "sessions"
        self.auth_dir = self.agent_dir / "auth"
        self.artifacts_dir = self.agent_dir / "artifacts"
        self.config_path = self.agent_dir / "config.json"

    # ── 目录生命周期 ──────────────────────────────────────────────────────

    def ensure_dirs(self) -> None:
        """确保所有必要目录存在。"""
        for d in [
            self.agent_dir,
            self.workspace_dir,
            self.sessions_dir,
            self.auth_dir,
            self.artifacts_dir,
        ]:
            d.mkdir(parents=True, exist_ok=True)
        if not self.config_path.exists():
            self.save_config({
                "agent_id": self.agent_id,
                "created_at": str(Path.cwd()),
                "shared_readonly": [],
                "tool_allowlist": [],
            })

    def load_config(self) -> Dict[str, Any]:
        """加载 agent 配置。"""
        if self.config_path.exists():
            return json.loads(self.config_path.read_text(encoding="utf-8"))
        return {}

    def save_config(self, config: Dict[str, Any]) -> None:
        """保存 agent 配置。"""
        self.agent_dir.mkdir(parents=True, exist_ok=True)
        self.config_path.write_text(
            json.dumps(config, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    # ── 路径安全验证 ──────────────────────────────────────────────────────

    def validate_path(self, path: str) -> Path:
        """验证路径安全：禁止穿越、跨盘符、敏感路径。

        返回 resolved 后的安全路径。
        """
        original = path
        # 拒绝空路径
        if not path or not path.strip():
            raise WorkspaceError("路径为空")
        # 拒绝绝对跨盘符路径
        if os.path.isabs(path):
            # 在 Windows 上检查是否跨盘符
            if _WIN_DRIVE_PATTERN.match(path):
                drive = path[0].upper()
                ws_drive = str(self.workspace_dir)[0].upper()
                if drive != ws_drive:
                    raise WorkspaceError(f"拒绝跨盘符路径: {original}")
            # 拒绝系统绝对路径
            for deny in _DENY_PATH_PATTERNS:
                if deny.lower() in path.lower():
                    raise WorkspaceError(f"拒绝敏感路径: {original} (匹配 {deny})")
        # 相对路径：拼接后 resolve
        full = (self.workspace_dir / path).resolve()
        # 检查是否在 workspace 内
        try:
            full.relative_to(self.workspace_dir)
        except ValueError:
            raise WorkspaceError(f"路径穿越检测: {original} -> {full}")
        # 拒绝敏感路径模式
        full_str = str(full).replace("\\", "/")  # 统一为 / 便于匹配
        for deny in _DENY_PATH_PATTERNS:
            deny_norm = deny.replace("\\", "/")
            if deny_norm.lower() in full_str.lower():
                raise WorkspaceError(f"路径匹配拒绝列表: {full_str} (匹配 {deny})")
        # 检查 symlink / junction（Windows）
        if full.exists() and full.is_symlink():
            real = full.resolve()
            try:
                real.relative_to(self.workspace_dir)
            except ValueError:
                raise WorkspaceError(f"符号链接指向工作空间外: {full} -> {real}")
        return full

    def safe_open(self, path: str, mode: str = "r", encoding: str = "utf-8"):
        """安全打开工作空间内的文件。"""
        safe_path = self.validate_path(path)
        return open(str(safe_path), mode, encoding=encoding)

    def safe_write(self, path: str, content: str) -> Path:
        """安全写入工作空间内的文件。"""
        safe_path = self.validate_path(path)
        safe_path.parent.mkdir(parents=True, exist_ok=True)
        safe_path.write_text(content, encoding="utf-8")
        return safe_path

    def safe_read(self, path: str) -> str:
        """安全读取工作空间内的文件。"""
        safe_path = self.validate_path(path)
        return safe_path.read_text(encoding="utf-8")

    def safe_delete(self, path: str) -> None:
        """安全删除工作空间内的文件。"""
        safe_path = self.validate_path(path)
        if safe_path.is_file():
            safe_path.unlink()
        elif safe_path.is_dir():
            shutil.rmtree(str(safe_path))

    def safe_list(self, subdir: str = "") -> List[Path]:
        """列出工作空间内的文件。"""
        target = self.workspace_dir
        if subdir:
            target = self.validate_path(subdir)
        if not target.exists():
            return []
        return sorted(target.iterdir())

    # ── 只读共享 ──────────────────────────────────────────────────────────

    def share_readonly(self, source_path: str) -> None:
        """将外部文件/目录作为只读共享添加到 agent workspace。"""
        source = Path(source_path).resolve()
        if not source.exists():
            raise WorkspaceError(f"共享源不存在: {source_path}")
        config = self.load_config()
        shared = config.get("shared_readonly", [])
        if str(source) not in shared:
            shared.append(str(source))
        config["shared_readonly"] = shared
        self.save_config(config)

    def get_shared_readonly(self) -> List[Path]:
        """获取所有只读共享路径。"""
        config = self.load_config()
        return [Path(p) for p in config.get("shared_readonly", [])]


class WorkspaceManager:
    """管理所有 Agent Workspace 的生命周期。"""

    def __init__(self, base_dir: str):
        self.base_dir = Path(base_dir).resolve()
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self._workspaces: Dict[str, AgentWorkspace] = {}

    def get_or_create(self, agent_id: str) -> AgentWorkspace:
        """获取或创建 agent workspace。"""
        if agent_id not in self._workspaces:
            ws = AgentWorkspace(agent_id, str(self.base_dir))
            ws.ensure_dirs()
            self._workspaces[agent_id] = ws
            logger.info("Agent workspace 已创建 agent_id=%s dir=%s", agent_id, ws.agent_dir)
        return self._workspaces[agent_id]

    def get(self, agent_id: str) -> Optional[AgentWorkspace]:
        """获取已存在的 workspace（不创建）。"""
        return self._workspaces.get(agent_id)

    def list_agents(self) -> List[str]:
        """列出所有 agent。"""
        agents = []
        if self.base_dir.exists():
            for d in self.base_dir.iterdir():
                if d.is_dir() and _AGENT_ID_PATTERN.match(d.name):
                    agents.append(d.name)
        return sorted(agents)

    def delete_workspace(self, agent_id: str) -> None:
        """删除 agent workspace。"""
        ws = self._workspaces.pop(agent_id, None)
        if ws and ws.agent_dir.exists():
            shutil.rmtree(str(ws.agent_dir))
            logger.info("Agent workspace 已删除 agent_id=%s", agent_id)


def workspace_manager_from_env() -> WorkspaceManager:
    """从环境变量创建 WorkspaceManager。"""
    base_dir = os.getenv(
        "AGENT_WORKSPACE_DIR",
        os.path.join(os.getenv("DOCFLOW_DATA_DIR", "./data/docflow"), "agents"),
    )
    return WorkspaceManager(base_dir)
