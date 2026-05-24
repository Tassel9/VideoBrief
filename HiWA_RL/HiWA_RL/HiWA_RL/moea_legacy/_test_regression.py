"""M7 回归冒烟测试 — 验证所有修改不破坏运行"""
import sys, os
# 切换到项目根目录确保相对路径正确
os.chdir(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _path_setup  # noqa
import numpy as np
from main_experiment import (
    run_config_A, run_config_D, prepare_planner,
    SCENARIOS, compute_statistics,
)

terrain = SCENARIOS[1]()
planner = prepare_planner()

starts = [(240.0, 240.0, 60.0)]
ends = [(760.0, 760.0, 60.0)]
seeds = [42, 123]

results_list = []
for s, e in zip(starts, ends):
    for seed in seeds:
        np.random.seed(seed)
        r = {}
        r['A'] = run_config_A(terrain, 2, seed=seed, start=s, end=e)
        r['D'] = run_config_D(terrain, 2, planner, start=s, end=e)
        results_list.append(r)

stats = compute_statistics(results_list)
print("\n=== Stats OK ===")
for cfg in ['A', 'D']:
    hv_info = stats[cfg]['hv']
    m, sd = hv_info['mean'], hv_info['std']
    print(f"  {cfg}: HV = {m:.4f} +/- {sd:.4f}")
print("Regression test PASSED")
