"""
轻量级段平滑策略网络
3 层 MLP，输入 16D 状态，输出 2D 动作 (delta_x, delta_z)
用于段级 RL 路径平滑，参数量 <5K，推理极快
"""
import os

import numpy as np

try:
    import torch
    import torch.nn as nn
    TORCH_AVAILABLE = True
except ImportError:
    TORCH_AVAILABLE = False


def get_device():
    if not TORCH_AVAILABLE:
        return None
    if os.environ.get("HIWA_FORCE_CPU", "").strip().lower() in {"1", "true", "yes", "on"}:
        return torch.device('cpu')
    if torch.cuda.is_available():
        try:
            # Test that CUDA actually works (may fail on unsupported GPU arch)
            torch.zeros(1, device='cuda')
            return torch.device('cuda')
        except RuntimeError:
            pass
    return torch.device('cpu')


if TORCH_AVAILABLE:
    class SegmentPolicy(nn.Module):
        """段级平滑策略网络: state_dim(10) → hidden → hidden → action_dim(2)"""

        def __init__(self, state_dim=10, action_dim=2, hidden=64, device=None):
            super().__init__()
            self.device = device or get_device()
            self.net = nn.Sequential(
                nn.Linear(state_dim, hidden),
                nn.ReLU(),
                nn.Linear(hidden, hidden),
                nn.ReLU(),
                nn.Linear(hidden, action_dim),
                nn.Tanh()
            )
            self.to(self.device)

        def forward(self, state):
            return self.net(state)

        def get_action(self, state, noise_std=0.1):
            """带探索噪声的动作选择"""
            with torch.no_grad():
                state_t = torch.FloatTensor(state).unsqueeze(0).to(self.device)
                action = self.net(state_t).squeeze(0).cpu().numpy()
            if noise_std > 0:
                action = action + np.random.randn(*action.shape) * noise_std
            return np.clip(action, -1.0, 1.0)

    # =========================================================================
    # ASAC: Adaptive SAC — Actor + Critic with Cross-Layer Connection
    # =========================================================================

    class ASACActor(nn.Module):
        """
        ASAC Actor with cross-layer (skip) connection and reparameterization trick.
        Architecture:
          L1 = ReLU(W1 · s)
          L2 = ReLU(W2 · [L1; s])       ← skip from input
          mean, log_std = W3 · [L2; s]   ← skip from input
          action = tanh(mean + std * ε)   ← reparameterization
        """
        LOG_STD_MIN = -20.0
        LOG_STD_MAX = 2.0

        def __init__(self, state_dim=10, action_dim=2, hidden=64, device=None):
            super().__init__()
            self.device = device or get_device()
            self.action_dim = action_dim

            # Layer 1: s → hidden
            self.fc1 = nn.Linear(state_dim, hidden)
            # Layer 2: [L1; s] → hidden (cross-layer)
            self.fc2 = nn.Linear(hidden + state_dim, hidden)
            # Output: [L2; s] → mean, log_std (cross-layer)
            self.fc_mean = nn.Linear(hidden + state_dim, action_dim)
            self.fc_log_std = nn.Linear(hidden + state_dim, action_dim)

            self.to(self.device)

        def forward(self, state):
            """Return mean and log_std (no sampling)."""
            L1 = torch.relu(self.fc1(state))
            L2 = torch.relu(self.fc2(torch.cat([L1, state], dim=-1)))
            cat_out = torch.cat([L2, state], dim=-1)
            mean = self.fc_mean(cat_out)
            log_std = self.fc_log_std(cat_out)
            log_std = torch.clamp(log_std, self.LOG_STD_MIN, self.LOG_STD_MAX)
            return mean, log_std

        def sample(self, state):
            """
            Reparameterization trick: a = tanh(mean + std * ε).
            Returns: action ∈ (-1, 1), log_prob (with Tanh squashing correction).
            """
            mean, log_std = self.forward(state)
            std = log_std.exp()
            normal = torch.distributions.Normal(mean, std)
            u = normal.rsample()  # reparameterized
            action = torch.tanh(u)

            # Log-prob with Tanh squashing correction:
            # log π(a|s) = log μ(u|s) - Σ log(1 - tanh²(uᵢ))
            log_prob = normal.log_prob(u) - torch.log(1.0 - action.pow(2) + 1e-6)
            log_prob = log_prob.sum(dim=-1, keepdim=True)
            return action, log_prob

        def deterministic(self, state):
            """Deterministic action for inference (no sampling)."""
            mean, _ = self.forward(state)
            return torch.tanh(mean)

        def get_action(self, state, noise_std=0.0):
            """Numpy interface for local_planner compatibility."""
            with torch.no_grad():
                state_t = torch.FloatTensor(state).unsqueeze(0).to(self.device)
                action = self.deterministic(state_t).squeeze(0).cpu().numpy()
            if noise_std > 0:
                action = action + np.random.randn(*action.shape) * noise_std
            return np.clip(action, -1.0, 1.0)

    class ASACCritic(nn.Module):
        """
        ASAC Critic with cross-layer connection.
        Input: [state; action] concatenated.
        Architecture: same skip-connection pattern as Actor.
        Output: scalar Q-value.
        """

        def __init__(self, state_dim=10, action_dim=2, hidden=64, device=None):
            super().__init__()
            self.device = device or get_device()
            input_dim = state_dim + action_dim

            self.fc1 = nn.Linear(input_dim, hidden)
            self.fc2 = nn.Linear(hidden + input_dim, hidden)
            self.fc_q = nn.Linear(hidden + input_dim, 1)

            self.to(self.device)

        def forward(self, state, action):
            sa = torch.cat([state, action], dim=-1)
            L1 = torch.relu(self.fc1(sa))
            L2 = torch.relu(self.fc2(torch.cat([L1, sa], dim=-1)))
            q = self.fc_q(torch.cat([L2, sa], dim=-1))
            return q

    # =========================================================================
    # PPO: Actor-Critic for segment-level navigation baseline
    # =========================================================================

    class PPOActorCritic(nn.Module):
        """
        PPO Actor-Critic with separate actor and critic heads.
        Actor: 2-layer MLP → mean, learnable log_std, Tanh squashed output.
        Critic: 2-layer MLP → scalar V(s).
        ~5K parameters (matching SegmentPolicy for fair comparison).
        """

        def __init__(self, state_dim=10, action_dim=2, hidden=64, device=None):
            super().__init__()
            self.device = device or get_device()
            self.action_dim = action_dim

            # Actor
            self.actor_net = nn.Sequential(
                nn.Linear(state_dim, hidden),
                nn.ReLU(),
                nn.Linear(hidden, hidden),
                nn.ReLU(),
            )
            self.actor_mean = nn.Linear(hidden, action_dim)
            self.actor_log_std = nn.Parameter(torch.zeros(action_dim))

            # Critic
            self.critic_net = nn.Sequential(
                nn.Linear(state_dim, hidden),
                nn.ReLU(),
                nn.Linear(hidden, hidden),
                nn.ReLU(),
                nn.Linear(hidden, 1),
            )

            self.to(self.device)

        def forward_actor(self, state):
            """Return mean and std for action distribution."""
            h = self.actor_net(state)
            mean = self.actor_mean(h)
            std = self.actor_log_std.exp().expand_as(mean)
            return mean, std

        def forward_critic(self, state):
            """Return scalar V(s)."""
            return self.critic_net(state)

        def get_action_and_value(self, state):
            """Sample action, return (action, log_prob, value)."""
            mean, std = self.forward_actor(state)
            dist = torch.distributions.Normal(mean, std)
            u = dist.rsample()
            action = torch.tanh(u)
            # Log-prob with Tanh correction
            log_prob = dist.log_prob(u) - torch.log(1.0 - action.pow(2) + 1e-6)
            log_prob = log_prob.sum(dim=-1, keepdim=True)
            value = self.forward_critic(state)
            return action, log_prob, value

        def evaluate_actions(self, state, action_raw):
            """Evaluate given pre-tanh actions: return (log_prob, value, entropy)."""
            mean, std = self.forward_actor(state)
            dist = torch.distributions.Normal(mean, std)
            log_prob = dist.log_prob(action_raw) - torch.log(
                1.0 - torch.tanh(action_raw).pow(2) + 1e-6)
            log_prob = log_prob.sum(dim=-1, keepdim=True)
            value = self.forward_critic(state)
            entropy = dist.entropy().sum(dim=-1, keepdim=True)
            return log_prob, value, entropy

        def get_action(self, state, noise_std=0.0):
            """Numpy interface compatible with flat_asac_plan."""
            with torch.no_grad():
                state_t = torch.FloatTensor(state).unsqueeze(0).to(self.device)
                mean, std = self.forward_actor(state_t)
                if noise_std > 0:
                    action = torch.tanh(mean + std * torch.randn_like(mean))
                else:
                    action = torch.tanh(mean)
                return action.squeeze(0).cpu().numpy()

else:
    class SegmentPolicy:
        """无 PyTorch 时的规则策略回退（段级）"""

        def __init__(self, state_dim=10, action_dim=2, hidden=64, device=None):
            self.state_dim = state_dim
            self.action_dim = action_dim

        def get_action(self, state, noise_std=0.1):
            # state[0:3]=方向, [3]=净空, [4:8]=雷达, [14]=转弯角余弦
            action_x = state[0] * 0.3
            clearance = state[3]
            if clearance < 0.1:
                action_z = 0.5
            elif clearance > 0.6:
                action_z = -0.2
            else:
                action_z = 0.0
            action = np.array([action_x, action_z])
            if noise_std > 0:
                action = action + np.random.randn(2) * noise_std
            return np.clip(action, -1.0, 1.0)

        def state_dict(self):
            return {}

        def load_state_dict(self, d):
            pass
