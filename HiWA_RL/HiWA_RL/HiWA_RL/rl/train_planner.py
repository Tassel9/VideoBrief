"""
Bézier Planner ASAC 训练模块。

使用 BezierPlannerEnv + ASACActor(34D→6D) + 三阶段课程学习:
  Phase A: S1 only, max_steps=5
  Phase B: S1+S2,   max_steps=8
  Phase C: S1-S4,   max_steps=10
升级条件: SR ≥ 60% 连续 100 episode。
"""
import os
import json
import numpy as np

try:
    import torch
    import torch.optim as optim
    TORCH_AVAILABLE = True
except ImportError:
    TORCH_AVAILABLE = False

from rl.waypoint_planner_env import WaypointPlannerEnv
from config import PlannerConfig, WindConfig
from problem.terrain import WindField


def _random_wind_field(rng, calm_prob, constant_prob, max_speed,
                       n_segments=4, seg_dur_range=(2.0, 6.0)):
    """采样一个 WindField（或 None表示 calm）。

    分布: calm | constant | piecewise_constant dynamic.
    seg_dur_range 下界 ≥ 2.0s = WaypointPlannerEnv 观测步长，避免混叠。
    """
    u = float(rng.random())
    if u < calm_prob:
        return None
    speed_ep = float(rng.uniform(0.5, max(max_speed, 0.5)))
    dir_ep = float(rng.uniform(0.0, 360.0))
    if u < calm_prob + constant_prob:
        return WindField.constant(speed=speed_ep, dir_deg=dir_ep)
    speeds, dirs, durs = [], [], []
    for _ in range(int(n_segments)):
        s = float(np.clip(speed_ep + rng.normal(0.0, max_speed * 0.25),
                          0.0, max_speed))
        d = float((dir_ep + rng.normal(0.0, 30.0)) % 360.0)
        dur = float(rng.uniform(*seg_dur_range))
        speeds.append(s); dirs.append(d); durs.append(dur)
    return WindField.piecewise_constant(speeds, dirs, durs)


_PHASE_WIND_PROFILES = {
    'A': WindConfig.TRAIN_WIND_PHASE_A,
    'B': WindConfig.TRAIN_WIND_PHASE_B,
    'C': WindConfig.TRAIN_WIND_PHASE_C,
}


# ---- Curriculum: 场景阶段(离散) ----
_SCENE_PHASES = [
    {'name': 'A',  'scenarios': [1]},            # 先学单场景
    {'name': 'B',  'scenarios': [1, 2]},          # 开放 S2
    {'name': 'C',  'scenarios': [1, 2, 3, 4]},    # 全场景泛化
]
_UPGRADE_SR = 0.60          # 场景升级所需的近期成功率
_UPGRADE_WINDOW = 100       # 保持该成功率的连续 episode 数
_MAX_STEPS = PlannerConfig.MAX_PLANNING_STEPS  # 35


def _create_env(terrain, max_steps, wind_aware=False, wind_risk_aware=False,
                v_norm=6.0):
    """用 PlannerConfig 默认参数构建 WaypointPlannerEnv。"""
    return WaypointPlannerEnv(
        terrain,
        start=PlannerConfig.START, end=PlannerConfig.END,
        step_size=PlannerConfig.STEP_SIZE,
        max_theta=PlannerConfig.MAX_THETA,
        max_phi=PlannerConfig.MAX_PHI,
        max_steps=max_steps,
        arrive_radius=PlannerConfig.ARRIVE_RADIUS,
        z_min=PlannerConfig.Z_MIN, z_max=PlannerConfig.Z_MAX,
        hmap_size=PlannerConfig.HEIGHTMAP_SIZE,
        hmap_spacing=PlannerConfig.HEIGHTMAP_SPACING,
        sigma_progress=PlannerConfig.SIGMA_PROGRESS,
        r_arrive=PlannerConfig.R_ARRIVE,
        r_crash=PlannerConfig.R_CRASH,
        r_step=PlannerConfig.R_STEP,
        r_timeout=PlannerConfig.R_TIMEOUT,
        wind_aware=wind_aware,
        wind_risk_aware=wind_risk_aware,
        v_norm=v_norm,
        wind_risk_horizon_s=PlannerConfig.WINDRISK_DRIFT_HORIZON_S,
        wind_risk_drift_norm=PlannerConfig.WINDRISK_DRIFT_NORM,
    )


def _warmup_action(state, rng):
    """
    APF-Guided Warmup (2D Waypoint): 朝目标方向 + heightmap 列级间隙检测 + 噪声。

    Heightmap 布局 (body-frame, _sample_heightmap 旋转矩阵):
      i 轴: 前方 (i=4 最前, i=0 最后)
      j 轴: 标准数学旋转, j 增大 → 机体左侧
        j=0,1 → 机体右侧 (RIGHT)
        j=3,4 → 机体左侧 (LEFT)

    State 索引:
      [3]  goal_forward (body-frame)
      [4]  goal_lateral (body-frame, +左/-右)
      [5]  goal_dz      (归一化海拔差)
      [9:34] 5×5 heightmap (正值=障碍高于 UAV)
    """
    # 1. 基础引力: 朝目标方向
    angle_to_goal = np.arctan2(state[4], state[3])
    # action[0] ∈ [-1,1] → Δθ ∈ [-π/4, π/4]
    theta_action = np.clip(angle_to_goal / (np.pi / 4.0), -1.0, 1.0)
    phi_action = np.clip(state[5] * 0.5, -1.0, 1.0)

    # 2. APF 避障: heightmap 产生斥力偏转 (列级间隙搜索)
    hmap = state[9:34].reshape(5, 5)   # (i=前后, j=左右)
    # 前向视野 (i=2,3,4)
    right_danger = np.sum(np.clip(hmap[2:5, 0:2], 0, None))
    left_danger = np.sum(np.clip(hmap[2:5, 3:5], 0, None))
    front_danger = np.sum(np.clip(hmap[3:5, 1:4], 0, None))

    # 列级间隙搜索: 逐列检查前方 (i=3,4) 是否有安全通道
    gap_steer = 0.8
    col_danger = np.array([np.sum(np.clip(hmap[3:5, j], 0, None))
                           for j in range(5)])
    best_col = np.argmin(col_danger)

    if front_danger > 0.3:
        # 前方有障碍
        if col_danger[best_col] < 0.1:
            # 存在安全列 → 导向该列
            col_offset = (best_col - 2) / 2.0  # [-1, 1]
            theta_action = np.clip(col_offset * gap_steer, -1.0, 1.0)
        elif right_danger < left_danger:
            theta_action = np.clip(theta_action - 0.35, -1.0, 1.0)
        elif left_danger < right_danger:
            theta_action = np.clip(theta_action + 0.35, -1.0, 1.0)
        else:
            phi_action = np.clip(phi_action + 0.3, -1.0, 1.0)
            theta_action += rng.choice([-0.2, 0.2])
    elif left_danger > 0.1 or right_danger > 0.1:
        lateral_bias = 0.15 * (right_danger - left_danger)
        theta_action = np.clip(theta_action + lateral_bias, -1.0, 1.0)

    # 3. 组装 2D 动作
    action = np.array([theta_action, phi_action], dtype=np.float32)

    # 4. 噪声 → 多样探索
    action += rng.normal(0, 0.25, size=2).astype(np.float32)
    return np.clip(action, -1.0, 1.0)


# =====================================================================
# Main training entry
# =====================================================================

def _torch_load_state_dict(path, device):
    try:
        obj = torch.load(path, map_location=device, weights_only=True)
    except TypeError:
        obj = torch.load(path, map_location=device)
    if isinstance(obj, dict) and 'state_dict' in obj:
        obj = obj['state_dict']
    return obj


def _copy_actor_prefix_state(actor, source_state, source_state_dim,
                             target_state_dim, hidden_dim):
    """Copy a smaller ASACActor into a larger state input actor.

    The extra wind-risk input columns are initialized to zero, so the target
    starts with the same policy as the source actor and can learn the new risk
    terms without losing the existing wind-aware behavior.
    """
    target_state = actor.state_dict()
    copied = []

    def copy_full(key):
        if key in source_state and source_state[key].shape == target_state[key].shape:
            target_state[key] = source_state[key].clone()
            copied.append(key)

    copy_full('fc1.bias')
    copy_full('fc2.bias')
    copy_full('fc_mean.bias')
    copy_full('fc_log_std.bias')

    if 'fc1.weight' in source_state:
        src = source_state['fc1.weight']
        tgt = target_state['fc1.weight'].clone()
        tgt[:, :source_state_dim] = src[:, :source_state_dim]
        tgt[:, source_state_dim:target_state_dim] = 0.0
        target_state['fc1.weight'] = tgt
        copied.append('fc1.weight')

    for key in ('fc2.weight', 'fc_mean.weight', 'fc_log_std.weight'):
        if key not in source_state:
            continue
        src = source_state[key]
        tgt = target_state[key].clone()
        src_prefix = hidden_dim + source_state_dim
        tgt_prefix = hidden_dim + target_state_dim
        tgt[:, :hidden_dim] = src[:, :hidden_dim]
        tgt[:, hidden_dim:hidden_dim + source_state_dim] = \
            src[:, hidden_dim:src_prefix]
        tgt[:, hidden_dim + source_state_dim:tgt_prefix] = 0.0
        target_state[key] = tgt
        copied.append(key)

    actor.load_state_dict(target_state)
    return copied


def warm_start_actor_from_model(actor, source_path, source_state_dim,
                                target_state_dim, hidden_dim, device=None,
                                verbose=True):
    if not source_path:
        return False
    if not os.path.exists(source_path):
        if verbose:
            print(f"  [Planner] warm-start skipped; missing {source_path}")
        return False
    source_state = _torch_load_state_dict(source_path, device)
    copied = _copy_actor_prefix_state(
        actor, source_state, source_state_dim, target_state_dim, hidden_dim)
    if verbose:
        print(f"  [Planner] warm-started actor from {source_path}")
        print(f"  [Planner] copied tensors: {', '.join(copied)}")
    return True


def init_windrisk_actor_from_windaware(output_path=None, source_path=None,
                                       device=None, verbose=True):
    """Create a 42D wind-risk actor initialized from the 39D wind-aware actor."""
    if not TORCH_AVAILABLE:
        raise RuntimeError("PyTorch is required")
    from rl.lightweight_policy import ASACActor, get_device

    device = device or get_device()
    source_path = source_path or os.path.join(
        PlannerConfig.MODEL_DIR, PlannerConfig.WINDAWARE_MODEL_NAME)
    output_path = output_path or os.path.join(
        PlannerConfig.MODEL_DIR, PlannerConfig.WINDRISK_MODEL_NAME)
    actor = ASACActor(
        state_dim=PlannerConfig.STATE_DIM_WINDRISK,
        action_dim=PlannerConfig.ACTION_DIM,
        hidden=PlannerConfig.HIDDEN_DIM,
        device=device,
    )
    ok = warm_start_actor_from_model(
        actor,
        source_path=source_path,
        source_state_dim=PlannerConfig.STATE_DIM_WINDAWARE,
        target_state_dim=PlannerConfig.STATE_DIM_WINDRISK,
        hidden_dim=PlannerConfig.HIDDEN_DIM,
        device=device,
        verbose=verbose,
    )
    if not ok:
        raise FileNotFoundError(source_path)
    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    torch.save(actor.state_dict(), output_path)
    if verbose:
        print(f"  [Planner] initialized wind-risk actor -> {output_path}")
    actor.eval()
    return actor


def train_planner(terrains, episodes=None, lr=None, gamma=None, tau=None,
                  batch_size=None, buffer_capacity=None, warmup_steps=None,
                  save_dir=None, verbose=True,
                  # --- L2/L3 wind-aware ---
                  wind_aware=False,
                  wind_risk_aware=False,
                  model_filename=None,
                  log_filename=None,
                  warm_start_model_path=None,
                  warm_start_state_dim=None,
                  seed=42):
    """
    ASAC 训练 Bézier Planner（课程学习 A→B→C）。

    Args:
        terrains: dict {1: terrain, 2: terrain, ...} — 按场景编号索引
        episodes: 总训练 episode 数 (默认 PlannerConfig.EPISODES)
        save_dir: 模型与日志保存目录 (默认 PlannerConfig.MODEL_DIR)
        verbose: 是否打印训练日志

    Returns:
        训练完成的 ASACActor (eval mode)
    """
    if not TORCH_AVAILABLE:
        raise RuntimeError("PyTorch is required for Planner training")

    from rl.lightweight_policy import ASACActor, ASACCritic, get_device
    from rl.replay_buffer import ReplayBuffer
    import copy

    # ---- 超参 ----
    episodes = PlannerConfig.EPISODES if episodes is None else episodes
    lr = PlannerConfig.LR if lr is None else lr
    gamma = PlannerConfig.GAMMA if gamma is None else gamma
    tau = PlannerConfig.TAU if tau is None else tau
    batch_size = PlannerConfig.BATCH_SIZE if batch_size is None else batch_size
    buffer_capacity = (PlannerConfig.BUFFER_CAPACITY
                       if buffer_capacity is None else buffer_capacity)
    warmup_steps = PlannerConfig.WARMUP_STEPS if warmup_steps is None else warmup_steps
    save_dir = save_dir or PlannerConfig.MODEL_DIR

    wind_risk_aware = bool(wind_risk_aware)
    wind_aware = bool(wind_aware) or wind_risk_aware

    # 模型与日志名（不覆盖原模型）
    if model_filename is None:
        if wind_risk_aware:
            model_filename = PlannerConfig.WINDRISK_MODEL_NAME
        elif wind_aware:
            model_filename = PlannerConfig.WINDAWARE_MODEL_NAME
        else:
            model_filename = 'planner_actor.pth'
    if log_filename is None:
        if wind_risk_aware:
            log_filename = PlannerConfig.WINDRISK_LOG_NAME
        elif wind_aware:
            log_filename = PlannerConfig.WINDAWARE_LOG_NAME
        else:
            log_filename = 'planner_train_log.json'

    device = get_device()
    if wind_risk_aware:
        state_dim = PlannerConfig.STATE_DIM_WINDRISK
    elif wind_aware:
        state_dim = PlannerConfig.STATE_DIM_WINDAWARE
    else:
        state_dim = PlannerConfig.STATE_DIM
    action_dim = PlannerConfig.ACTION_DIM
    hidden = PlannerConfig.HIDDEN_DIM

    # Seed: numpy / torch / cuda 统一
    np.random.seed(int(seed))
    torch.manual_seed(int(seed))
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(int(seed))

    if verbose:
        print(f"  [Planner] Device: {device}")
        print(f"  [Planner] episodes={episodes}, lr={lr}, γ={gamma}, τ={tau}")
        print(f"  [Planner] state={state_dim}, action={action_dim}, hidden={hidden}")
        print(f"  [Planner] wind_aware={wind_aware}, "
              f"wind_risk_aware={wind_risk_aware}, seed={seed}")
        print(f"  [Planner] save: {os.path.join(save_dir, model_filename)}")

    # dict 格式统一
    if isinstance(terrains, (list, tuple)):
        terrains = {i + 1: t for i, t in enumerate(terrains)}

    # ---- 网络 ----
    actor = ASACActor(state_dim, action_dim, hidden=hidden, device=device)
    if warm_start_model_path is not None:
        warm_start_actor_from_model(
            actor,
            source_path=warm_start_model_path,
            source_state_dim=(warm_start_state_dim
                              or PlannerConfig.STATE_DIM_WINDAWARE),
            target_state_dim=state_dim,
            hidden_dim=hidden,
            device=device,
            verbose=verbose,
        )
    critic1 = ASACCritic(state_dim, action_dim, hidden=hidden, device=device)
    critic2 = ASACCritic(state_dim, action_dim, hidden=hidden, device=device)
    target_c1 = copy.deepcopy(critic1)
    target_c2 = copy.deepcopy(critic2)

    actor_optim = optim.Adam(actor.parameters(), lr=lr)
    c1_optim = optim.Adam(critic1.parameters(), lr=lr)
    c2_optim = optim.Adam(critic2.parameters(), lr=lr)

    buffer = ReplayBuffer(state_dim, action_dim, capacity=buffer_capacity)
    rng = np.random.default_rng(int(seed))

    # ---- 自适应温度 (Bounded SAC: 松弛目标熵 + α 下界) ----
    target_entropy = -float(action_dim) * 0.5    # -1.0 (2D, 松弛)
    alpha_min = 0.10                             # α 下界, 提高保底探索能力
    log_alpha = torch.zeros(1, requires_grad=True, device=device)
    alpha_optim = optim.Adam([log_alpha], lr=lr)

    # ---- 课程: 场景阶段 ----
    phase_idx = 0
    stable_count = 0

    # ---- 统计 ----
    global_step = 0
    best_reward = -float('inf')
    best_avg_reward = -float('inf')
    recent_rewards = []
    recent_success = []
    log_entries = []

    for ep in range(episodes):
        phase = _SCENE_PHASES[min(phase_idx, len(_SCENE_PHASES) - 1)]

        # --- 场景阶段升级检测 ---
        if len(recent_success) >= 50:
            sr_50 = np.mean(recent_success[-50:])
            stable_count = stable_count + 1 if sr_50 >= _UPGRADE_SR else 0
            if stable_count >= _UPGRADE_WINDOW and phase_idx < len(_SCENE_PHASES) - 1:
                phase_idx += 1
                stable_count = 0
                phase = _SCENE_PHASES[phase_idx]
                if verbose:
                    print(f"  [Planner] Curriculum → Phase {phase['name']} "
                          f"at ep {ep + 1}")

        # --- 采样本 episode 的场景 ---
        available = [s for s in phase['scenarios'] if s in terrains]
        sid = int(rng.choice(available))
        terrain_ep = terrains[sid]

        # --- L2 wind-aware: per-episode wind injection (按 phase 课程) ---
        saved_wind = getattr(terrain_ep, 'wind', None)
        if wind_aware:
            calm_p, const_p, dyn_p, max_spd = _PHASE_WIND_PROFILES.get(
                phase['name'], WindConfig.TRAIN_WIND_PHASE_C)
            terrain_ep.wind = _random_wind_field(
                rng,
                calm_prob=calm_p,
                constant_prob=const_p,
                max_speed=max_spd,
                n_segments=WindConfig.TRAIN_DYN_NUM_SEGMENTS,
                seg_dur_range=WindConfig.TRAIN_DYN_SEG_DUR_RANGE,
            )
            if terrain_ep.wind is not None:
                terrain_ep.wind.reset()
        try:
            env = _create_env(
                terrain_ep, max_steps=_MAX_STEPS,
                wind_aware=wind_aware,
                wind_risk_aware=wind_risk_aware,
                v_norm=PlannerConfig.WINDAWARE_V_NORM,
            )
            state = env.reset()

            ep_reward = 0.0
            done = False

            while not done:
                # 动作选择
                if global_step < warmup_steps:
                    action_np = _warmup_action(state, rng)
                else:
                    state_t = torch.FloatTensor(state).unsqueeze(0).to(device)
                    with torch.no_grad():
                        action_t, _ = actor.sample(state_t)
                    action_np = action_t.squeeze(0).cpu().numpy()

                next_state, reward, done, info = env.step(action_np)
                buffer.add(state, action_np, reward, next_state, done)
                state = next_state
                ep_reward += reward

                # --- 离策略更新 (warmup 后) ---
                if global_step >= warmup_steps and len(buffer) >= batch_size:
                    batch = buffer.sample(batch_size, rng)
                    s = torch.FloatTensor(batch['states']).to(device)
                    a = torch.FloatTensor(batch['actions']).to(device)
                    r = torch.FloatTensor(batch['rewards']).unsqueeze(1).to(device)
                    sn = torch.FloatTensor(batch['next_states']).to(device)
                    d = torch.FloatTensor(batch['dones']).unsqueeze(1).to(device)

                    alpha = torch.clamp(log_alpha.exp(), min=alpha_min).detach()

                    # Critic update
                    with torch.no_grad():
                        a_next, logp_next = actor.sample(sn)
                        q_tgt = torch.min(target_c1(sn, a_next),
                                          target_c2(sn, a_next)) - alpha * logp_next
                        y = r + gamma * (1.0 - d) * q_tgt

                    for critic, opt in [(critic1, c1_optim), (critic2, c2_optim)]:
                        loss = ((critic(s, a) - y) ** 2).mean()
                        opt.zero_grad()
                        loss.backward()
                        torch.nn.utils.clip_grad_norm_(critic.parameters(), 1.0)
                        opt.step()

                    # Actor + Alpha update (every 2 steps)
                    if global_step % 2 == 0:
                        a_new, logp_new = actor.sample(s)
                        q_min = torch.min(critic1(s, a_new), critic2(s, a_new))
                        alpha_bounded = torch.clamp(log_alpha.exp(), min=alpha_min).detach()
                        actor_loss = (alpha_bounded * logp_new - q_min).mean()

                        actor_optim.zero_grad()
                        actor_loss.backward()
                        torch.nn.utils.clip_grad_norm_(actor.parameters(), 1.0)
                        actor_optim.step()

                        alpha_loss = -(log_alpha *
                                       (logp_new.detach() + target_entropy)).mean()
                        alpha_optim.zero_grad()
                        alpha_loss.backward()
                        alpha_optim.step()

                        # Target soft update
                        for tp, p in zip(target_c1.parameters(),
                                         critic1.parameters()):
                            tp.data.copy_(tau * p.data + (1.0 - tau) * tp.data)
                        for tp, p in zip(target_c2.parameters(),
                                         critic2.parameters()):
                            tp.data.copy_(tau * p.data + (1.0 - tau) * tp.data)

                global_step += 1
        finally:
            # 训练阶段挂的临时风必须撤回，避免污染 terrain 的下次 episode
            if wind_aware:
                terrain_ep.wind = saved_wind

        # ---- Episode 统计 ----
        recent_rewards.append(ep_reward)
        is_success = info.get('arrived', False)
        recent_success.append(1.0 if is_success else 0.0)
        if ep_reward > best_reward:
            best_reward = ep_reward

        if len(recent_rewards) > 100:
            recent_rewards.pop(0)
            recent_success.pop(0)

        # ---- Save best checkpoint (任何 Phase, SR≥60% 即保存) ----
        if (len(recent_rewards) >= 50
                and (ep + 1) % 100 == 0):
            avg_r = float(np.mean(recent_rewards))
            sr = float(np.mean(recent_success))
            if sr >= 0.60 and avg_r > 0 and avg_r > best_avg_reward:
                best_avg_reward = avg_r
                os.makedirs(save_dir, exist_ok=True)
                best_path = os.path.join(save_dir, model_filename)
                torch.save(actor.state_dict(), best_path)
                if verbose:
                    print(f"  [Planner] ★ Best model saved (avg={avg_r:.1f}, SR={sr:.0%}, Phase {phase['name']})")

        # JSON 日志 (每 100 ep)
        if (ep + 1) % 100 == 0:
            _sr = float(np.mean(recent_success)) if recent_success else 0.0
            _ar_val = float(np.mean(recent_rewards)) if recent_rewards else 0.0
            entry = {
                'episode': ep + 1,
                'success_rate': round(_sr, 4),
                'avg_reward': round(_ar_val, 2),
                'phase': phase['name'],
                'arrive_radius': PlannerConfig.ARRIVE_RADIUS,
                'alpha': round(max(float(log_alpha.exp().item()), alpha_min), 4),
            }
            log_entries.append(entry)

            # 增量保存日志 (防训练中断丢失)
            os.makedirs(save_dir, exist_ok=True)
            log_path = os.path.join(save_dir, log_filename)
            with open(log_path, 'w') as f:
                json.dump(log_entries, f, indent=2)

        if verbose and (ep + 1) % 100 == 0:
            avg_r = np.mean(recent_rewards) if recent_rewards else 0.0
            sr = np.mean(recent_success) if recent_success else 0.0
            eff_alpha = max(log_alpha.exp().item(), alpha_min)
            print(f"  [Planner] Ep {ep + 1}/{episodes}, phase={phase['name']}, "
                  f"S{sid}, reward={ep_reward:.1f}, avg={avg_r:.1f}, "
                  f"SR={sr:.0%}, α={eff_alpha:.3f}, steps={global_step}")

    # ---- 保存 ----
    os.makedirs(save_dir, exist_ok=True)
    # Save final model only if no best checkpoint was saved
    model_path = os.path.join(save_dir, model_filename)
    if best_avg_reward <= -float('inf'):
        torch.save(actor.state_dict(), model_path)
    else:
        final_path = os.path.join(
            save_dir, model_filename.replace('.pth', '_final.pth'))
        torch.save(actor.state_dict(), final_path)

    log_path = os.path.join(save_dir, log_filename)
    with open(log_path, 'w') as f:
        json.dump(log_entries, f, indent=2)

    if verbose:
        print(f"  [Planner] Actor saved → {model_path}")
        print(f"  [Planner] Log saved  → {log_path}")

    actor.eval()
    return actor


# =====================================================================
# Load helper
# =====================================================================

def load_planner(path=None, device=None, wind_aware=False,
                 wind_risk_aware=False, state_dim=None):
    """加载预训练 Planner Actor。

    wind_aware=True 默认加载 39D 风感知模型（planner_actor_windaware.pth）。
    wind_risk_aware=True 默认加载 42D 风风险模型（planner_actor_windrisk.pth）。
    """
    if not TORCH_AVAILABLE:
        raise RuntimeError("PyTorch is required")

    from rl.lightweight_policy import ASACActor, get_device
    device = device or get_device()
    wind_risk_aware = bool(wind_risk_aware)
    wind_aware = bool(wind_aware) or wind_risk_aware
    if state_dim is None:
        if wind_risk_aware:
            state_dim = PlannerConfig.STATE_DIM_WINDRISK
        elif wind_aware:
            state_dim = PlannerConfig.STATE_DIM_WINDAWARE
        else:
            state_dim = PlannerConfig.STATE_DIM
    if path is None:
        if wind_risk_aware:
            fname = PlannerConfig.WINDRISK_MODEL_NAME
        elif wind_aware:
            fname = PlannerConfig.WINDAWARE_MODEL_NAME
        else:
            fname = 'planner_actor.pth'
        path = os.path.join(PlannerConfig.MODEL_DIR, fname)

    actor = ASACActor(
        state_dim=state_dim,
        action_dim=PlannerConfig.ACTION_DIM,
        hidden=PlannerConfig.HIDDEN_DIM,
        device=device,
    )
    if os.path.exists(path):
        actor.load_state_dict(
            torch.load(path, map_location=device, weights_only=True))
        actor.eval()
    return actor
