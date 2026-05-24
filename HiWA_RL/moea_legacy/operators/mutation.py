"""
变异算子：差分进化变异 + 多项式变异
"""
import numpy as np


def de_rand_1(population, idx, F=0.5, rng=None):
    """
    DE/rand/1 变异策略
    v = x_r1 + F * (x_r2 - x_r3)
    Parameters:
        population: (N, D) 种群
        idx: 当前个体索引
        F: 缩放因子
    Returns:
        mutant: (D,) 变异向量
    """
    if rng is None:
        rng = np.random.default_rng()
    N = population.shape[0]
    candidates = [i for i in range(N) if i != idx]
    r1, r2, r3 = rng.choice(candidates, 3, replace=False)
    mutant = population[r1] + F * (population[r2] - population[r3])
    return mutant


def de_current_to_best_1(population, idx, best_idx, F=0.5, rng=None):
    """
    DE/current-to-best/1 变异策略
    v = x_i + F * (x_best - x_i) + F * (x_r1 - x_r2)
    """
    if rng is None:
        rng = np.random.default_rng()
    N = population.shape[0]
    candidates = [i for i in range(N) if i != idx and i != best_idx]
    r1, r2 = rng.choice(candidates, 2, replace=False)
    mutant = (population[idx]
              + F * (population[best_idx] - population[idx])
              + F * (population[r1] - population[r2]))
    return mutant


def polynomial_mutation(x, lb, ub, eta=20, prob=None, rng=None):
    """
    多项式变异 (Polynomial Mutation)
    Parameters:
        x: (D,) 个体
        lb, ub: (D,) 边界
        eta: 分布指数，越大变异越小
        prob: 每维变异概率，默认 1/D
    Returns:
        mutated: (D,) 变异后个体
    """
    if rng is None:
        rng = np.random.default_rng()
    D = len(x)
    if prob is None:
        prob = 1.0 / D

    mutated = x.copy()
    for j in range(D):
        if rng.random() < prob:
            delta_max = ub[j] - lb[j]
            if delta_max < 1e-12:
                continue
            delta1 = (mutated[j] - lb[j]) / delta_max
            delta2 = (ub[j] - mutated[j]) / delta_max
            u = rng.random()

            if u < 0.5:
                xy = 1.0 - delta1
                val = 2.0 * u + (1.0 - 2.0 * u) * (xy ** (eta + 1))
                delta_q = val ** (1.0 / (eta + 1)) - 1.0
            else:
                xy = 1.0 - delta2
                val = 2.0 * (1.0 - u) + 2.0 * (u - 0.5) * (xy ** (eta + 1))
                delta_q = 1.0 - val ** (1.0 / (eta + 1))

            mutated[j] = mutated[j] + delta_q * delta_max
            mutated[j] = np.clip(mutated[j], lb[j], ub[j])

    return mutated


def adaptive_de_mutation(population, idx, F, dim_sensitivity, rng=None):
    """
    自适应 DE 变异：根据维度敏感度调整步长
    关键维度（高敏感度）使用较大的缩放因子
    Parameters:
        population: (N, D) 种群
        idx: 当前个体索引
        F: 基础缩放因子
        dim_sensitivity: (D,) 各维度敏感度 [0,1]
    """
    if rng is None:
        rng = np.random.default_rng()
    N, D = population.shape
    candidates = [i for i in range(N) if i != idx]
    r1, r2, r3 = rng.choice(candidates, 3, replace=False)

    # 自适应 F：关键维度 F 增大，非关键维度 F 缩小
    F_adaptive = F * (0.5 + dim_sensitivity)  # 范围 [0.5F, 1.5F]
    mutant = population[r1] + F_adaptive * (population[r2] - population[r3])
    return mutant


def single_point_mutation(x, lb, ub, prob=0.1, rng=None):
    """
    单点变异（论文 S=FALSE 时的变异策略）。
    以 prob 概率随机选一个维度替换为随机值。
    """
    if rng is None:
        rng = np.random.default_rng()
    mutated = x.copy()
    if rng.random() < prob:
        j = rng.integers(len(x))
        mutated[j] = lb[j] + rng.random() * (ub[j] - lb[j])
    return mutated
