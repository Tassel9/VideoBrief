"""
System Overview — ASAC-based UAV Path Planning Architecture Diagram
Run: python draw_system_overview.py
Output: figures/system_overview.pdf / .png
"""
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch
import numpy as np
import os

# ── Global Style ─────────────────────────────────────────────
plt.rcParams.update({
    'font.family': 'sans-serif',
    'font.sans-serif': ['Arial', 'Helvetica', 'DejaVu Sans'],
    'font.size': 9,
    'text.color': '#2C3E50',
    'axes.facecolor': 'white',
    'figure.facecolor': 'white',
})

# ── Color Palette (soft academic tones) ──────────────────────
C_ENV       = '#D5E8D4'   # soft green   — Simulation Environment
C_ENV_BD    = '#82B366'
C_TRAIN     = '#DAE8FC'   # soft blue    — Training Pipeline
C_TRAIN_BD  = '#6C8EBF'
C_NET       = '#E1D5E7'   # soft purple  — Network Architecture
C_NET_BD    = '#9673A6'
C_POST      = '#FFF2CC'   # soft yellow  — Post-processing
C_POST_BD   = '#D6B656'
C_REPLAN    = '#F8CECC'   # soft red     — Event-triggered Replanning
C_REPLAN_BD = '#B85450'
C_ARROW     = '#5D6D7E'
C_DARK      = '#2C3E50'
C_GRAY      = '#7F8C8D'
C_WHITE     = '#FFFFFF'

fig, ax = plt.subplots(1, 1, figsize=(18, 8.5))
ax.set_xlim(-0.5, 18.0)
ax.set_ylim(-0.5, 8.5)
ax.set_aspect('equal')
ax.axis('off')

# ── Helpers ──────────────────────────────────────────────────
def draw_box(x, y, w, h, label, fc, ec, fontsize=9, bold=True,
             sublabel=None, sublabel_fs=7, rx=0.15):
    box = FancyBboxPatch((x, y), w, h, boxstyle=f"round,pad=0.08,rounding_size={rx}",
                          facecolor=fc, edgecolor=ec, linewidth=1.3, zorder=2)
    ax.add_patch(box)
    if sublabel:
        ax.text(x + w/2, y + h/2 + 0.15, label, ha='center', va='center',
                fontsize=fontsize, fontweight='bold' if bold else 'normal',
                color=C_DARK, zorder=3)
        ax.text(x + w/2, y + h/2 - 0.22, sublabel, ha='center', va='center',
                fontsize=sublabel_fs, color=C_GRAY, zorder=3, style='italic')
    else:
        ax.text(x + w/2, y + h/2, label, ha='center', va='center',
                fontsize=fontsize, fontweight='bold' if bold else 'normal',
                color=C_DARK, zorder=3)
    return (x, y, w, h)


def draw_arrow(x1, y1, x2, y2, label=None, color=C_ARROW, style='->', lw=1.2,
               label_offset=(0, 0.15)):
    ax.annotate('', xy=(x2, y2), xytext=(x1, y1),
                arrowprops=dict(arrowstyle=style, color=color, lw=lw,
                                connectionstyle='arc3,rad=0'),
                zorder=4)
    if label:
        mx, my = (x1+x2)/2 + label_offset[0], (y1+y2)/2 + label_offset[1]
        ax.text(mx, my, label, ha='center', va='center', fontsize=7,
                color=C_GRAY, zorder=5)


def draw_dashed_arrow(x1, y1, x2, y2, label=None, color=C_ARROW, lw=1.0,
                      label_offset=(0, 0.15)):
    ax.annotate('', xy=(x2, y2), xytext=(x1, y1),
                arrowprops=dict(arrowstyle='->', color=color, lw=lw,
                                linestyle='dashed',
                                connectionstyle='arc3,rad=0'),
                zorder=4)
    if label:
        mx, my = (x1+x2)/2 + label_offset[0], (y1+y2)/2 + label_offset[1]
        ax.text(mx, my, label, ha='center', va='center', fontsize=7,
                color=C_GRAY, zorder=5)


def draw_group_frame(x, y, w, h, title, ec, lw=1.5, fs=10):
    rect = FancyBboxPatch((x, y), w, h,
                           boxstyle="round,pad=0.1,rounding_size=0.2",
                           facecolor='none', edgecolor=ec,
                           linewidth=lw, linestyle='--', zorder=1)
    ax.add_patch(rect)
    ax.text(x + 0.15, y + h - 0.08, title, ha='left', va='top',
            fontsize=fs, fontweight='bold', color=ec, zorder=3)


# ══════════════════════════════════════════════════════════════
# BLOCK 1: 3D Urban Simulation Environment  (left column)
# ══════════════════════════════════════════════════════════════
draw_group_frame(0, 1.0, 3.4, 6.9, 'Simulation Environment', C_ENV_BD)

draw_box(0.2, 6.5, 3.0, 0.8, '3D Urban Terrain', C_ENV, C_ENV_BD,
         sublabel='1000m x 1000m x 120m')
draw_box(0.2, 5.2, 3.0, 0.8, 'Static Obstacles', C_ENV, C_ENV_BD,
         sublabel='AABB Buildings + Skybridges')
draw_box(0.2, 3.9, 3.0, 0.8, 'Dynamic Threats', C_ENV, C_ENV_BD,
         sublabel='Moving Spheres (3-5 m/s)')
draw_box(0.2, 2.6, 3.0, 0.8, 'No-Fly Zones', C_ENV, C_ENV_BD,
         sublabel='Cylindrical Restricted Areas')
draw_box(0.2, 1.5, 3.0, 0.8, 'Collision Detector', C_ENV, C_ENV_BD,
         sublabel='Multi-layer Ray Marching')

# vertical arrows within env
for yy in [6.5, 5.2, 3.9, 2.6]:
    draw_arrow(1.7, yy, 1.7, yy - 0.15, color=C_ENV_BD, lw=0.8)

# ══════════════════════════════════════════════════════════════
# BLOCK 2: ASAC Training Pipeline  (center column)
# ══════════════════════════════════════════════════════════════
draw_group_frame(4.0, 2.8, 5.4, 5.1, 'Offline Training (ASAC)', C_TRAIN_BD)

# Curriculum Learning
draw_box(4.3, 6.4, 4.8, 0.9, 'Curriculum Learning', C_TRAIN, C_TRAIN_BD,
         sublabel='Phase A (S1) → B (S1-S2) → C (S1-S4)')

# APF Warmup
draw_box(4.3, 5.1, 2.2, 0.8, 'APF Warmup', C_TRAIN, C_TRAIN_BD,
         sublabel='First 3K steps')

# Replay Buffer
draw_box(7.0, 5.1, 2.1, 0.8, 'Replay Buffer', C_TRAIN, C_TRAIN_BD,
         sublabel='200K capacity')

# ASAC Actor-Critic (network detail)
draw_box(4.3, 3.5, 4.8, 1.1, 'ASAC Actor-Critic', C_NET, C_NET_BD, fontsize=10,
         sublabel='Residual MLP (37D → 128 → 128 → 2D), ~25K params')

# Arrows in training block
draw_arrow(5.4, 5.1, 5.4, 4.65, color=C_TRAIN_BD, lw=0.8,
           label='guided samples', label_offset=(0.8, 0.1))
draw_arrow(7.0, 5.5, 6.7, 5.5, color=C_TRAIN_BD, lw=0.8)
draw_arrow(8.0, 5.1, 8.0, 4.65, color=C_TRAIN_BD, lw=0.8,
           label='mini-batch', label_offset=(0.6, 0.1))
draw_arrow(6.7, 6.4, 6.7, 5.95, color=C_TRAIN_BD, lw=0.8)

# Adaptive alpha
draw_box(4.3, 3.05, 4.8, 0.38, '', C_WHITE, C_NET_BD, bold=False)
ax.text(6.7, 3.24, 'Bounded Adaptive α  (α_min = 0.10, Target Entropy = -1.0)',
        ha='center', va='center', fontsize=6.5, color=C_NET_BD, zorder=3)

# env → training interaction
draw_arrow(3.2, 4.1, 4.3, 4.1, label='state (37D)', color=C_ARROW, lw=1.3,
           label_offset=(0, 0.22))
draw_dashed_arrow(4.3, 1.9, 3.2, 1.9, label='action (2D)',
                  color=C_ARROW, lw=1.0, label_offset=(0, 0.2))

# R_composite label near env→training
draw_box(4.0, 0.3, 5.4, 0.9, 'Composite Reward', C_TRAIN, C_TRAIN_BD,
         sublabel='R_arrive=+50 / R_crash=-100 / R_step=-0.5 / R_progress')
draw_arrow(3.2, 1.9, 4.0, 0.95, color=C_ENV_BD, lw=0.8,
           label='reward', label_offset=(-0.3, 0.15))

# ══════════════════════════════════════════════════════════════
# BLOCK 3: Online Inference + Post-processing  (right column, top)
# ══════════════════════════════════════════════════════════════
draw_group_frame(10.0, 4.7, 7.6, 3.2, 'Online Inference', C_POST_BD)

draw_box(10.3, 6.4, 2.4, 0.9, 'ASAC Actor', C_NET, C_NET_BD, fontsize=9,
         sublabel='Forward Pass (~37ms)')

draw_box(13.2, 6.4, 4.1, 0.9, 'Post-processing Pipeline', C_POST, C_POST_BD,
         sublabel='Truncation → LOS Pruning → Resampling')

draw_box(10.3, 5.1, 7.0, 0.9, 'Waypoint Path (raw → refined)', C_POST, C_POST_BD,
         sublabel='Fixed step 30m → Uniform 2m spacing')

# L-shaped trained weights arrow (vertical then horizontal)
ax.plot([9.1, 9.1], [4.6, 6.85], color=C_NET_BD, lw=1.3, zorder=4,
        solid_capstyle='round')
draw_arrow(9.1, 6.85, 10.3, 6.85, color=C_NET_BD, lw=1.3)
ax.text(9.5, 6.55, 'trained weights', ha='right', va='center', fontsize=7,
        color=C_GRAY, zorder=5)
draw_arrow(12.7, 6.85, 13.2, 6.85, color=C_POST_BD, lw=1.0)
draw_arrow(15.25, 6.4, 15.25, 6.05, color=C_POST_BD, lw=1.0)

# ══════════════════════════════════════════════════════════════
# BLOCK 4: Event-Triggered Replanning  (right column, bottom)
# ══════════════════════════════════════════════════════════════
draw_group_frame(10.0, 0.3, 7.6, 3.6, 'Event-Triggered Replanning', C_REPLAN_BD)

draw_box(10.3, 2.5, 2.8, 0.8, 'Ray-Cast Sensing', C_REPLAN, C_REPLAN_BD,
         sublabel='4-dir, 60m range, 2m step')

draw_box(13.8, 2.5, 3.5, 0.8, 'Threat Detector', C_REPLAN, C_REPLAN_BD,
         sublabel='dist < 2.5 × radius → trigger')

draw_box(10.3, 1.0, 2.8, 0.8, 'Replanning Controller', C_REPLAN, C_REPLAN_BD,
         sublabel='max 10 replans')

draw_box(13.8, 1.0, 3.5, 0.8, 'Path Stitching', C_REPLAN, C_REPLAN_BD,
         sublabel='Inherit yaw + LOS prune')

# arrows in replanning block
draw_arrow(13.1, 2.9, 13.8, 2.9, color=C_REPLAN_BD, lw=0.8)
draw_arrow(11.7, 2.5, 11.7, 1.85, color=C_REPLAN_BD, lw=0.8,
           label='trigger', label_offset=(0.4, 0.0))
draw_arrow(15.5, 2.5, 15.5, 1.85, color=C_REPLAN_BD, lw=0.8,
           label='trigger', label_offset=(0.45, 0.0))
draw_arrow(13.1, 1.4, 13.8, 1.4, color=C_REPLAN_BD, lw=0.8,
           label='new path', label_offset=(0, 0.18))

# replanning → ASAC Actor (re-invoke) — routed along left frame edge
ax.plot([10.3, 10.1], [1.4, 1.4], color=C_REPLAN_BD, lw=1.0,
        linestyle='--', zorder=4)
ax.plot([10.1, 10.1], [1.4, 5.55], color=C_REPLAN_BD, lw=1.0,
        linestyle='--', zorder=4)
ax.annotate('', xy=(10.3, 5.55), xytext=(10.1, 5.55),
            arrowprops=dict(arrowstyle='->', color=C_REPLAN_BD, lw=1.0,
                            linestyle='dashed'), zorder=4)
ax.text(9.6, 4.3, 're-invoke', ha='center', va='center', fontsize=6.5,
        color=C_REPLAN_BD, zorder=5)
ax.text(9.6, 4.05, 'ASAC', ha='center', va='center', fontsize=6.5,
        color=C_REPLAN_BD, zorder=5)

# Post-proc output → Replanning input — routed along right frame edge
ax.plot([17.3, 17.8], [5.55, 5.55], color=C_ARROW, lw=1.0, zorder=4)
ax.plot([17.8, 17.8], [5.55, 2.9], color=C_ARROW, lw=1.0, zorder=4)
draw_arrow(17.8, 2.9, 17.3, 2.9, color=C_ARROW, lw=1.0)
ax.text(18.1, 4.3, 'planned path', ha='center', va='center', fontsize=6.5,
        color=C_GRAY, zorder=5, rotation=90)

# ══════════════════════════════════════════════════════════════
# Final output label
# ══════════════════════════════════════════════════════════════
draw_box(14.8, 0.0, 2.7, 0.6, 'Collision-Free Path', '#E8F8F5', '#1ABC9C',
         fontsize=9, sublabel='for flight execution')
draw_arrow(16.1, 1.0, 16.1, 0.6, color='#1ABC9C', lw=1.3)

# ── Save ─────────────────────────────────────────────────────
os.makedirs('figures', exist_ok=True)
fig.savefig('figures/system_overview.pdf', dpi=300, bbox_inches='tight',
            pad_inches=0.15, facecolor='white')
fig.savefig('figures/system_overview.png', dpi=300, bbox_inches='tight',
            pad_inches=0.15, facecolor='white')
print('Saved → figures/system_overview.pdf / .png')
plt.close()
