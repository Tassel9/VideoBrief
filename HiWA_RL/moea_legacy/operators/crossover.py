"""
交叉算子：模拟二进制交叉 (SBX) + DE 二项式交叉
"""
import numpy as np


def sbx_crossover(parent1, parent2, lb, ub, eta=20, prob=0.9, rng=None):
    """
    模拟二进制交叉 (Simulated Binary Crossover)
    Parameters:
        parent1, parent2: (D,) 父代个体
        lb, ub: (D,) 边界
        eta: 分布指数，越大产生的子代越接近父代
        prob: 交叉概率
    Returns:
        child1, child2: (D,) 两个子代
    """
    if rng is None:
        rng = np.random.default_rng()
    D = len(parent1)
    child1 = parent1.copy()
    child2 = parent2.copy()

    if rng.random() > prob:
        return child1, child2

    for j in range(D):
        if rng.random() > 0.5:
            continue
        if abs(parent1[j] - parent2[j]) < 1e-14:
            continue

        y1 = min(parent1[j], parent2[j])
        y2 = max(parent1[j], parent2[j])
        yl = lb[j]
        yu = ub[j]

        # 计算 beta
        rand = rng.random()
        beta = 1.0 + (2.0 * (y1 - yl) / (y2 - y1 + 1e-14))
        alpha = 2.0 - beta ** (-(eta + 1))
        if rand <= 1.0 / alpha:
            betaq = (rand * alpha) ** (1.0 / (eta + 1))
        else:
            betaq = (1.0 / (2.0 - rand * alpha)) ** (1.0 / (eta + 1))
        c1 = 0.5 * ((y1 + y2) - betaq * (y2 - y1))

        beta = 1.0 + (2.0 * (yu - y2) / (y2 - y1 + 1e-14))
        alpha = 2.0 - beta ** (-(eta + 1))
        if rand <= 1.0 / alpha:
            betaq = (rand * alpha) ** (1.0 / (eta + 1))
        else:
            betaq = (1.0 / (2.0 - rand * alpha)) ** (1.0 / (eta + 1))
        c2 = 0.5 * ((y1 + y2) + betaq * (y2 - y1))

        child1[j] = np.clip(c1, yl, yu)
        child2[j] = np.clip(c2, yl, yu)

        if rng.random() > 0.5:
            child1[j], child2[j] = child2[j], child1[j]

    return child1, child2


def de_binomial_crossover(target, mutant, CR=0.9, rng=None):
    """
    DE 二项式交叉
    Parameters:
        target: (D,) 目标个体
        mutant: (D,) 变异向量
        CR: 交叉概率
    Returns:
        trial: (D,) 试验向量
    """
    if rng is None:
        rng = np.random.default_rng()
    D = len(target)
    trial = target.copy()
    j_rand = rng.integers(D)  # 保证至少一维来自变异向量
    for j in range(D):
        if rng.random() < CR or j == j_rand:
            trial[j] = mutant[j]
    return trial
