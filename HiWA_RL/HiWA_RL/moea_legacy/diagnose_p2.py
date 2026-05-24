"""
P2 诊断脚本 —— 收集 MOEA-2DE paper_mode 的 baseline 数据
输出：KLD 序列、策略分布、key_dims、可行解比例、收敛/多样性代的子代可行率
用法：python diagnose_p2.py
"""
import _path_setup  # noqa: F401
import sys, os
import numpy as np

from config import Config, PaperConfig
from problem.terrain import create_terrain_scenario_1
from problem.uav_problem import UAVPathProblem
from operators.dimensional_perturbation import (
    compute_population_sensitivity, identify_key_dimensions,
)
from operators.discrepancy_evolution import (
    compute_kld, determine_strategy, generate_offspring_paper,
)
from utils.moo_utils import environmental_selection

# ── 参数 ──
SEED = 42
N = 50
G = 200

terrain = create_terrain_scenario_1()
problem = UAVPathProblem(
    terrain=terrain, start=PaperConfig.START, end=PaperConfig.END,
    num_waypoints=PaperConfig.RUGGED_WAYPOINTS,
    z_min=PaperConfig.Z_MIN, z_max=PaperConfig.Z_MAX,
    num_objectives=2,
    n_trajectory=PaperConfig.RUGGED_TRAJECTORY,
    paper_mode=True,
)

rng = np.random.default_rng(SEED)
population = problem.random_population(N, rng)
objectives, cvs = problem.evaluate_population(population)

# ── 维度敏感度（一次性）──
dim_sensitivity = compute_population_sensitivity(
    population, problem, sample_ratio=0.3, delta_ratio=0.01, rng=rng
)
key_dims, non_key_dims = identify_key_dimensions(dim_sensitivity)

print("=" * 70)
print("维度敏感度分析")
print("=" * 70)
for j in range(problem.n_var):
    wp_idx = j // 2
    coord = 'x' if j % 2 == 0 else 'z'
    marker = " ★ KEY" if j in key_dims else ""
    print(f"  dim {j:2d}  (wp{wp_idx} {coord})  sensitivity={dim_sensitivity[j]:.4f}{marker}")
print(f"\n  关键维度: {len(key_dims)}/{problem.n_var}  → {sorted(key_dims.tolist())}")

# ── 主循环：逐代记录 ──
prev_population = population.copy()
diff_history = []

kld_list = []
strategy_list = []
feasible_ratio_list = []
offspring_feasible_ratio_list = []
best_f1_list = []
best_f2_list = []

for gen in range(G):
    kld = compute_kld(prev_population, population)
    diff_history.append(kld)
    S_flag = determine_strategy(diff_history)

    offspring = generate_offspring_paper(
        population, objectives, cvs, problem,
        key_dims, S_flag, PaperConfig.SD, PaperConfig.ETA_C, PaperConfig.ETA_M, rng
    )
    off_obj, off_cvs = problem.evaluate_population(offspring)

    # 记录子代可行解比例
    off_feasible = (off_cvs <= 0).sum() / N

    prev_population = population.copy()
    merged_pop = np.vstack([population, offspring])
    merged_obj = np.vstack([objectives, off_obj])
    merged_cv = np.concatenate([cvs, off_cvs])
    population, objectives, cvs = environmental_selection(
        merged_pop, merged_obj, merged_cv, N
    )

    feasible_mask = cvs <= 0
    feasible_ratio = feasible_mask.sum() / N

    kld_list.append(kld)
    strategy_list.append('C' if S_flag else 'D')
    feasible_ratio_list.append(feasible_ratio)
    offspring_feasible_ratio_list.append(off_feasible)
    if feasible_mask.any():
        best_f1_list.append(objectives[feasible_mask, 0].min())
        best_f2_list.append(objectives[feasible_mask, 1].min())
    else:
        best_f1_list.append(float('inf'))
        best_f2_list.append(float('inf'))

# ── 输出汇总 ──
print("\n" + "=" * 70)
print("逐代 KLD + 策略 + 可行解比例")
print("=" * 70)
print(f"  {'Gen':>4}  {'KLD':>8}  {'S':>2}  {'Pop可行%':>8}  {'子代可行%':>8}  {'best_f1':>10}  {'best_f2':>10}")
for i in range(G):
    print(f"  {i:4d}  {kld_list[i]:8.4f}  {strategy_list[i]:>2}  "
          f"{feasible_ratio_list[i]:8.1%}  {offspring_feasible_ratio_list[i]:8.1%}  "
          f"{best_f1_list[i]:10.2f}  {best_f2_list[i]:10.2f}")

# ── 统计 ──
n_C = strategy_list.count('C')
n_D = strategy_list.count('D')
kld_arr = np.array(kld_list)

print("\n" + "=" * 70)
print("统计摘要")
print("=" * 70)
print(f"  策略分布: C(收敛)={n_C} 代 ({n_C/G:.1%}),  D(多样性)={n_D} 代 ({n_D/G:.1%})")
print(f"  KLD 范围: [{kld_arr.min():.4f}, {kld_arr.max():.4f}],  均值={kld_arr.mean():.4f},  std={kld_arr.std():.4f}")
print(f"  连续相同策略最长 run:")
max_run, cur_run, cur_s = 0, 1, strategy_list[0]
for i in range(1, G):
    if strategy_list[i] == cur_s:
        cur_run += 1
    else:
        max_run = max(max_run, cur_run)
        cur_run = 1
        cur_s = strategy_list[i]
max_run = max(max_run, cur_run)
print(f"    最长连续 run = {max_run} 代")

off_feas_arr = np.array(offspring_feasible_ratio_list)
c_indices = [i for i, s in enumerate(strategy_list) if s == 'C']
d_indices = [i for i, s in enumerate(strategy_list) if s == 'D']
if c_indices:
    print(f"  收敛代子代可行率: 均值={off_feas_arr[c_indices].mean():.1%},  中位={np.median(off_feas_arr[c_indices]):.1%}")
if d_indices:
    print(f"  多样性代子代可行率: 均值={off_feas_arr[d_indices].mean():.1%},  中位={np.median(off_feas_arr[d_indices]):.1%}")

# 前10代 vs 后10代 f1 改善
if best_f1_list[9] != float('inf') and best_f1_list[-1] != float('inf'):
    early = np.mean(best_f1_list[:10])
    late = np.mean(best_f1_list[-10:])
    print(f"  f1 收敛: 前10代均值={early:.2f} → 后10代均值={late:.2f} (改善 {(early-late)/early:.1%})")

print("\n  完成。")
