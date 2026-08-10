"""Isolated command adapter for registered baseline/candidate evaluations."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict

from evaluation.harness.models import EvalExecutionResult, EvalPlan
from evaluation.harness.registry import EvalRegistry


class CommandEvalRunner:
    def __init__(self, registry: EvalRegistry):
        self.registry = registry

    @staticmethod
    def _command(parts: tuple[str, ...]) -> list[str]:
        return [sys.executable if item == "${PYTHON}" else item for item in parts]

    def run_one(self, eval_id: str, root: Path) -> EvalExecutionResult:
        descriptor = self.registry.get(eval_id)
        started = time.monotonic()
        env = os.environ.copy()
        env["DOCFLOW_EVAL_ID"] = descriptor.eval_id
        env["DOCFLOW_EVAL_VERSION"] = descriptor.version
        try:
            completed = subprocess.run(
                self._command(descriptor.command),
                cwd=str(root),
                env=env,
                capture_output=True,
                text=True,
                timeout=descriptor.timeout_seconds,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return EvalExecutionResult(
                eval_id=eval_id,
                success=False,
                sample_count=0,
                infrastructure_error=str(exc),
            )
        duration_ms = (time.monotonic() - started) * 1000
        return EvalExecutionResult(
            eval_id=eval_id,
            success=completed.returncode == 0,
            sample_count=1,
            metrics={"duration_ms": duration_ms},
            exit_code=completed.returncode,
            stdout_tail=(completed.stdout + "\n" + completed.stderr)[-4000:],
        )
    def run_plan(self, plan: EvalPlan, root: Path) -> Dict[str, EvalExecutionResult]:
        return {eval_id: self.run_one(eval_id, root) for eval_id in plan.eval_ids}

    def run_pair(
        self,
        plan: EvalPlan,
        *,
        baseline_root: Path,
        candidate_root: Path,
    ) -> tuple[Dict[str, EvalExecutionResult], Dict[str, EvalExecutionResult]]:
        if baseline_root.resolve() == candidate_root.resolve():
            raise ValueError("baseline_root and candidate_root must be isolated directories")
        return (
            self.run_plan(plan, baseline_root.resolve()),
            self.run_plan(plan, candidate_root.resolve()),
        )
