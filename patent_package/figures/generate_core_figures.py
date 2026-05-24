"""Generate simple black-and-white patent figure drafts."""
from __future__ import annotations

from pathlib import Path

import matplotlib.pyplot as plt
from matplotlib.patches import Circle, FancyArrowPatch, Rectangle


OUT_DIR = Path(__file__).resolve().parent


def _box(ax, xy, wh, text, fontsize=9):
    rect = Rectangle(xy, wh[0], wh[1], fill=False, linewidth=1.4, edgecolor="black")
    ax.add_patch(rect)
    ax.text(
        xy[0] + wh[0] / 2,
        xy[1] + wh[1] / 2,
        text,
        ha="center",
        va="center",
        fontsize=fontsize,
        wrap=True,
    )
    return rect


def _arrow(ax, start, end, text=None, rad=0.0):
    arr = FancyArrowPatch(
        start,
        end,
        arrowstyle="->",
        mutation_scale=12,
        linewidth=1.2,
        color="black",
        connectionstyle=f"arc3,rad={rad}",
    )
    ax.add_patch(arr)
    if text:
        ax.text((start[0] + end[0]) / 2, (start[1] + end[1]) / 2 + 0.15, text, fontsize=8, ha="center")


def _save(fig, name):
    fig.tight_layout()
    fig.savefig(OUT_DIR / f"{name}.png", dpi=220, bbox_inches="tight")
    fig.savefig(OUT_DIR / f"{name}.pdf", bbox_inches="tight")
    plt.close(fig)


def fig1_system_architecture():
    fig, ax = plt.subplots(figsize=(10.5, 6))
    ax.set_xlim(0, 12)
    ax.set_ylim(0, 8)
    ax.axis("off")
    _box(ax, (0.5, 5.8), (2.2, 1.0), "UAV state\nTarget state")
    _box(ax, (0.5, 4.2), (2.2, 1.0), "Terrain\nObstacles\nNFZ")
    _box(ax, (0.5, 2.6), (2.2, 1.0), "Wind-field\ninformation")
    _box(ax, (3.3, 5.0), (2.5, 1.2), "Wind-risk\nstate builder")
    _box(ax, (6.5, 5.0), (2.3, 1.2), "High-level\nwaypoint policy")
    _box(ax, (9.5, 5.0), (2.0, 1.2), "Waypoint\nintent")
    _box(ax, (6.5, 2.3), (2.3, 1.2), "Event trigger\nscheduler")
    _box(ax, (9.5, 2.3), (2.0, 1.2), "Lower-layer\nexecutor")
    _box(ax, (6.5, 0.7), (2.3, 1.0), "Executed\ntrajectory")
    _box(ax, (3.3, 0.7), (2.5, 1.0), "Safety metrics\nclearance / TTC")
    for y in (6.3, 4.7, 3.1):
        _arrow(ax, (2.7, y), (3.3, 5.6))
    _arrow(ax, (5.8, 5.6), (6.5, 5.6))
    _arrow(ax, (8.8, 5.6), (9.5, 5.6))
    _arrow(ax, (10.5, 5.0), (10.5, 3.5))
    _arrow(ax, (10.5, 2.3), (8.8, 1.2))
    _arrow(ax, (6.5, 1.2), (5.8, 1.2))
    _arrow(ax, (3.3, 1.2), (2.2, 2.6), text="feedback")
    _arrow(ax, (5.8, 1.2), (6.5, 2.8))
    _arrow(ax, (7.65, 3.5), (7.65, 5.0), text="selective call")
    ax.set_title("Fig. 1 Hierarchical Closed-Loop Navigation System", fontsize=12)
    _save(fig, "fig1_system_architecture")


def fig2_wind_risk_state():
    fig, ax = plt.subplots(figsize=(8, 6))
    ax.set_xlim(-1, 9)
    ax.set_ylim(-1, 7)
    ax.axis("off")
    ax.plot([1, 5.5], [1, 4.8], color="black", linewidth=1.4)
    ax.scatter([1], [1], s=40, color="black")
    ax.text(0.7, 0.55, "UAV", fontsize=9)
    _arrow(ax, (1, 1), (3.1, 2.8), text="heading")
    _arrow(ax, (1, 1), (1.0, 4.3), text="world wind")
    _arrow(ax, (1, 1), (2.55, 2.3), text="along")
    _arrow(ax, (1, 1), (-0.05, 2.25), text="lateral")
    _box(ax, (4.1, 4.6), (2.1, 0.9), "world wind\nwx, wy")
    _box(ax, (4.1, 3.1), (2.1, 0.9), "projection to\nmotion direction")
    _box(ax, (4.1, 1.6), (2.1, 0.9), "risk state\nalong, lateral,\ndrift")
    _box(ax, (6.8, 2.3), (1.6, 1.2), "waypoint\npolicy input")
    _arrow(ax, (5.15, 4.6), (5.15, 4.0))
    _arrow(ax, (5.15, 3.1), (5.15, 2.5))
    _arrow(ax, (6.2, 2.05), (6.8, 2.9))
    ax.set_title("Fig. 2 Wind-Disturbance Risk State Conversion", fontsize=12)
    _save(fig, "fig2_wind_risk_state")


def fig3_planned_executed_replan():
    fig, ax = plt.subplots(figsize=(9, 6))
    ax.set_xlim(0, 10)
    ax.set_ylim(0, 7)
    ax.set_aspect("equal", adjustable="box")
    ax.axis("off")
    ax.plot([0.8, 3.0, 5.3, 8.8], [1.0, 2.4, 3.0, 5.8], "k--", linewidth=1.4, label="planned")
    ax.plot([0.8, 2.3, 3.8, 4.8, 5.2], [1.0, 1.7, 1.9, 2.2, 2.4], "k-", linewidth=1.6, label="executed no replan")
    ax.plot([5.2, 6.3, 7.5, 8.8], [2.4, 3.4, 4.7, 5.8], "k-", linewidth=2.0, label="executed after replan")
    obs = Circle((5.4, 2.9), 0.85, fill=False, linewidth=1.4, edgecolor="black")
    ax.add_patch(obs)
    ax.text(4.65, 3.9, "risk envelope", fontsize=9)
    ax.scatter([0.8, 8.8], [1.0, 5.8], s=45, color="black")
    ax.text(0.45, 0.55, "start", fontsize=9)
    ax.text(8.55, 6.15, "goal", fontsize=9)
    ax.scatter([5.2], [2.4], s=55, facecolor="white", edgecolor="black", linewidth=1.4)
    ax.text(5.35, 2.1, "current real\nposition", fontsize=8)
    _arrow(ax, (5.2, 2.4), (6.25, 3.35), text="replan")
    _arrow(ax, (4.3, 1.1), (4.3, 2.05), text="wind drift")
    ax.legend(loc="upper left", frameon=False, fontsize=8)
    ax.set_title("Fig. 3 Planned Path vs Executed-Trajectory Replanning", fontsize=12)
    _save(fig, "fig3_planned_executed_replan")


def main():
    fig1_system_architecture()
    fig2_wind_risk_state()
    fig3_planned_executed_replan()
    print(f"Saved core figures to {OUT_DIR}")


if __name__ == "__main__":
    main()

