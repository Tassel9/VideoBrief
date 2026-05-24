"""
段级 RL 策略训练（REINFORCE + 课程学习）
分三阶段课程：easy（平坦段）→ medium（有山段）→ hard（复杂段）
"""
import os
import json
import numpy as np

from rl.environment import UAVSegmentEnv
from rl.lightweight_policy import SegmentPolicy, TORCH_AVAILABLE

if TORCH_AVAILABLE:
    import torch
    import torch.optim as optim


def _sample_segment(terrain, difficulty, rng):
    """
    根据难度采样训练段的起终点。
    difficulty: 'easy' | 'medium' | 'hard'
    
    ===【19维泛化修复】高度随机化，防止绝对坐标过拟合===
    起点Z和终点Z独立随机在[20, 50]米之间，强制网络学习相对高度差！
    """
    xr = terrain.x_range
    yr = terrain.y_range
    margin = (xr[1] - xr[0]) * 0.1

    if difficulty == 'easy':
        # 平坦区域，短段
        cx = rng.uniform(xr[0] + margin * 3, xr[1] - margin * 3)
        cy = rng.uniform(yr[0] + margin * 3, yr[1] - margin * 3)
        seg_len = rng.uniform(5, 15)
    elif difficulty == 'medium':
        # 靠近山峰，中等段
        if terrain.peaks:
            pk = terrain.peaks[rng.integers(len(terrain.peaks))]
            cx = pk[0] + rng.uniform(-8, 8)
            cy = pk[1] + rng.uniform(-8, 8)
        else:
            cx = rng.uniform(xr[0] + margin, xr[1] - margin)
            cy = rng.uniform(yr[0] + margin, yr[1] - margin)
        seg_len = rng.uniform(10, 25)
    else:  # hard
        # 25% 峰顶 + 15% 威胁源 + 30% 建筑附近 + 30% 全域随机
        r_val = rng.random()
        if r_val < 0.25 and terrain.peaks:
            pk = terrain.peaks[rng.integers(len(terrain.peaks))]
            cx = pk[0] + rng.uniform(-6, 6)
            cy = pk[1] + rng.uniform(-6, 6)
        elif r_val < 0.40 and hasattr(terrain, 'threat_sources') and terrain.threat_sources:
            ts = terrain.threat_sources[rng.integers(len(terrain.threat_sources))]
            cx = ts.center[0] + rng.uniform(-15, 15)
            cy = ts.center[1] + rng.uniform(-15, 15)
        elif r_val < 0.70 and hasattr(terrain, 'buildings') and terrain.buildings:
            b = terrain.buildings[rng.integers(len(terrain.buildings))]
            cx = (b.x_range[0] + b.x_range[1]) / 2 + rng.uniform(-30, 30)
            cy = (b.y_range[0] + b.y_range[1]) / 2 + rng.uniform(-30, 30)
        else:
            cx = rng.uniform(xr[0] + margin, xr[1] - margin)
            cy = rng.uniform(yr[0] + margin, yr[1] - margin)
        seg_len = rng.uniform(15, 35)

    # 随机方向
    angle = rng.uniform(0, 2 * np.pi)
    dx = seg_len * np.cos(angle)
    dy = seg_len * np.sin(angle)

    # 起点和终点高度：基于运动学约束限制 z_diff
    # step_size=2m, max_pitch → max_z_gain = seg_len * tan(pitch)
    if difficulty == 'easy':
        max_pitch_deg = 10.0
    elif difficulty == 'medium':
        max_pitch_deg = 15.0
    else:
        max_pitch_deg = 18.0
    max_z_diff = seg_len * np.tan(np.deg2rad(max_pitch_deg))
    start_z = rng.uniform(9, 120)
    end_z = np.clip(start_z + rng.uniform(-max_z_diff, max_z_diff), 9, 120)

    start = np.array([
        np.clip(cx - dx / 2, xr[0] + margin, xr[1] - margin),
        np.clip(cy - dy / 2, yr[0] + margin, yr[1] - margin),
        start_z,
    ])
    end = np.array([
        np.clip(cx + dx / 2, xr[0] + margin, xr[1] - margin),
        np.clip(cy + dy / 2, yr[0] + margin, yr[1] - margin),
        end_z,
    ])

    # 地形高度保底——起点和终点都不能低于 terrain + safety_height + margin
    floor_margin = 10.0 if difficulty == 'easy' else 3.0
    terrain_h_start = terrain.get_height(start[0], start[1])
    start[2] = max(start[2], terrain_h_start + terrain.safety_height + floor_margin)
    terrain_h_end = terrain.get_height(end[0], end[1])
    end[2] = max(end[2], terrain_h_end + terrain.safety_height + floor_margin)

    return start, end


def train_segment_policy(terrain, step_size=2.0, max_steps=100, max_turn_angle=45.0,
                         episodes=500, lr=3e-4, gamma=0.99,
                         save_path=None, verbose=True):
    """
    课程学习训练段级策略

    训练分 3 阶段：
      Phase 1 (0-40%): easy 段
      Phase 2 (40%-70%): medium 段
      Phase 3 (70%-100%): hard 段
    """
    if not TORCH_AVAILABLE:
        if verbose:
            print("  [RL] PyTorch 不可用，使用规则策略回退")
        return SegmentPolicy()

    from rl.lightweight_policy import get_device
    device = get_device()
    if verbose:
        print(f"  [RL] 训练设备: {device}")
        print(f"  [RL] 课程学习: {episodes} episodes, step_size={step_size}m")

    env = UAVSegmentEnv(terrain, step_size=step_size, max_steps=max_steps, max_turn_angle=max_turn_angle)
    policy = SegmentPolicy(state_dim=env.state_dim, action_dim=env.action_dim, device=device)
    optimizer = optim.Adam(policy.parameters(), lr=lr)
    rng = np.random.default_rng(42)

    best_reward = -float('inf')
    recent_rewards = []  # 记录最近的奖励用于计算平均值
    recent_success = []  # 记录最近的成功率

    for ep in range(episodes):
        # 课程难度
        progress = ep / episodes
        if progress < 0.4:
            difficulty = 'easy'
        elif progress < 0.7:
            difficulty = 'medium'
        else:
            difficulty = 'hard'

        seg_start, seg_end = _sample_segment(terrain, difficulty, rng)
        
        # === 训练时加入随机航向扰动（防止 OOD 崩溃）===
        # 计算理想航向
        delta = seg_end - seg_start
        seg_len_2d = np.sqrt(delta[0]**2 + delta[1]**2)
        ideal_yaw = np.arctan2(delta[1], delta[0])
        ideal_pitch = np.arctan2(delta[2], seg_len_2d + 1e-8)
        
        # 随机扰动：±30° yaw, ±15° pitch（覆盖段间漂移但不至于起步即死）
        random_yaw = ideal_yaw + rng.uniform(-np.pi/6, np.pi/6)
        random_pitch = ideal_pitch + rng.uniform(-np.pi/12, np.pi/12)
        
        state = env.reset(seg_start, seg_end, initial_heading=(random_yaw, random_pitch))

        log_probs = []
        rewards = []
        done = False

        exploration_std = 0.4 * max(0.1, 1.0 - progress)

        while not done:
            state_t = torch.FloatTensor(state).unsqueeze(0).to(device)
            action_mean = policy(state_t).squeeze(0)
            dist = torch.distributions.Normal(action_mean, exploration_std)
            action = dist.sample()
            log_prob = dist.log_prob(action).sum()

            action_np = action.detach().cpu().numpy().clip(-1, 1)
            state, reward, done, _ = env.step(action_np)

            log_probs.append(log_prob)
            rewards.append(reward)

        # 折扣回报
        returns = []
        G = 0
        for r in reversed(rewards):
            G = r + gamma * G
            returns.insert(0, G)
        returns = torch.FloatTensor(returns).to(device)
        if returns.std() > 1e-8:
            returns = (returns - returns.mean()) / (returns.std() + 1e-8)

        # REINFORCE
        loss = torch.tensor(0.0, device=device)
        for lp, R in zip(log_probs, returns):
            loss = loss - lp * R

        optimizer.zero_grad()
        loss.backward()
        torch.nn.utils.clip_grad_norm_(policy.parameters(), max_norm=1.0)
        optimizer.step()

        ep_reward = sum(rewards)
        if ep_reward > best_reward:
            best_reward = ep_reward
        
        # 记录最近50个episode的奖励和成功率
        recent_rewards.append(ep_reward)
        # 判断成功：到达终点距离 < 4米（与 env.capture_radius 对齐）
        final_dist = np.linalg.norm(env.seg_end - env.current_pos)
        is_success = final_dist < 4.0
        recent_success.append(1.0 if is_success else 0.0)
        
        if len(recent_rewards) > 50:
            recent_rewards.pop(0)
            recent_success.pop(0)

        # ===【修复 4】每50个episode打印监控日志 ===
        if verbose and (ep + 1) % 50 == 0:
            avg_reward = np.mean(recent_rewards) if recent_rewards else 0
            success_rate = np.mean(recent_success) if recent_success else 0
            print(f"  [RL Train] Ep {ep+1}/{episodes}, diff={difficulty}, "
                  f"reward={ep_reward:.2f}, avg_reward={avg_reward:.2f}, "
                  f"success_rate={success_rate:.2%}, best={best_reward:.2f}")

    if save_path:
        os.makedirs(os.path.dirname(save_path), exist_ok=True)
        torch.save(policy.state_dict(), save_path)
        if verbose:
            print(f"  [RL] 策略网络已保存到 {save_path}")

    return policy


def load_segment_policy(path, state_dim=10, action_dim=2):
    """加载预训练段级策略"""
    if not TORCH_AVAILABLE:
        return SegmentPolicy()

    from rl.lightweight_policy import get_device
    device = get_device()
    policy = SegmentPolicy(state_dim=state_dim, action_dim=action_dim, device=device)
    if os.path.exists(path):
        policy.load_state_dict(torch.load(path, map_location=device, weights_only=True))
        policy.eval()
    return policy


# =========================================================================
# ASAC Training (Adaptive SAC with cross-layer connection)
# =========================================================================

def train_asac_policy(terrain, step_size=2.0, max_steps=100, max_turn_angle=15.0,
                      episodes=1000, lr=3e-4, gamma=0.99, tau=5e-3,
                      batch_size=256, buffer_capacity=100_000,
                      warmup_steps=1000, update_actor_every=2,
                      update_target_every=2, lambda_0=0.1, iota=50_000,
                      save_path=None, verbose=True):
    """
    ASAC (Adaptive SAC) 训练段级策略。

    核心特点：
    - 1 Actor + 2 Critic + 2 Target Critic
    - 自适应温度 λ = λ₀ + (1-λ₀) * exp(-n/ι)
    - 跨层连接 MLP
    - 经验回放 + 课程学习 (easy/medium/hard)
    """
    if not TORCH_AVAILABLE:
        if verbose:
            print("  [ASAC] PyTorch 不可用，使用规则策略回退")
        return SegmentPolicy()

    from rl.lightweight_policy import ASACActor, ASACCritic, get_device
    from rl.replay_buffer import ReplayBuffer
    import copy

    device = get_device()
    if verbose:
        print(f"  [ASAC] 训练设备: {device}")
        print(f"  [ASAC] episodes={episodes}, lr={lr}, γ={gamma}, τ={tau}")
        print(f"  [ASAC] batch={batch_size}, warmup={warmup_steps}, lambda0={lambda_0}, iota={iota}")

    env = UAVSegmentEnv(terrain, step_size=step_size, max_steps=max_steps,
                        max_turn_angle=max_turn_angle)
    state_dim = env.state_dim
    action_dim = env.action_dim

    # Networks
    actor = ASACActor(state_dim, action_dim, hidden=64, device=device)
    critic1 = ASACCritic(state_dim, action_dim, hidden=64, device=device)
    critic2 = ASACCritic(state_dim, action_dim, hidden=64, device=device)
    target_critic1 = copy.deepcopy(critic1)
    target_critic2 = copy.deepcopy(critic2)

    # Optimizers
    actor_optim = optim.Adam(actor.parameters(), lr=lr)
    critic1_optim = optim.Adam(critic1.parameters(), lr=lr)
    critic2_optim = optim.Adam(critic2.parameters(), lr=lr)

    # Replay buffer
    buffer = ReplayBuffer(state_dim, action_dim, capacity=buffer_capacity)
    rng = np.random.default_rng(42)

    global_step = 0
    best_reward = -float('inf')
    recent_rewards = []
    recent_success = []

    # ASAC adaptive temperature: λ = λ₀ + (1 - λ₀) * exp(-n / ι)
    # (replaces standard SAC learnable log_alpha)

    # Adaptive curriculum (SR-based upgrade, no downgrade)
    curriculum_stage = 'easy'
    stage_stable_count = 0
    train_log = []

    for ep in range(episodes):
        # Adaptive curriculum (SR>70% for 200 consecutive eps → upgrade)
        if len(recent_success) >= 50:
            recent_sr = np.mean(recent_success[-50:])
            if recent_sr >= 0.70:
                stage_stable_count += 1
            else:
                stage_stable_count = 0
            if stage_stable_count >= 200:
                if curriculum_stage == 'easy':
                    curriculum_stage = 'medium'
                    if verbose:
                        print(f"  [ASAC] Curriculum → medium at ep {ep+1}")
                elif curriculum_stage == 'medium':
                    curriculum_stage = 'hard'
                    if verbose:
                        print(f"  [ASAC] Curriculum → hard at ep {ep+1}")
                stage_stable_count = 0
        difficulty = curriculum_stage

        seg_start, seg_end = _sample_segment(terrain, difficulty, rng)

        # Random initial heading perturbation (same as REINFORCE training)
        delta = seg_end - seg_start
        seg_len_2d = np.sqrt(delta[0]**2 + delta[1]**2)
        ideal_yaw = np.arctan2(delta[1], delta[0])
        ideal_pitch = np.arctan2(delta[2], seg_len_2d + 1e-8)
        random_yaw = ideal_yaw + rng.uniform(-np.pi/6, np.pi/6)
        random_pitch = ideal_pitch + rng.uniform(-np.pi/12, np.pi/12)

        state = env.reset(seg_start, seg_end, initial_heading=(random_yaw, random_pitch))
        ep_reward = 0.0
        done = False

        while not done:
            # Warmup: heuristic rule-based policy + noise (B1)
            if global_step < warmup_steps:
                action_np = np.array([
                    np.clip(state[1] * 2.0, -1.0, 1.0),   # sin(yaw_err) → steer
                    np.clip(state[3] * 0.5, -1.0, 1.0),   # height_diff → pitch
                ], dtype=np.float32)
                # F1: 净空低时强制抬头（对齐 8m 净空惩罚阈值: 8/30≈0.27）
                if state[9] < 0.27:  # 净空 < 8m
                    action_np[1] = max(action_np[1], 0.5)
                elif state[5] < 0.5:  # 前方 15m 内有障碍 → 弱爬升
                    action_np[1] = max(action_np[1], 0.3)
                action_np += rng.normal(0, 0.3, size=action_dim).astype(np.float32)
                action_np = np.clip(action_np, -1.0, 1.0)
            else:
                state_t = torch.FloatTensor(state).unsqueeze(0).to(device)
                with torch.no_grad():
                    action_t, _ = actor.sample(state_t)
                action_np = action_t.squeeze(0).cpu().numpy()

            next_state, reward, done, info = env.step(action_np)
            buffer.add(state, action_np, reward, next_state, done)
            state = next_state
            ep_reward += reward

            # Training updates after warmup
            if global_step >= warmup_steps and len(buffer) >= batch_size:
                batch = buffer.sample(batch_size, rng)
                s = torch.FloatTensor(batch['states']).to(device)
                a = torch.FloatTensor(batch['actions']).to(device)
                r = torch.FloatTensor(batch['rewards']).unsqueeze(1).to(device)
                s_next = torch.FloatTensor(batch['next_states']).to(device)
                d = torch.FloatTensor(batch['dones']).unsqueeze(1).to(device)

                # ASAC adaptive temperature: λ = λ₀ + (1 - λ₀) * exp(-n / ι)
                import math
                alpha = lambda_0 + (1.0 - lambda_0) * math.exp(-global_step / iota)

                # --- Critic update ---
                with torch.no_grad():
                    a_next, logp_next = actor.sample(s_next)
                    q1_target = target_critic1(s_next, a_next)
                    q2_target = target_critic2(s_next, a_next)
                    q_target = torch.min(q1_target, q2_target) - alpha * logp_next
                    y = r + gamma * (1.0 - d) * q_target

                q1_pred = critic1(s, a)
                q2_pred = critic2(s, a)
                critic1_loss = ((q1_pred - y) ** 2).mean()
                critic2_loss = ((q2_pred - y) ** 2).mean()

                critic1_optim.zero_grad()
                critic1_loss.backward()
                torch.nn.utils.clip_grad_norm_(critic1.parameters(), 1.0)
                critic1_optim.step()

                critic2_optim.zero_grad()
                critic2_loss.backward()
                torch.nn.utils.clip_grad_norm_(critic2.parameters(), 1.0)
                critic2_optim.step()

                # --- Actor update (every f_a steps) ---
                if global_step % update_actor_every == 0:
                    a_new, logp_new = actor.sample(s)
                    q1_new = critic1(s, a_new)
                    q2_new = critic2(s, a_new)
                    q_min = torch.min(q1_new, q2_new)
                    actor_loss = (alpha * logp_new - q_min).mean()

                    actor_optim.zero_grad()
                    actor_loss.backward()
                    torch.nn.utils.clip_grad_norm_(actor.parameters(), 1.0)
                    actor_optim.step()

                    # (ASAC: α is schedule-based, no gradient update needed)

                # --- Target soft update (every f_c steps) ---
                if global_step % update_target_every == 0:
                    for tp, p in zip(target_critic1.parameters(), critic1.parameters()):
                        tp.data.copy_(tau * p.data + (1.0 - tau) * tp.data)
                    for tp, p in zip(target_critic2.parameters(), critic2.parameters()):
                        tp.data.copy_(tau * p.data + (1.0 - tau) * tp.data)

            global_step += 1

        # Episode logging
        recent_rewards.append(ep_reward)
        final_dist = np.linalg.norm(env.seg_end - env.current_pos)
        is_success = final_dist < 4.0
        recent_success.append(1.0 if is_success else 0.0)
        if ep_reward > best_reward:
            best_reward = ep_reward

        if len(recent_rewards) > 50:
            recent_rewards.pop(0)
            recent_success.pop(0)

        if verbose and (ep + 1) % 50 == 0:
            avg_r = np.mean(recent_rewards) if recent_rewards else 0
            sr = np.mean(recent_success) if recent_success else 0
            import math as _math
            alpha_now = lambda_0 + (1.0 - lambda_0) * _math.exp(-global_step / iota)
            print(f"  [ASAC] Ep {ep+1}/{episodes}, diff={difficulty}, "
                  f"reward={ep_reward:.1f}, avg={avg_r:.1f}, "
                  f"SR={sr:.0%}, α={alpha_now:.3f}, steps={global_step}")

        # Log entry every 10 episodes
        if (ep + 1) % 10 == 0:
            train_log.append({
                'episode': ep + 1,
                'reward': float(np.mean(recent_rewards)) if recent_rewards else 0,
                'success_rate': float(np.mean(recent_success)) if recent_success else 0,
                'stage': difficulty,
            })

    # Save
    if save_path:
        os.makedirs(os.path.dirname(save_path), exist_ok=True)
        torch.save(actor.state_dict(), save_path)
        # Save training log alongside model
        log_path = save_path.replace('.pth', '_train_log.json')
        with open(log_path, 'w') as f:
            json.dump(train_log, f, indent=2)
        if verbose:
            print(f"  [ASAC] Actor 已保存到 {save_path}")
            print(f"  [ASAC] 训练日志已保存到 {log_path}")

    actor.eval()
    return actor


def load_asac_policy(path, state_dim=10, action_dim=2):
    """加载预训练 ASAC Actor"""
    if not TORCH_AVAILABLE:
        return SegmentPolicy()

    from rl.lightweight_policy import ASACActor, get_device
    device = get_device()
    actor = ASACActor(state_dim=state_dim, action_dim=action_dim, device=device)
    if os.path.exists(path):
        actor.load_state_dict(torch.load(path, map_location=device, weights_only=True))
        actor.eval()
    return actor


# =========================================================================
# PPO Training (segment-level baseline)
# =========================================================================

def train_ppo_policy(terrain, step_size=2.0, max_steps=100, max_turn_angle=15.0,
                     episodes=1000, lr=3e-4, gamma=0.99, gae_lambda=0.95,
                     clip_eps=0.2, rollout_steps=2048, ppo_epochs=10,
                     mini_batch_size=256, ent_coef=0.01, vf_coef=0.5,
                     save_path=None, verbose=True):
    """
    PPO (Proximal Policy Optimization) 训练段级策略。

    用于与 ASAC 对比的 baseline — 使用同样的课程学习和环境。
    """
    if not TORCH_AVAILABLE:
        if verbose:
            print("  [PPO] PyTorch 不可用，使用规则策略回退")
        return SegmentPolicy()

    from rl.lightweight_policy import PPOActorCritic, get_device
    device = get_device()
    if verbose:
        print(f"  [PPO] 训练设备: {device}")
        print(f"  [PPO] episodes={episodes}, lr={lr}, γ={gamma}, λ_GAE={gae_lambda}")
        print(f"  [PPO] clip={clip_eps}, rollout={rollout_steps}, K={ppo_epochs}")

    env = UAVSegmentEnv(terrain, step_size=step_size, max_steps=max_steps,
                        max_turn_angle=max_turn_angle)
    state_dim = env.state_dim
    action_dim = env.action_dim

    model = PPOActorCritic(state_dim, action_dim, hidden=64, device=device)
    optimizer = optim.Adam(model.parameters(), lr=lr)

    rng = np.random.default_rng(42)
    best_reward = -float('inf')
    recent_rewards = []
    recent_success = []
    train_log = []

    # Adaptive curriculum (same as ASAC)
    curriculum_stage = 'easy'
    stage_stable_count = 0

    ep = 0
    global_step = 0

    while ep < episodes:
        # Adaptive curriculum
        if len(recent_success) >= 50:
            recent_sr = np.mean(recent_success[-50:])
            if recent_sr >= 0.70:
                stage_stable_count += 1
            else:
                stage_stable_count = 0
            if stage_stable_count >= 200:
                if curriculum_stage == 'easy':
                    curriculum_stage = 'medium'
                    if verbose:
                        print(f"  [PPO] Curriculum → medium at ep {ep+1}")
                elif curriculum_stage == 'medium':
                    curriculum_stage = 'hard'
                    if verbose:
                        print(f"  [PPO] Curriculum → hard at ep {ep+1}")
                stage_stable_count = 0
        difficulty = curriculum_stage

        # ---- Collect rollout ----
        states_buf = []
        actions_raw_buf = []  # pre-tanh
        logprobs_buf = []
        rewards_buf = []
        dones_buf = []
        values_buf = []

        steps_collected = 0
        while steps_collected < rollout_steps and ep < episodes:
            seg_start, seg_end = _sample_segment(terrain, difficulty, rng)
            delta = seg_end - seg_start
            seg_len_2d = np.sqrt(delta[0]**2 + delta[1]**2)
            ideal_yaw = np.arctan2(delta[1], delta[0])
            ideal_pitch = np.arctan2(delta[2], seg_len_2d + 1e-8)
            random_yaw = ideal_yaw + rng.uniform(-np.pi/6, np.pi/6)
            random_pitch = ideal_pitch + rng.uniform(-np.pi/12, np.pi/12)

            state = env.reset(seg_start, seg_end, initial_heading=(random_yaw, random_pitch))
            done = False
            ep_reward = 0.0

            while not done:
                state_t = torch.FloatTensor(state).unsqueeze(0).to(device)
                with torch.no_grad():
                    mean, std = model.forward_actor(state_t)
                    dist = torch.distributions.Normal(mean, std)
                    u = dist.sample()
                    action = torch.tanh(u)
                    log_prob = dist.log_prob(u) - torch.log(1.0 - action.pow(2) + 1e-6)
                    log_prob = log_prob.sum(dim=-1)
                    value = model.forward_critic(state_t)

                action_np = action.squeeze(0).cpu().numpy()
                next_state, reward, done, info = env.step(action_np)

                states_buf.append(state)
                actions_raw_buf.append(u.squeeze(0).cpu().numpy())
                logprobs_buf.append(log_prob.squeeze(0).cpu().item())
                rewards_buf.append(reward)
                dones_buf.append(float(done))
                values_buf.append(value.squeeze().cpu().item())

                state = next_state
                ep_reward += reward
                steps_collected += 1
                global_step += 1

            # Episode done
            recent_rewards.append(ep_reward)
            final_dist = np.linalg.norm(env.seg_end - env.current_pos)
            is_success = final_dist < 4.0
            recent_success.append(1.0 if is_success else 0.0)
            if ep_reward > best_reward:
                best_reward = ep_reward

            if len(recent_rewards) > 50:
                recent_rewards.pop(0)
                recent_success.pop(0)

            ep += 1

            if verbose and ep % 50 == 0:
                avg_r = np.mean(recent_rewards) if recent_rewards else 0
                sr = np.mean(recent_success) if recent_success else 0
                print(f"  [PPO] Ep {ep}/{episodes}, diff={difficulty}, "
                      f"reward={ep_reward:.1f}, avg={avg_r:.1f}, "
                      f"SR={sr:.0%}, steps={global_step}")

            if (ep) % 10 == 0:
                train_log.append({
                    'episode': ep,
                    'reward': float(np.mean(recent_rewards)) if recent_rewards else 0,
                    'success_rate': float(np.mean(recent_success)) if recent_success else 0,
                    'stage': difficulty,
                })

        # ---- Compute GAE ----
        T = len(states_buf)
        if T == 0:
            break
        advantages = np.zeros(T, dtype=np.float32)
        last_gae = 0.0
        # Bootstrap: if last step not terminal, use V(s')
        with torch.no_grad():
            next_val = model.forward_critic(
                torch.FloatTensor(state).unsqueeze(0).to(device)
            ).squeeze().cpu().item() if not dones_buf[-1] else 0.0

        for t in reversed(range(T)):
            if t == T - 1:
                next_non_terminal = 1.0 - dones_buf[t]
                next_value = next_val
            else:
                next_non_terminal = 1.0 - dones_buf[t]
                next_value = values_buf[t + 1]
            delta_t = rewards_buf[t] + gamma * next_value * next_non_terminal - values_buf[t]
            advantages[t] = last_gae = delta_t + gamma * gae_lambda * next_non_terminal * last_gae

        returns = advantages + np.array(values_buf, dtype=np.float32)

        # Convert to tensors
        s_t = torch.FloatTensor(np.array(states_buf)).to(device)
        a_raw_t = torch.FloatTensor(np.array(actions_raw_buf)).to(device)
        old_logp_t = torch.FloatTensor(np.array(logprobs_buf)).to(device)
        adv_t = torch.FloatTensor(advantages).to(device)
        ret_t = torch.FloatTensor(returns).to(device)

        # Normalize advantages
        adv_t = (adv_t - adv_t.mean()) / (adv_t.std() + 1e-8)

        # ---- PPO update ----
        indices = np.arange(T)
        for _ in range(ppo_epochs):
            rng.shuffle(indices)
            for start in range(0, T, mini_batch_size):
                end = min(start + mini_batch_size, T)
                mb_idx = indices[start:end]

                mb_s = s_t[mb_idx]
                mb_a = a_raw_t[mb_idx]
                mb_old_logp = old_logp_t[mb_idx]
                mb_adv = adv_t[mb_idx]
                mb_ret = ret_t[mb_idx]

                new_logp, value, entropy = model.evaluate_actions(mb_s, mb_a)
                new_logp = new_logp.squeeze(-1)
                value = value.squeeze(-1)
                entropy = entropy.squeeze(-1)

                ratio = torch.exp(new_logp - mb_old_logp)
                surr1 = ratio * mb_adv
                surr2 = torch.clamp(ratio, 1.0 - clip_eps, 1.0 + clip_eps) * mb_adv
                policy_loss = -torch.min(surr1, surr2).mean()
                value_loss = ((value - mb_ret) ** 2).mean()
                entropy_loss = -entropy.mean()

                loss = policy_loss + vf_coef * value_loss + ent_coef * entropy_loss

                optimizer.zero_grad()
                loss.backward()
                torch.nn.utils.clip_grad_norm_(model.parameters(), 0.5)
                optimizer.step()

    # Save
    if save_path:
        os.makedirs(os.path.dirname(save_path), exist_ok=True)
        torch.save(model.state_dict(), save_path)
        log_path = save_path.replace('.pth', '_train_log.json')
        with open(log_path, 'w') as f:
            json.dump(train_log, f, indent=2)
        if verbose:
            print(f"  [PPO] 模型已保存到 {save_path}")
            print(f"  [PPO] 训练日志已保存到 {log_path}")

    model.eval()
    return model


def load_ppo_policy(path, state_dim=10, action_dim=2):
    """加载预训练 PPO Actor-Critic"""
    if not TORCH_AVAILABLE:
        return SegmentPolicy()

    from rl.lightweight_policy import PPOActorCritic, get_device
    device = get_device()
    model = PPOActorCritic(state_dim=state_dim, action_dim=action_dim, device=device)
    if os.path.exists(path):
        model.load_state_dict(torch.load(path, map_location=device, weights_only=True))
        model.eval()
    return model
