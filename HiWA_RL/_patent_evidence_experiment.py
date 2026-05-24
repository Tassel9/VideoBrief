"""Unified patent-evidence experiment runner.

This entry point builds one paired protocol for the patent evidence chain:

* paired scenario / start-end pair / seed / wind condition across variants
* executed-path evaluation for wind-disturbed trials
* four-way Periodic/Event x Wind-blind/Wind-aware ablation
* threshold and periodic-frequency sweeps
* summary, effect-size, significance, and figure outputs

Examples:
    python _patent_evidence_experiment.py --mode smoke
    python _patent_evidence_experiment.py --mode main
    python _patent_evidence_experiment.py --mode full --output-dir results/patent_evidence_full
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

try:
    import torch
    TORCH_AVAILABLE = True
except ImportError:  # pragma: no cover - torch is a project dependency.
    TORCH_AVAILABLE = False

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from scipy import stats

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from algorithms.baselines import astar_3d, flat_asac_plan, rrt_star_3d
from config import Config, PlannerConfig
from problem.terrain import (
    WindField,
    create_terrain_scenario_1,
    create_terrain_scenario_2,
    create_terrain_scenario_3,
    create_terrain_scenario_4,
)
from problem.uav_problem import UAVPathProblem
from rl.hierarchical_planner import _point_to_polyline_dist, _step_kinematics
from rl.train_planner import load_planner
from rl.train_policy import load_asac_policy
from utils.rl_eval import evaluate_with_executed_path
from utils.test_case_generator import load_test_cases


DEFAULT_SEEDS = (42, 123, 456, 789, 1024)
DEFAULT_WIND_SPEEDS = (0.0, 2.0, 4.0, 6.0)
DEFAULT_WIND_DIRS = (0.0, 90.0, 180.0, 270.0)
DEFAULT_THRESHOLDS = (15.0, 20.0, 25.0, 30.0, 35.0)
DEFAULT_PERIODIC_INTERVALS = (3, 5, 10, 20)
DEFAULT_VARIANTS = (
    "periodic_wind_blind_h5",
    "event_wind_blind",
    "periodic_wind_aware_h5",
    "event_wind_aware",
    "planner_only_wind_blind",
    "flat_asac",
    "rrtstar",
    "astar_3d",
)
COMBO_VARIANTS = (
    "periodic_wind_blind_h5",
    "event_wind_blind",
    "periodic_wind_aware_h5",
    "event_wind_aware",
)
MAIN_EFFECT_COMPARISONS = (
    ("etc_blind", "event_wind_blind", "periodic_wind_blind_h5"),
    ("etc_aware", "event_wind_aware", "periodic_wind_aware_h5"),
    ("wind_periodic", "periodic_wind_aware_h5", "periodic_wind_blind_h5"),
    ("wind_event", "event_wind_aware", "event_wind_blind"),
    ("full_combo", "event_wind_aware", "periodic_wind_blind_h5"),
    ("hierarchy_trigger", "event_wind_blind", "planner_only_wind_blind"),
)
BOOTSTRAP_CI_COMPARISONS = (
    ("full_combo", "event_wind_aware", "periodic_wind_blind_h5"),
    ("wind_event", "event_wind_aware", "event_wind_blind"),
)
REQUIRED_FINAL_OUTPUTS = (
    "full_trials.csv",
    "pair_level.csv",
    "summary.csv",
    "effect_size.csv",
    "significance.csv",
    "significance.md",
    "paired_binary.csv",
    "bootstrap_ci.csv",
    "qa_checklist.csv",
    "qa_checklist.md",
    "failure_mode_summary.csv",
    "claim_to_evidence.md",
    "threshold_sweep.csv",
    "periodic_sweep.csv",
    "fig_pareto_sr_replan.png",
    "fig_wind_speed_success.png",
    "fig_threshold_sensitivity.png",
    "fig_periodic_sensitivity.png",
    "fig_combo_ablation.png",
)
SWEEP_OUTPUTS = {
    "threshold_sweep.csv",
    "periodic_sweep.csv",
    "fig_threshold_sensitivity.png",
    "fig_periodic_sensitivity.png",
}


SCENARIO_BUILDERS = {
    1: create_terrain_scenario_1,
    2: create_terrain_scenario_2,
    3: create_terrain_scenario_3,
    4: create_terrain_scenario_4,
}


_SWEEP_WORKER_RUNNER: Optional["PatentEvidenceRunner"] = None


@dataclass(frozen=True)
class PairCase:
    scenario: int
    pair_id: int
    start: np.ndarray
    end: np.ndarray


@dataclass
class TrialConfig:
    scenario: int
    pair_id: int
    start: np.ndarray
    end: np.ndarray
    seed: int
    wind_speed: float
    wind_dir_deg: float
    variant: str
    trigger_threshold: float = 25.0
    periodic_interval: int = 5


def _parse_csv_floats(text: Optional[str]) -> Optional[Tuple[float, ...]]:
    if text is None:
        return None
    vals = tuple(float(x.strip()) for x in text.split(",") if x.strip())
    return vals or None


def _parse_csv_ints(text: Optional[str]) -> Optional[Tuple[int, ...]]:
    if text is None:
        return None
    vals = tuple(int(x.strip()) for x in text.split(",") if x.strip())
    return vals or None


def _parse_csv_strings(text: Optional[str]) -> Optional[Tuple[str, ...]]:
    if text is None:
        return None
    vals = tuple(x.strip() for x in text.split(",") if x.strip())
    return vals or None


def _make_terrain(scenario: int, wind_speed: float, wind_dir_deg: float):
    if scenario == 3:
        terrain = create_terrain_scenario_3(freeze_dynamic=False)
    elif scenario == 4:
        terrain = create_terrain_scenario_4(freeze_dynamic=False)
    else:
        terrain = SCENARIO_BUILDERS[scenario]()

    if float(wind_speed) > 0.0:
        terrain.wind = WindField.constant(float(wind_speed), float(wind_dir_deg))
        terrain.wind.reset()
    return terrain


def _set_seed(seed: int) -> None:
    np.random.seed(int(seed))
    if TORCH_AVAILABLE:
        torch.manual_seed(int(seed))
        if torch.cuda.is_available():
            torch.cuda.manual_seed_all(int(seed))


def _load_pairs(scenarios: Sequence[int], pairs_by_scenario: Dict[int, int]) -> List[PairCase]:
    all_cases = load_test_cases()
    out: List[PairCase] = []
    for sid in scenarios:
        cases = all_cases.get(int(sid), [])
        n_pairs = int(pairs_by_scenario[int(sid)])
        if len(cases) < n_pairs:
            raise RuntimeError(f"S{sid} has only {len(cases)} test pairs, requested {n_pairs}")
        for idx, (start, end) in enumerate(cases[:n_pairs], start=1):
            out.append(PairCase(int(sid), idx, np.asarray(start, dtype=float), np.asarray(end, dtype=float)))
    return out


def _init_sweep_worker(rrt_max_iter: int, astar_grid_res: float, baseline_timeout_s: float) -> None:
    global _SWEEP_WORKER_RUNNER
    if TORCH_AVAILABLE:
        try:
            torch.set_num_threads(1)
            torch.set_num_interop_threads(1)
        except Exception:
            pass
    _SWEEP_WORKER_RUNNER = PatentEvidenceRunner(
        rrt_max_iter=rrt_max_iter,
        astar_grid_res=astar_grid_res,
        baseline_timeout_s=baseline_timeout_s,
    )


def _run_event_sweep_task(task: Tuple[int, PairCase, int, float, float, str, float]) -> Tuple[int, dict]:
    if _SWEEP_WORKER_RUNNER is None:
        raise RuntimeError("Sweep worker was not initialized")
    idx, case, seed, wind_speed, wind_dir_deg, actor_kind, threshold = task
    row = _SWEEP_WORKER_RUNNER.run_event_sweep_trial(
        case,
        int(seed),
        float(wind_speed),
        float(wind_dir_deg),
        str(actor_kind),
        float(threshold),
    )
    return int(idx), row


def _run_periodic_sweep_task(task: Tuple[int, PairCase, int, float, float, str, int]) -> Tuple[int, dict]:
    if _SWEEP_WORKER_RUNNER is None:
        raise RuntimeError("Sweep worker was not initialized")
    idx, case, seed, wind_speed, wind_dir_deg, actor_kind, interval = task
    row = _SWEEP_WORKER_RUNNER.run_periodic_sweep_trial(
        case,
        int(seed),
        float(wind_speed),
        float(wind_dir_deg),
        str(actor_kind),
        int(interval),
    )
    return int(idx), row


def _run_main_trial_task(task: Tuple[int, TrialConfig]) -> Tuple[int, dict]:
    if _SWEEP_WORKER_RUNNER is None:
        raise RuntimeError("Experiment worker was not initialized")
    idx, cfg = task
    return int(idx), _SWEEP_WORKER_RUNNER.run_trial(cfg)


def _empty_failure_info(method: str, elapsed_ms: float, failure_mode: str = "planner_fail") -> dict:
    return {
        "time_ms": float(elapsed_ms),
        "total_time_ms": float(elapsed_ms),
        "plan_time_ms": float(elapsed_ms),
        "replan_time_ms": 0.0,
        "total_steps": 0,
        "trigger_count": 0,
        "replan_rate": 0.0,
        "cruise_ratio": 1.0,
        "arrived": False,
        "collision": False,
        "timeout": failure_mode != "collision",
        "failure_mode": failure_mode,
        "method": method,
    }


def _collision_now(terrain, pos: np.ndarray) -> bool:
    if terrain.is_collision(pos[0], pos[1], pos[2]):
        return True
    for nfz in getattr(terrain, "no_fly_zones", []):
        if nfz.violation(pos) > 0:
            return True
    for thr in getattr(terrain, "dynamic_threats", []):
        if thr.is_collision(pos[0], pos[1], pos[2]):
            return True
    return False


def _execute_reference_path(
    reference_path: Optional[np.ndarray],
    terrain,
    end: np.ndarray,
    method: str,
    plan_time_ms: float,
    cruise_speed_exec: float = 10.0,
    dt_step: float = 0.2,
    max_steps: int = 5000,
) -> Tuple[Optional[np.ndarray], dict]:
    """Execute a non-hierarchical reference path under the same wind model."""
    if reference_path is None or len(reference_path) < 2:
        return None, _empty_failure_info(method, plan_time_ms)

    path = np.asarray(reference_path, dtype=float)
    env_snap = terrain.snapshot()
    exec_t0 = time.perf_counter()

    arrive_r = PlannerConfig.ARRIVE_RADIUS
    capture_radius = 0.5 * cruise_speed_exec * dt_step
    alpha_wind = float(getattr(terrain.wind, "alpha_wind", 1.0)) if terrain.wind is not None else 1.0

    pos = path[0].copy()
    flown = [pos.copy()]
    wp_idx = 1
    total_steps = 0
    online_collision = False
    sim_t = 0.0
    wind_along_track_buf: List[float] = []
    wind_cross_track_buf: List[float] = []
    cross_track_drift = 0.0

    if terrain.wind is not None:
        v_wind0 = terrain.wind.wind_at(pos, 0.0)
        wind_speed = float(np.linalg.norm(v_wind0[:2]))
        wind_dir_deg = float(np.degrees(np.arctan2(v_wind0[1], v_wind0[0])))
    else:
        wind_speed = 0.0
        wind_dir_deg = 0.0

    while total_steps < max_steps and wp_idx < len(path):
        target_wp = path[wp_idx]
        if terrain.wind is not None:
            v_wind = terrain.wind.wind_at(pos, sim_t)
        else:
            v_wind = np.zeros(3, dtype=float)

        p_next, v_cmd = _step_kinematics(
            pos, target_wp, v_wind, dt_step, cruise_speed_exec, alpha_wind
        )

        sim_t += dt_step
        for thr in getattr(terrain, "dynamic_threats", []):
            thr.update(dt_step)
        if terrain.wind is not None:
            terrain.wind.update(dt_step)

        pos = p_next
        flown.append(pos.copy())
        total_steps += 1

        if wind_speed > 1e-6:
            cmd_speed = float(np.linalg.norm(v_cmd[:2]))
            if cmd_speed > 1e-6:
                t_hat = v_cmd[:2] / cmd_speed
                n_hat = np.array([-t_hat[1], t_hat[0]])
                wind_along_track_buf.append(float(np.dot(v_wind[:2], t_hat)))
                wind_cross_track_buf.append(float(np.dot(v_wind[:2], n_hat)))

        cross_track_drift = max(cross_track_drift, _point_to_polyline_dist(pos, path))

        if np.linalg.norm(pos - end) < arrive_r:
            break
        if np.linalg.norm(pos - target_wp) < capture_radius:
            wp_idx += 1
            if wp_idx >= len(path):
                break
        if _collision_now(terrain, pos):
            online_collision = True
            break

    executed_path = np.asarray(flown, dtype=float)
    arrived = (not online_collision) and np.linalg.norm(executed_path[-1] - end) < arrive_r
    collision = bool(online_collision)
    exec_time_ms = (time.perf_counter() - exec_t0) * 1000.0
    terrain.restore(env_snap)

    total_time_ms = float(plan_time_ms) + float(exec_time_ms)
    info = {
        "time_ms": total_time_ms,
        "total_time_ms": total_time_ms,
        "plan_time_ms": float(plan_time_ms),
        "replan_time_ms": 0.0,
        "total_steps": int(total_steps),
        "trigger_count": 0,
        "replan_rate": 0.0,
        "cruise_ratio": 1.0,
        "arrived": bool(arrived),
        "collision": collision,
        "timeout": bool(not arrived and not collision),
        "failure_mode": "success" if arrived else ("collision" if collision else "timeout"),
        "executed_path": executed_path,
        "static_trigger_count": 0,
        "dynamic_trigger_count": 0,
        "imminent_guard_count": 0,
        "cooldown_suppressed_count": 0,
        "replan_success_count": 0,
        "replan_fail_count": 0,
        "wind_speed": wind_speed,
        "wind_dir_deg": wind_dir_deg,
        "wind_along_track": float(np.mean(wind_along_track_buf)) if wind_along_track_buf else 0.0,
        "wind_cross_track": float(np.mean(wind_cross_track_buf)) if wind_cross_track_buf else 0.0,
        "cross_track_drift": float(cross_track_drift),
        "ttc_trigger_slack_s_mean": float("nan"),
        "ttc_trigger_slack_s_min": float("nan"),
        "method": method,
    }
    return path, info


class PatentEvidenceRunner:
    def __init__(
        self,
        rrt_max_iter: int = 5000,
        astar_grid_res: float = 2.5,
        baseline_timeout_s: float = 300.0,
    ):
        self.rrt_max_iter = int(rrt_max_iter)
        self.astar_grid_res = float(astar_grid_res)
        self.baseline_timeout_s = float(baseline_timeout_s)
        self._planner_actor_cache: Dict[bool, object] = {}
        self._flat_policy_cache: Dict[int, Optional[object]] = {}
        self._reference_plan_cache: Dict[Tuple[str, int, int, int], Tuple[Optional[np.ndarray], dict]] = {}

    def planner_actor(self, wind_aware: bool):
        key = bool(wind_aware)
        if key not in self._planner_actor_cache:
            self._planner_actor_cache[key] = load_planner(wind_aware=key)
        return self._planner_actor_cache[key]

    def flat_policy(self, scenario: int):
        if scenario not in self._flat_policy_cache:
            model_path = os.path.join(Config.RL_MODEL_DIR, f"asac_actor_s{scenario}.pth")
            if os.path.exists(model_path):
                self._flat_policy_cache[scenario] = load_asac_policy(model_path, state_dim=Config.RL_STATE_DIM)
            else:
                self._flat_policy_cache[scenario] = None
        return self._flat_policy_cache[scenario]

    def _plan_reference_baseline(self, cfg: TrialConfig) -> Tuple[Optional[np.ndarray], dict]:
        seed_key = 0 if cfg.variant == "astar_3d" else int(cfg.seed)
        cache_key = (cfg.variant, int(cfg.scenario), int(cfg.pair_id), seed_key)
        if cache_key in self._reference_plan_cache:
            path, info = self._reference_plan_cache[cache_key]
            return None if path is None else path.copy(), dict(info)

        terrain = _make_terrain(cfg.scenario, 0.0, 0.0)
        _set_seed(cfg.seed)

        if cfg.variant == "flat_asac":
            policy = self.flat_policy(cfg.scenario)
            if policy is None:
                path, info = None, _empty_failure_info("flat_asac", 0.0, "missing_model")
            else:
                path, elapsed_ms = flat_asac_plan(
                    terrain,
                    policy,
                    cfg.start,
                    cfg.end,
                    noise_std=0.05,
                    seed=cfg.seed,
                )
                info = _empty_failure_info("flat_asac", elapsed_ms)
                info.update({"arrived": path is not None, "failure_mode": "success" if path is not None else "timeout"})
        elif cfg.variant == "rrtstar":
            path, elapsed_ms = rrt_star_3d(
                terrain,
                cfg.start,
                cfg.end,
                max_iter=self.rrt_max_iter,
                step_size=5.0,
                goal_radius=10.0,
                seed=cfg.seed,
            )
            info = _empty_failure_info("rrtstar", elapsed_ms)
            info.update({"arrived": path is not None, "failure_mode": "success" if path is not None else "timeout"})
        elif cfg.variant == "astar_3d":
            path, elapsed_ms = astar_3d(
                terrain,
                cfg.start,
                cfg.end,
                grid_res=self.astar_grid_res,
                z_levels=8,
                seed=0,
                max_time_s=self.baseline_timeout_s,
            )
            info = _empty_failure_info("astar_3d", elapsed_ms)
            failure_mode = "success" if path is not None else "timeout"
            if path is None and elapsed_ms >= self.baseline_timeout_s * 1000.0 * 0.95:
                failure_mode = "planner_timeout"
            info.update({"arrived": path is not None, "failure_mode": failure_mode})
        else:
            raise ValueError(f"Unsupported reference baseline: {cfg.variant}")

        self._reference_plan_cache[cache_key] = (None if path is None else np.asarray(path, dtype=float).copy(), dict(info))
        return path, info

    def run_trial(self, cfg: TrialConfig) -> dict:
        terrain = _make_terrain(cfg.scenario, cfg.wind_speed, cfg.wind_dir_deg)
        problem = UAVPathProblem(terrain, np.asarray(cfg.start), np.asarray(cfg.end), paper_mode=True)
        _set_seed(cfg.seed)

        path: Optional[np.ndarray]
        info: dict
        elapsed_ms = 0.0

        if cfg.variant in {
            "periodic_wind_blind_h5",
            "event_wind_blind",
            "periodic_wind_aware_h5",
            "event_wind_aware",
            "planner_only_wind_blind",
        }:
            wind_aware = "wind_aware" in cfg.variant
            actor = self.planner_actor(wind_aware)
            from rl.hierarchical_planner import HierarchicalPlanner

            hp = HierarchicalPlanner(terrain, actor=actor, wind_aware=wind_aware)
            t0 = time.perf_counter()
            if cfg.variant.startswith("event_"):
                path, info = hp.plan_with_event_trigger(
                    noise_std=0.05,
                    trigger_threshold=float(cfg.trigger_threshold),
                    start=tuple(cfg.start),
                    end=tuple(cfg.end),
                )
            elif cfg.variant.startswith("periodic_"):
                path, info = hp.plan_always_replan(
                    noise_std=0.05,
                    replan_interval=int(cfg.periodic_interval),
                    start=tuple(cfg.start),
                    end=tuple(cfg.end),
                )
            elif cfg.variant == "planner_only_wind_blind":
                path, info = hp.plan_planner_only(
                    noise_std=0.05,
                    start=tuple(cfg.start),
                    end=tuple(cfg.end),
                )
            else:  # pragma: no cover - guarded by set above.
                raise ValueError(cfg.variant)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            info = dict(info or {})
            info["time_ms"] = float(info.get("time_ms", elapsed_ms))
            info["total_time_ms"] = float(info.get("total_time_ms", elapsed_ms))
        elif cfg.variant in {"flat_asac", "rrtstar", "astar_3d"}:
            reference_path, plan_info = self._plan_reference_baseline(cfg)
            path, info = _execute_reference_path(
                reference_path,
                terrain,
                cfg.end,
                method=cfg.variant,
                plan_time_ms=float(plan_info.get("plan_time_ms", plan_info.get("time_ms", 0.0))),
            )
            elapsed_ms = float(info.get("time_ms", 0.0))
        else:
            raise ValueError(f"Unknown variant: {cfg.variant}")

        metrics = evaluate_with_executed_path(
            path,
            terrain,
            problem,
            elapsed_ms=elapsed_ms,
            extra_info=info,
        )

        row = {
            "scenario": int(cfg.scenario),
            "pair_id": int(cfg.pair_id),
            "seed": int(cfg.seed),
            "variant": cfg.variant,
            "wind_speed": float(cfg.wind_speed),
            "wind_dir_deg": float(cfg.wind_dir_deg),
            "trigger_threshold": float(cfg.trigger_threshold),
            "periodic_interval": int(cfg.periodic_interval),
            "start_x": float(cfg.start[0]),
            "start_y": float(cfg.start[1]),
            "start_z": float(cfg.start[2]),
            "end_x": float(cfg.end[0]),
            "end_y": float(cfg.end[1]),
            "end_z": float(cfg.end[2]),
        }
        row.update(metrics)
        # Some legacy planner infos do not populate wind metadata, and
        # _shared_eval_fields defaults it to zero. Keep the experimental
        # condition keys authoritative for paired grouping and summaries.
        row["scenario"] = int(cfg.scenario)
        row["pair_id"] = int(cfg.pair_id)
        row["seed"] = int(cfg.seed)
        row["variant"] = cfg.variant
        row["wind_speed"] = float(cfg.wind_speed)
        row["wind_dir_deg"] = float(cfg.wind_dir_deg)
        row["trigger_threshold"] = float(cfg.trigger_threshold)
        row["periodic_interval"] = int(cfg.periodic_interval)
        row["eval_source"] = "executed_path" if info.get("executed_path") is not None else "path_fallback"
        return row

    def run_event_sweep_trial(
        self,
        case: PairCase,
        seed: int,
        wind_speed: float,
        wind_dir_deg: float,
        actor_kind: str,
        threshold: float,
    ) -> dict:
        variant = f"event_{actor_kind}"
        cfg = TrialConfig(
            scenario=case.scenario,
            pair_id=case.pair_id,
            start=case.start,
            end=case.end,
            seed=seed,
            wind_speed=wind_speed,
            wind_dir_deg=wind_dir_deg,
            variant=variant,
            trigger_threshold=threshold,
            periodic_interval=5,
        )
        row = self.run_trial(cfg)
        row["actor_kind"] = actor_kind
        row["threshold"] = float(threshold)
        return row

    def run_periodic_sweep_trial(
        self,
        case: PairCase,
        seed: int,
        wind_speed: float,
        wind_dir_deg: float,
        actor_kind: str,
        interval: int,
    ) -> dict:
        variant = f"periodic_{actor_kind}_h5"
        cfg = TrialConfig(
            scenario=case.scenario,
            pair_id=case.pair_id,
            start=case.start,
            end=case.end,
            seed=seed,
            wind_speed=wind_speed,
            wind_dir_deg=wind_dir_deg,
            variant=variant,
            trigger_threshold=25.0,
            periodic_interval=interval,
        )
        row = self.run_trial(cfg)
        row["actor_kind"] = actor_kind
        row["periodic_interval_sweep"] = int(interval)
        return row


def _aggregate_summary(df: pd.DataFrame, group_cols: Sequence[str]) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame()

    agg_spec = {
        "SR": ("success", "mean"),
        "collision_rate": ("collision", "mean"),
        "timeout_rate": ("timeout", "mean"),
        "trigger_count": ("trigger_count", "mean"),
        "replan_rate": ("replan_rate", "mean"),
        "plan_time_ms": ("plan_time_ms", "mean"),
        "replan_time_ms": ("replan_time_ms", "mean"),
        "total_time_ms": ("total_time_ms", "mean"),
        "length": ("length", "mean"),
        "min_clearance": ("min_clearance", "mean"),
        "cross_track_drift": ("cross_track_drift", "mean"),
        "max_turn": ("max_turn", "mean"),
        "smoothness": ("smoothness", "mean"),
        "n": ("success", "count"),
    }
    present = {k: v for k, v in agg_spec.items() if v[0] in df.columns}
    return df.groupby(list(group_cols), as_index=False).agg(**present).round(6)


def _pair_level(df: pd.DataFrame) -> pd.DataFrame:
    group_cols = ["scenario", "pair_id", "variant", "wind_speed", "wind_dir_deg"]
    return _aggregate_summary(df, group_cols)


def _compute_effect_sizes(pair_df: pd.DataFrame) -> pd.DataFrame:
    rows = []
    metrics = (
        ("SR", True),
        ("collision_rate", False),
        ("replan_rate", False),
        ("trigger_count", False),
        ("replan_time_ms", False),
        ("total_time_ms", False),
        ("cross_track_drift", False),
    )
    key_cols = ["scenario", "pair_id", "wind_speed", "wind_dir_deg"]

    for effect_name, a_name, b_name in MAIN_EFFECT_COMPARISONS:
        a = pair_df[pair_df["variant"] == a_name]
        b = pair_df[pair_df["variant"] == b_name]
        if a.empty or b.empty:
            continue
        merged = a.merge(b, on=key_cols, suffixes=("_a", "_b"))
        if merged.empty:
            continue
        for metric, higher_is_better in metrics:
            ca, cb = f"{metric}_a", f"{metric}_b"
            if ca not in merged.columns or cb not in merged.columns:
                continue
            diff = merged[ca].astype(float) - merged[cb].astype(float)
            valid = diff[np.isfinite(diff)]
            if valid.empty:
                continue
            rows.append({
                "effect": effect_name,
                "variant_a": a_name,
                "variant_b": b_name,
                "metric": metric,
                "direction": "higher_better" if higher_is_better else "lower_better",
                "mean_delta_a_minus_b": float(valid.mean()),
                "median_delta_a_minus_b": float(valid.median()),
                "n_pairs": int(valid.shape[0]),
            })

    # Interaction term: (aware event gain) - (blind event gain)
    needed = set(COMBO_VARIANTS)
    if needed.issubset(set(pair_df["variant"].unique())):
        pivot = pair_df[pair_df["variant"].isin(COMBO_VARIANTS)].pivot_table(
            index=key_cols,
            columns="variant",
            values=[m for m, _ in metrics if m in pair_df.columns],
            aggfunc="mean",
        )
        for metric, higher_is_better in metrics:
            if metric not in pivot.columns.get_level_values(0):
                continue
            try:
                interaction = (
                    pivot[(metric, "event_wind_aware")]
                    - pivot[(metric, "periodic_wind_aware_h5")]
                    - pivot[(metric, "event_wind_blind")]
                    + pivot[(metric, "periodic_wind_blind_h5")]
                )
            except KeyError:
                continue
            interaction = interaction[np.isfinite(interaction)]
            if interaction.empty:
                continue
            rows.append({
                "effect": "etc_x_wind_interaction",
                "variant_a": "event_wind_aware - periodic_wind_aware_h5",
                "variant_b": "event_wind_blind - periodic_wind_blind_h5",
                "metric": metric,
                "direction": "higher_better" if higher_is_better else "lower_better",
                "mean_delta_a_minus_b": float(interaction.mean()),
                "median_delta_a_minus_b": float(interaction.median()),
                "n_pairs": int(interaction.shape[0]),
            })

    return pd.DataFrame(rows)


def _paired_wilcoxon(a_vals: np.ndarray, b_vals: np.ndarray, higher_is_better: bool) -> dict:
    a = np.asarray(a_vals, dtype=float)
    b = np.asarray(b_vals, dtype=float)
    mask = np.isfinite(a) & np.isfinite(b)
    a, b = a[mask], b[mask]
    diff = a - b
    nonzero = diff[diff != 0]
    if len(nonzero) < 5:
        return {
            "test": "wilcoxon",
            "statistic": 0.0,
            "p_value": 1.0,
            "significant": False,
            "better": "tie",
            "n_pairs": int(len(nonzero)),
            "median_delta": float(np.median(diff)) if len(diff) else np.nan,
        }

    stat, p_value = stats.wilcoxon(a, b, zero_method="wilcox", alternative="two-sided")
    median_delta = float(np.median(diff))
    if p_value < 0.05:
        a_better = median_delta > 0 if higher_is_better else median_delta < 0
        better = "A" if a_better else "B"
    else:
        better = "tie"
    return {
        "test": "wilcoxon",
        "statistic": float(stat),
        "p_value": float(p_value),
        "significant": bool(p_value < 0.05),
        "better": better,
        "n_pairs": int(len(nonzero)),
        "median_delta": median_delta,
    }


def _compute_significance(pair_df: pd.DataFrame) -> pd.DataFrame:
    rows = []
    metrics = (
        ("SR", True),
        ("collision_rate", False),
        ("replan_rate", False),
        ("trigger_count", False),
        ("replan_time_ms", False),
        ("total_time_ms", False),
    )
    key_cols = ["scenario", "pair_id", "wind_speed", "wind_dir_deg"]

    for comparison, a_name, b_name in MAIN_EFFECT_COMPARISONS:
        a = pair_df[pair_df["variant"] == a_name]
        b = pair_df[pair_df["variant"] == b_name]
        if a.empty or b.empty:
            continue
        merged = a.merge(b, on=key_cols, suffixes=("_a", "_b"))
        for metric, higher_is_better in metrics:
            ca, cb = f"{metric}_a", f"{metric}_b"
            if ca not in merged.columns or cb not in merged.columns:
                continue
            for (scenario, wind_speed, wind_dir), sub in merged.groupby(["scenario", "wind_speed", "wind_dir_deg"]):
                test = _paired_wilcoxon(sub[ca].to_numpy(), sub[cb].to_numpy(), higher_is_better)
                rows.append({
                    "comparison": comparison,
                    "variant_a": a_name,
                    "variant_b": b_name,
                    "scenario": int(scenario),
                    "wind_speed": float(wind_speed),
                    "wind_dir_deg": float(wind_dir),
                    "metric": metric,
                    "higher_is_better": bool(higher_is_better),
                    **test,
                })
    return pd.DataFrame(rows)


def _binom_two_sided_p(successes: int, n: int) -> float:
    if n <= 0:
        return 1.0
    if hasattr(stats, "binomtest"):
        return float(stats.binomtest(int(successes), int(n), p=0.5, alternative="two-sided").pvalue)
    return float(stats.binom_test(int(successes), int(n), p=0.5, alternative="two-sided"))


def _compute_paired_binary(full_df: pd.DataFrame) -> pd.DataFrame:
    rows = []
    metrics = (("success", True), ("collision", False))
    key_cols = ["scenario", "pair_id", "seed", "wind_speed", "wind_dir_deg"]
    required = set(key_cols) | {"variant", "success", "collision"}
    if full_df.empty or not required.issubset(full_df.columns):
        return pd.DataFrame()

    for comparison, a_name, b_name in MAIN_EFFECT_COMPARISONS:
        a = full_df[full_df["variant"] == a_name]
        b = full_df[full_df["variant"] == b_name]
        if a.empty or b.empty:
            continue
        merged = a.merge(b, on=key_cols, suffixes=("_a", "_b"))
        if merged.empty:
            continue
        for metric, higher_is_better in metrics:
            ca, cb = f"{metric}_a", f"{metric}_b"
            if ca not in merged.columns or cb not in merged.columns:
                continue
            for (scenario, wind_speed, wind_dir), sub in merged.groupby(["scenario", "wind_speed", "wind_dir_deg"]):
                a_bool = sub[ca].astype(bool).to_numpy()
                b_bool = sub[cb].astype(bool).to_numpy()
                if higher_is_better:
                    a_wins_mask = a_bool & ~b_bool
                    b_wins_mask = ~a_bool & b_bool
                else:
                    a_wins_mask = ~a_bool & b_bool
                    b_wins_mask = a_bool & ~b_bool
                a_wins = int(np.sum(a_wins_mask))
                b_wins = int(np.sum(b_wins_mask))
                both_true = int(np.sum(a_bool & b_bool))
                both_false = int(np.sum(~a_bool & ~b_bool))
                discordant = a_wins + b_wins
                p_value = _binom_two_sided_p(a_wins, discordant)
                if p_value < 0.05 and discordant > 0:
                    better = "A" if a_wins > b_wins else "B"
                else:
                    better = "tie"
                rows.append({
                    "comparison": comparison,
                    "variant_a": a_name,
                    "variant_b": b_name,
                    "scenario": int(scenario),
                    "wind_speed": float(wind_speed),
                    "wind_dir_deg": float(wind_dir),
                    "metric": metric,
                    "higher_is_better": bool(higher_is_better),
                    "test": "exact_mcnemar_binomial",
                    "n_pairs": int(len(sub)),
                    "a_wins": a_wins,
                    "b_wins": b_wins,
                    "discordant_n": discordant,
                    "both_true": both_true,
                    "both_false": both_false,
                    "a_positive_rate": float(np.mean(a_bool)) if len(a_bool) else np.nan,
                    "b_positive_rate": float(np.mean(b_bool)) if len(b_bool) else np.nan,
                    "a_win_rate_discordant": float(a_wins / discordant) if discordant else np.nan,
                    "p_value": p_value,
                    "significant": bool(p_value < 0.05),
                    "better": better,
                })
    return pd.DataFrame(rows)


def _compute_bootstrap_ci(pair_df: pd.DataFrame, n_boot: int = 2000, seed: int = 20260521) -> pd.DataFrame:
    rows = []
    metrics = (
        ("SR", True),
        ("collision_rate", False),
        ("replan_rate", False),
        ("total_time_ms", False),
        ("cross_track_drift", False),
    )
    key_cols = ["scenario", "pair_id", "wind_speed", "wind_dir_deg"]
    if pair_df.empty or not set(key_cols + ["variant"]).issubset(pair_df.columns):
        return pd.DataFrame()

    rng = np.random.default_rng(seed)
    for comparison, a_name, b_name in BOOTSTRAP_CI_COMPARISONS:
        a = pair_df[pair_df["variant"] == a_name]
        b = pair_df[pair_df["variant"] == b_name]
        if a.empty or b.empty:
            continue
        merged = a.merge(b, on=key_cols, suffixes=("_a", "_b"))
        if merged.empty:
            continue
        for metric, higher_is_better in metrics:
            ca, cb = f"{metric}_a", f"{metric}_b"
            if ca not in merged.columns or cb not in merged.columns:
                continue
            for (scenario, wind_speed, wind_dir), sub in merged.groupby(["scenario", "wind_speed", "wind_dir_deg"]):
                diff = sub[ca].astype(float).to_numpy() - sub[cb].astype(float).to_numpy()
                diff = diff[np.isfinite(diff)]
                if len(diff) == 0:
                    continue
                if len(diff) == 1:
                    ci_low = ci_high = float(diff[0])
                else:
                    sample_idx = rng.integers(0, len(diff), size=(int(n_boot), len(diff)))
                    boot_means = diff[sample_idx].mean(axis=1)
                    ci_low, ci_high = np.percentile(boot_means, [2.5, 97.5])
                if higher_is_better:
                    ci_better = "A" if ci_low > 0 else ("B" if ci_high < 0 else "tie")
                else:
                    ci_better = "A" if ci_high < 0 else ("B" if ci_low > 0 else "tie")
                rows.append({
                    "comparison": comparison,
                    "variant_a": a_name,
                    "variant_b": b_name,
                    "scenario": int(scenario),
                    "wind_speed": float(wind_speed),
                    "wind_dir_deg": float(wind_dir),
                    "metric": metric,
                    "direction": "higher_better" if higher_is_better else "lower_better",
                    "mean_delta_a_minus_b": float(np.mean(diff)),
                    "median_delta_a_minus_b": float(np.median(diff)),
                    "ci95_low": float(ci_low),
                    "ci95_high": float(ci_high),
                    "ci_excludes_zero": bool(ci_low > 0 or ci_high < 0),
                    "better_by_ci": ci_better,
                    "n_pairs": int(len(diff)),
                    "bootstrap_samples": int(n_boot),
                })
    return pd.DataFrame(rows)


def _compute_failure_mode_summary(full_df: pd.DataFrame) -> pd.DataFrame:
    required = {"scenario", "variant", "wind_speed", "wind_dir_deg", "success", "failure_mode"}
    if full_df.empty or not required.issubset(full_df.columns):
        return pd.DataFrame()
    sub = full_df[~full_df["success"].astype(bool)].copy()
    if sub.empty:
        return pd.DataFrame(columns=[
            "scenario", "variant", "wind_speed", "wind_dir_deg", "failure_mode", "n", "strong_wind"
        ])
    sub["failure_mode"] = sub["failure_mode"].fillna("unknown").astype(str)
    sub["strong_wind"] = sub["wind_speed"].astype(float) >= 4.0
    out = (
        sub.groupby(["scenario", "variant", "wind_speed", "wind_dir_deg", "failure_mode", "strong_wind"], as_index=False)
        .size()
        .rename(columns={"size": "n"})
        .sort_values(["strong_wind", "scenario", "wind_dir_deg", "wind_speed", "variant", "failure_mode"])
    )
    return out


def _compute_qa_outputs(
    full_df: pd.DataFrame,
    scenarios: Sequence[int],
    pairs_by_scenario: Dict[int, int],
    seeds: Sequence[int],
    wind_speeds: Sequence[float],
    wind_dirs: Sequence[float],
    variants: Sequence[str],
) -> Tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    checks = []
    key_cols = ["scenario", "pair_id", "seed", "variant", "wind_speed", "wind_dir_deg"]
    expected_rows = []
    for sid in scenarios:
        for pair_id in range(1, int(pairs_by_scenario[int(sid)]) + 1):
            for wd in wind_dirs:
                for ws in wind_speeds:
                    for seed in seeds:
                        for variant in variants:
                            expected_rows.append({
                                "scenario": int(sid),
                                "pair_id": int(pair_id),
                                "seed": int(seed),
                                "variant": str(variant),
                                "wind_speed": float(ws),
                                "wind_dir_deg": float(wd),
                            })
    expected = pd.DataFrame(expected_rows)

    if full_df.empty or not set(key_cols).issubset(full_df.columns):
        checks.append({
            "check": "main_matrix_schema",
            "status": "FAIL",
            "details": "full_trials is empty or missing key columns",
        })
        return pd.DataFrame(checks), expected, pd.DataFrame()

    observed = full_df[key_cols].copy()
    observed["wind_speed"] = observed["wind_speed"].astype(float)
    observed["wind_dir_deg"] = observed["wind_dir_deg"].astype(float)
    observed_unique = observed.drop_duplicates()
    missing = expected.merge(observed_unique, on=key_cols, how="left", indicator=True)
    missing = missing[missing["_merge"] == "left_only"].drop(columns=["_merge"])
    duplicated = (
        observed.groupby(key_cols, as_index=False)
        .size()
        .rename(columns={"size": "n"})
    )
    duplicated = duplicated[duplicated["n"] > 1]

    checks.append({
        "check": "main_matrix_completeness",
        "status": "OK" if missing.empty else "FAIL",
        "details": f"expected={len(expected)}, observed_unique={len(observed_unique)}, missing={len(missing)}",
    })
    checks.append({
        "check": "main_matrix_duplicates",
        "status": "OK" if duplicated.empty else "WARN",
        "details": f"duplicate_keys={len(duplicated)}",
    })

    metric_cols = ["success", "collision", "timeout", "replan_rate", "trigger_count", "replan_time_ms"]
    missing_cols = [c for c in metric_cols if c not in full_df.columns]
    null_counts = {
        c: int(full_df[c].isna().sum())
        for c in metric_cols
        if c in full_df.columns
    }
    checks.append({
        "check": "core_metric_schema",
        "status": "OK" if not missing_cols and all(v == 0 for v in null_counts.values()) else "FAIL",
        "details": f"missing_cols={missing_cols}, null_counts={null_counts}",
    })

    optional_geom = ["length", "min_clearance", "smoothness", "cross_track_drift", "n_points"]
    geom_missing = [c for c in optional_geom if c not in full_df.columns]
    geom_nulls = {
        c: int(full_df[c].isna().sum())
        for c in optional_geom
        if c in full_df.columns
    }
    checks.append({
        "check": "executed_geometry_metrics",
        "status": "OK" if not geom_missing else "WARN",
        "details": f"missing_cols={geom_missing}, null_counts={geom_nulls}",
    })

    if "eval_source" in full_df.columns:
        source_counts = full_df["eval_source"].fillna("missing").value_counts().to_dict()
        eval_source = full_df["eval_source"].fillna("legacy_unmarked")
        fallback = full_df[eval_source.eq("path_fallback")]
        acceptable_fallback = fallback[
            fallback.get("n_points", pd.Series(index=fallback.index, dtype=float)).fillna(0).astype(float).le(0)
            & fallback.get("failure_mode", pd.Series(index=fallback.index, dtype=object)).isin(
                ["planner_fail", "planner_timeout", "missing_model", "timeout"]
            )
        ]
        bad_fallback = fallback.drop(index=acceptable_fallback.index, errors="ignore")
        unexpected_sources = sorted(
            set(eval_source.unique())
            - {"executed_path", "legacy_unmarked", "path_fallback"}
        )
        checks.append({
            "check": "dynamic_eval_source",
            "status": "OK" if bad_fallback.empty and not unexpected_sources else "WARN",
            "details": (
                f"eval_source_counts={source_counts}, "
                f"legacy_unmarked={int(eval_source.eq('legacy_unmarked').sum())}, "
                f"acceptable_path_fallback={len(acceptable_fallback)}, "
                f"bad_path_fallback={len(bad_fallback)}, "
                f"unexpected_sources={unexpected_sources}"
            ),
        })
    else:
        checks.append({
            "check": "dynamic_eval_source",
            "status": "OK",
            "details": "eval_source column absent in older runs; runner code path calls evaluate_with_executed_path for all variants",
        })

    if {"success", "collision", "timeout"}.issubset(full_df.columns):
        impossible = full_df[full_df["success"].astype(bool) & (full_df["collision"].astype(bool) | full_df["timeout"].astype(bool))]
        checks.append({
            "check": "outcome_flag_consistency",
            "status": "OK" if impossible.empty else "FAIL",
            "details": f"success_with_collision_or_timeout={len(impossible)}",
        })

    return pd.DataFrame(checks), missing, duplicated


def _write_qa_md(qa_df: pd.DataFrame, failure_df: pd.DataFrame, path: str) -> None:
    lines = ["# Patent Evidence QA Checklist", ""]
    if qa_df.empty:
        lines.append("No QA checks were generated.")
    else:
        lines.append("| Check | Status | Details |")
        lines.append("|---|---:|---|")
        for _, row in qa_df.iterrows():
            lines.append(f"| {row['check']} | {row['status']} | {row['details']} |")

    lines.extend(["", "## Strong-Wind Failure Modes", ""])
    if failure_df.empty:
        lines.append("No failed trials are available in the current result set.")
    else:
        strong = failure_df[failure_df["strong_wind"].astype(bool)] if "strong_wind" in failure_df.columns else failure_df
        top = strong.sort_values("n", ascending=False).head(20)
        lines.append("| Scenario | Variant | Wind | Dir | Failure | N |")
        lines.append("|---:|---|---:|---:|---|---:|")
        for _, row in top.iterrows():
            lines.append(
                f"| S{int(row['scenario'])} | {row['variant']} | {float(row['wind_speed']):.0f} | "
                f"{float(row['wind_dir_deg']):.0f} | {row['failure_mode']} | {int(row['n'])} |"
            )
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines).rstrip() + "\n")


def _write_claim_to_evidence_md(
    summary: pd.DataFrame,
    effect_size: pd.DataFrame,
    binary_df: pd.DataFrame,
    ci_df: pd.DataFrame,
    out_dir: str,
    path: str,
    sweeps_expected: bool = True,
) -> None:
    def _effect_hint(effect: str, metric: str) -> str:
        if effect_size.empty:
            return "pending"
        sub = effect_size[(effect_size["effect"] == effect) & (effect_size["metric"] == metric)]
        if sub.empty:
            return "pending"
        mean_delta = float(sub["mean_delta_a_minus_b"].mean())
        return f"mean delta {mean_delta:.4g}"

    def _ci_hint(comparison: str, metric: str) -> str:
        if ci_df.empty:
            return "pending"
        sub = ci_df[(ci_df["comparison"] == comparison) & (ci_df["metric"] == metric)]
        if sub.empty:
            return "pending"
        better_counts = sub["better_by_ci"].value_counts().to_dict()
        return f"CI better counts {better_counts}"

    self_name = os.path.basename(path)
    missing_outputs = [
        name for name in REQUIRED_FINAL_OUTPUTS
        if name != self_name
        and (sweeps_expected or name not in SWEEP_OUTPUTS)
        and not os.path.exists(os.path.join(out_dir, name))
    ]

    lines = [
        "# Claim-to-Evidence Map",
        "",
        "| Claim element | Evidence files | Primary metrics | Patent interpretation sentence |",
        "|---|---|---|---|",
        (
            "| Hierarchical RL waypoint + lower execution | `summary.csv`, `effect_size.csv`, "
            "`qa_checklist.md` | "
            f"`hierarchy_trigger`: {_effect_hint('hierarchy_trigger', 'SR')}; executed geometry QA | "
            "The method separates RL waypoint generation from lower-layer closed-loop execution and evaluates safety on the executed trajectory. |"
        ),
        (
            "| Event-triggered replanning (ETC) | `summary.csv`, `effect_size.csv`, `significance.md`, "
            "`threshold_sweep.csv`, `fig_threshold_sensitivity.png` | "
            f"`etc_blind/aware` replan-rate deltas; {_effect_hint('etc_aware', 'replan_rate')} | "
            "Event triggering reduces unnecessary replanning while preserving route completion under matched scenarios and winds. |"
        ),
        (
            "| Wind-aware state augmentation | `summary.csv`, `effect_size.csv`, `paired_binary.csv`, "
            "`fig_wind_speed_success.png` | "
            f"`wind_event`: {_effect_hint('wind_event', 'SR')}; binary paired success/collision tests | "
            "Wind-aware state information improves robustness under wind disturbance without changing the evaluation protocol. |"
        ),
        (
            "| Combined ETC x Wind-aware effect | `effect_size.csv`, `bootstrap_ci.csv`, "
            "`fig_pareto_sr_replan.png`, `fig_combo_ablation.png` | "
            f"`full_combo`: {_effect_hint('full_combo', 'SR')}; {_ci_hint('full_combo', 'SR')} | "
            "The combined system targets a Pareto advantage: higher or stable success with lower replanning burden than fixed-period blind replanning. |"
        ),
        (
            "| Periodic-frequency sensitivity | `periodic_sweep.csv`, `fig_periodic_sensitivity.png` | "
            "SR and replan_rate across h=3/5/10/20 | "
            "Fixed-period replanning is sensitive to the selected interval, supporting the event-triggered design choice. |"
        ),
        "",
        "## Output Readiness",
        "",
    ]
    if missing_outputs:
        lines.append("Missing or not-yet-produced files:")
        for name in missing_outputs:
            lines.append(f"- `{name}`")
    else:
        if sweeps_expected:
            lines.append("All required final evidence files are present.")
        else:
            lines.append("All required final evidence files for this no-sweep run are present.")

    if not binary_df.empty:
        sig_binary = int(binary_df["significant"].astype(bool).sum()) if "significant" in binary_df.columns else 0
        lines.extend(["", f"Binary paired tests with p<0.05: {sig_binary}."])
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines).rstrip() + "\n")


def _write_significance_md(
    sig_df: pd.DataFrame,
    path: str,
    binary_df: Optional[pd.DataFrame] = None,
    ci_df: Optional[pd.DataFrame] = None,
) -> None:
    lines = ["# Patent Evidence Paired Significance", ""]
    if sig_df.empty:
        lines.append("No paired significance rows were generated.")
    else:
        lines.append("## Wilcoxon Continuous Metrics")
        lines.append("")
        for (comparison, scenario), sub in sig_df.groupby(["comparison", "scenario"]):
            lines.append(f"### {comparison} | S{scenario}")
            for _, row in sub.sort_values(["wind_dir_deg", "wind_speed", "metric"]).iterrows():
                lines.append(
                    f"- wd={row['wind_dir_deg']:.0f}, ws={row['wind_speed']:.1f}, "
                    f"{row['metric']}: n={int(row['n_pairs'])}, p={row['p_value']:.4g}, "
                    f"median_delta={row['median_delta']:.4g}, better={row['better']}"
                )
            lines.append("")

    if binary_df is not None and not binary_df.empty:
        lines.append("## Paired Binary Success/Collision")
        lines.append("")
        for (comparison, scenario), sub in binary_df.groupby(["comparison", "scenario"]):
            lines.append(f"### {comparison} | S{scenario}")
            for _, row in sub.sort_values(["wind_dir_deg", "wind_speed", "metric"]).iterrows():
                lines.append(
                    f"- wd={row['wind_dir_deg']:.0f}, ws={row['wind_speed']:.1f}, "
                    f"{row['metric']}: discordant={int(row['discordant_n'])}, "
                    f"A_wins={int(row['a_wins'])}, B_wins={int(row['b_wins'])}, "
                    f"p={row['p_value']:.4g}, better={row['better']}"
                )
            lines.append("")

    if ci_df is not None and not ci_df.empty:
        lines.append("## Bootstrap 95% Confidence Intervals")
        lines.append("")
        for (comparison, scenario), sub in ci_df.groupby(["comparison", "scenario"]):
            lines.append(f"### {comparison} | S{scenario}")
            for _, row in sub.sort_values(["wind_dir_deg", "wind_speed", "metric"]).iterrows():
                lines.append(
                    f"- wd={row['wind_dir_deg']:.0f}, ws={row['wind_speed']:.1f}, "
                    f"{row['metric']}: mean_delta={row['mean_delta_a_minus_b']:.4g}, "
                    f"CI95=[{row['ci95_low']:.4g}, {row['ci95_high']:.4g}], "
                    f"better_by_ci={row['better_by_ci']}"
                )
            lines.append("")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines).rstrip() + "\n")


def _save_csv(df: pd.DataFrame, path: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    df.to_csv(path, index=False)
    print(f"[save] {path} ({len(df)} rows)", flush=True)


def _trial_key_from_cfg(cfg: TrialConfig) -> Tuple[int, int, int, str, float, float, float, int]:
    return (
        int(cfg.scenario),
        int(cfg.pair_id),
        int(cfg.seed),
        str(cfg.variant),
        round(float(cfg.wind_speed), 6),
        round(float(cfg.wind_dir_deg), 6),
        round(float(cfg.trigger_threshold), 6),
        int(cfg.periodic_interval),
    )


def _trial_key_from_row(row: pd.Series) -> Tuple[int, int, int, str, float, float, float, int]:
    return (
        int(row["scenario"]),
        int(row["pair_id"]),
        int(row["seed"]),
        str(row["variant"]),
        round(float(row["wind_speed"]), 6),
        round(float(row["wind_dir_deg"]), 6),
        round(float(row.get("trigger_threshold", 25.0)), 6),
        int(row.get("periodic_interval", 5)),
    )


def _load_resume_trials(out_dir: str) -> Tuple[List[dict], set]:
    """Load completed main-matrix rows from final or partial CSV."""
    candidates = (
        os.path.join(out_dir, "full_trials.csv"),
        os.path.join(out_dir, "full_trials.partial.csv"),
    )
    for path in candidates:
        if not os.path.exists(path) or os.path.getsize(path) == 0:
            continue
        try:
            df = pd.read_csv(path)
        except Exception as exc:
            print(f"[resume] could not read {path}: {exc}", flush=True)
            continue
        required = {"scenario", "pair_id", "seed", "variant", "wind_speed", "wind_dir_deg"}
        if not required.issubset(df.columns):
            print(f"[resume] ignoring {path}: missing required columns", flush=True)
            continue
        # Keep the last row for a key in case a partial file was manually merged.
        key_series = df.apply(_trial_key_from_row, axis=1)
        df = df.assign(_resume_key=key_series)
        df = df.drop_duplicates("_resume_key", keep="last")
        keys = set(df["_resume_key"].tolist())
        rows = df.drop(columns=["_resume_key"]).to_dict("records")
        print(f"[resume] loaded {len(rows)} completed rows from {path}", flush=True)
        return rows, keys
    return [], set()


def _sweep_key_from_row(row: pd.Series, key_cols: Sequence[str]) -> Tuple:
    key = []
    for col in key_cols:
        val = row[col]
        if col in {"scenario", "pair_id", "seed", "periodic_interval_sweep"}:
            key.append(int(val))
        elif col in {"wind_speed", "wind_dir_deg", "threshold"}:
            key.append(round(float(val), 6))
        else:
            key.append(str(val))
    return tuple(key)


def _load_resume_sweep(out_dir: str, file_stem: str, key_cols: Sequence[str]) -> Tuple[List[dict], set]:
    candidates = (
        os.path.join(out_dir, f"{file_stem}_trials.csv"),
        os.path.join(out_dir, f"{file_stem}_trials.partial.csv"),
    )
    for path in candidates:
        if not os.path.exists(path) or os.path.getsize(path) == 0:
            continue
        try:
            df = pd.read_csv(path)
        except Exception as exc:
            print(f"[resume] could not read {path}: {exc}", flush=True)
            continue
        if not set(key_cols).issubset(df.columns):
            print(f"[resume] ignoring {path}: missing sweep key columns", flush=True)
            continue
        key_series = df.apply(lambda r: _sweep_key_from_row(r, key_cols), axis=1)
        df = df.assign(_resume_key=key_series)
        df = df.drop_duplicates("_resume_key", keep="last")
        keys = set(df["_resume_key"].tolist())
        rows = df.drop(columns=["_resume_key"]).to_dict("records")
        print(f"[resume] loaded {len(rows)} completed {file_stem} rows from {path}", flush=True)
        return rows, keys
    return [], set()


def _plot_pareto(summary: pd.DataFrame, out_dir: str, primary_wind_dir: float) -> None:
    sub = summary[np.isclose(summary["wind_dir_deg"], float(primary_wind_dir))]
    if sub.empty:
        return
    fig, ax = plt.subplots(figsize=(8.0, 5.2))
    for variant, g in sub.groupby("variant"):
        ax.scatter(g["replan_rate"], g["SR"], s=46, label=variant, alpha=0.82)
        for _, row in g.iterrows():
            ax.annotate(
                f"S{int(row['scenario'])}/w{row['wind_speed']:.0f}",
                (row["replan_rate"], row["SR"]),
                fontsize=7,
                xytext=(3, 3),
                textcoords="offset points",
            )
    ax.set_xlabel("Replan rate")
    ax.set_ylabel("Success rate")
    ax.set_title(f"SR vs Replan Rate (wind dir {primary_wind_dir:.0f} deg)")
    ax.grid(True, linestyle="--", linewidth=0.4, alpha=0.35)
    ax.legend(fontsize=7, ncol=2)
    fig.tight_layout()
    fig.savefig(os.path.join(out_dir, "fig_pareto_sr_replan.png"), dpi=180)
    plt.close(fig)


def _plot_wind_success(summary: pd.DataFrame, out_dir: str, primary_wind_dir: float) -> None:
    sub = summary[np.isclose(summary["wind_dir_deg"], float(primary_wind_dir))]
    if sub.empty:
        return
    fig, axes = plt.subplots(1, max(1, sub["scenario"].nunique()), figsize=(10.0, 4.4), squeeze=False)
    for ax, (scenario, g_s) in zip(axes[0], sub.groupby("scenario")):
        for variant, g in g_s.groupby("variant"):
            g = g.sort_values("wind_speed")
            ax.plot(g["wind_speed"], g["SR"], marker="o", linewidth=1.6, label=variant)
        ax.set_title(f"S{int(scenario)}")
        ax.set_xlabel("Wind speed (m/s)")
        ax.set_ylabel("Success rate")
        ax.set_ylim(-0.03, 1.03)
        ax.grid(True, linestyle="--", linewidth=0.4, alpha=0.35)
    axes[0, -1].legend(fontsize=7, bbox_to_anchor=(1.04, 1.0), loc="upper left")
    fig.tight_layout()
    fig.savefig(os.path.join(out_dir, "fig_wind_speed_success.png"), dpi=180)
    plt.close(fig)


def _plot_combo_ablation(summary: pd.DataFrame, out_dir: str, primary_wind_dir: float) -> None:
    sub = summary[
        summary["variant"].isin(COMBO_VARIANTS)
        & np.isclose(summary["wind_dir_deg"], float(primary_wind_dir))
    ]
    if sub.empty:
        return
    # Prefer strong wind; fall back to the largest available speed.
    target_ws = 4.0 if np.any(np.isclose(sub["wind_speed"], 4.0)) else float(sub["wind_speed"].max())
    sub = sub[np.isclose(sub["wind_speed"], target_ws)]
    labels = list(COMBO_VARIANTS)
    x = np.arange(len(labels))
    width = 0.34
    fig, ax = plt.subplots(figsize=(8.6, 4.6))
    for offset, (scenario, g_s) in zip([-width / 2, width / 2], sub.groupby("scenario")):
        means = []
        for label in labels:
            val = g_s[g_s["variant"] == label]["SR"]
            means.append(float(val.iloc[0]) if not val.empty else np.nan)
        ax.bar(x + offset, means, width=width, label=f"S{int(scenario)}")
    ax.set_xticks(x)
    ax.set_xticklabels(labels, rotation=20, ha="right")
    ax.set_ylabel("Success rate")
    ax.set_ylim(0, 1.05)
    ax.set_title(f"Periodic/Event x Blind/Aware Ablation (ws={target_ws:.0f}, wd={primary_wind_dir:.0f})")
    ax.grid(True, axis="y", linestyle="--", linewidth=0.4, alpha=0.35)
    ax.legend()
    fig.tight_layout()
    fig.savefig(os.path.join(out_dir, "fig_combo_ablation.png"), dpi=180)
    plt.close(fig)


def _plot_threshold_sensitivity(threshold_df: pd.DataFrame, out_dir: str) -> None:
    if threshold_df.empty:
        return
    fig, axes = plt.subplots(1, 2, figsize=(10.0, 4.4))
    for (actor, scenario), g in threshold_df.groupby(["actor_kind", "scenario"]):
        g_main = g.groupby("threshold", as_index=False).agg(SR=("SR", "mean"), replan_rate=("replan_rate", "mean"))
        axes[0].plot(g_main["threshold"], g_main["SR"], marker="o", label=f"{actor}-S{int(scenario)}")
        axes[1].plot(g_main["threshold"], g_main["replan_rate"], marker="o", label=f"{actor}-S{int(scenario)}")
    axes[0].set_title("Threshold vs SR")
    axes[0].set_xlabel("Distance threshold")
    axes[0].set_ylabel("Success rate")
    axes[1].set_title("Threshold vs Replan Rate")
    axes[1].set_xlabel("Distance threshold")
    axes[1].set_ylabel("Replan rate")
    for ax in axes:
        ax.grid(True, linestyle="--", linewidth=0.4, alpha=0.35)
        ax.legend(fontsize=7)
    fig.tight_layout()
    fig.savefig(os.path.join(out_dir, "fig_threshold_sensitivity.png"), dpi=180)
    plt.close(fig)


def _plot_periodic_sensitivity(periodic_df: pd.DataFrame, out_dir: str) -> None:
    if periodic_df.empty:
        return
    if "periodic_interval_sweep" not in periodic_df.columns:
        return
    fig, axes = plt.subplots(1, 2, figsize=(10.0, 4.4))
    for (actor, scenario), g in periodic_df.groupby(["actor_kind", "scenario"]):
        g_main = (
            g.groupby("periodic_interval_sweep", as_index=False)
            .agg(SR=("SR", "mean"), replan_rate=("replan_rate", "mean"))
            .sort_values("periodic_interval_sweep")
        )
        axes[0].plot(
            g_main["periodic_interval_sweep"],
            g_main["SR"],
            marker="o",
            label=f"{actor}-S{int(scenario)}",
        )
        axes[1].plot(
            g_main["periodic_interval_sweep"],
            g_main["replan_rate"],
            marker="o",
            label=f"{actor}-S{int(scenario)}",
        )
    axes[0].set_title("Periodic Interval vs SR")
    axes[0].set_xlabel("Replan interval h")
    axes[0].set_ylabel("Success rate")
    axes[1].set_title("Periodic Interval vs Replan Rate")
    axes[1].set_xlabel("Replan interval h")
    axes[1].set_ylabel("Replan rate")
    for ax in axes:
        ax.grid(True, linestyle="--", linewidth=0.4, alpha=0.35)
        ax.legend(fontsize=7)
    fig.tight_layout()
    fig.savefig(os.path.join(out_dir, "fig_periodic_sensitivity.png"), dpi=180)
    plt.close(fig)


def _make_plots(
    summary: pd.DataFrame,
    threshold_df: pd.DataFrame,
    periodic_df: Optional[pd.DataFrame],
    out_dir: str,
    primary_wind_dir: float,
) -> None:
    os.makedirs(out_dir, exist_ok=True)
    _plot_pareto(summary, out_dir, primary_wind_dir)
    _plot_wind_success(summary, out_dir, primary_wind_dir)
    _plot_combo_ablation(summary, out_dir, primary_wind_dir)
    _plot_threshold_sensitivity(threshold_df, out_dir)
    if periodic_df is not None:
        _plot_periodic_sensitivity(periodic_df, out_dir)


def write_evidence_package(
    full_df: pd.DataFrame,
    pair_df: pd.DataFrame,
    summary: pd.DataFrame,
    effect_size: pd.DataFrame,
    significance: pd.DataFrame,
    threshold_summary: pd.DataFrame,
    periodic_summary: pd.DataFrame,
    out_dir: str,
    scenarios: Sequence[int],
    pairs_by_scenario: Dict[int, int],
    seeds: Sequence[int],
    wind_speeds: Sequence[float],
    wind_dirs: Sequence[float],
    variants: Sequence[str],
    primary_wind_dir: float,
    make_plots: bool = True,
    sweeps_expected: bool = True,
) -> None:
    binary_stats = _compute_paired_binary(full_df)
    _save_csv(binary_stats, os.path.join(out_dir, "paired_binary.csv"))

    bootstrap_ci = _compute_bootstrap_ci(pair_df)
    _save_csv(bootstrap_ci, os.path.join(out_dir, "bootstrap_ci.csv"))

    failure_summary = _compute_failure_mode_summary(full_df)
    _save_csv(failure_summary, os.path.join(out_dir, "failure_mode_summary.csv"))

    qa_df, missing_df, duplicate_df = _compute_qa_outputs(
        full_df,
        scenarios,
        pairs_by_scenario,
        seeds,
        wind_speeds,
        wind_dirs,
        variants,
    )
    _save_csv(qa_df, os.path.join(out_dir, "qa_checklist.csv"))
    _save_csv(missing_df, os.path.join(out_dir, "missing_main_configs.csv"))
    _save_csv(duplicate_df, os.path.join(out_dir, "duplicate_main_configs.csv"))
    _write_qa_md(qa_df, failure_summary, os.path.join(out_dir, "qa_checklist.md"))
    print(f"[save] {os.path.join(out_dir, 'qa_checklist.md')}", flush=True)

    _write_significance_md(
        significance,
        os.path.join(out_dir, "significance.md"),
        binary_df=binary_stats,
        ci_df=bootstrap_ci,
    )
    print(f"[save] {os.path.join(out_dir, 'significance.md')}", flush=True)

    if make_plots:
        _make_plots(summary, threshold_summary, periodic_summary, out_dir, primary_wind_dir)
        print(f"[save] figures -> {out_dir}", flush=True)

    _write_claim_to_evidence_md(
        summary,
        effect_size,
        binary_stats,
        bootstrap_ci,
        out_dir,
        os.path.join(out_dir, "claim_to_evidence.md"),
        sweeps_expected=sweeps_expected,
    )
    print(f"[save] {os.path.join(out_dir, 'claim_to_evidence.md')}", flush=True)


def _mode_defaults(args: argparse.Namespace) -> argparse.Namespace:
    if args.scenarios is None:
        args.scenarios = (3,) if args.mode == "smoke" else ((1, 2, 3, 4) if args.mode == "full" else (3, 4))
    if args.pairs is None:
        args.pairs = 2 if args.mode == "smoke" else 10
    if args.simple_pairs is None:
        args.simple_pairs = 2 if args.mode == "smoke" else 3
    if args.n_seeds is None:
        args.n_seeds = 2 if args.mode == "smoke" else 5
    if args.wind_speeds is None:
        args.wind_speeds = (0.0, 4.0) if args.mode == "smoke" else DEFAULT_WIND_SPEEDS
    if args.wind_dirs is None:
        args.wind_dirs = (90.0,) if args.mode == "smoke" else DEFAULT_WIND_DIRS
    if args.variants is None:
        args.variants = DEFAULT_VARIANTS
    if args.thresholds is None:
        args.thresholds = (20.0, 25.0, 30.0) if args.mode == "smoke" else DEFAULT_THRESHOLDS
    if args.periodic_intervals is None:
        args.periodic_intervals = (5, 10) if args.mode == "smoke" else DEFAULT_PERIODIC_INTERVALS
    if args.sweep_pairs is None:
        args.sweep_pairs = min(args.pairs, 2) if args.mode == "smoke" else args.pairs
    return args


def _build_pairs_by_scenario(args: argparse.Namespace) -> Dict[int, int]:
    out: Dict[int, int] = {}
    for sid in args.scenarios:
        out[int(sid)] = int(args.simple_pairs if int(sid) in (1, 2) else args.pairs)
    return out


def _iter_trial_configs(
    cases: Sequence[PairCase],
    variants: Sequence[str],
    seeds: Sequence[int],
    wind_speeds: Sequence[float],
    wind_dirs: Sequence[float],
) -> Iterable[TrialConfig]:
    for case in cases:
        for wd in wind_dirs:
            for ws in wind_speeds:
                for seed in seeds:
                    for variant in variants:
                        yield TrialConfig(
                            scenario=case.scenario,
                            pair_id=case.pair_id,
                            start=case.start,
                            end=case.end,
                            seed=int(seed),
                            wind_speed=float(ws),
                            wind_dir_deg=float(wd),
                            variant=variant,
                            trigger_threshold=25.0,
                            periodic_interval=5,
                        )


def _run_main_matrix(
    runner: PatentEvidenceRunner,
    cases: Sequence[PairCase],
    variants: Sequence[str],
    seeds: Sequence[int],
    wind_speeds: Sequence[float],
    wind_dirs: Sequence[float],
    out_dir: str,
    checkpoint_every: int,
    resume: bool,
    workers: int = 1,
) -> pd.DataFrame:
    configs = list(_iter_trial_configs(cases, variants, seeds, wind_speeds, wind_dirs))
    rows: List[dict]
    completed_keys: set
    if resume:
        rows, completed_keys = _load_resume_trials(out_dir)
    else:
        rows, completed_keys = [], set()

    skipped = 0
    t0 = time.perf_counter()
    pending: List[Tuple[int, TrialConfig]] = []
    pending_keys: Dict[int, Tuple] = {}
    for i, cfg in enumerate(configs, start=1):
        if _trial_key_from_cfg(cfg) in completed_keys:
            skipped += 1
            continue
        pending.append((i, cfg))
        pending_keys[i] = _trial_key_from_cfg(cfg)

    if workers <= 1:
        for i, cfg in pending:
            print(
                f"[trial {i}/{len(configs)}] S{cfg.scenario} pair={cfg.pair_id:02d} "
                f"seed={cfg.seed} ws={cfg.wind_speed:g} wd={cfg.wind_dir_deg:g} {cfg.variant}",
                flush=True,
            )
            row = runner.run_trial(cfg)
            rows.append(row)
            completed_keys.add(pending_keys[i])
            if checkpoint_every > 0 and i % checkpoint_every == 0:
                partial = pd.DataFrame(rows)
                _save_csv(partial, os.path.join(out_dir, "full_trials.partial.csv"))
    else:
        print(
            f"[main] running {len(pending)} pending configs with {workers} worker processes "
            f"(skipped {skipped} resumed configs)",
            flush=True,
        )
        done = 0
        with ProcessPoolExecutor(
            max_workers=int(workers),
            initializer=_init_sweep_worker,
            initargs=(runner.rrt_max_iter, runner.astar_grid_res, runner.baseline_timeout_s),
        ) as pool:
            futures = [pool.submit(_run_main_trial_task, task) for task in pending]
            for fut in as_completed(futures):
                task_idx, row = fut.result()
                rows.append(row)
                completed_keys.add(pending_keys[task_idx])
                done += 1
                print(f"[trial {task_idx}/{len(configs)}] done parallel={done}/{len(pending)}", flush=True)
                if checkpoint_every > 0 and done % checkpoint_every == 0:
                    partial = pd.DataFrame(rows)
                    _save_csv(partial, os.path.join(out_dir, "full_trials.partial.csv"))
    df = pd.DataFrame(rows)
    elapsed_min = (time.perf_counter() - t0) / 60.0
    print(
        f"[main] completed {len(df)} rows in {elapsed_min:.1f} min "
        f"(skipped {skipped} resumed configs)",
        flush=True,
    )
    return df


def _run_threshold_sweep(
    runner: PatentEvidenceRunner,
    cases: Sequence[PairCase],
    seeds: Sequence[int],
    wind_speeds: Sequence[float],
    primary_wind_dir: float,
    thresholds: Sequence[float],
    out_dir: str,
    checkpoint_every: int,
    resume: bool,
    workers: int = 1,
) -> pd.DataFrame:
    key_cols = ["scenario", "pair_id", "seed", "wind_speed", "wind_dir_deg", "actor_kind", "threshold"]
    rows, completed_keys = _load_resume_sweep(out_dir, "threshold_sweep", key_cols) if resume else ([], set())
    actors = ("wind_blind", "wind_aware")
    total = len(cases) * len(seeds) * len(wind_speeds) * len(thresholds) * len(actors)
    idx = 0
    skipped = 0
    pending: List[Tuple[int, PairCase, int, float, float, str, float]] = []
    pending_keys: Dict[int, Tuple] = {}
    for case in cases:
        for ws in wind_speeds:
            for seed in seeds:
                for actor in actors:
                    for th in thresholds:
                        idx += 1
                        key = (
                            int(case.scenario),
                            int(case.pair_id),
                            int(seed),
                            round(float(ws), 6),
                            round(float(primary_wind_dir), 6),
                            str(actor),
                            round(float(th), 6),
                        )
                        if key in completed_keys:
                            skipped += 1
                            continue
                        pending.append((idx, case, int(seed), float(ws), float(primary_wind_dir), str(actor), float(th)))
                        pending_keys[idx] = key

    if workers <= 1:
        for idx, case, seed, ws, wd, actor, th in pending:
            print(
                f"[threshold {idx}/{total}] S{case.scenario} pair={case.pair_id:02d} "
                f"seed={seed} ws={ws:g} actor={actor} th={th:g}",
                flush=True,
            )
            rows.append(runner.run_event_sweep_trial(case, seed, ws, wd, actor, th))
            completed_keys.add(pending_keys[idx])
            if checkpoint_every > 0 and idx % checkpoint_every == 0:
                _save_csv(pd.DataFrame(rows), os.path.join(out_dir, "threshold_sweep_trials.partial.csv"))
    else:
        print(
            f"[threshold] running {len(pending)} pending configs with {workers} worker processes "
            f"(skipped {skipped} resumed configs)",
            flush=True,
        )
        done = 0
        with ProcessPoolExecutor(
            max_workers=int(workers),
            initializer=_init_sweep_worker,
            initargs=(runner.rrt_max_iter, runner.astar_grid_res, runner.baseline_timeout_s),
        ) as pool:
            futures = [pool.submit(_run_event_sweep_task, task) for task in pending]
            for fut in as_completed(futures):
                task_idx, row = fut.result()
                rows.append(row)
                completed_keys.add(pending_keys[task_idx])
                done += 1
                print(f"[threshold {task_idx}/{total}] done parallel={done}/{len(pending)}", flush=True)
                if checkpoint_every > 0 and done % checkpoint_every == 0:
                    _save_csv(pd.DataFrame(rows), os.path.join(out_dir, "threshold_sweep_trials.partial.csv"))
    trial_df = pd.DataFrame(rows)
    _save_csv(trial_df, os.path.join(out_dir, "threshold_sweep_trials.csv"))
    print(f"[threshold] completed {len(trial_df)} rows (skipped {skipped} resumed configs)", flush=True)
    return _aggregate_summary(
        trial_df,
        ["scenario", "actor_kind", "threshold", "wind_speed", "wind_dir_deg"],
    )


def _run_periodic_sweep(
    runner: PatentEvidenceRunner,
    cases: Sequence[PairCase],
    seeds: Sequence[int],
    wind_speeds: Sequence[float],
    primary_wind_dir: float,
    intervals: Sequence[int],
    out_dir: str,
    checkpoint_every: int,
    resume: bool,
    workers: int = 1,
) -> pd.DataFrame:
    key_cols = ["scenario", "pair_id", "seed", "wind_speed", "wind_dir_deg", "actor_kind", "periodic_interval_sweep"]
    rows, completed_keys = _load_resume_sweep(out_dir, "periodic_sweep", key_cols) if resume else ([], set())
    actors = ("wind_blind", "wind_aware")
    total = len(cases) * len(seeds) * len(wind_speeds) * len(intervals) * len(actors)
    idx = 0
    skipped = 0
    pending: List[Tuple[int, PairCase, int, float, float, str, int]] = []
    pending_keys: Dict[int, Tuple] = {}
    for case in cases:
        for ws in wind_speeds:
            for seed in seeds:
                for actor in actors:
                    for interval in intervals:
                        idx += 1
                        key = (
                            int(case.scenario),
                            int(case.pair_id),
                            int(seed),
                            round(float(ws), 6),
                            round(float(primary_wind_dir), 6),
                            str(actor),
                            int(interval),
                        )
                        if key in completed_keys:
                            skipped += 1
                            continue
                        pending.append((idx, case, int(seed), float(ws), float(primary_wind_dir), str(actor), int(interval)))
                        pending_keys[idx] = key

    if workers <= 1:
        for idx, case, seed, ws, wd, actor, interval in pending:
            print(
                f"[periodic {idx}/{total}] S{case.scenario} pair={case.pair_id:02d} "
                f"seed={seed} ws={ws:g} actor={actor} h={interval}",
                flush=True,
            )
            rows.append(runner.run_periodic_sweep_trial(case, seed, ws, wd, actor, interval))
            completed_keys.add(pending_keys[idx])
            if checkpoint_every > 0 and idx % checkpoint_every == 0:
                _save_csv(pd.DataFrame(rows), os.path.join(out_dir, "periodic_sweep_trials.partial.csv"))
    else:
        print(
            f"[periodic] running {len(pending)} pending configs with {workers} worker processes "
            f"(skipped {skipped} resumed configs)",
            flush=True,
        )
        done = 0
        with ProcessPoolExecutor(
            max_workers=int(workers),
            initializer=_init_sweep_worker,
            initargs=(runner.rrt_max_iter, runner.astar_grid_res, runner.baseline_timeout_s),
        ) as pool:
            futures = [pool.submit(_run_periodic_sweep_task, task) for task in pending]
            for fut in as_completed(futures):
                task_idx, row = fut.result()
                rows.append(row)
                completed_keys.add(pending_keys[task_idx])
                done += 1
                print(f"[periodic {task_idx}/{total}] done parallel={done}/{len(pending)}", flush=True)
                if checkpoint_every > 0 and done % checkpoint_every == 0:
                    _save_csv(pd.DataFrame(rows), os.path.join(out_dir, "periodic_sweep_trials.partial.csv"))
    trial_df = pd.DataFrame(rows)
    _save_csv(trial_df, os.path.join(out_dir, "periodic_sweep_trials.csv"))
    print(f"[periodic] completed {len(trial_df)} rows (skipped {skipped} resumed configs)", flush=True)
    return _aggregate_summary(
        trial_df,
        ["scenario", "actor_kind", "periodic_interval_sweep", "wind_speed", "wind_dir_deg"],
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Patent evidence experiment runner")
    parser.add_argument("--mode", choices=("smoke", "main", "full"), default="smoke")
    parser.add_argument("--output-dir", default="results/patent_evidence")
    parser.add_argument("--scenarios", type=lambda s: tuple(int(x) for x in s.split(",") if x.strip()), default=None)
    parser.add_argument("--pairs", type=int, default=None)
    parser.add_argument("--simple-pairs", type=int, default=None)
    parser.add_argument("--sweep-pairs", type=int, default=None)
    parser.add_argument("--n-seeds", type=int, default=None)
    parser.add_argument("--wind-speeds", type=_parse_csv_floats, default=None)
    parser.add_argument("--wind-dirs", type=_parse_csv_floats, default=None)
    parser.add_argument("--primary-wind-dir", type=float, default=90.0)
    parser.add_argument("--variants", type=_parse_csv_strings, default=None)
    parser.add_argument("--thresholds", type=_parse_csv_floats, default=None)
    parser.add_argument("--periodic-intervals", type=_parse_csv_ints, default=None)
    parser.add_argument("--no-sweeps", action="store_true")
    parser.add_argument("--no-plots", action="store_true")
    parser.add_argument("--checkpoint-every", type=int, default=25)
    parser.add_argument("--rrt-max-iter", type=int, default=5000)
    parser.add_argument("--astar-grid-res", type=float, default=2.5)
    parser.add_argument("--baseline-timeout-s", type=float, default=300.0)
    parser.add_argument(
        "--force-cpu",
        action="store_true",
        help="Force PyTorch inference onto CPU. This is slower but avoids CUDA/context pressure during parallel sweeps.",
    )
    parser.add_argument(
        "--main-workers",
        type=int,
        default=1,
        help="Number of worker processes for the paired main matrix. Use 1 for serial execution.",
    )
    parser.add_argument(
        "--sweep-workers",
        type=int,
        default=1,
        help="Number of worker processes for threshold/periodic sweeps. Use 1 for serial execution.",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Load full_trials.csv/full_trials.partial.csv and skip completed main-matrix configs.",
    )
    args = _mode_defaults(parser.parse_args())

    invalid = sorted(set(args.variants) - set(DEFAULT_VARIANTS))
    if invalid:
        raise ValueError(f"Unknown variants: {invalid}")

    if args.force_cpu:
        os.environ["HIWA_FORCE_CPU"] = "1"
        os.environ["CUDA_VISIBLE_DEVICES"] = ""
        os.environ.setdefault("OMP_NUM_THREADS", "1")
        os.environ.setdefault("MKL_NUM_THREADS", "1")
        os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
        if TORCH_AVAILABLE:
            try:
                torch.set_num_threads(1)
                torch.set_num_interop_threads(1)
            except Exception:
                pass

    os.makedirs(args.output_dir, exist_ok=True)
    seeds = DEFAULT_SEEDS[: int(args.n_seeds)]
    pairs_by_scenario = _build_pairs_by_scenario(args)
    cases = _load_pairs(args.scenarios, pairs_by_scenario)

    print("=" * 78, flush=True)
    print("Patent evidence experiment", flush=True)
    print(f"mode={args.mode}", flush=True)
    print(f"out_dir={args.output_dir}", flush=True)
    print(f"scenarios={tuple(args.scenarios)} pairs_by_scenario={pairs_by_scenario}", flush=True)
    print(f"seeds={seeds}", flush=True)
    print(f"wind_speeds={tuple(args.wind_speeds)} wind_dirs={tuple(args.wind_dirs)}", flush=True)
    print(f"variants={tuple(args.variants)}", flush=True)
    print(f"main_workers={int(args.main_workers)}", flush=True)
    print(f"sweep_workers={int(args.sweep_workers)}", flush=True)
    print(f"force_cpu={bool(args.force_cpu)}", flush=True)
    print("=" * 78, flush=True)

    runner = PatentEvidenceRunner(
        rrt_max_iter=args.rrt_max_iter,
        astar_grid_res=args.astar_grid_res,
        baseline_timeout_s=args.baseline_timeout_s,
    )

    full_df = _run_main_matrix(
        runner,
        cases,
        args.variants,
        seeds,
        args.wind_speeds,
        args.wind_dirs,
        args.output_dir,
        args.checkpoint_every,
        args.resume,
        max(1, int(args.main_workers)),
    )
    full_path = os.path.join(args.output_dir, "full_trials.csv")
    _save_csv(full_df, full_path)

    pair_df = _pair_level(full_df)
    _save_csv(pair_df, os.path.join(args.output_dir, "pair_level.csv"))

    summary = _aggregate_summary(
        full_df,
        ["scenario", "variant", "wind_speed", "wind_dir_deg"],
    )
    _save_csv(summary, os.path.join(args.output_dir, "summary.csv"))

    effect_size = _compute_effect_sizes(pair_df)
    _save_csv(effect_size, os.path.join(args.output_dir, "effect_size.csv"))

    significance = _compute_significance(pair_df)
    _save_csv(significance, os.path.join(args.output_dir, "significance.csv"))

    threshold_summary = pd.DataFrame()
    periodic_summary = pd.DataFrame()
    if not args.no_sweeps:
        sweep_pairs_by_scenario = {
            int(sid): min(int(args.sweep_pairs), pairs_by_scenario[int(sid)])
            for sid in args.scenarios
            if int(sid) in (3, 4)
        }
        sweep_cases = _load_pairs(tuple(sweep_pairs_by_scenario.keys()), sweep_pairs_by_scenario) if sweep_pairs_by_scenario else []
        if sweep_cases:
            threshold_summary = _run_threshold_sweep(
                runner,
                sweep_cases,
                seeds,
                args.wind_speeds,
                args.primary_wind_dir,
                args.thresholds,
                args.output_dir,
                args.checkpoint_every,
                args.resume,
                max(1, int(args.sweep_workers)),
            )
            _save_csv(threshold_summary, os.path.join(args.output_dir, "threshold_sweep.csv"))

            periodic_summary = _run_periodic_sweep(
                runner,
                sweep_cases,
                seeds,
                args.wind_speeds,
                args.primary_wind_dir,
                args.periodic_intervals,
                args.output_dir,
                args.checkpoint_every,
                args.resume,
                max(1, int(args.sweep_workers)),
            )
            _save_csv(periodic_summary, os.path.join(args.output_dir, "periodic_sweep.csv"))
        else:
            _save_csv(threshold_summary, os.path.join(args.output_dir, "threshold_sweep.csv"))
            _save_csv(periodic_summary, os.path.join(args.output_dir, "periodic_sweep.csv"))

    write_evidence_package(
        full_df,
        pair_df,
        summary,
        effect_size,
        significance,
        threshold_summary,
        periodic_summary,
        args.output_dir,
        args.scenarios,
        pairs_by_scenario,
        seeds,
        args.wind_speeds,
        args.wind_dirs,
        args.variants,
        args.primary_wind_dir,
        make_plots=not args.no_plots,
        sweeps_expected=not args.no_sweeps,
    )

    print("Done.", flush=True)


if __name__ == "__main__":
    main()
