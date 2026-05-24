"""
生成 LOS 剪枝前后路径对比示意图 (论文用)
左: 原始锯齿路径 (RL 输出)  右: LOS 拉直后路径
"""
import numpy as np
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
from matplotlib.patches import Rectangle, FancyArrowPatch
import os

plt.rcParams.update({
    'font.family': 'Times New Roman',
    'font.size': 10,
    'axes.linewidth': 0.8,
    'figure.facecolor': 'white',
    'mathtext.fontset': 'stix',
})

# ── 配色 ──
C_BUILDING = '#6C9BD2'
C_BUILDING_EDGE = '#3C6DAF'
C_RAW_PATH = '#E76F6F'
C_PRUNED_PATH = '#2CA02C'
C_PRUNED_SEG = '#1B7A1B'
C_REMOVED = '#CCCCCC'
C_START = '#2CA02C'
C_END = '#D62728'
C_WAYPOINT = '#555555'
C_LOS_LINE = '#F0A030'


def make_buildings():
    """简化的建筑障碍物 (2D 俯视)"""
    return [
        (120, 180, 80, 120),   # (x, y, w, h)
        (280, 100, 90, 80),
        (250, 280, 70, 100),
        (450, 200, 80, 90),
        (380, 380, 100, 70),
        (550, 350, 70, 80),
        (150, 400, 60, 70),
    ]


def make_raw_path():
    """模拟 RL 输出的锯齿路径 (绕障碍物的非最优路径)"""
    return np.array([
        [50, 50],
        [90, 100],
        [110, 160],
        [130, 310],
        [160, 350],
        [220, 380],
        [230, 320],
        [240, 270],
        [330, 250],
        [340, 210],
        [370, 190],
        [420, 180],
        [440, 200],
        [460, 300],
        [490, 350],
        [530, 340],
        [560, 310],
        [590, 340],
        [620, 400],
        [650, 450],
    ])


def los_clear(p1, p2, buildings, margin=5):
    """简化 LOS 检测: 线段是否与任何建筑相交"""
    d = np.linalg.norm(p2 - p1)
    if d < 1e-6:
        return True
    n = max(int(np.ceil(d / 2)), 2)
    for i in range(n + 1):
        t = i / n
        pt = p1 + t * (p2 - p1)
        for (bx, by, bw, bh) in buildings:
            if (bx - margin <= pt[0] <= bx + bw + margin and
                by - margin <= pt[1] <= by + bh + margin):
                return False
    return True


def los_prune(path, buildings):
    """贪心 LOS 剪枝"""
    if len(path) < 3:
        return path.copy(), set(range(len(path)))
    pruned = [0]  # 保留的索引
    i = 0
    while i < len(path) - 1:
        best_j = i + 1
        for j in range(len(path) - 1, i + 1, -1):
            if los_clear(path[i], path[j], buildings):
                best_j = j
                break
        pruned.append(best_j)
        i = best_j
    return path[pruned], set(pruned)


def draw_buildings(ax, buildings):
    for (bx, by, bw, bh) in buildings:
        rect = Rectangle((bx, by), bw, bh,
                          facecolor=C_BUILDING, edgecolor=C_BUILDING_EDGE,
                          linewidth=0.8, alpha=0.55)
        ax.add_patch(rect)


def setup_ax(ax, title):
    ax.set_xlim(0, 700)
    ax.set_ylim(0, 500)
    ax.set_aspect('equal')
    ax.set_facecolor('#FAFAFA')
    ax.set_title(title, fontsize=13, fontweight='bold', pad=10)
    ax.set_xlabel('X (m)', fontsize=10)
    ax.set_ylabel('Y (m)', fontsize=10)
    ax.tick_params(labelsize=8)
    ax.grid(True, ls='--', alpha=0.20, lw=0.4)


def draw_start_end(ax, start, end):
    ax.plot(*start, marker='^', color=C_START, markersize=11,
            markeredgecolor='white', markeredgewidth=0.8, zorder=10)
    ax.text(start[0] + 15, start[1] - 15, 'Start',
            fontsize=9, color=C_START, fontweight='bold', zorder=10)
    ax.plot(*end, marker='*', color=C_END, markersize=14,
            markeredgecolor='white', markeredgewidth=0.6, zorder=10)
    ax.text(end[0] - 15, end[1] + 15, 'Goal',
            fontsize=9, color=C_END, fontweight='bold',
            ha='right', zorder=10)


def main():
    buildings = make_buildings()
    raw_path = make_raw_path()
    pruned_path, kept_indices = los_prune(raw_path, buildings)

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12, 5))

    # ══════════ 左图: 原始锯齿路径 ══════════
    setup_ax(ax1, '(a) Raw RL Trajectory')
    draw_buildings(ax1, buildings)

    # 画路径线
    ax1.plot(raw_path[:, 0], raw_path[:, 1],
             color=C_RAW_PATH, linewidth=1.8, linestyle='-',
             alpha=0.85, zorder=5)
    # 画所有路径点
    ax1.scatter(raw_path[1:-1, 0], raw_path[1:-1, 1],
                color=C_RAW_PATH, s=25, zorder=6,
                edgecolors='white', linewidths=0.5)

    draw_start_end(ax1, raw_path[0], raw_path[-1])

    # 标注路径点编号
    for idx in range(len(raw_path)):
        offset_x, offset_y = 8, 8
        if idx % 2 == 0:
            offset_y = -12
        ax1.text(raw_path[idx, 0] + offset_x, raw_path[idx, 1] + offset_y,
                 f'$w_{{{idx}}}$', fontsize=6.5, color='#666666',
                 ha='left', va='center', zorder=7)

    # ══════════ 右图: LOS 剪枝后路径 ══════════
    setup_ax(ax2, '(b) After LOS Pruning')
    draw_buildings(ax2, buildings)

    # 先画原始路径 (灰色虚线, 作为对比背景)
    ax2.plot(raw_path[:, 0], raw_path[:, 1],
             color=C_REMOVED, linewidth=1.2, linestyle='--',
             alpha=0.6, zorder=3)

    # 被删除的路径点 (灰色空心)
    removed_mask = [i not in kept_indices for i in range(len(raw_path))]
    removed_pts = raw_path[removed_mask]
    if len(removed_pts) > 0:
        ax2.scatter(removed_pts[:, 0], removed_pts[:, 1],
                    color='none', s=25, zorder=4,
                    edgecolors=C_REMOVED, linewidths=1.0)
        # 在被删除点上画 × 标记
        ax2.scatter(removed_pts[:, 0], removed_pts[:, 1],
                    marker='x', color=C_REMOVED, s=20, zorder=4,
                    linewidths=0.8)

    # 画 LOS 拉直后的路径 (绿色实线)
    ax2.plot(pruned_path[:, 0], pruned_path[:, 1],
             color=C_PRUNED_PATH, linewidth=2.2, linestyle='-',
             alpha=0.90, zorder=6)

    # 保留的路径点 (绿色实心)
    ax2.scatter(pruned_path[1:-1, 0], pruned_path[1:-1, 1],
                color=C_PRUNED_PATH, s=35, zorder=7,
                edgecolors='white', linewidths=0.6)

    draw_start_end(ax2, raw_path[0], raw_path[-1])

    # 标注 LOS 视线检测虚线 (展示几条典型的视线检测线)
    # 选几对点展示 LOS 检测过程
    los_demo_pairs = []
    for i in range(len(pruned_path) - 1):
        # 找到原路径中对应的索引
        idx_start = np.where((raw_path == pruned_path[i]).all(axis=1))[0]
        idx_end = np.where((raw_path == pruned_path[i + 1]).all(axis=1))[0]
        if len(idx_start) > 0 and len(idx_end) > 0:
            si, ei = idx_start[0], idx_end[0]
            if ei - si > 1:  # 跳过了中间点才有意义
                los_demo_pairs.append((pruned_path[i], pruned_path[i + 1]))

    for (p1, p2) in los_demo_pairs[:3]:  # 最多画3条
        mid = (p1 + p2) / 2
        ax2.annotate('', xy=p2, xytext=p1,
                     arrowprops=dict(arrowstyle='-',
                                     color=C_LOS_LINE,
                                     lw=1.0,
                                     linestyle=(0, (4, 3)),
                                     alpha=0.6),
                     zorder=5)

    # 标注保留点编号
    for i, pt in enumerate(pruned_path):
        idx_in_raw = np.where((raw_path == pt).all(axis=1))[0]
        label = f'$w_{{{idx_in_raw[0]}}}$' if len(idx_in_raw) > 0 else ''
        offset_x, offset_y = 10, 10
        if i % 2 == 0:
            offset_y = -14
        ax2.text(pt[0] + offset_x, pt[1] + offset_y,
                 label, fontsize=7, color=C_PRUNED_SEG,
                 ha='left', va='center', fontweight='bold', zorder=8)

    # ══════════ 全局图例 ══════════
    legend_handles = [
        mpatches.Patch(facecolor=C_BUILDING, edgecolor=C_BUILDING_EDGE,
                       linewidth=0.6, alpha=0.55, label='Obstacle'),
        plt.Line2D([0], [0], color=C_RAW_PATH, linewidth=1.8,
                   label='Raw trajectory'),
        plt.Line2D([0], [0], color=C_REMOVED, linewidth=1.2,
                   linestyle='--', label='Removed segments'),
        plt.Line2D([0], [0], color=C_PRUNED_PATH, linewidth=2.2,
                   label='Pruned trajectory'),
        plt.Line2D([0], [0], color=C_LOS_LINE, linewidth=1.0,
                   linestyle=(0, (4, 3)), label='LOS check'),
    ]
    fig.legend(handles=legend_handles, loc='lower center',
               ncol=5, fontsize=9, frameon=True,
               edgecolor='#CCCCCC', fancybox=True,
               bbox_to_anchor=(0.5, -0.02))

    plt.tight_layout(rect=[0, 0.05, 1, 1], w_pad=2.0)

    os.makedirs('figures', exist_ok=True)
    plt.savefig('figures/los_pruning_comparison.png', dpi=300,
                bbox_inches='tight', facecolor='white', edgecolor='none')
    plt.savefig('figures/los_pruning_comparison.pdf',
                bbox_inches='tight', facecolor='white', edgecolor='none')
    print('Saved: figures/los_pruning_comparison.png / .pdf')
    plt.show()


if __name__ == '__main__':
    main()
