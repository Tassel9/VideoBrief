"""
纯 RL 实验图表生成。

读取 run_experiment_rl.py 输出的 CSV，生成论文所需图表：
  Fig 1: 3D 路径对比 (每场景 4 算法叠加)
  Fig 2: 箱线图 (SR, Length, Altitude, Clearance)
  Fig 3: 推理时间柱状图
  Fig 4: 消融雷达图
  Fig 5: Planner 训练曲线

用法:
  python generate_rl_figures.py                          # 默认读取 results/rl_experiment/
  python generate_rl_figures.py --input results/rl_experiment --output figures/
"""

import os
import sys
import argparse
import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

from config import Config, PaperConfig
from problem.terrain import (
    create_terrain_scenario_1, create_terrain_scenario_2,
    create_terrain_scenario_3, create_terrain_scenario_4,
)
from utils.visualization import plot_terrain_3d, plot_radar_chart

SCENARIOS = {
    1: create_terrain_scenario_1,
    2: create_terrain_scenario_2,
    3: create_terrain_scenario_3,
    4: create_terrain_scenario_4,
}

ALG_COLORS = {
    'TAP (Ours)': '#e74c3c',
    'Flat ASAC': '#3498db',
    'Flat PPO': '#9b59b6',
    'RRT*': '#2ecc71',
    'A*-3D': '#f39c12',
}

ALG_ORDER = ['TAP (Ours)', 'Flat ASAC', 'Flat PPO', 'RRT*', 'A*-3D']


def _draw_building(ax, bld):
    """在 3D 坐标系中绘制建筑物 (AABB 方块)."""
    x0, x1 = bld.x_range
    y0, y1 = bld.y_range
    z0, z1 = 0, bld.height
    from mpl_toolkits.mplot3d.art3d import Poly3DCollection
    verts = [
        [(x0,y0,z0),(x1,y0,z0),(x1,y1,z0),(x0,y1,z0)],
        [(x0,y0,z1),(x1,y0,z1),(x1,y1,z1),(x0,y1,z1)],
        [(x0,y0,z0),(x1,y0,z0),(x1,y0,z1),(x0,y0,z1)],
        [(x0,y1,z0),(x1,y1,z0),(x1,y1,z1),(x0,y1,z1)],
        [(x0,y0,z0),(x0,y1,z0),(x0,y1,z1),(x0,y0,z1)],
        [(x1,y0,z0),(x1,y1,z0),(x1,y1,z1),(x1,y0,z1)],
    ]
    ax.add_collection3d(Poly3DCollection(
        verts, alpha=0.25, facecolor='steelblue', edgecolor='gray', linewidth=0.3))


def _draw_skybridge(ax, sb):
    """在 3D 坐标系中绘制 Skybridge (AABB, z_base > 0)."""
    x0, x1 = sb.x_range
    y0, y1 = sb.y_range
    z0, z1 = sb.z_base, sb.z_top
    from mpl_toolkits.mplot3d.art3d import Poly3DCollection
    verts = [
        [(x0,y0,z0),(x1,y0,z0),(x1,y1,z0),(x0,y1,z0)],
        [(x0,y0,z1),(x1,y0,z1),(x1,y1,z1),(x0,y1,z1)],
        [(x0,y0,z0),(x1,y0,z0),(x1,y0,z1),(x0,y0,z1)],
        [(x0,y1,z0),(x1,y1,z0),(x1,y1,z1),(x0,y1,z1)],
        [(x0,y0,z0),(x0,y1,z0),(x0,y1,z1),(x0,y0,z1)],
        [(x1,y0,z0),(x1,y1,z0),(x1,y1,z1),(x1,y0,z1)],
    ]
    ax.add_collection3d(Poly3DCollection(
        verts, alpha=0.35, facecolor='orange', edgecolor='darkorange', linewidth=0.5))


def fig_3d_paths(df, output_dir):
    """Fig 1: 每个场景一张 3D 地形图，叠加各算法的一条代表路径。"""
    scenario_ids = sorted(df['scenario'].unique())
    n = len(scenario_ids)
    fig = plt.figure(figsize=(6 * n, 5))

    for idx, sid in enumerate(scenario_ids):
        terrain = SCENARIOS[sid]()
        ax = fig.add_subplot(1, n, idx + 1, projection='3d')

        # 画地形表面 (500×500m)
        x = np.linspace(0, 500, 120)
        y = np.linspace(0, 500, 120)
        X, Y = np.meshgrid(x, y)
        Z = np.vectorize(terrain.get_height)(X, Y)
        ax.plot_surface(X, Y, Z, alpha=0.3, cmap='terrain', linewidth=0)

        # 画建筑物
        for bld in terrain.buildings:
            _draw_building(ax, bld)

        # 画 Skybridge
        for sb in getattr(terrain, 'skybridges', []):
            _draw_skybridge(ax, sb)

        # 画禁飞区
        for nfz in terrain.no_fly_zones:
            u = np.linspace(0, 2 * np.pi, 40)
            v = np.linspace(nfz.z_range[0], nfz.z_range[1], 10)
            cx = nfz.center_xy[0] + nfz.radius * np.outer(np.cos(u), np.ones_like(v))
            cy = nfz.center_xy[1] + nfz.radius * np.outer(np.sin(u), np.ones_like(v))
            cz = np.outer(np.ones_like(u), v)
            ax.plot_surface(cx, cy, cz, alpha=0.15, color='red')

        # 叠加路径
        sub = df[df['scenario'] == sid]
        for alg_name in ALG_ORDER:
            alg_df = sub[sub['algorithm'] == alg_name]
            successes = alg_df[alg_df['success'] == True]
            if len(successes) == 0:
                continue
            # 选路径长度中位数对应的下标
            median_idx = successes['length'].sub(
                successes['length'].median()).abs().idxmin()
            row = successes.loc[median_idx]
            path_file = row.get('path_file', None)
            if path_file is not None and pd.notna(path_file) and os.path.exists(str(path_file)):
                path = np.load(str(path_file))
            else:
                continue
            ax.plot(path[:, 0], path[:, 1], path[:, 2],
                    linewidth=2, label=alg_name,
                    color=ALG_COLORS.get(alg_name, 'gray'))

        ax.set_title(f'Scenario {sid}', fontsize=12)
        ax.set_xlabel('X'); ax.set_ylabel('Y'); ax.set_zlabel('Z')
        if idx == 0:
            ax.legend(fontsize=8)

    plt.tight_layout()
    save_path = os.path.join(output_dir, 'fig_3d_paths.png')
    plt.savefig(save_path, dpi=200, bbox_inches='tight')
    plt.close()
    print(f"  Fig 3D paths → {save_path}")


def fig_boxplots(df, output_dir):
    """Fig 2: 箱线图。4 个指标 × 4 场景 = 4 × 4 子图。"""
    metrics = [
        ('SR_%', 'Success Rate (%)', True),
        ('length', 'Path Length (m)', False),
        ('altitude_cost', 'Altitude Cost', False),
        ('min_clearance', 'Min Clearance (m)', False),
    ]
    scenario_ids = sorted(df['scenario'].unique())
    n_scen = len(scenario_ids)
    n_met = len(metrics)

    fig, axes = plt.subplots(n_met, n_scen, figsize=(4 * n_scen, 3.5 * n_met),
                              squeeze=False)

    # 预先计算 SR (需要按 scenario+algorithm 聚合)
    df = df.copy()

    for mi, (col, ylabel, is_sr) in enumerate(metrics):
        for si, sid in enumerate(scenario_ids):
            ax = axes[mi][si]
            sub = df[df['scenario'] == sid]

            box_data = []
            labels = []
            colors = []
            for alg in ALG_ORDER:
                alg_df = sub[sub['algorithm'] == alg]
                if len(alg_df) == 0:
                    continue
                if is_sr:
                    vals = alg_df['success'].astype(float) * 100
                else:
                    vals = alg_df[alg_df['success'] == True][col]
                box_data.append(vals.values)
                labels.append(alg)
                colors.append(ALG_COLORS.get(alg, 'gray'))

            if not box_data:
                continue

            bp = ax.boxplot(box_data, labels=labels, patch_artist=True,
                           widths=0.6)
            for patch, c in zip(bp['boxes'], colors):
                patch.set_facecolor(c)
                patch.set_alpha(0.6)

            ax.set_title(f'S{sid}', fontsize=10)
            if si == 0:
                ax.set_ylabel(ylabel, fontsize=9)
            ax.tick_params(axis='x', rotation=30, labelsize=7)

    plt.tight_layout()
    save_path = os.path.join(output_dir, 'fig_boxplots.png')
    plt.savefig(save_path, dpi=200, bbox_inches='tight')
    plt.close()
    print(f"  Fig boxplots → {save_path}")


def fig_time_bar(df, output_dir):
    """Fig 3: 推理时间柱状图 (grouped bar)。"""
    scenario_ids = sorted(df['scenario'].unique())

    fig, ax = plt.subplots(figsize=(8, 4))
    x = np.arange(len(scenario_ids))
    width = 0.18
    offsets = np.arange(len(ALG_ORDER)) - (len(ALG_ORDER) - 1) / 2

    for i, alg in enumerate(ALG_ORDER):
        means = []
        stds = []
        for sid in scenario_ids:
            sub = df[(df['scenario'] == sid) & (df['algorithm'] == alg)]
            means.append(sub['time_ms'].mean() if len(sub) else 0)
            stds.append(sub['time_ms'].std() if len(sub) > 1 else 0)
        ax.bar(x + offsets[i] * width, means, width, yerr=stds,
               label=alg, color=ALG_COLORS.get(alg, 'gray'), alpha=0.8,
               capsize=3)

    ax.set_xticks(x)
    ax.set_xticklabels([f'S{s}' for s in scenario_ids])
    ax.set_ylabel('Inference Time (ms)')
    ax.set_title('Inference Time Comparison')
    ax.legend(fontsize=8)
    ax.set_yscale('log')

    plt.tight_layout()
    save_path = os.path.join(output_dir, 'fig_time_bar.png')
    plt.savefig(save_path, dpi=200, bbox_inches='tight')
    plt.close()
    print(f"  Fig time bar → {save_path}")


def fig_ablation_radar(ablation_df, output_dir):
    """Fig 4: 消融雷达图 (多维度对比)。"""
    if ablation_df is None or len(ablation_df) == 0:
        print("  [skip] No ablation data")
        return

    categories = ['SR', 'Length↓', 'Altitude↓', 'Clearance↑', 'Smoothness']
    variant_names = sorted(ablation_df['variant'].unique())

    metrics_dict = {}
    for v in variant_names:
        vdf = ablation_df[ablation_df['variant'] == v]
        sr = vdf['success'].mean() * 100
        s_ok = vdf[vdf['success'] == True]
        length = s_ok['length'].mean() if len(s_ok) else 0
        alt = s_ok['altitude_cost'].mean() if len(s_ok) else 0
        clr = s_ok['min_clearance'].mean() if len(s_ok) else 0
        smo = s_ok['smoothness'].mean() if len(s_ok) else 0

        # 归一化到 [0,1] 相对最优
        metrics_dict[v] = [sr, length, alt, clr, smo]

    # 自动归一化: 每个维度除以所有变体的最大值
    all_vals = np.array(list(metrics_dict.values()))
    maxs = all_vals.max(axis=0)
    maxs[maxs == 0] = 1
    for v in metrics_dict:
        arr = np.array(metrics_dict[v])
        # Length 和 Altitude 越小越好 → 反转
        arr[1] = maxs[1] / arr[1] if arr[1] > 0 else 0
        arr[2] = maxs[2] / arr[2] if arr[2] > 0 else 0
        # 其他越大越好 → 直接归一化
        arr[0] /= maxs[0] if maxs[0] > 0 else 1
        arr[3] /= maxs[3] if maxs[3] > 0 else 1
        arr[4] /= maxs[4] if maxs[4] > 0 else 1
        metrics_dict[v] = arr.tolist()

    plot_radar_chart(metrics_dict, categories,
                     title='Ablation Study',
                     save_path=os.path.join(output_dir, 'fig_ablation_radar.png'))
    print(f"  Fig ablation radar → {os.path.join(output_dir, 'fig_ablation_radar.png')}")


def fig_training_curves(log_dir, output_dir):
    """Fig 5: Planner 训练曲线 (从 JSON 日志)。"""
    import json as _json

    # 训练日志保存在 rl_models/ 目录
    log_path = os.path.join('rl_models', 'planner_train_log.json')
    if not os.path.exists(log_path):
        # fallback: 尝试 log_dir
        log_path = os.path.join(log_dir, 'planner_train_log.json')
    if not os.path.exists(log_path):
        print(f"  [skip] No training log found")
        return

    with open(log_path, 'r') as f:
        entries = _json.load(f)
    log = pd.DataFrame(entries)

    fig, axes = plt.subplots(1, 3, figsize=(15, 4))

    # Avg reward
    if 'episode' in log.columns and 'avg_reward' in log.columns:
        ax = axes[0]
        ax.plot(log['episode'], log['avg_reward'], color='blue', linewidth=1.5)
        ax.set_xlabel('Episode'); ax.set_ylabel('Avg Reward')
        ax.set_title('Episode Reward (100-ep avg)')
        ax.grid(alpha=0.3)

    # Success rate
    if 'episode' in log.columns and 'success_rate' in log.columns:
        ax = axes[1]
        ax.plot(log['episode'], log['success_rate'] * 100,
                color='green', linewidth=1.5)
        ax.set_xlabel('Episode'); ax.set_ylabel('SR (%)')
        ax.set_title('Success Rate')
        ax.set_ylim(0, 105)
        ax.grid(alpha=0.3)
        # 标注课程阶段切换
        if 'phase' in log.columns:
            phases = log['phase'].values
            for i in range(1, len(phases)):
                if phases[i] != phases[i - 1]:
                    ax.axvline(log['episode'].iloc[i], color='red',
                               linestyle='--', alpha=0.5)
                    ax.text(log['episode'].iloc[i], 102, phases[i],
                            fontsize=8, ha='left', color='red')

    # Alpha (entropy temperature)
    if 'episode' in log.columns and 'alpha' in log.columns:
        ax = axes[2]
        ax.plot(log['episode'], log['alpha'], color='orange', linewidth=1.5)
        ax.set_xlabel('Episode'); ax.set_ylabel('α')
        ax.set_title('Entropy Temperature α')
        ax.grid(alpha=0.3)

    plt.suptitle('Planner Training Curves', fontsize=14)
    plt.tight_layout()
    save_path = os.path.join(output_dir, 'fig_training_curves.png')
    plt.savefig(save_path, dpi=200, bbox_inches='tight')
    plt.close()
    print(f"  Fig training curves → {save_path}")


def fig_navigator_training(output_dir):
    """
    Fig 6: Navigator Training Curves — ASAC vs PPO on 4 scenarios.
    2×4 subplots: row0=Reward, row1=SR × 4 scenarios.
    """
    import json

    fig, axes = plt.subplots(2, 4, figsize=(18, 7))
    nav_types = [('ASAC', 'asac_actor', '#3498db'), ('PPO', 'ppo_actor', '#9b59b6')]

    for col, sid in enumerate([1, 2, 3, 4]):
        for nav_name, prefix, color in nav_types:
            log_path = os.path.join(Config.RL_MODEL_DIR,
                                    f'{prefix}_s{sid}_train_log.json')
            if not os.path.exists(log_path):
                continue
            with open(log_path, 'r') as f:
                log = json.load(f)
            eps = [e['episode'] for e in log]
            rewards = [e['reward'] for e in log]
            srs = [e['success_rate'] * 100 for e in log]

            axes[0, col].plot(eps, rewards, color=color, linewidth=1.2,
                              label=nav_name, alpha=0.85)
            axes[1, col].plot(eps, srs, color=color, linewidth=1.2,
                              label=nav_name, alpha=0.85)

        axes[0, col].set_title(f'Scenario {sid}', fontsize=11)
        axes[0, col].set_xlabel('Episode')
        axes[0, col].grid(alpha=0.3)
        axes[1, col].set_xlabel('Episode')
        axes[1, col].set_ylim(0, 105)
        axes[1, col].grid(alpha=0.3)

    axes[0, 0].set_ylabel('Avg Reward')
    axes[1, 0].set_ylabel('SR (%)')
    axes[0, 3].legend(fontsize=9)
    axes[1, 3].legend(fontsize=9)

    plt.suptitle('Navigator Training: ASAC vs PPO', fontsize=14)
    plt.tight_layout()
    save_path = os.path.join(output_dir, 'fig_navigator_training.png')
    plt.savefig(save_path, dpi=200, bbox_inches='tight')
    plt.close()
    print(f"  Fig navigator training → {save_path}")


def main():
    parser = argparse.ArgumentParser(description='Generate RL experiment figures')
    parser.add_argument('--input', type=str, default='results/rl_experiment')
    parser.add_argument('--output', type=str, default='figures')
    args = parser.parse_args()

    os.makedirs(args.output, exist_ok=True)

    # 主实验
    main_csv = os.path.join(args.input, 'main_results.csv')
    if os.path.exists(main_csv):
        print(f"Loading {main_csv} ...")
        df = pd.read_csv(main_csv)
        fig_boxplots(df, args.output)
        fig_time_bar(df, args.output)
        fig_3d_paths(df, args.output)
    else:
        print(f"  [skip] {main_csv} not found")

    # 消融
    abl_csv = os.path.join(args.input, 'ablation_results.csv')
    if os.path.exists(abl_csv):
        abl_df = pd.read_csv(abl_csv)
        fig_ablation_radar(abl_df, args.output)
    else:
        print(f"  [skip] {abl_csv} not found")

    # 训练曲线
    fig_training_curves(args.input, args.output)

    # Navigator 训练对比
    fig_navigator_training(args.output)

    print("\nAll figures generated.")


if __name__ == '__main__':
    main()
