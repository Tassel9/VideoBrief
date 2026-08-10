from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class MCPToolPolicy:
    read_write: str = "write"
    risk_level: str = "medium"
    requires_approval: bool = True


@dataclass(frozen=True)
class MCPServerConfig:
    name: str
    enabled: bool = True
    auto_connect: bool = False
    transport: str = "stdio"
    command: str = ""
    args: List[str] = field(default_factory=list)
    env: List[str] = field(default_factory=list)
    allowed_agents: List[str] = field(default_factory=lambda: ["general", "technical", "review"])
    trusted: bool = False
    tool_policy: Dict[str, MCPToolPolicy] = field(default_factory=dict)
    endpoint: str = ""
    headers_env: Dict[str, str] = field(default_factory=dict)
    raw: Dict[str, Any] = field(default_factory=dict)
    server_type: str = ""  # R-HSR05: database / "" — 用于 data_source 路由筛选

    def env_values(self) -> Dict[str, str]:
        return {name: os.environ[name] for name in self.env if name in os.environ}

    def header_values(self) -> Dict[str, str]:
        return {
            header: os.environ[env_name]
            for header, env_name in self.headers_env.items()
            if env_name in os.environ
        }

    def public_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "enabled": self.enabled,
            "auto_connect": self.auto_connect,
            "transport": self.transport,
            "command": self.command,
            "args": list(self.args),
            "env": list(self.env),
            "endpoint": self.endpoint,
            "allowed_agents": list(self.allowed_agents),
            "trusted": self.trusted,
            "tool_policy": {
                name: {
                    "read_write": policy.read_write,
                    "risk_level": policy.risk_level,
                    "requires_approval": policy.requires_approval,
                }
                for name, policy in self.tool_policy.items()
            },
        }


class MCPServerRegistry:
    """Registry-backed MCP server configuration.

    The registry intentionally stores only environment variable names, never
    secret values. Missing files are treated as an empty registry so the app can
    start with MCP disabled.
    """

    def __init__(self, path: Optional[str] = None):
        from core.env_profile import get_env_profile
        profile = get_env_profile()
        default_path = path or os.getenv("MCP_SERVER_REGISTRY", "config/mcp_servers.json")
        # 按 profile 路由：mcp_servers.{env}.json 优先，不存在则回退
        self.path = profile.resolve_config_path(default_path)
        self._servers: Dict[str, MCPServerConfig] = {}
        # 存储 profile 引用，供 production 安全加固使用
        self._profile = profile

    @classmethod
    def from_env(cls) -> "MCPServerRegistry":
        registry = cls()
        registry.reload()
        return registry

    def reload(self) -> Dict[str, MCPServerConfig]:
        if not self.path.exists():
            logger.info("MCP server registry not found: %s", self.path)
            self._servers = {}
            return self._servers

        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("MCP server registry parse failed: %s", exc)
            self._servers = {}
            return self._servers

        servers_raw = payload.get("servers", {})
        if not isinstance(servers_raw, dict):
            logger.warning("MCP server registry ignored: 'servers' must be an object")
            self._servers = {}
            return self._servers

        servers: Dict[str, MCPServerConfig] = {}
        for name, data in servers_raw.items():
            if not isinstance(name, str) or not name:
                logger.warning("MCP server registry skipped invalid server key: %r", name)
                continue
            if not isinstance(data, dict):
                logger.warning("MCP server registry skipped %s: config must be object", name)
                continue
            try:
                servers[name] = self._parse_server(name, data)
            except Exception as exc:
                logger.warning("MCP server registry skipped %s: %s", name, exc)
        self._servers = servers
        logger.info("MCP server registry loaded: %d servers", len(servers))
        return self._servers

    def _parse_server(self, name: str, data: Dict[str, Any]) -> MCPServerConfig:
        transport = str(data.get("transport") or "stdio")
        if transport not in {"stdio", "streamable_http", "legacy_sse"}:
            raise ValueError(f"unsupported transport: {transport}")

        tool_policy: Dict[str, MCPToolPolicy] = {}
        raw_policy = data.get("tool_policy") or {}
        if isinstance(raw_policy, dict):
            for tool_name, policy in raw_policy.items():
                if not isinstance(tool_name, str) or not isinstance(policy, dict):
                    continue
                read_write = str(policy.get("read_write") or "write")
                if read_write not in {"read", "write"}:
                    read_write = "write"
                risk_level = str(policy.get("risk_level") or "medium")
                if risk_level not in {"low", "medium", "high", "unknown"}:
                    risk_level = "medium"
                tool_policy[tool_name] = MCPToolPolicy(
                    read_write=read_write,
                    risk_level=risk_level,
                    requires_approval=bool(policy.get("requires_approval", True)),
                )

        return MCPServerConfig(
            name=name,
            enabled=bool(data.get("enabled", True)),
            auto_connect=bool(data.get("auto_connect", False)),
            transport=transport,
            command=str(data.get("command") or ""),
            args=[str(item) for item in data.get("args") or []],
            env=[str(item) for item in data.get("env") or []],
            allowed_agents=[str(item) for item in data.get("allowed_agents") or ["general", "technical", "review"]],
            trusted=bool(data.get("trusted", False)),
            tool_policy=tool_policy,
            endpoint=str(data.get("endpoint") or ""),
            headers_env={str(k): str(v) for k, v in (data.get("headers_env") or {}).items()},
            raw=dict(data),
        )

    def get(self, name: str) -> Optional[MCPServerConfig]:
        return self._servers.get(name)

    def list(self) -> List[MCPServerConfig]:
        return list(self._servers.values())

    def public_list(self) -> List[Dict[str, Any]]:
        return [server.public_dict() for server in self.list()]

    def add_server(self, config: MCPServerConfig) -> None:
        """添加或覆盖一个 MCP 服务器配置，并持久化到文件。"""
        if not config.name or not isinstance(config.name, str):
            raise ValueError("server name is required")
        self._servers[config.name] = config
        self._save()

    def remove_server(self, name: str) -> bool:
        """删除一个 MCP 服务器配置，并持久化到文件。返回是否成功删除。"""
        if name not in self._servers:
            return False
        del self._servers[name]
        self._save()
        return True

    def update_server(self, name: str, updates: Dict[str, Any]) -> Optional[MCPServerConfig]:
        """更新一个 MCP 服务器配置的部分字段，并持久化到文件。"""
        existing = self._servers.get(name)
        if existing is None:
            return None
        merged_data = existing.raw.copy()
        merged_data.update(updates)
        merged_data["name"] = name
        try:
            new_config = self._parse_server(name, merged_data)
        except Exception as exc:
            raise ValueError(f"invalid server config: {exc}") from exc
        self._servers[name] = new_config
        self._save()
        return new_config

    def _save(self) -> None:
        """将当前服务器列表序列化回 JSON 文件。"""
        servers_data = {
            name: {
                "enabled": cfg.enabled,
                "auto_connect": cfg.auto_connect,
                "transport": cfg.transport,
                "command": cfg.command,
                "args": cfg.args,
                "env": cfg.env,
                "allowed_agents": cfg.allowed_agents,
                "trusted": cfg.trusted,
                "tool_policy": {
                    tool_name: {
                        "read_write": policy.read_write,
                        "risk_level": policy.risk_level,
                        "requires_approval": policy.requires_approval,
                    }
                    for tool_name, policy in cfg.tool_policy.items()
                },
                "endpoint": cfg.endpoint,
                "headers_env": cfg.headers_env,
            }
            for name, cfg in self._servers.items()
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps({"servers": servers_data}, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        logger.info("MCP server registry saved: %d servers to %s", len(servers_data), self.path)
