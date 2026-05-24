"""Train a 39D wind-aware ASAC waypoint actor.

Default training uses body-frame wind components. Use ``--wind-frame world``
to train the experimental world-frame baseline required by the patent
wind-frame ablation.
"""
from __future__ import annotations

import argparse

import numpy as np
import torch

from config import PlannerConfig
from problem.terrain import (
    create_terrain_scenario_1,
    create_terrain_scenario_2,
    create_terrain_scenario_3,
    create_terrain_scenario_4,
)
from rl.train_planner import train_planner


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--episodes', type=int, default=20000)
    ap.add_argument('--seed', type=int, default=42)
    ap.add_argument('--smoke', action='store_true',
                    help='5000 episode smoke run')
    ap.add_argument('--wind-frame', choices=('body', 'world'), default='body',
                    help='wind state encoding for the 39D actor')
    args = ap.parse_args()

    if args.smoke:
        args.episodes = 5000

    np.random.seed(args.seed)
    torch.manual_seed(args.seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(args.seed)

    print(f"[L2 wind-aware] CUDA available: {torch.cuda.is_available()}")
    if torch.cuda.is_available():
        print(f"[L2 wind-aware] GPU: {torch.cuda.get_device_name(0)}")
    print(f"[L2 wind-aware] episodes={args.episodes}, seed={args.seed}")
    print(f"[L2 wind-aware] wind_frame={args.wind_frame}")

    terrains = {
        1: create_terrain_scenario_1(),
        2: create_terrain_scenario_2(),
        3: create_terrain_scenario_3(freeze_dynamic=False),
        4: create_terrain_scenario_4(freeze_dynamic=False),
    }

    model_name = (PlannerConfig.WINDWORLD_MODEL_NAME
                  if args.wind_frame == 'world'
                  else PlannerConfig.WINDAWARE_MODEL_NAME)
    log_name = (PlannerConfig.WINDWORLD_LOG_NAME
                if args.wind_frame == 'world'
                else PlannerConfig.WINDAWARE_LOG_NAME)

    train_planner(
        terrains,
        episodes=args.episodes,
        verbose=True,
        wind_aware=True,
        wind_frame=args.wind_frame,
        model_filename=model_name,
        log_filename=log_name,
        seed=args.seed,
    )

    print(f"[L2 wind-aware] done. saved -> rl_models/{model_name}")


if __name__ == '__main__':
    main()
