"""
生成 ASAC 训练学习曲线 (论文用, 三合一子图)
  (a) Episode Reward  — 滑动平均 + 置信带
  (b) Success Rate
  (c) α (temperature)
标注 Phase A/B/C 分界线, 4 场景分色
"""
import json
import math
import numpy as np
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
import os

plt.rcParams.update({
    'font.family': 'Times New Roman',
    'font.size': 10,
    'axes.linewidth': 0.8,
    'figure.facecolor': 'white',
    'mathtext.fontset': 'stix',
})

# ── 配色 (4 场景) ──
COLORS = {
    'S1': '#4C72B0',   # 蓝
    'S2': '#DD8452',   # 橙
    'S3': '#55A868',   # 绿
    'S4': '#C44E52',   # 红
}
LABELS = {'S1': 'S1', 'S2': 'S2', 'S3': 'S3', 'S4': 'S4'}

# ── ASAC 温度参数 ──
LAMBDA_0 = 0.10
IOTA = 50_000
AVG_STEPS_PER_EP = 35  # 估计: 部分早期碰撞 + 成功到达 ≈ 35


def load_log(scenario_id):
    path = f'rl_models/asac_actor_{scenario_id}_train_log.json'
    with open(path) as f:
        data = json.load(f)
    episodes = np.array([d['episode'] for d in data])
    rewards = np.array([d['reward'] for d in data])
    success = np.array([d['success_rate'] for d in data])
    stages = [d['stage'] for d in data]
    return episodes, rewards, success, stages


def get_phase_boundaries(episodes, stages):
    """返回 A→B 和 B→C 的 episode 分界点"""
    ab, bc = None, None
    prev = stages[0]
    for i, st in enumerate(stages):
        if st != prev:
            if prev == 'easy' and st == 'medium':
                ab = episodes[i]
            elif prev == 'medium' and st == 'hard':
                bc = episodes[i]
            prev = st
    return ab, bc


def smooth(y, window=30):
    """滑动平均"""
    kernel = np.ones(window) / window
    return np.convolve(y, kernel, mode='same')


def confidence_band(y, window=30):
    """滑动标准差"""
    n = len(y)
    std = np.zeros(n)
    hw = window // 2
    for i in range(n):
        lo = max(0, i - hw)
        hi = min(n, i + hw + 1)
        std[i] = np.std(y[lo:hi])
    return std


def compute_alpha(episodes):
    """根据 episode 近似重建 α 曲线"""
    global_steps = episodes * AVG_STEPS_PER_EP
    alpha = LAMBDA_0 + (1.0 - LAMBDA_0) * np.exp(-global_steps / IOTA)
    return alpha


def main():
    scenarios = ['s1', 's2', 's3', 's4']
    data = {}
    for sid in scenarios:
        eps, rew, sr, stages = load_log(sid)
        ab, bc = get_phase_boundaries(eps, stages)
        key = sid.upper()
        data[key] = {
            'episodes': eps, 'rewards': rew,
            'success': sr, 'stages': stages,
            'phase_ab': ab, 'phase_bc': bc,
        }

    fig, (ax1, ax2, ax3) = plt.subplots(3, 1, figsize=(10, 8.5),
                                          sharex=True)

    # ══════════ (a) Episode Reward ══════════
    for key in ['S1', 'S2', 'S3', 'S4']:
        d = data[key]
        eps = d['episodes']
        rew_smooth = smooth(d['rewards'], window=30)
        rew_std = confidence_band(d['rewards'], window=30)
        c = COLORS[key]

        ax1.plot(eps, rew_smooth, color=c, linewidth=1.2,
                 label=key, alpha=0.90)
        ax1.fill_between(eps,
                         rew_smooth - rew_std,
                         rew_smooth + rew_std,
                         color=c, alpha=0.12)

    ax1.set_ylabel('Episode Reward', fontsize=11)
    ax1.set_title('(a) Episode Reward (Smoothed)', fontsize=12,
                  fontweight='bold', pad=8)
    ax1.legend(loc='lower right', fontsize=9, ncol=4,
               frameon=True, edgecolor='#CCCCCC', fancybox=True)
    ax1.grid(True, ls='--', alpha=0.25, lw=0.4)

    # ══════════ (b) Success Rate ══════════
    for key in ['S1', 'S2', 'S3', 'S4']:
        d = data[key]
        eps = d['episodes']
        sr_smooth = smooth(d['success'], window=20)
        c = COLORS[key]

        ax2.plot(eps, sr_smooth, color=c, linewidth=1.2,
                 label=key, alpha=0.90)

    ax2.set_ylabel('Success Rate', fontsize=11)
    ax2.set_title('(b) Success Rate', fontsize=12,
                  fontweight='bold', pad=8)
    ax2.set_ylim(-0.05, 1.05)
    ax2.axhline(y=0.60, color='#999999', linestyle=':', linewidth=0.8,
                alpha=0.6)
    ax2.text(20200, 0.60, '$SR_{50}=0.60$', fontsize=8,
             color='#666666', va='bottom')
    ax2.legend(loc='lower right', fontsize=9, ncol=4,
               frameon=True, edgecolor='#CCCCCC', fancybox=True)
    ax2.grid(True, ls='--', alpha=0.25, lw=0.4)

    # ══════════ (c) Temperature α ══════════
    # α 曲线对所有场景相同 (只依赖 global_step)
    eps_dense = np.linspace(1, 20000, 500)
    alpha_curve = compute_alpha(eps_dense)
    ax3.plot(eps_dense, alpha_curve, color='#8B5CF6', linewidth=1.8,
             label=r'$\alpha = \lambda_0 + (1-\lambda_0)\,e^{-n/\iota}$')
    ax3.axhline(y=LAMBDA_0, color='#999999', linestyle=':', linewidth=0.8,
                alpha=0.6)
    ax3.text(20200, LAMBDA_0, r'$\alpha_{\min}=0.10$', fontsize=8,
             color='#666666', va='bottom')
    ax3.set_ylabel(r'Temperature $\alpha$', fontsize=11)
    ax3.set_xlabel('Episode', fontsize=11)
    ax3.set_title(r'(c) Temperature $\alpha$', fontsize=12,
                  fontweight='bold', pad=8)
    ax3.set_ylim(0, 1.05)
    ax3.legend(loc='upper right', fontsize=9,
               frameon=True, edgecolor='#CCCCCC', fancybox=True)
    ax3.grid(True, ls='--', alpha=0.25, lw=0.4)

    # ══════════ Phase 分界线 ══════════
    for key in ['S1', 'S2', 'S3', 'S4']:
        d = data[key]
        c = COLORS[key]
        for ax in [ax1, ax2]:
            if d['phase_ab'] is not None:
                ax.axvline(x=d['phase_ab'], color=c, linestyle='--',
                           linewidth=0.8, alpha=0.50)
            if d['phase_bc'] is not None:
                ax.axvline(x=d['phase_bc'], color=c, linestyle='-.',
                           linewidth=0.8, alpha=0.50)

    # 在 ax1 顶部标注 Phase 区域 (用 S1 的分界做参考标注)
    ab_s1 = data['S1']['phase_ab'] or 250
    bc_s1 = data['S1']['phase_bc'] or 650

    # Phase 标注放在 ax1 上方
    y_top = ax1.get_ylim()[1]
    ax1.annotate('Phase A', xy=(ab_s1 / 2, 0.98),
                 fontsize=9, color='#555555', fontweight='bold',
                 ha='center', va='top',
                 xycoords=('data', 'axes fraction'))
    # 找所有场景 B→C 的中位
    bc_vals = [data[k]['phase_bc'] for k in ['S1','S2','S3','S4']
               if data[k]['phase_bc'] is not None]
    bc_median = np.median(bc_vals) if bc_vals else 1000
    ax1.annotate('Phase B', xy=((ab_s1 + bc_median) / 2, 0.98),
                 fontsize=9, color='#555555', fontweight='bold',
                 ha='center', va='top',
                 xycoords=('data', 'axes fraction'))
    ax1.annotate('Phase C', xy=((bc_median + 20000) / 2, 0.98),
                 fontsize=9, color='#555555', fontweight='bold',
                 ha='center', va='top',
                 xycoords=('data', 'axes fraction'))

    # 阶段分界图例条目
    phase_legend = [
        plt.Line2D([0], [0], color='#888888', linestyle='--',
                   linewidth=0.8, label='A→B boundary'),
        plt.Line2D([0], [0], color='#888888', linestyle='-.',
                   linewidth=0.8, label='B→C boundary'),
    ]
    ax1.legend(handles=ax1.get_legend_handles_labels()[0] + phase_legend,
               loc='lower right', fontsize=8, ncol=3,
               frameon=True, edgecolor='#CCCCCC', fancybox=True)

    plt.tight_layout(h_pad=1.2)

    os.makedirs('figures', exist_ok=True)
    plt.savefig('figures/training_curves.png', dpi=300,
                bbox_inches='tight', facecolor='white', edgecolor='none')
    plt.savefig('figures/training_curves.pdf',
                bbox_inches='tight', facecolor='white', edgecolor='none')
    print('Saved: figures/training_curves.png / .pdf')
    plt.show()


if __name__ == '__main__':
    main()
