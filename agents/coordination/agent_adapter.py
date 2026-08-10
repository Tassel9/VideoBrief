"""Adapters from existing DocFlow agents to the Specialist contract."""

from __future__ import annotations

from typing import Any

from agents.base import Request
from agents.coordination.types import ArtifactDraft, WorkPacket


class BaseAgentSpecialistAdapter:
    """Execute an existing BaseAgent with a deliberately minimal context."""

    def __init__(
        self,
        agent: Any,
        *,
        agent_id: str,
        agent_version: str,
        capabilities: set[str],
        artifact_type: str,
    ):
        self.agent = agent
        self.agent_id = agent_id
        self.agent_version = agent_version
        self.capabilities = frozenset(capabilities)
        self.artifact_type = artifact_type

    async def execute(self, packet: WorkPacket) -> ArtifactDraft:
        context_parts = []
        for artifact in packet.artifacts:
            content = packet.artifact_contents.get(artifact.artifact_id)
            context_parts.append(
                f"Authorized artifact {artifact.artifact_id} v{artifact.artifact_version}: {content}"
            )
        for evidence in packet.evidence:
            context_parts.append(
                f"Authorized evidence {evidence.evidence_id}: {evidence.source_ref} {dict(evidence.locator)}"
            )
        req = Request(
            message=packet.work_item.goal,
            user_id=packet.scope.user_id,
            conv_id=packet.scope.session_id or packet.work_item.run_id,
            context="\n".join(context_parts),
            history=None,
            request_id=packet.work_item.work_item_id,
            tenant_id=packet.scope.tenant_id,
            permission_level=str(packet.permission_snapshot.get("level", "default")),
            disable_agent_tools=not bool(packet.allowed_tools),
            allowed_tool_names=list(packet.allowed_tools),
        )
        response = await self.agent.handle(req)
        if not response.success:
            raise RuntimeError(response.error or "specialist execution failed")
        return ArtifactDraft(
            artifact_type=(
                "synthesis"
                if "synthesis" in packet.work_item.required_capabilities
                else self.artifact_type
            ),
            media_type="text/markdown",
            content=response.content,
            evidence_refs=tuple(item.evidence_id for item in packet.evidence),
            provenance={
                "agent_id": self.agent_id,
                "agent_version": self.agent_version,
                "work_item_id": packet.work_item.work_item_id,
                "goal_version": packet.work_item.goal_version,
            },
            inference_only=not packet.evidence,
        )
