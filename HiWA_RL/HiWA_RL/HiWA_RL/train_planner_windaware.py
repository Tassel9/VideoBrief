"""L2 Wind-Aware ASAC Planner — GPU 训练入口。

不覆盖原 37D 模型 (planner_actor.pth)；保存到 planner_actor_windaware.pth。

Usage:
    python train_planner_windaware.py                    # 默认 20000 ep
    python train_planner_windaware.py --episodes 5000    # smoke
    python train_planner_windaware.py --seed 123
"""
from __future__ import annotations

import argparse
import os

import numpy as np
import torch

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
                    help='5000 ep smoke run')
    args = ap.parse_args()

    if args.smoke:
        args.episodes = 5000

    # Seed 全栈
    np.random.seed(args.seed)
    torch.manual_seed(args.seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(args.seed)

    print(f"[L2 wind-aware] CUDA available: {torch.cuda.is_available()}")
    if torch.cuda.is_available():
        print(f"[L2 wind-aware] GPU: {torch.cuda.get_device_name(0)}")
    print(f"[L2 wind-aware] episodes={args.episodes}, seed={args.seed}")

    # S3/S4 必须 freeze_dynamic=False —— 训练时威胁需要真动
    terrains = {
        1: create_terrain_scenario_1(),
        2: create_terrain_scenario_2(),
        3: create_terrain_scenario_3(freeze_dynamic=False),
        4: create_terrain_scenario_4(freeze_dynamic=False),
    }

    train_planner(
        terrains,
        episodes=args.episodes,
        verbose=True,
        wind_aware=True,
        seed=args.seed,
    )

    print("[L2 wind-aware] done. saved → rl_models/planner_actor_windaware.pth")


if __name__ == '__main__':
    main()
