"""L3 Wind-Risk ASAC Planner training entry.

This trains a 42D actor and saves it separately from the 37D wind-blind and
39D wind-aware actors.

Usage:
    python train_planner_windrisk.py --episodes 20000
    python train_planner_windrisk.py --smoke
"""
from __future__ import annotations

import argparse
import os

import numpy as np
import torch

from config import PlannerConfig
from problem.terrain import (
    create_terrain_scenario_1,
    create_terrain_scenario_2,
    create_terrain_scenario_3,
    create_terrain_scenario_4,
)
from rl.train_planner import init_windrisk_actor_from_windaware, train_planner


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--episodes', type=int, default=20000)
    ap.add_argument('--seed', type=int, default=42)
    ap.add_argument('--lr', type=float, default=1e-4,
                    help='fine-tune learning rate; default is lower than base SAC training')
    ap.add_argument('--warmup-steps', type=int, default=None,
                    help='default 0 with warm-start, otherwise PlannerConfig.WARMUP_STEPS')
    ap.add_argument('--smoke', action='store_true',
                    help='5000 ep smoke run')
    ap.add_argument('--init-only', action='store_true',
                    help='write a 42D wind-risk actor from the 39D wind-aware actor and exit')
    ap.add_argument('--no-warm-start', action='store_true',
                    help='train from random initialization instead of the wind-aware actor')
    ap.add_argument('--warm-start-from', default='',
                    help='source 39D actor path; defaults to rl_models/planner_actor_windaware.pth')
    ap.add_argument('--output-name', default=PlannerConfig.WINDRISK_MODEL_NAME,
                    help='output actor filename under rl_models')
    ap.add_argument('--log-name', default=PlannerConfig.WINDRISK_LOG_NAME,
                    help='training log filename under rl_models')
    args = ap.parse_args()

    if args.smoke:
        args.episodes = 5000

    warm_start_path = None
    if not args.no_warm_start:
        warm_start_path = args.warm_start_from or os.path.join(
            PlannerConfig.MODEL_DIR, PlannerConfig.WINDAWARE_MODEL_NAME)
    if args.warmup_steps is None:
        args.warmup_steps = 0 if warm_start_path else PlannerConfig.WARMUP_STEPS

    np.random.seed(args.seed)
    torch.manual_seed(args.seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(args.seed)

    print(f"[L3 wind-risk] CUDA available: {torch.cuda.is_available()}")
    if torch.cuda.is_available():
        print(f"[L3 wind-risk] GPU: {torch.cuda.get_device_name(0)}")
    print(f"[L3 wind-risk] episodes={args.episodes}, seed={args.seed}")
    print(f"[L3 wind-risk] lr={args.lr}, warmup_steps={args.warmup_steps}")
    if warm_start_path:
        print(f"[L3 wind-risk] warm-start from: {warm_start_path}")

    if args.init_only:
        output_path = os.path.join(PlannerConfig.MODEL_DIR, args.output_name)
        init_windrisk_actor_from_windaware(
            source_path=warm_start_path,
            output_path=output_path,
        )
        print("[L3 wind-risk] init-only done.")
        return

    terrains = {
        1: create_terrain_scenario_1(),
        2: create_terrain_scenario_2(),
        3: create_terrain_scenario_3(freeze_dynamic=False),
        4: create_terrain_scenario_4(freeze_dynamic=False),
    }

    train_planner(
        terrains,
        episodes=args.episodes,
        lr=args.lr,
        warmup_steps=args.warmup_steps,
        verbose=True,
        wind_risk_aware=True,
        model_filename=args.output_name,
        log_filename=args.log_name,
        warm_start_model_path=warm_start_path,
        warm_start_state_dim=PlannerConfig.STATE_DIM_WINDAWARE,
        seed=args.seed,
    )

    print(f"[L3 wind-risk] done. saved -> rl_models/{args.output_name}")


if __name__ == '__main__':
    main()
