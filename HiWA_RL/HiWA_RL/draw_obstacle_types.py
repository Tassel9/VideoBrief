"""
生成五种障碍物类型示意图 (论文用)
Building (AABB) / Skybridge / DynamicThreat / ThreatSource / NoFlyZone
"""
import numpy as np
import matplotlib.pyplot as plt
from mpl_toolkits.mplot3d import Axes3D
from mpl_toolkits.mplot3d.art3d import Poly3DCollection
import matplotlib.patches as mpatches

# ── 全局样式 ──────────────────────────────────────────────
plt.rcParams.update({
    'font.family': 'Times New Roman',
    'font.size': 11,
    'axes.linewidth': 0.8,
    'figure.facecolor': 'white',
})

# 柔和学术配色
C_BUILDING  = '#6C9BD2'   # 柔蓝
C_SKYBRIDGE = '#E8A87C'   # 柔橙
C_DYNAMIC   = '#E76F6F'   # 柔红
C_THREAT    = '#A8D8A8'   # 柔绿
C_NFZ       = '#C4A8D8'   # 柔紫
C_GROUND    = '#E8E8E0'   # 浅灰地面


def _draw_box(ax, x_range, y_range, z_range, color, alpha=0.35, edge_alpha=0.7):
    """绘制 AABB 长方体"""
    x0, x1 = x_range
    y0, y1 = y_range
    z0, z1 = z_range
    # 六个面
    verts = [
        # bottom
        [(x0,y0,z0),(x1,y0,z0),(x1,y1,z0),(x0,y1,z0)],
        # top
        [(x0,y0,z1),(x1,y0,z1),(x1,y1,z1),(x0,y1,z1)],
        # front
        [(x0,y0,z0),(x1,y0,z0),(x1,y0,z1),(x0,y0,z1)],
        # back
        [(x0,y1,z0),(x1,y1,z0),(x1,y1,z1),(x0,y1,z1)],
        # left
        [(x0,y0,z0),(x0,y1,z0),(x0,y1,z1),(x0,y0,z1)],
        # right
        [(x1,y0,z0),(x1,y1,z0),(x1,y1,z1),(x1,y0,z1)],
    ]
    poly = Poly3DCollection(verts, alpha=alpha, facecolor=color,
                            edgecolor=color, linewidth=0.6)
    ax.add_collection3d(poly)
    # 描边
    edges = [
        [(x0,y0,z0),(x1,y0,z0)], [(x1,y0,z0),(x1,y1,z0)],
        [(x1,y1,z0),(x0,y1,z0)], [(x0,y1,z0),(x0,y0,z0)],
        [(x0,y0,z1),(x1,y0,z1)], [(x1,y0,z1),(x1,y1,z1)],
        [(x1,y1,z1),(x0,y1,z1)], [(x0,y1,z1),(x0,y0,z1)],
        [(x0,y0,z0),(x0,y0,z1)], [(x1,y0,z0),(x1,y0,z1)],
        [(x1,y1,z0),(x1,y1,z1)], [(x0,y1,z0),(x0,y1,z1)],
    ]
    for e in edges:
        xs, ys, zs = zip(*e)
        ax.plot(xs, ys, zs, color=color, alpha=edge_alpha, linewidth=0.5)


def _draw_sphere(ax, center, radius, color, alpha=0.3, n=30):
    """绘制球体"""
    u = np.linspace(0, 2*np.pi, n)
    v = np.linspace(0, np.pi, n)
    x = center[0] + radius * np.outer(np.cos(u), np.sin(v))
    y = center[1] + radius * np.outer(np.sin(u), np.sin(v))
    z = center[2] + radius * np.outer(np.ones_like(u), np.cos(v))
    ax.plot_surface(x, y, z, color=color, alpha=alpha, linewidth=0, shade=True)


def _draw_cylinder(ax, center_xy, radius, z_range, color, alpha=0.25, n=40):
    """绘制圆柱体"""
    theta = np.linspace(0, 2*np.pi, n)
    z_vals = np.linspace(z_range[0], z_range[1], 2)
    Theta, Z = np.meshgrid(theta, z_vals)
    X = center_xy[0] + radius * np.cos(Theta)
    Y = center_xy[1] + radius * np.sin(Theta)
    ax.plot_surface(X, Y, Z, color=color, alpha=alpha, linewidth=0, shade=True)
    # 顶面和底面
    for z_val in z_range:
        r = np.linspace(0, radius, 2)
        R, Th = np.meshgrid(r, theta)
        Xc = center_xy[0] + R * np.cos(Th)
        Yc = center_xy[1] + R * np.sin(Th)
        Zc = np.full_like(Xc, z_val)
        ax.plot_surface(Xc, Yc, Zc, color=color, alpha=alpha+0.1, linewidth=0, shade=True)


def _draw_gaussian_field(ax, center, radius, color, alpha_max=0.35, n=50):
    """绘制高斯威胁场 (同心半透明球壳)"""
    # 底部投影圈
    theta = np.linspace(0, 2*np.pi, 80)
    for frac, a in [(1.0, 0.08), (0.6, 0.15), (0.3, 0.25)]:
        r = radius * frac
        u = np.linspace(0, 2*np.pi, 30)
        v = np.linspace(0, np.pi, 30)
        x = center[0] + r * np.outer(np.cos(u), np.sin(v))
        y = center[1] + r * np.outer(np.sin(u), np.sin(v))
        z = center[2] + r * np.outer(np.ones_like(u), np.cos(v))
        ax.plot_surface(x, y, z, color=color, alpha=a, linewidth=0, shade=True)
    # 中心点
    ax.scatter(*center, color=color, s=30, zorder=10, edgecolors='k', linewidth=0.5)


def _draw_ground(ax, xlim, ylim, z=0):
    """绘制地面平面"""
    xx = np.array([[xlim[0], xlim[1]], [xlim[0], xlim[1]]])
    yy = np.array([[ylim[0], ylim[0]], [ylim[1], ylim[1]]])
    zz = np.full_like(xx, z, dtype=float)
    ax.plot_surface(xx, yy, zz, color=C_GROUND, alpha=0.4, linewidth=0, shade=False)


def _setup_ax(ax, title, xlim, ylim, zlim):
    """统一坐标轴设置"""
    ax.set_xlim(xlim)
    ax.set_ylim(ylim)
    ax.set_zlim(zlim)
    ax.set_xlabel('X (m)', fontsize=8, labelpad=1)
    ax.set_ylabel('Y (m)', fontsize=8, labelpad=1)
    ax.set_zlabel('Z (m)', fontsize=8, labelpad=1)
    ax.set_title(title, fontsize=11, fontweight='bold', pad=8)
    ax.tick_params(labelsize=7, pad=0)
    ax.xaxis.pane.fill = False
    ax.yaxis.pane.fill = False
    ax.zaxis.pane.fill = False
    ax.xaxis.pane.set_edgecolor('lightgray')
    ax.yaxis.pane.set_edgecolor('lightgray')
    ax.zaxis.pane.set_edgecolor('lightgray')
    ax.grid(True, alpha=0.15, linewidth=0.3)
    ax.view_init(elev=25, azim=-55)


def main():
    fig = plt.figure(figsize=(9, 12))

    # 3 行 × 2 列布局, 第 6 格留空
    positions = [(3, 2, 1), (3, 2, 2),
                 (3, 2, 3), (3, 2, 4),
                 (3, 2, 5)]

    # ── (a) Building (AABB) ─────────────────────────────
    ax1 = fig.add_subplot(*positions[0], projection='3d')
    _draw_ground(ax1, (0, 100), (0, 100))
    _draw_box(ax1, (20, 80), (25, 75), (0, 70), C_BUILDING, alpha=0.40)
    ax1.text(50, 10, 78, 'h', fontsize=9, ha='center', color='#333', style='italic')
    ax1.text(50, 50, -12, 'x_range × y_range', fontsize=7, ha='center', color='#555')
    _setup_ax(ax1, '(a) Building (AABB)', (0,100), (0,100), (0,100))

    # ── (b) Skybridge ────────────────────────────────────
    ax2 = fig.add_subplot(*positions[1], projection='3d')
    _draw_ground(ax2, (0, 100), (0, 100))
    _draw_box(ax2, (5, 30), (20, 80), (0, 70), C_BUILDING, alpha=0.25)
    _draw_box(ax2, (70, 95), (20, 80), (0, 75), C_BUILDING, alpha=0.25)
    _draw_box(ax2, (30, 70), (38, 62), (45, 55), C_SKYBRIDGE, alpha=0.50)
    ax2.plot([75, 85], [82, 82], [45, 45], color='k', lw=0.6, ls='--')
    ax2.plot([75, 85], [82, 82], [55, 55], color='k', lw=0.6, ls='--')
    ax2.text(88, 82, 45, '$z_{base}$', fontsize=8, color='#333')
    ax2.text(88, 82, 55, '$z_{top}$', fontsize=8, color='#333')
    _setup_ax(ax2, '(b) Skybridge (Elevated AABB)', (0,100), (0,100), (0,100))

    # ── (c) Dynamic Threat ───────────────────────────────
    ax3 = fig.add_subplot(*positions[2], projection='3d')
    _draw_ground(ax3, (0, 100), (0, 100))
    center_dt = (50, 50, 50)
    _draw_sphere(ax3, center_dt, 18, C_DYNAMIC, alpha=0.30)
    t = np.linspace(0, 1, 30)
    traj_x = 50 + 30 * t
    traj_y = 50 + 20 * t
    traj_z = 50 + 5 * np.sin(2*np.pi*t)
    ax3.plot(traj_x, traj_y, traj_z, color=C_DYNAMIC, ls='--', lw=1.2, alpha=0.7)
    ax3.quiver(traj_x[-2], traj_y[-2], traj_z[-2],
               traj_x[-1]-traj_x[-2], traj_y[-1]-traj_y[-2], traj_z[-1]-traj_z[-2],
               color=C_DYNAMIC, arrow_length_ratio=0.6, lw=1.5)
    ax3.plot([50, 68], [50, 50], [50, 50], color='k', lw=0.7)
    ax3.text(60, 48, 53, 'r', fontsize=9, ha='center', color='#333', style='italic')
    ax3.text(75, 68, 55, 'v', fontsize=9, ha='center', color=C_DYNAMIC, style='italic')
    _setup_ax(ax3, '(c) Dynamic Threat (Moving Sphere)', (0,100), (0,100), (0,100))

    # ── (d) Threat Source ────────────────────────────────
    ax4 = fig.add_subplot(*positions[3], projection='3d')
    _draw_ground(ax4, (0, 100), (0, 100))
    center_ts = (50, 50, 40)
    _draw_gaussian_field(ax4, center_ts, 35, C_THREAT)
    ax4.plot([50, 85], [50, 50], [40, 40], color='k', lw=0.7, ls='-.')
    ax4.text(70, 45, 44, 'R', fontsize=9, ha='center', color='#333', style='italic')
    for frac in [1.0, 0.6, 0.3]:
        th = np.linspace(0, 2*np.pi, 60)
        r = 35 * frac
        ax4.plot(50 + r*np.cos(th), 50 + r*np.sin(th),
                 np.full(60, 0.5), color=C_THREAT, alpha=0.3, lw=0.5)
    ax4.text(50, 50, 10, 'Gaussian\ndecay', fontsize=7, ha='center', color='#555')
    _setup_ax(ax4, '(d) Threat Source (Gaussian Field)', (0,100), (0,100), (0,100))

    # ── (e) No-Fly Zone ─────────────────────────────────
    ax5 = fig.add_subplot(*positions[4], projection='3d')
    _draw_ground(ax5, (0, 100), (0, 100))
    _draw_cylinder(ax5, (50, 50), 25, (0, 90), C_NFZ, alpha=0.22)
    ax5.plot([50, 75], [50, 50], [45, 45], color='k', lw=0.7)
    ax5.text(65, 45, 48, 'r', fontsize=9, ha='center', color='#333', style='italic')
    ax5.plot([80, 80], [50, 50], [0, 90], color='k', lw=0.6, ls='--')
    ax5.text(85, 50, 0, '$z_{min}$', fontsize=8, color='#333')
    ax5.text(85, 50, 90, '$z_{max}$', fontsize=8, color='#333')
    # 用 X 文字替代 ✕ 特殊字符 (Times New Roman 不含该 glyph)
    ax5.text(50, 50, 50, 'X', fontsize=18, ha='center', va='center',
             color=C_NFZ, fontweight='bold', alpha=0.5)
    _setup_ax(ax5, '(e) No-Fly Zone (Cylinder)', (0,100), (0,100), (0,100))

    plt.tight_layout(h_pad=2.5, w_pad=1.5)
    plt.savefig('figures/obstacle_types.png', dpi=300, bbox_inches='tight',
                facecolor='white', edgecolor='none')
    plt.savefig('figures/obstacle_types.pdf', bbox_inches='tight',
                facecolor='white', edgecolor='none')
    print('Saved: figures/obstacle_types.png / .pdf')
    plt.show()


if __name__ == '__main__':
    main()
