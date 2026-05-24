"""
可视化工具：3D地形+路径、Pareto前沿、收敛曲线、论文级图表
"""
import numpy as np
import matplotlib.pyplot as plt
from mpl_toolkits.mplot3d import Axes3D  # noqa: F401
from mpl_toolkits.mplot3d.art3d import Poly3DCollection
import os

# 全局论文级设置
plt.rcParams.update({
    'font.size': 12,
    'axes.titlesize': 14,
    'axes.labelsize': 12,
    'legend.fontsize': 10,
    'figure.dpi': 150,
})


def plot_terrain_3d(terrain, paths=None, labels=None, title="3D Terrain & UAV Paths",
                    save_path=None):
    """
    绘制3D地形和UAV路径
    
    Parameters:
        terrain: Terrain 对象
        paths: list of (K, 3) 路径点数组，可同时绘制多条路径
        labels: 路径标签列表
        title: 图标题
        save_path: 保存路径（可选）
    """
    fig = plt.figure(figsize=(12, 8))
    ax = fig.add_subplot(111, projection='3d')

    # 降采样地形以提高渲染速度
    step = max(1, terrain.resolution // 100)
    X = terrain.X[::step, ::step]
    Y = terrain.Y[::step, ::step]
    Z = terrain.Z[::step, ::step]

    ax.plot_surface(X, Y, Z, cmap='terrain', alpha=0.6, edgecolor='none')

    # 绘制威胁源
    if hasattr(terrain, 'threat_sources'):
        for ts in terrain.threat_sources:
            u = np.linspace(0, 2 * np.pi, 30)
            v = np.linspace(0, np.pi, 15)
            r = ts.radius * 0.3  # 缩小半径用于可视化
            xs = ts.center[0] + r * np.outer(np.cos(u), np.sin(v))
            ys = ts.center[1] + r * np.outer(np.sin(u), np.sin(v))
            zs = ts.center[2] + r * np.outer(np.ones_like(u), np.cos(v))
            ax.plot_surface(xs, ys, zs, color='red', alpha=0.4)

    # 绘制禁飞区
    if hasattr(terrain, 'no_fly_zones'):
        for nfz in terrain.no_fly_zones:
            theta = np.linspace(0, 2 * np.pi, 30)
            cx, cy = nfz.center_xy
            r = nfz.radius
            z_lo, z_hi = nfz.z_range
            xc = cx + r * np.cos(theta)
            yc = cy + r * np.sin(theta)
            ax.plot(xc, yc, [z_lo] * len(theta), 'k--', alpha=0.5)
            ax.plot(xc, yc, [z_hi] * len(theta), 'k--', alpha=0.5)

    # 绘制建筑物（AABB 长方体）
    if hasattr(terrain, 'buildings'):
        for bld in terrain.buildings:
            x0, x1 = bld.x_range
            y0, y1 = bld.y_range
            h = bld.height
            verts = [
                [(x0,y0,0),(x1,y0,0),(x1,y1,0),(x0,y1,0)],
                [(x0,y0,h),(x1,y0,h),(x1,y1,h),(x0,y1,h)],
                [(x0,y0,0),(x1,y0,0),(x1,y0,h),(x0,y0,h)],
                [(x0,y1,0),(x1,y1,0),(x1,y1,h),(x0,y1,h)],
                [(x0,y0,0),(x0,y1,0),(x0,y1,h),(x0,y0,h)],
                [(x1,y0,0),(x1,y1,0),(x1,y1,h),(x1,y0,h)],
            ]
            ax.add_collection3d(Poly3DCollection(
                verts, alpha=0.35, facecolor='steelblue',
                edgecolor='midnightblue', linewidth=0.5))

    # 绘制路径
    if paths is not None:
        colors = ['red', 'blue', 'green', 'orange', 'purple']
        if labels is None:
            labels = [f'Path {i + 1}' for i in range(len(paths))]
        for i, path in enumerate(paths):
            color = colors[i % len(colors)]
            ax.plot(path[:, 0], path[:, 1], path[:, 2],
                    color=color, linewidth=2, marker='o', markersize=3,
                    label=labels[i])
            # 标记起点和终点
            ax.scatter(*path[0], color=color, s=80, marker='^', zorder=5)
            ax.scatter(*path[-1], color=color, s=80, marker='v', zorder=5)

    ax.set_xlabel('X')
    ax.set_ylabel('Y')
    ax.set_zlabel('Z (Height)')
    ax.set_title(title)
    if paths is not None:
        ax.legend()

    plt.tight_layout()
    if save_path:
        os.makedirs(os.path.dirname(save_path), exist_ok=True)
        plt.savefig(save_path, dpi=150, bbox_inches='tight')
    plt.show()


def plot_pareto_front(objectives_list, labels=None,
                      title="Pareto Front", save_path=None):
    """
    绘制 Pareto 前沿（2目标）
    
    Parameters:
        objectives_list: list of (N, 2) 目标值数组
        labels: 标签列表
    """
    fig, ax = plt.subplots(figsize=(8, 6))
    markers = ['o', 's', '^', 'D', 'v']
    colors = ['red', 'blue', 'green', 'orange', 'purple']

    if not isinstance(objectives_list, list):
        objectives_list = [objectives_list]
    if labels is None:
        labels = [f'Algorithm {i + 1}' for i in range(len(objectives_list))]

    for i, obj in enumerate(objectives_list):
        ax.scatter(obj[:, 0], obj[:, 1],
                   c=colors[i % len(colors)],
                   marker=markers[i % len(markers)],
                   s=30, alpha=0.7, label=labels[i])

    ax.set_xlabel('f1: Path Length')
    ax.set_ylabel('f2: Threat Cost')
    ax.set_title(title)
    ax.legend()
    ax.grid(True, alpha=0.3)

    plt.tight_layout()
    if save_path:
        os.makedirs(os.path.dirname(save_path), exist_ok=True)
        plt.savefig(save_path, dpi=150, bbox_inches='tight')
    plt.show()


def plot_convergence(history, title="Convergence Curves", save_path=None):
    """
    绘制收敛曲线（最优f1、最优f2、差异度、可行解比例）
    """
    fig, axes = plt.subplots(2, 2, figsize=(12, 8))

    gens = range(1, len(history['best_f1']) + 1)

    # 最优 f1
    ax = axes[0, 0]
    ax.plot(gens, history['best_f1'], 'r-', linewidth=1)
    ax.set_ylabel('Best f1 (Path Length)')
    ax.set_title('Best Path Length')
    ax.grid(True, alpha=0.3)

    # 最优 f2
    ax = axes[0, 1]
    ax.plot(gens, history['best_f2'], 'b-', linewidth=1)
    ax.set_ylabel('Best f2 (Threat Cost)')
    ax.set_title('Best Threat Cost')
    ax.grid(True, alpha=0.3)

    # 种群差异度
    ax = axes[1, 0]
    ax.plot(gens, history['discrepancy'], 'g-', linewidth=1)
    ax.set_xlabel('Generation')
    ax.set_ylabel('Population Discrepancy')
    ax.set_title('Population Discrepancy')
    ax.grid(True, alpha=0.3)

    # 可行解比例
    ax = axes[1, 1]
    ax.plot(gens, history['feasible_ratio'], 'm-', linewidth=1)
    ax.set_xlabel('Generation')
    ax.set_ylabel('Feasible Ratio')
    ax.set_title('Feasible Solution Ratio')
    ax.set_ylim(-0.05, 1.05)
    ax.grid(True, alpha=0.3)

    plt.suptitle(title, fontsize=14)
    plt.tight_layout()
    if save_path:
        os.makedirs(os.path.dirname(save_path), exist_ok=True)
        plt.savefig(save_path, dpi=150, bbox_inches='tight')
    plt.show()


def plot_terrain_2d_contour(terrain, paths=None, labels=None,
                            title="Terrain Contour & Paths", save_path=None):
    """
    绘制2D等高线图+路径（俯视图）
    """
    fig, ax = plt.subplots(figsize=(8, 8))

    step = max(1, terrain.resolution // 200)
    X = terrain.X[::step, ::step]
    Y = terrain.Y[::step, ::step]
    Z = terrain.Z[::step, ::step]

    contour = ax.contourf(X, Y, Z, levels=20, cmap='terrain', alpha=0.7)
    plt.colorbar(contour, ax=ax, label='Height')
    ax.contour(X, Y, Z, levels=10, colors='gray', linewidths=0.5, alpha=0.5)

    if paths is not None:
        colors = ['red', 'blue', 'green', 'orange', 'purple']
        if labels is None:
            labels = [f'Path {i + 1}' for i in range(len(paths))]
        for i, path in enumerate(paths):
            color = colors[i % len(colors)]
            ax.plot(path[:, 0], path[:, 1], color=color, linewidth=2,
                    marker='o', markersize=4, label=labels[i])
            ax.scatter(path[0, 0], path[0, 1], color=color, s=100,
                       marker='^', zorder=5)
            ax.scatter(path[-1, 0], path[-1, 1], color=color, s=100,
                       marker='v', zorder=5)

    ax.set_xlabel('X')
    ax.set_ylabel('Y')
    ax.set_title(title)
    if paths is not None:
        ax.legend()

    plt.tight_layout()
    if save_path:
        os.makedirs(os.path.dirname(save_path), exist_ok=True)
        plt.savefig(save_path, dpi=150, bbox_inches='tight')
    plt.show()


def plot_pareto_front_3d(objectives_list, labels=None,
                         title="3D Pareto Front", save_path=None):
    """
    绘制 3 目标 Pareto 前沿散点图

    Parameters:
        objectives_list: list of (N, 3) 目标值数组
        labels: 标签列表
    """
    fig = plt.figure(figsize=(10, 8))
    ax = fig.add_subplot(111, projection='3d')
    markers = ['o', 's', '^', 'D', 'v']
    colors = ['red', 'blue', 'green', 'orange', 'purple']

    if not isinstance(objectives_list, list):
        objectives_list = [objectives_list]
    if labels is None:
        labels = [f'Algorithm {i + 1}' for i in range(len(objectives_list))]

    for i, obj in enumerate(objectives_list):
        ax.scatter(obj[:, 0], obj[:, 1], obj[:, 2],
                   c=colors[i % len(colors)],
                   marker=markers[i % len(markers)],
                   s=30, alpha=0.7, label=labels[i])

    ax.set_xlabel('f1: Path Length')
    ax.set_ylabel('f2: Threat Cost')
    ax.set_zlabel('f3: Smoothness')
    ax.set_title(title)
    ax.legend()

    plt.tight_layout()
    if save_path:
        os.makedirs(os.path.dirname(save_path), exist_ok=True)
        plt.savefig(save_path, dpi=150, bbox_inches='tight')
    plt.show()


def plot_parallel_coordinates(objectives, labels_obj=None,
                              title="Parallel Coordinates", save_path=None):
    """
    平行坐标图：可视化多目标 Pareto 解
    """
    fig, ax = plt.subplots(figsize=(10, 6))
    N, M = objectives.shape
    if labels_obj is None:
        labels_obj = [f'f{i + 1}' for i in range(M)]

    # 归一化到 [0, 1]
    obj_min = objectives.min(axis=0)
    obj_max = objectives.max(axis=0)
    obj_range = obj_max - obj_min
    obj_range[obj_range < 1e-12] = 1.0
    obj_norm = (objectives - obj_min) / obj_range

    x = np.arange(M)
    for i in range(N):
        ax.plot(x, obj_norm[i], 'b-', alpha=max(0.05, 0.5 / (N ** 0.5)))

    ax.set_xticks(x)
    ax.set_xticklabels(labels_obj)
    ax.set_ylabel('Normalized Objective Value')
    ax.set_title(title)
    ax.grid(True, alpha=0.3)

    plt.tight_layout()
    if save_path:
        os.makedirs(os.path.dirname(save_path), exist_ok=True)
        plt.savefig(save_path, dpi=150, bbox_inches='tight')
    plt.show()


def plot_pareto_shift(coarse_obj, refined_obj, title="Pareto Shift (Coarse → Refined)",
                      save_path=None):
    """
    Pareto 前沿偏移图：空心圆=粗路径，实心圆=细化路径，箭头连接同一解。
    仅支持 2 目标。
    """
    fig, ax = plt.subplots(figsize=(8, 6))
    n = min(len(coarse_obj), len(refined_obj))

    ax.scatter(coarse_obj[:n, 0], coarse_obj[:n, 1],
               facecolors='none', edgecolors='blue', s=40, linewidths=1.2,
               label='Coarse (MOEA)', zorder=3)
    ax.scatter(refined_obj[:n, 0], refined_obj[:n, 1],
               c='red', s=30, alpha=0.8,
               label='Refined (MOEA+RL)', zorder=4)
    for i in range(n):
        ax.annotate('', xy=(refined_obj[i, 0], refined_obj[i, 1]),
                    xytext=(coarse_obj[i, 0], coarse_obj[i, 1]),
                    arrowprops=dict(arrowstyle='->', color='gray', lw=0.6, alpha=0.5))

    ax.set_xlabel('f1: Path Length')
    ax.set_ylabel('f2: Threat Cost')
    ax.set_title(title)
    ax.legend()
    ax.grid(True, alpha=0.3)
    plt.tight_layout()
    if save_path:
        os.makedirs(os.path.dirname(save_path), exist_ok=True)
        plt.savefig(save_path, dpi=150, bbox_inches='tight')
    plt.show()


def plot_coarse_vs_refined(terrain, coarse_path, refined_path,
                           title="Coarse vs Refined Path",
                           save_path=None):
    """3D 地形上对比粗路径和细化路径"""
    fig = plt.figure(figsize=(12, 8))
    ax = fig.add_subplot(111, projection='3d')

    step = max(1, terrain.resolution // 100)
    X = terrain.X[::step, ::step]
    Y = terrain.Y[::step, ::step]
    Z = terrain.Z[::step, ::step]
    ax.plot_surface(X, Y, Z, cmap='terrain', alpha=0.5, edgecolor='none')

    ax.plot(coarse_path[:, 0], coarse_path[:, 1], coarse_path[:, 2],
            'b--o', linewidth=2, markersize=6, label='Coarse (MOEA)')
    ax.plot(refined_path[:, 0], refined_path[:, 1], refined_path[:, 2],
            'r-s', linewidth=1.5, markersize=3, label='Refined (MOEA+RL)')

    ax.set_xlabel('X')
    ax.set_ylabel('Y')
    ax.set_zlabel('Z')
    ax.set_title(title)
    ax.legend()
    plt.tight_layout()
    if save_path:
        os.makedirs(os.path.dirname(save_path), exist_ok=True)
        plt.savefig(save_path, dpi=150, bbox_inches='tight')
    plt.show()


# =====================================================================
# Phase 4: 论文级新增图表
# =====================================================================

def plot_hv_convergence_multi(hv_histories, labels, scenarios=None,
                              title="HV Convergence Comparison",
                              save_path=None):
    """
    多算法 HV 收敛曲线对比（4子图 = 4场景）。

    Parameters:
        hv_histories: dict {scenario_id: {label: [hv_per_gen]}}
        labels: list of str, 算法标签
        scenarios: list of int, 场景 ID
        save_path: 保存路径
    """
    if scenarios is None:
        scenarios = sorted(hv_histories.keys())

    n = len(scenarios)
    cols = min(n, 2)
    rows = (n + cols - 1) // cols
    fig, axes = plt.subplots(rows, cols, figsize=(6 * cols, 5 * rows), squeeze=False)

    colors = ['#e41a1c', '#377eb8', '#4daf4a', '#984ea3', '#ff7f00', '#a65628', '#f781bf']
    linestyles = ['-', '--', '-.', ':', '-', '--', '-.']

    for idx, sid in enumerate(scenarios):
        ax = axes[idx // cols][idx % cols]
        for i, label in enumerate(labels):
            if label in hv_histories.get(sid, {}):
                data = hv_histories[sid][label]
                gens = range(1, len(data) + 1)
                ax.plot(gens, data,
                        color=colors[i % len(colors)],
                        linestyle=linestyles[i % len(linestyles)],
                        linewidth=1.5, label=label)
        ax.set_xlabel('Generation')
        ax.set_ylabel('Hypervolume')
        ax.set_title(f'Scenario {sid}')
        ax.legend(fontsize=8)
        ax.grid(True, alpha=0.3)

    # Hide unused subplots
    for idx in range(n, rows * cols):
        axes[idx // cols][idx % cols].set_visible(False)

    fig.suptitle(title, fontsize=16, y=1.02)
    fig.tight_layout()
    if save_path:
        os.makedirs(os.path.dirname(save_path), exist_ok=True)
        fig.savefig(save_path, dpi=150, bbox_inches='tight')
    plt.close(fig)


def plot_asac_training_curves(reward_history, success_history,
                              lambda_history=None, critic_loss_history=None,
                              title="ASAC Training Curves",
                              save_path=None):
    """
    ASAC 训练曲线四合一图：reward / 成功率 / λ 衰减 / Critic loss。

    Parameters:
        reward_history: list of float, 每 episode 的累计奖励
        success_history: list of float, 每 episode 的成功 (0/1)
        lambda_history: list of float, 自适应温度 λ (可选)
        critic_loss_history: list of float, Critic loss (可选)
    """
    n_plots = 2
    if lambda_history is not None:
        n_plots += 1
    if critic_loss_history is not None:
        n_plots += 1

    fig, axes = plt.subplots(1, n_plots, figsize=(5 * n_plots, 4))
    if n_plots == 1:
        axes = [axes]

    idx = 0
    eps = range(1, len(reward_history) + 1)

    # Reward (smoothed)
    ax = axes[idx]
    ax.plot(eps, reward_history, alpha=0.2, color='blue')
    window = min(50, len(reward_history) // 5 + 1)
    if window > 1:
        smoothed = np.convolve(reward_history, np.ones(window) / window, mode='valid')
        ax.plot(range(window, len(reward_history) + 1), smoothed, color='blue', linewidth=2)
    ax.set_xlabel('Episode')
    ax.set_ylabel('Episode Reward')
    ax.set_title('Reward')
    ax.grid(True, alpha=0.3)
    idx += 1

    # Success rate (running average)
    ax = axes[idx]
    if len(success_history) > 0:
        running_sr = np.convolve(success_history,
                                 np.ones(min(50, len(success_history))) / min(50, len(success_history)),
                                 mode='valid')
        ax.plot(range(len(running_sr)), running_sr, color='green', linewidth=2)
    ax.set_xlabel('Episode')
    ax.set_ylabel('Success Rate')
    ax.set_title('Success Rate')
    ax.set_ylim(-0.05, 1.05)
    ax.grid(True, alpha=0.3)
    idx += 1

    # Lambda
    if lambda_history is not None:
        ax = axes[idx]
        ax.plot(range(len(lambda_history)), lambda_history, color='orange', linewidth=2)
        ax.set_xlabel('Step')
        ax.set_ylabel('λ (Temperature)')
        ax.set_title('Adaptive Temperature λ')
        ax.grid(True, alpha=0.3)
        idx += 1

    # Critic loss
    if critic_loss_history is not None:
        ax = axes[idx]
        ax.plot(range(len(critic_loss_history)), critic_loss_history, alpha=0.3, color='red')
        window = min(100, len(critic_loss_history) // 5 + 1)
        if window > 1:
            smoothed = np.convolve(critic_loss_history,
                                   np.ones(window) / window, mode='valid')
            ax.plot(range(window, len(critic_loss_history) + 1),
                    smoothed, color='red', linewidth=2)
        ax.set_xlabel('Update Step')
        ax.set_ylabel('Critic Loss')
        ax.set_title('Critic Loss')
        ax.grid(True, alpha=0.3)

    fig.suptitle(title, fontsize=14, y=1.02)
    fig.tight_layout()
    if save_path:
        os.makedirs(os.path.dirname(save_path), exist_ok=True)
        fig.savefig(save_path, dpi=150, bbox_inches='tight')
    plt.close(fig)


def plot_rl_init_comparison(hv_random, hv_rl_init, labels=('Random Init', 'RL-Guided Init'),
                            title="RL Initialization Effect on Early HV",
                            save_path=None):
    """
    RL 初始化 vs 随机初始化的早期 HV 收敛对比。

    Parameters:
        hv_random: list, 随机初始化各代 HV
        hv_rl_init: list, RL 初始化各代 HV
    """
    fig, ax = plt.subplots(figsize=(8, 5))
    gens = range(1, min(len(hv_random), len(hv_rl_init)) + 1)

    ax.plot(gens, hv_random[:len(gens)], 'b--', linewidth=2, label=labels[0])
    ax.plot(gens, hv_rl_init[:len(gens)], 'r-', linewidth=2, label=labels[1])

    ax.set_xlabel('Generation')
    ax.set_ylabel('Hypervolume')
    ax.set_title(title)
    ax.legend()
    ax.grid(True, alpha=0.3)
    fig.tight_layout()
    if save_path:
        os.makedirs(os.path.dirname(save_path), exist_ok=True)
        fig.savefig(save_path, dpi=150, bbox_inches='tight')
    plt.close(fig)


def plot_segment_success_heatmap(segment_infos, n_paths=None,
                                 title="Segment Refinement Success Rate",
                                 save_path=None):
    """
    段精炼成功率热图（路径 × 段）。

    Parameters:
        segment_infos: list of list of dict, 每条路径每段的成功信息
                       shape 为 [n_paths][n_segments]，每个元素有 'success' key
        n_paths: 最多显示多少条路径（None = 全部）
    """
    if n_paths is not None:
        segment_infos = segment_infos[:n_paths]

    n = len(segment_infos)
    if n == 0:
        return

    max_segs = max(len(si) for si in segment_infos)
    heatmap = np.full((n, max_segs), np.nan)
    for i, si in enumerate(segment_infos):
        for j, s in enumerate(si):
            heatmap[i, j] = 1.0 if s['success'] else 0.0

    fig, ax = plt.subplots(figsize=(max(8, max_segs * 0.5), max(4, n * 0.3)))
    im = ax.imshow(heatmap, cmap='RdYlGn', aspect='auto', vmin=0, vmax=1)
    ax.set_xlabel('Segment Index')
    ax.set_ylabel('Path Index')
    ax.set_title(title)
    plt.colorbar(im, ax=ax, label='Success (1=RL, 0=Fallback)')
    fig.tight_layout()
    if save_path:
        os.makedirs(os.path.dirname(save_path), exist_ok=True)
        fig.savefig(save_path, dpi=150, bbox_inches='tight')
    plt.close(fig)


def plot_hv_boxplot(data_dict, title="HV Distribution", save_path=None):
    """
    HV 箱线图：每个配置一个箱。

    Parameters:
        data_dict: {config_label: [list of HV values]}
    """
    labels = list(data_dict.keys())
    data = [data_dict[k] for k in labels]

    # Shorten labels
    short_labels = []
    for l in labels:
        short = l.split(':')[-1].strip() if ':' in l else l
        short_labels.append(short)

    fig, ax = plt.subplots(figsize=(max(8, len(labels) * 1.5), 6))
    bp = ax.boxplot(data, labels=short_labels, patch_artist=True, widths=0.6)
    colors = plt.cm.Set2(np.linspace(0, 1, len(data)))
    for patch, c in zip(bp['boxes'], colors):
        patch.set_facecolor(c)
        patch.set_alpha(0.8)

    ax.set_ylabel('Hypervolume (HV)')
    ax.set_title(title)
    ax.tick_params(axis='x', rotation=30)
    ax.grid(True, alpha=0.3, axis='y')
    fig.tight_layout()
    if save_path:
        os.makedirs(os.path.dirname(save_path), exist_ok=True)
        fig.savefig(save_path, dpi=150, bbox_inches='tight')
    plt.close(fig)


def plot_radar_chart(metrics_dict, categories, title="Algorithm Comparison",
                     save_path=None):
    """
    雷达图（蛛网图）：多维指标对比。

    Parameters:
        metrics_dict: {algorithm_label: [value for each category]}
        categories: list of str, 指标名称
    """
    N = len(categories)
    angles = np.linspace(0, 2 * np.pi, N, endpoint=False).tolist()
    angles += angles[:1]

    fig, ax = plt.subplots(figsize=(8, 8), subplot_kw=dict(polar=True))
    colors = ['#e41a1c', '#377eb8', '#4daf4a', '#984ea3', '#ff7f00']

    for i, (label, values) in enumerate(metrics_dict.items()):
        vals = list(values) + [values[0]]
        ax.plot(angles, vals, color=colors[i % len(colors)],
                linewidth=2, label=label)
        ax.fill(angles, vals, color=colors[i % len(colors)], alpha=0.1)

    ax.set_xticks(angles[:-1])
    ax.set_xticklabels(categories)
    ax.set_title(title, y=1.1)
    ax.legend(loc='upper right', bbox_to_anchor=(1.3, 1.1))
    fig.tight_layout()
    if save_path:
        os.makedirs(os.path.dirname(save_path), exist_ok=True)
        fig.savefig(save_path, dpi=150, bbox_inches='tight')
    plt.close(fig)
