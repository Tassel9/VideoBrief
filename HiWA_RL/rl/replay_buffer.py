"""
经验回放缓冲区 (Ring Buffer)
用于 ASAC 离策略训练，存储 (s, a, r, s', done) 元组。
"""
import numpy as np


class ReplayBuffer:
    """固定容量的环形经验回放缓冲区"""

    def __init__(self, state_dim, action_dim, capacity=100_000):
        self.capacity = capacity
        self.ptr = 0
        self.size = 0

        self.states = np.zeros((capacity, state_dim), dtype=np.float32)
        self.actions = np.zeros((capacity, action_dim), dtype=np.float32)
        self.rewards = np.zeros(capacity, dtype=np.float32)
        self.next_states = np.zeros((capacity, state_dim), dtype=np.float32)
        self.dones = np.zeros(capacity, dtype=np.float32)

    def add(self, state, action, reward, next_state, done):
        self.states[self.ptr] = state
        self.actions[self.ptr] = action
        self.rewards[self.ptr] = reward
        self.next_states[self.ptr] = next_state
        self.dones[self.ptr] = float(done)

        self.ptr = (self.ptr + 1) % self.capacity
        self.size = min(self.size + 1, self.capacity)

    def sample(self, batch_size, rng=None):
        if rng is None:
            rng = np.random.default_rng()
        idxs = rng.integers(0, self.size, size=batch_size)
        return {
            'states': self.states[idxs],
            'actions': self.actions[idxs],
            'rewards': self.rewards[idxs],
            'next_states': self.next_states[idxs],
            'dones': self.dones[idxs],
        }

    def __len__(self):
        return self.size
