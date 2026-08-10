# agents/prompt_experiment.py — Prompt A/B 实验管理器
"""Phase 3: PromptExperimentManager — 实验配置加载、稳定 hash 分流、版本选择。

职责：读取 config/prompt_experiments.yaml，按 user_id 稳定 hash 分配 variant。
不直接读取 prompt 模板正文，模板解析由 PromptRegistry 负责。
"""
from __future__ import annotations

import hashlib
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

try:
    import yaml
    _HAS_YAML = True
except ImportError:
    _HAS_YAML = False


@dataclass
class PromptAssignment:
    """单次请求的 prompt 版本分配结果。"""
    experiment_id: Optional[str] = None
    agent: str = ""
    variant: str = "control"
    prompt_version: str = ""
    bucket: Optional[int] = None
    reason: str = "default"


@dataclass
class ExperimentConfig:
    """单个实验的配置。"""
    experiment_id: str = ""
    status: str = "draft"  # draft/running/paused/stopped/promoted
    agent: str = ""
    control_version: str = ""
    treatment_version: str = ""
    traffic: Dict[str, int] = field(default_factory=lambda: {"control": 90, "treatment": 10})
    unit: str = "user_id"
    start_at: str = ""
    min_samples_per_variant: int = 1000
    primary_metric: str = ""
    guardrail_metrics: List[str] = field(default_factory=list)

    def is_active(self) -> bool:
        return self.status == "running"


class PromptExperimentManager:
    """Prompt A/B 实验管理器。

    从 config/prompt_experiments.yaml 加载实验配置，
    按 stable hash 分配 variant，支持强制指定 variant 用于测试。
    """

    def __init__(
        self,
        config_path: str = "config/prompt_experiments.yaml",
        *,
        enabled: Optional[bool] = None,
    ):
        self._config_path = Path(config_path)
        self._experiments: Dict[str, ExperimentConfig] = {}
        self._enabled = (
            os.getenv("PROMPT_EXPERIMENT_ENABLED", "0").strip().lower() in ("1", "true", "yes")
            if enabled is None
            else enabled
        )
        if _HAS_YAML and self._config_path.exists():
            self._load()

    @property
    def enabled(self) -> bool:
        return self._enabled

    def _load(self) -> None:
        try:
            with open(self._config_path, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
            experiments_raw = data.get("experiments") or {}
            for exp_id, cfg in experiments_raw.items():
                exp = ExperimentConfig(
                    experiment_id=exp_id,
                    status=cfg.get("status", "draft"),
                    agent=cfg.get("agent", ""),
                    control_version=cfg.get("control_version", ""),
                    treatment_version=cfg.get("treatment_version", ""),
                    traffic={
                        "control": int(cfg.get("traffic", {}).get("control", 90)),
                        "treatment": int(cfg.get("traffic", {}).get("treatment", 10)),
                    },
                    unit=cfg.get("unit", "user_id"),
                    start_at=cfg.get("start_at", ""),
                    min_samples_per_variant=int(cfg.get("min_samples_per_variant", 1000)),
                    primary_metric=cfg.get("primary_metric", ""),
                    guardrail_metrics=cfg.get("guardrail_metrics", []),
                )
                self._experiments[exp_id] = exp
                logger.info("PromptExperiment: 加载实验 %s agent=%s status=%s", exp_id, exp.agent, exp.status)
        except Exception as ex:
            logger.warning("PromptExperimentManager: 加载配置失败: %s", ex)

    def get_experiment(self, agent: str) -> Optional[ExperimentConfig]:
        """获取指定 Agent 的活跃实验（同一时间只允许一个 running 实验）。"""
        for exp in self._experiments.values():
            if exp.agent == agent and exp.is_active():
                return exp
        return None

    def assign(
        self,
        *,
        agent: str,
        user_id: str,
        request_id: str = "",
        forced_variant: Optional[str] = None,
    ) -> PromptAssignment:
        """为一次请求分配 prompt variant。

        Args:
            agent: Agent 名称。
            user_id: 用户 ID，用于稳定 hash。
            request_id: 请求 ID（仅用于 trace）。
            forced_variant: 强制指定 variant（用于测试/回放）。

        Returns:
            PromptAssignment 包含 experiment_id/variant/prompt_version。
        """
        # 实验未启用 → 默认 control
        if not self._enabled:
            return PromptAssignment(agent=agent, variant="control", reason="experiment_disabled")

        experiment = self.get_experiment(agent)
        if experiment is None:
            return PromptAssignment(agent=agent, variant="control", reason="no_active_experiment")

        # 强制指定（用于测试）
        if forced_variant in ("control", "treatment"):
            version = experiment.control_version if forced_variant == "control" else experiment.treatment_version
            return PromptAssignment(
                experiment_id=experiment.experiment_id,
                agent=agent,
                variant=forced_variant,
                prompt_version=version,
                reason="forced",
            )

        # paused/stopped → 全部 control
        if not experiment.is_active():
            return PromptAssignment(
                experiment_id=experiment.experiment_id,
                agent=agent,
                variant="control",
                prompt_version=experiment.control_version,
                reason=f"experiment_{experiment.status}",
            )

        # 缺少 user_id → control
        if not user_id:
            return PromptAssignment(
                experiment_id=experiment.experiment_id,
                agent=agent,
                variant="control",
                prompt_version=experiment.control_version,
                reason="missing_user_id",
            )

        # stable hash 分流
        hash_input = f"{experiment.experiment_id}:{user_id}"
        bucket = int(hashlib.sha256(hash_input.encode("utf-8")).hexdigest(), 16) % 100

        control_pct = experiment.traffic.get("control", 90)
        if bucket < control_pct:
            variant = "control"
            version = experiment.control_version
        else:
            variant = "treatment"
            version = experiment.treatment_version

        return PromptAssignment(
            experiment_id=experiment.experiment_id,
            agent=agent,
            variant=variant,
            prompt_version=version,
            bucket=bucket,
            reason="stable_hash",
        )

    def list_experiments(self) -> List[ExperimentConfig]:
        return list(self._experiments.values())

    def write_event(
        self,
        assignment: PromptAssignment,
        *,
        request_id: str = "",
        user_id: str = "",
        latency_ms: float = 0,
        input_tokens: int = 0,
        output_tokens: int = 0,
        status: str = "success",
        format_valid: Optional[bool] = None,
        critic_passed: Optional[bool] = None,
        events_dir: str = "data/prompt_experiments",
    ) -> None:
        """写入实验事件到 JSONL。"""
        if not assignment.experiment_id:
            return
        import json
        from datetime import datetime, timezone

        # 不存明文 user_id
        user_id_hash = hashlib.sha256(
            f"{assignment.experiment_id}:{user_id}".encode("utf-8")
        ).hexdigest()[:16] if user_id else ""

        event = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "request_id": request_id,
            "experiment_id": assignment.experiment_id,
            "agent": assignment.agent,
            "variant": assignment.variant,
            "prompt_version": assignment.prompt_version,
            "user_id_hash": user_id_hash,
            "latency_ms": latency_ms,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "status": status,
            "format_valid": format_valid,
            "critic_passed": critic_passed,
            "user_feedback": None,
            "task_completed": None,
        }

        try:
            events_path = Path(events_dir)
            events_path.mkdir(parents=True, exist_ok=True)
            date_str = datetime.now(timezone.utc).strftime("%Y%m%d")
            jsonl_path = events_path / f"events_{date_str}.jsonl"
            with open(jsonl_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(event, ensure_ascii=False) + "\n")
        except Exception as ex:
            logger.warning("PromptExperiment: 事件写入失败: %s", ex)
