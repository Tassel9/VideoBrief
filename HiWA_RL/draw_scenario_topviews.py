"""
生成 S1–S4 四场景俯视平面图 (2×2 布局, 论文用)
标注: 建筑物(蓝), 架空桥(橙), 威胁源(绿), 禁飞区(紫), 动态威胁(红), 起/终点
"""
import numpy as np
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
from matplotlib.patches import FancyArrowPatch, Circle, Rectangle
from matplotlib.collections import PatchCollection
import sys, os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from problem.terrain import (
    create_terrain_scenario_1,
    create_terrain_scenario_2,
    create_terrain_scenario_3,
    create_terrain_scenario_4,
)

# ── 全局样式 ──────────────────────────────────────────────
plt.rcParams.update({
    'font.family': 'Times New Roman',
    'font.size': 10,
    'axes.linewidth': 0.8,
    'figure.facecolor': 'white',
    'mathtext.fontset': 'stix',
})

# 柔和学术配色
C_BUILDING  = '#6C9BD2'
C_SKYBRIDGE = '#E8A87C'
C_DYNAMIC   = '#E76F6F'
C_THREAT    = '#7FC97F'
C_NFZ       = '#C4A8D8'
C_START     = '#2CA02C'
C_END       = '#D62728'


def draw_scenario(ax, terrain, title, start=(50, 50), end=(950, 950)):
    """在 ax 上绘制单个场景的俯视图"""
    ax.set_xlim(0, 1000)
    ax.set_ylim(0, 1000)
    ax.set_aspect('equal')
    ax.set_facecolor('#FAFAFA')
    ax.set_title(title, fontsize=12, fontweight='bold', pad=8)
    ax.set_xlabel('X (m)', fontsize=9)
    ax.set_ylabel('Y (m)', fontsize=9)
    ax.tick_params(labelsize=8)

    # 网格
    ax.grid(True, ls='--', alpha=0.25, lw=0.4)

    # ── 建筑物 (蓝色填充矩形) ──
    for b in terrain.buildings:
        x0, x1 = b.x_range
        y0, y1 = b.y_range
        w, h = x1 - x0, y1 - y0
        rect = Rectangle((x0, y0), w, h,
                          facecolor=C_BUILDING, edgecolor='#3C6DAF',
                          linewidth=0.6, alpha=0.55)
        ax.add_patch(rect)
        # 标注高度
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        # 只有非边缘建筑才标注高度 (避免边缘建筑文字溢出)
        if x0 > 5 and x1 < 995 and y0 > 5 and y1 < 995:
            ax.text(cx, cy, f'{b.height:.0f}m',
                    fontsize=6, ha='center', va='center',
                    color='#1a3a6a', fontweight='bold')

    # ── 架空桥 (橙色填充, 斜线阴影) ──
    for sb in getattr(terrain, 'skybridges', []):
        x0, x1 = sb.x_range
        y0, y1 = sb.y_range
        w, h = x1 - x0, y1 - y0
        rect = Rectangle((x0, y0), w, h,
                          facecolor=C_SKYBRIDGE, edgecolor='#C07040',
                          linewidth=1.0, alpha=0.70, linestyle='-',
                          hatch='///')
        ax.add_patch(rect)
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        ax.text(cx, cy, f'SB\n{sb.z_base:.0f}-{sb.z_top:.0f}m',
                fontsize=5.5, ha='center', va='center',
                color='#6B3A10', fontweight='bold')

    # ── 威胁源 (绿色同心圆) ──
    for ts in getattr(terrain, 'threat_sources', []):
        cx, cy = ts.center[0], ts.center[1]
        # 外圈: 有效半径
        circle_outer = Circle((cx, cy), ts.radius,
                              facecolor=C_THREAT, edgecolor='#3A8A3A',
                              linewidth=0.8, alpha=0.20)
        ax.add_patch(circle_outer)
        # 中圈
        circle_mid = Circle((cx, cy), ts.radius * 0.6,
                            facecolor='none', edgecolor=C_THREAT,
                            linewidth=0.6, alpha=0.50, linestyle='--')
        ax.add_patch(circle_mid)
        # 内圈
        circle_inner = Circle((cx, cy), ts.radius * 0.3,
                              facecolor=C_THREAT, edgecolor='#3A8A3A',
                              linewidth=0.6, alpha=0.35)
        ax.add_patch(circle_inner)
        # 标注
        ax.text(cx, cy + ts.radius + 18, 'TS',
                fontsize=7, ha='center', va='bottom',
                color='#2A6A2A', fontweight='bold')

    # ── 禁飞区 (紫色虚线圆) ──
    for nfz in getattr(terrain, 'no_fly_zones', []):
        cx, cy = nfz.center_xy[0], nfz.center_xy[1]
        circle = Circle((cx, cy), nfz.radius,
                         facecolor=C_NFZ, edgecolor='#7A4A9A',
                         linewidth=1.2, alpha=0.30, linestyle='--')
        ax.add_patch(circle)
        ax.plot(cx, cy, marker='x', color='#7A4A9A', markersize=8,
                markeredgewidth=1.8, zorder=5)
        ax.text(cx, cy - nfz.radius - 18, 'NFZ',
                fontsize=7, ha='center', va='top',
                color='#5A2A7A', fontweight='bold')

    # ── 动态威胁 (红色圆 + 速度箭头) ──
    for dt in getattr(terrain, 'dynamic_threats', []):
        cx, cy = dt.center[0], dt.center[1]
        circle = Circle((cx, cy), dt.radius,
                         facecolor=C_DYNAMIC, edgecolor='#B03030',
                         linewidth=1.0, alpha=0.35)
        ax.add_patch(circle)
        # 速度方向箭头
        vx, vy = dt.velocity[0], dt.velocity[1]
        v_len = np.sqrt(vx**2 + vy**2)
        if v_len > 0:
            scale = dt.radius * 1.8
            ax.annotate('', xy=(cx + vx/v_len*scale, cy + vy/v_len*scale),
                        xytext=(cx, cy),
                        arrowprops=dict(arrowstyle='->', color='#B03030',
                                        lw=1.5, mutation_scale=12))
        ax.text(cx, cy + dt.radius + 18, 'DT',
                fontsize=7, ha='center', va='bottom',
                color='#8A2020', fontweight='bold')

    # ── 起点 / 终点 ──
    ax.plot(*start, marker='^', color=C_START, markersize=10,
            markeredgecolor='white', markeredgewidth=0.8, zorder=10)
    ax.text(start[0] + 30, start[1] + 15, 'Start',
            fontsize=8, color=C_START, fontweight='bold', zorder=10)

    ax.plot(*end, marker='*', color=C_END, markersize=13,
            markeredgecolor='white', markeredgewidth=0.6, zorder=10)
    ax.text(end[0] - 30, end[1] - 35, 'Goal',
            fontsize=8, color=C_END, fontweight='bold',
            ha='right', zorder=10)


def main():
    # 创建 4 个场景
    terrains = [
        (create_terrain_scenario_1(), '(a) S1: 3×3 Grid, Static'),
        (create_terrain_scenario_2(), '(b) S2: 4×4 Grid + 1 SB'),
        (create_terrain_scenario_3(), '(c) S3: 4×4 Grid + 2 SB + 1 DT'),
        (create_terrain_scenario_4(), '(d) S4: 4×4 Grid + 3 SB + 2 DT'),
    ]

    fig, axes = plt.subplots(2, 2, figsize=(10, 10))
    axes = axes.ravel()

    for ax, (terrain, title) in zip(axes, terrains):
        draw_scenario(ax, terrain, title)

    # ── 全局图例 ──
    legend_handles = [
        mpatches.Patch(facecolor=C_BUILDING, edgecolor='#3C6DAF',
                       linewidth=0.6, alpha=0.55, label='Building'),
        mpatches.Patch(facecolor=C_SKYBRIDGE, edgecolor='#C07040',
                       linewidth=0.8, alpha=0.70, label='Skybridge'),
        mpatches.Patch(facecolor=C_THREAT, edgecolor='#3A8A3A',
                       linewidth=0.6, alpha=0.30, label='Threat Source'),
        mpatches.Patch(facecolor=C_NFZ, edgecolor='#7A4A9A',
                       linewidth=0.8, alpha=0.30, label='No-Fly Zone'),
        mpatches.Patch(facecolor=C_DYNAMIC, edgecolor='#B03030',
                       linewidth=0.8, alpha=0.35, label='Dynamic Threat'),
    ]
    fig.legend(handles=legend_handles, loc='lower center',
               ncol=5, fontsize=9, frameon=True,
               edgecolor='#CCCCCC', fancybox=True,
               bbox_to_anchor=(0.5, -0.01))

    plt.tight_layout(rect=[0, 0.03, 1, 1], h_pad=1.5, w_pad=1.5)

    os.makedirs('figures', exist_ok=True)
    plt.savefig('figures/scenario_topviews.png', dpi=300, bbox_inches='tight',
                facecolor='white', edgecolor='none')
    plt.savefig('figures/scenario_topviews.pdf', bbox_inches='tight',
                facecolor='white', edgecolor='none')
    print('Saved: figures/scenario_topviews.png / .pdf')
    plt.show()


if __name__ == '__main__':
    main()
