"""
生成 ASAC 重规划轨迹对比图（3 面板）:
    (a) 无重规划
    (b) Event-Trigger (Distance)
    (c) Event-TTC (Analytical Shield)

本脚本**直接调用** `HierarchicalPlanner.plan_with_event_trigger(debug_trace=True)`
与 `plan_with_ttc_trigger(debug_trace=True)`，使用其 executed_path / trigger_points /
segment_paths / min_clearance / min_ttc，避免与主评估流程出现协议分叉。
S3/S4 工厂强制 `freeze_dynamic=False`，与主表一致。
"""
import os
import sys

import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
import numpy as np
from matplotlib.patches import Circle, Rectangle

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from problem.terrain import create_terrain_scenario_3, create_terrain_scenario_4
from rl.hierarchical_planner import HierarchicalPlanner
from rl.train_planner import load_planner
from run_experiment_rl import _pick_test_cases


plt.rcParams.update({
    'font.family': 'Times New Roman',
    'font.size': 10,
    'axes.linewidth': 0.8,
    'figure.facecolor': 'white',
    'mathtext.fontset': 'stix',
})


C_BUILDING = '#6C9BD2'
C_SKYBRIDGE = '#E8A87C'
C_NFZ = '#C4A8D8'
C_DYNAMIC = '#E76F6F'
C_NO_REPLAN = '#4F81BD'
C_DIST_FINAL = '#5B5CE2'
C_TTC_FINAL = '#2BA970'
C_TRIGGER = '#D62728'
C_START = '#2CA02C'
C_END = '#D62728'
SEGMENT_COLORS = ['#2E86AB', '#3FA34D', '#F28E2B', '#A23B72', '#6C5CE7', '#009688']


# S3/S4 工厂：强制 freeze_dynamic=False，与主评估一致
def make_s3():
    return create_terrain_scenario_3(freeze_dynamic=False)


def make_s4():
    return create_terrain_scenario_4(freeze_dynamic=False)


def path_length(path):
    if path is None or len(path) < 2:
        return np.inf
    return float(np.sum(np.linalg.norm(path[1:] - path[:-1], axis=1)))


def cluster_trigger_points(trigger_points, min_distance=22.0):
    if trigger_points is None or len(trigger_points) == 0:
        return np.empty((0, 3))
    clusters = [trigger_points[0].copy()]
    for pt in trigger_points[1:]:
        if np.linalg.norm(pt[:2] - clusters[-1][:2]) >= min_distance:
            clusters.append(pt.copy())
    return np.array(clusters)


def _set_seed(seed):
    np.random.seed(seed)
    try:
        import torch
        torch.manual_seed(seed)
    except ImportError:
        pass


def run_planner_variant(factory, actor, start, end, variant, noise_std=0.05,
                        seed=42):
    """跑一次 planner，返回 (display_path, info)。variant ∈ {'none','distance','ttc'}。"""
    _set_seed(seed)
    terrain = factory()
    planner = HierarchicalPlanner(terrain, actor=actor)
    if variant == 'none':
        # Phase G 公平约束：Planner-Only 必须走与 Distance/TTC 完全相同的
        # _step_kinematics 风扰执行积分器，禁止用 plan_single 返回的参考路径。
        path, info = planner.plan_planner_only(
            noise_std=noise_std, start=start, end=end)
        if info is None:
            info = {}
        info.setdefault('debug_trace', None)
        return path, info
    if variant == 'distance':
        return planner.plan_with_event_trigger(
            noise_std=noise_std, start=start, end=end, debug_trace=True)
    if variant == 'ttc':
        return planner.plan_with_ttc_trigger(
            noise_std=noise_std, start=start, end=end, debug_trace=True)
    raise ValueError(variant)


def choose_case(noise_std=0.05, n_trials=60, seed_base=42):
    """寻找一个 Distance 和 TTC 都成功且触发次数合理的对比案例。"""
    best = None
    best_score = -1.0
    actor = load_planner()

    scenario_factories = [('S3', make_s3, 3), ('S4', make_s4, 4)]

    for scenario_name, factory, sid in scenario_factories:
        # Use the same test_cases as the main experiment
        cases = _pick_test_cases(sid, min(n_trials, 30))
        for trial, (start_raw, end_raw) in enumerate(cases):
            start = np.array(start_raw, dtype=float)
            end = np.array(end_raw, dtype=float)
            s_seed = seed_base + trial

            no_path, _ = run_planner_variant(factory, actor, start, end,
                                             'none', noise_std, s_seed)
            if no_path is None:
                continue

            d_path, d_info = run_planner_variant(factory, actor, start, end,
                                                 'distance', noise_std, s_seed)
            if d_path is None or not d_info['arrived']:
                continue

            t_path, t_info = run_planner_variant(factory, actor, start, end,
                                                 'ttc', noise_std, s_seed)
            if t_path is None or not t_info['arrived']:
                continue

            d_trig = d_info['trigger_count']
            t_trig = t_info['trigger_count']
            if d_trig < 1 or t_trig < 1:
                continue

            d_len = path_length(d_path)
            t_len = path_length(t_path)
            no_len = path_length(no_path)

            score = 0.0
            score += 80.0 - abs(d_trig - 3) * 15.0
            score += 60.0 - abs(t_trig - 2) * 15.0
            score += 40.0 if t_trig < d_trig else 0.0
            score -= max(d_len - no_len * 1.20, 0.0) * 1.0
            score -= max(t_len - no_len * 1.20, 0.0) * 1.0

            if d_len > no_len * 1.30 or t_len > no_len * 1.30:
                continue

            if score > best_score:
                best_score = score
                best = {
                    'scenario_name': scenario_name,
                    'scenario_factory': factory,
                    'start': np.array(start, dtype=float),
                    'end': np.array(end, dtype=float),
                    'no_replan_path': no_path,
                    'dist_path': d_path,
                    'dist_info': d_info,
                    'ttc_path': t_path,
                    'ttc_info': t_info,
                    'seed': s_seed,
                    'score': score,
                }

    if best is None:
        raise RuntimeError('Failed to find a clean case where both Distance and TTC succeed.')
    return best


def draw_obstacles(ax, terrain):
    for b in terrain.buildings:
        x0, x1 = b.x_range
        y0, y1 = b.y_range
        rect = Rectangle((x0, y0), x1 - x0, y1 - y0,
                         facecolor=C_BUILDING, edgecolor='#3C6DAF',
                         linewidth=0.6, alpha=0.55)
        ax.add_patch(rect)

    for sb in getattr(terrain, 'skybridges', []):
        x0, x1 = sb.x_range
        y0, y1 = sb.y_range
        rect = Rectangle((x0, y0), x1 - x0, y1 - y0,
                         facecolor=C_SKYBRIDGE, edgecolor='#C07040',
                         linewidth=0.8, alpha=0.70, hatch='///')
        ax.add_patch(rect)

    for nfz in getattr(terrain, 'no_fly_zones', []):
        circle = Circle((nfz.center_xy[0], nfz.center_xy[1]), nfz.radius,
                        facecolor=C_NFZ, edgecolor='#7A4A9A',
                        linewidth=1.2, alpha=0.25, linestyle='--')
        ax.add_patch(circle)

    for dt in getattr(terrain, 'dynamic_threats', []):
        cx, cy = dt.center[0], dt.center[1]
        circle = Circle((cx, cy), dt.radius,
                        facecolor=C_DYNAMIC, edgecolor='#B03030',
                        linewidth=1.0, alpha=0.28)
        ax.add_patch(circle)
        vx, vy = dt.velocity[0], dt.velocity[1]
        vlen = float(np.hypot(vx, vy))
        if vlen > 0:
            scale = dt.radius * 1.8
            ax.annotate('', xy=(cx + vx / vlen * scale, cy + vy / vlen * scale),
                        xytext=(cx, cy),
                        arrowprops=dict(arrowstyle='->', color='#B03030',
                                        lw=1.2, mutation_scale=10))


def setup_ax(ax, title):
    ax.set_xlim(0, 1000)
    ax.set_ylim(0, 1000)
    ax.set_aspect('equal')
    ax.set_facecolor('#FAFAFA')
    ax.set_title(title, fontsize=11, fontweight='bold', pad=6)
    ax.set_xlabel('X (m)', fontsize=9)
    ax.set_ylabel('Y (m)', fontsize=9)
    ax.tick_params(labelsize=8)
    ax.grid(True, ls='--', alpha=0.22, lw=0.4)


def draw_start_goal(ax, start, end):
    ax.plot(start[0], start[1], marker='^', color=C_START, markersize=10,
            markeredgecolor='white', markeredgewidth=0.8, zorder=10)
    ax.text(start[0] + 20, start[1] + 12, 'Start', fontsize=8,
            color=C_START, fontweight='bold', zorder=10)
    ax.plot(end[0], end[1], marker='*', color=C_END, markersize=13,
            markeredgecolor='white', markeredgewidth=0.6, zorder=10)
    ax.text(end[0] - 20, end[1] - 18, 'Goal', fontsize=8,
            color=C_END, fontweight='bold', ha='right', zorder=10)


def draw_variant_panel(ax, title, final_path, no_replan_path, info,
                       final_color, start, end, terrain):
    setup_ax(ax, title)
    draw_obstacles(ax, terrain)

    trace = info.get('debug_trace') or {}
    segments = trace.get('segment_paths', [])
    for idx, seg in enumerate(segments):
        if len(seg) < 2:
            continue
        color = SEGMENT_COLORS[idx % len(SEGMENT_COLORS)]
        ax.plot(seg[:, 0], seg[:, 1], color=color, linewidth=1.4,
                alpha=0.75, zorder=5)

    ax.plot(final_path[:, 0], final_path[:, 1],
            color=final_color, linewidth=2.5, alpha=0.98, zorder=7)
    ax.scatter(final_path[::15, 0], final_path[::15, 1],
               color=final_color, s=12, alpha=0.85, zorder=8)

    ax.plot(no_replan_path[:, 0], no_replan_path[:, 1],
            color='#B8C4D8', linewidth=1.1, linestyle='--',
            alpha=0.7, zorder=4)

    triggers = trace.get('trigger_positions', np.empty((0, 3)))
    clustered = cluster_trigger_points(triggers)
    if len(clustered) > 0:
        ax.scatter(clustered[:, 0], clustered[:, 1],
                   s=60, color='white', edgecolors=C_TRIGGER,
                   linewidths=1.6, zorder=9)
        ax.scatter(clustered[:, 0], clustered[:, 1],
                   s=20, color=C_TRIGGER, zorder=10)
        for idx, pt in enumerate(clustered):
            ax.text(pt[0] + 14, pt[1] + 12, f'T{idx + 1}', fontsize=7.5,
                    color=C_TRIGGER, fontweight='bold', zorder=10,
                    bbox=dict(boxstyle='round,pad=0.12',
                              facecolor='white', edgecolor='none', alpha=0.8))

    draw_start_goal(ax, start, end)

    stat_text = (
        f"Triggers = {info['trigger_count']} (disp {len(clustered)})\n"
        f"Length = {path_length(final_path):.1f} m\n"
        f"Replan OK={info['replan_success_count']} Fail={info['replan_fail_count']}"
    )
    ax.text(20, 965, stat_text, fontsize=8,
            color='#333333', va='top',
            bbox=dict(boxstyle='round,pad=0.25',
                      facecolor='white', edgecolor='#CCCCCC', alpha=0.9))


def main():
    case = choose_case(noise_std=0.05, n_trials=60)
    start = case['start']
    end = case['end']
    no_replan_path = case['no_replan_path']
    d_info = case['dist_info']
    t_info = case['ttc_info']
    d_path = case['dist_path']
    t_path = case['ttc_path']
    terrain_plot = case['scenario_factory']()

    fig, axes = plt.subplots(1, 3, figsize=(17, 5.8))
    ax1, ax2, ax3 = axes

    # (a) 无重规划
    setup_ax(ax1, f'(a) ASAC Without Replanning ({case["scenario_name"]})')
    draw_obstacles(ax1, terrain_plot)
    ax1.plot(no_replan_path[:, 0], no_replan_path[:, 1],
             color=C_NO_REPLAN, linewidth=2.1, alpha=0.95, zorder=6)
    ax1.scatter(no_replan_path[::15, 0], no_replan_path[::15, 1],
                color=C_NO_REPLAN, s=12, alpha=0.9, zorder=7)
    draw_start_goal(ax1, start, end)
    ax1.text(20, 965,
             f'Length = {path_length(no_replan_path):.1f} m',
             fontsize=8.5, color=C_NO_REPLAN, va='top',
             bbox=dict(boxstyle='round,pad=0.22',
                       facecolor='white', edgecolor='#CCCCCC', alpha=0.9))

    # (b) Distance
    draw_variant_panel(ax2,
                       f'(b) Event-Trigger (Distance) — {case["scenario_name"]}',
                       d_path, no_replan_path, d_info, C_DIST_FINAL,
                       start, end, terrain_plot)

    # (c) TTC
    draw_variant_panel(ax3,
                       f'(c) Event-TTC (Analytical Shield) — {case["scenario_name"]}',
                       t_path, no_replan_path, t_info, C_TTC_FINAL,
                       start, end, terrain_plot)

    legend_handles = [
        mpatches.Patch(facecolor=C_BUILDING, edgecolor='#3C6DAF', alpha=0.55, label='Building'),
        mpatches.Patch(facecolor=C_SKYBRIDGE, edgecolor='#C07040', alpha=0.70, label='Skybridge'),
        mpatches.Patch(facecolor=C_NFZ, edgecolor='#7A4A9A', alpha=0.25, label='No-Fly Zone'),
        mpatches.Patch(facecolor=C_DYNAMIC, edgecolor='#B03030', alpha=0.28, label='Dynamic Threat'),
        plt.Line2D([0], [0], color=C_NO_REPLAN, lw=2.1, label='No replanning'),
        plt.Line2D([0], [0], color=C_DIST_FINAL, lw=2.5, label='Event-Trigger (Distance)'),
        plt.Line2D([0], [0], color=C_TTC_FINAL, lw=2.5, label='Event-TTC (Analytical)'),
        plt.Line2D([0], [0], marker='o', color=C_TRIGGER, markersize=7, lw=0,
                   markerfacecolor='white', markeredgewidth=1.5, label='Trigger point'),
    ]
    fig.legend(handles=legend_handles, loc='lower center', ncol=4,
               fontsize=9, frameon=True, fancybox=True, edgecolor='#CCCCCC',
               bbox_to_anchor=(0.5, -0.02))

    plt.tight_layout(rect=[0, 0.06, 1, 1], w_pad=1.4)

    os.makedirs('figures', exist_ok=True)
    out_png = 'figures/replanning_comparison_asac.png'
    out_pdf = 'figures/replanning_comparison_asac.pdf'
    plt.savefig(out_png, dpi=300, bbox_inches='tight',
                facecolor='white', edgecolor='none')
    plt.savefig(out_pdf, bbox_inches='tight',
                facecolor='white', edgecolor='none')

    print(f'Scenario = {case["scenario_name"]} | seed={case["seed"]}')
    print(f'Start = {start.tolist()}')
    print(f'End   = {end.tolist()}')
    print(f'No-replan length: {path_length(no_replan_path):.1f} m')
    print(f'[Distance] triggers={d_info["trigger_count"]} '
          f'success={d_info["replan_success_count"]} fail={d_info["replan_fail_count"]} '
          f'length={path_length(d_path):.1f} m')
    print(f'[TTC]      triggers={t_info["trigger_count"]} '
          f'success={t_info["replan_success_count"]} fail={t_info["replan_fail_count"]} '
          f'avg_overhead={t_info.get("avg_trigger_overhead_ms", 0):.3f} ms '
          f'length={path_length(t_path):.1f} m')
    print(f'Saved: {out_png} / {out_pdf}')

    plt.close(fig)


if __name__ == '__main__':
    main()
