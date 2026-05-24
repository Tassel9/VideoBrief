"""
MOEA-2DE 论文复现 — 主入口
运行 MOEA-2DE 算法求解 UAV 3D 路径规划问题并可视化结果
"""
import _path_setup  # noqa: F401
import sys
import os
import numpy as np

from config import Config
from problem.terrain import Terrain, create_terrain_scenario_1, create_terrain_scenario_2
from problem.uav_problem import UAVPathProblem
from algorithms.moea_2de import MOEA2DE
from utils.visualization import (
    plot_terrain_3d,
    plot_pareto_front,
    plot_convergence,
    plot_terrain_2d_contour,
)
from utils.metrics import hypervolume_2d, spacing


def run_experiment(scenario=1):
    """运行单个实验场景"""

    print(f"\n{'#' * 60}")
    print(f"# 场景 {scenario}")
    print(f"{'#' * 60}\n")

    # === 1. 创建地形 ===
    if scenario == 1:
        terrain = create_terrain_scenario_1()
    else:
        terrain = create_terrain_scenario_2()

    # === 2. 定义 UAV 路径规划问题 ===
    problem = UAVPathProblem(
        terrain=terrain,
        start=Config.START,
        end=Config.END,
        num_waypoints=Config.NUM_WAYPOINTS,
        z_min=Config.Z_MIN,
        z_max=Config.Z_MAX,
    )

    # === 3. 运行 MOEA-2DE ===
    algorithm = MOEA2DE(
        problem=problem,
        pop_size=Config.POP_SIZE,
        max_gen=Config.MAX_GEN,
        perturbation_interval=Config.PERTURBATION_INTERVAL,
        seed=Config.SEED,
    )
    pareto_pop, pareto_obj = algorithm.run(verbose=True)

    # === 4. 性能指标 ===
    print("\n--- 性能指标 ---")
    ref_point = np.array([pareto_obj[:, 0].max() * 1.2,
                          pareto_obj[:, 1].max() * 1.2])
    hv = hypervolume_2d(pareto_obj, ref_point)
    sp = spacing(pareto_obj)
    print(f"  Hypervolume (HV): {hv:.4f}")
    print(f"  Spacing (SP):     {sp:.4f}")
    print(f"  Pareto解数量:     {len(pareto_obj)}")

    # === 5. 选取代表性路径可视化 ===
    # 选3条路径：最短路径、最安全路径、折中路径
    paths = []
    path_labels = []

    if len(pareto_obj) > 0:
        # 最短路径（f1 最小）
        idx_shortest = np.argmin(pareto_obj[:, 0])
        paths.append(problem.decode(pareto_pop[idx_shortest]))
        path_labels.append(f'Shortest (f1={pareto_obj[idx_shortest, 0]:.1f})')

        # 最安全路径（f2 最小）
        idx_safest = np.argmin(pareto_obj[:, 1])
        paths.append(problem.decode(pareto_pop[idx_safest]))
        path_labels.append(f'Safest (f2={pareto_obj[idx_safest, 1]:.2f})')

        # 折中路径（归一化后两个目标之和最小）
        if len(pareto_obj) > 2:
            obj_norm = pareto_obj.copy()
            for m in range(2):
                r = pareto_obj[:, m].max() - pareto_obj[:, m].min()
                if r > 1e-12:
                    obj_norm[:, m] = (pareto_obj[:, m] - pareto_obj[:, m].min()) / r
            idx_balanced = np.argmin(obj_norm.sum(axis=1))
            paths.append(problem.decode(pareto_pop[idx_balanced]))
            path_labels.append(f'Balanced')

    # === 6. 可视化 ===
    save_dir = os.path.join(Config.RESULTS_DIR, f"scenario_{scenario}")

    # 3D 地形 + 路径
    plot_terrain_3d(
        terrain, paths, path_labels,
        title=f"Scenario {scenario}: 3D Terrain & UAV Paths",
        save_path=os.path.join(save_dir, "terrain_3d.png") if Config.SAVE_FIGURES else None,
    )

    # 2D 等高线 + 路径
    plot_terrain_2d_contour(
        terrain, paths, path_labels,
        title=f"Scenario {scenario}: Terrain Contour & Paths (Top View)",
        save_path=os.path.join(save_dir, "terrain_2d.png") if Config.SAVE_FIGURES else None,
    )

    # Pareto 前沿
    plot_pareto_front(
        pareto_obj,
        labels=["MOEA-2DE"],
        title=f"Scenario {scenario}: Pareto Front",
        save_path=os.path.join(save_dir, "pareto_front.png") if Config.SAVE_FIGURES else None,
    )

    # 收敛曲线
    plot_convergence(
        algorithm.history,
        title=f"Scenario {scenario}: Convergence Curves",
        save_path=os.path.join(save_dir, "convergence.png") if Config.SAVE_FIGURES else None,
    )

    return pareto_pop, pareto_obj, algorithm.history


def main():
    """主函数"""
    import matplotlib
    matplotlib.use('Agg')  # 非交互模式，直接保存图片

    print("=" * 60)
    print("  MOEA-2DE 论文复现")
    print("  UAV 3D 路径规划多目标优化")
    print("=" * 60)

    # 运行场景1
    pop1, obj1, hist1 = run_experiment(scenario=1)

    # 运行场景2
    pop2, obj2, hist2 = run_experiment(scenario=2)

    print("\n" + "=" * 60)
    print("  所有实验完成！")
    print(f"  结果已保存到 {Config.RESULTS_DIR}/ 目录")
    print("=" * 60)


if __name__ == "__main__":
    main()
