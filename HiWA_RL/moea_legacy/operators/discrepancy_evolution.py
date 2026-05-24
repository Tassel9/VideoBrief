"""
差异性自适应进化 (Discrepancy Evolution) — MOEA-2DE 核心创新 2

paper_mode=True (论文逻辑):
  - KLD 衡量代际分布差异 (Eq.11)
  - 二值策略切换: Diff_i >= Diff_{i-1} → S=TRUE(收敛), 否则 S=FALSE(多样性)
  - S=TRUE: 精英父本 + 关键维度探索 (Eq.12-13)
  - S=FALSE: 随机父本 + binary crossover + single-point mutation

paper_mode=False (旧逻辑):
  - spread 差异度
  - 连续加权策略切换
  - DE/current-to-best + DE/rand/1
"""
import numpy as np

from operators.mutation import de_rand_1, de_current_to_best_1, polynomial_mutation, single_point_mutation
from operators.crossover import de_binomial_crossover, sbx_crossover
from utils.moo_utils import fast_non_dominated_sort_with_constraints


# =====================================================================
# 论文模式 (paper_mode=True) — KLD + 二值策略 + Eq.12-13
# =====================================================================

def compute_kld(prev_population, curr_population, n_bins=10):
    """
    KLD (Kullback-Leibler Divergence) 衡量代际种群分布差异 (论文 Eq.11)。
    对每个决策变量维度做直方图, 计算 D_KL(P_{i-1} || P_i), 返回均值。
    """
    D = prev_population.shape[1]
    eps = 1e-10
    kld_sum = 0.0

    for j in range(D):
        col_prev = prev_population[:, j]
        col_curr = curr_population[:, j]

        # 统一 bin 边界
        lo = min(col_prev.min(), col_curr.min())
        hi = max(col_prev.max(), col_curr.max())
        if hi - lo < 1e-12:
            continue
        bins = np.linspace(lo, hi, n_bins + 1)

        hist_prev, _ = np.histogram(col_prev, bins=bins)
        hist_curr, _ = np.histogram(col_curr, bins=bins)

        # 转为概率分布 (加 eps 避免 log(0))
        p = hist_prev / hist_prev.sum() + eps
        q = hist_curr / hist_curr.sum() + eps
        p = p / p.sum()
        q = q / q.sum()

        kld_sum += np.sum(p * np.log(p / q))

    return kld_sum / max(D, 1)


def determine_strategy(diff_history, window=5):
    """
    二值策略切换（论文原版: 相邻代比较）。
    Diff_i >= Diff_{i-1} → S=True(收敛), 否则 S=False(多样性)。
    前 2 代默认 S=False(多样性)。
    """
    if len(diff_history) < 2:
        return False
    return diff_history[-1] >= diff_history[-2]


def determine_strategy_smoothed(diff_history, window=5):
    """
    二值策略切换（滑动窗口改进版, 备用）。
    前 window 代默认 S=False(多样性)。
    之后比较最近 window 代 KLD 均值与前 window 代 KLD 均值：
    若近期均值 >= 前期均值 → S=True(收敛), 否则 S=False(多样性)。
    """
    if len(diff_history) < 2 * window:
        return False
    recent = np.mean(diff_history[-window:])
    previous = np.mean(diff_history[-2 * window:-window])
    return recent >= previous


def generate_offspring_convergence(population, objectives, cvs, problem,
                                   key_dims, SD=0.3, rng=None):
    """
    S=TRUE (收敛策略): 精英父本 + 关键维度探索 (论文 Eq.12-13)。
    从第一非支配前沿有放回采样精英, 关键维度 100% 随机替换, 非关键维度以 SD 概率替换。
    """
    if rng is None:
        rng = np.random.default_rng()

    N, D = population.shape
    offspring = np.zeros((N, D))

    # 获取第一层非支配前沿
    fronts, _ = fast_non_dominated_sort_with_constraints(objectives, cvs)
    elite_indices = np.array(fronts[0])

    non_key_dims = np.array([j for j in range(D) if j not in key_dims])

    for i in range(0, N, 2):
        # 有放回采样 2 个精英父本
        p1_idx, p2_idx = rng.choice(elite_indices, 2, replace=True)

        for k, parent_idx in enumerate([p1_idx, p2_idx]):
            child_idx = i + k
            if child_idx >= N:
                break
            child = population[parent_idx].copy()

            # 关键维度: 高斯扰动 (Eq.12 改进: 以精英值为中心)
            for j in key_dims:
                sigma = 0.12 * (problem.ub[j] - problem.lb[j])
                child[j] = child[j] + rng.normal(0, sigma)

            # 非关键维度: 以 SD 概率高斯扰动 (Eq.13 改进)
            for j in non_key_dims:
                if rng.random() < SD:
                    sigma = 0.05 * (problem.ub[j] - problem.lb[j])
                    child[j] = child[j] + rng.normal(0, sigma)

            child = np.clip(child, problem.lb, problem.ub)
            offspring[child_idx] = child

    return offspring


def generate_offspring_diversity(population, problem, eta_c=0.9, eta_m=0.1,
                                 rng=None):
    """
    S=FALSE (多样性策略): 随机父本 + SBX crossover + single-point mutation。
    """
    if rng is None:
        rng = np.random.default_rng()

    N, D = population.shape
    offspring = np.zeros((N, D))

    for i in range(0, N, 2):
        # 随机选两个父本
        p1_idx, p2_idx = rng.choice(N, 2, replace=False)
        child1, child2 = sbx_crossover(
            population[p1_idx], population[p2_idx],
            problem.lb, problem.ub, eta=15, prob=eta_c, rng=rng
        )

        # 单点变异
        child1 = single_point_mutation(child1, problem.lb, problem.ub, prob=eta_m, rng=rng)
        child2 = single_point_mutation(child2, problem.lb, problem.ub, prob=eta_m, rng=rng)

        offspring[i] = np.clip(child1, problem.lb, problem.ub)
        if i + 1 < N:
            offspring[i + 1] = np.clip(child2, problem.lb, problem.ub)

    return offspring


def generate_offspring_paper(population, objectives, cvs, problem,
                             key_dims, S, SD=0.3, eta_c=0.9, eta_m=0.1,
                             rng=None):
    """
    论文模式子代生成 (Algorithm 1 第 4-13 行)。
    根据策略标志 S 调用收敛或多样性方法, 然后约束修复。
    """
    if rng is None:
        rng = np.random.default_rng()

    if S:
        offspring = generate_offspring_convergence(
            population, objectives, cvs, problem, key_dims, SD, rng)
    else:
        offspring = generate_offspring_diversity(
            population, problem, eta_c, eta_m, rng)

    # 约束修复 (Algorithm 1 第 12 行)
    for i in range(len(offspring)):
        offspring[i] = problem.adjust_constraints(offspring[i], rng)

    return offspring


# =====================================================================
# 旧模式 (paper_mode=False) — spread 差异度 + DE 变异
# =====================================================================


def compute_population_discrepancy(population, objectives):
    """
    计算种群差异度
    综合决策空间和目标空间的分散程度
    
    Parameters:
        population: (N, D) 决策变量
        objectives: (N, M) 目标值
    
    Returns:
        discrepancy: float ∈ [0, 1]，0=完全聚集，1=最大分散
    """
    N = population.shape[0]
    if N <= 1:
        return 0.0

    # 决策空间归一化后的标准差
    pop_min = population.min(axis=0)
    pop_max = population.max(axis=0)
    pop_range = pop_max - pop_min
    pop_range[pop_range < 1e-12] = 1.0
    pop_norm = (population - pop_min) / pop_range
    decision_spread = np.mean(np.std(pop_norm, axis=0))

    # 目标空间归一化后的标准差
    obj_min = objectives.min(axis=0)
    obj_max = objectives.max(axis=0)
    obj_range = obj_max - obj_min
    obj_range[obj_range < 1e-12] = 1.0
    obj_norm = (objectives - obj_min) / obj_range
    objective_spread = np.mean(np.std(obj_norm, axis=0))

    # 综合差异度 (加权平均)
    discrepancy = 0.5 * decision_spread + 0.5 * objective_spread

    # 裁剪到 [0, 1]
    return np.clip(discrepancy, 0.0, 1.0)


def adaptive_parameters(discrepancy, gen, max_gen):
    """
    根据差异度和进化进度自适应调整参数
    
    Parameters:
        discrepancy: 当前种群差异度
        gen: 当前代数
        max_gen: 最大代数
    
    Returns:
        F: DE 缩放因子
        CR: DE 交叉概率
        strategy: 'convergence' 或 'diversity'
    """
    progress = gen / max_gen  # 进化进度 [0, 1]

    # 差异度高 → 收敛；差异度低 → 多样性
    # 进化后期（progress 大）也逐渐偏向收敛
    convergence_tendency = discrepancy * 0.6 + progress * 0.4

    if convergence_tendency > 0.5:
        # 收敛策略：较小 F，较大 CR
        strategy = 'convergence'
        F = 0.3 + 0.3 * (1.0 - convergence_tendency)  # [0.3, 0.6]
        CR = 0.7 + 0.3 * convergence_tendency           # [0.7, 1.0]
    else:
        # 多样性策略：较大 F，较小 CR
        strategy = 'diversity'
        F = 0.5 + 0.5 * (1.0 - convergence_tendency)  # [0.5, 1.0]
        CR = 0.3 + 0.4 * convergence_tendency           # [0.3, 0.7]

    return F, CR, strategy


def generate_offspring_adaptive(population, objectives, constraint_violations,
                                problem, dim_sensitivity, discrepancy,
                                gen, max_gen, rng=None):
    """
    基于差异度自适应策略生成子代
    
    Parameters:
        population: (N, D) 种群
        objectives: (N, M) 目标值
        constraint_violations: (N,) 约束违反度
        problem: UAVPathProblem
        dim_sensitivity: (D,) 维度敏感度
        discrepancy: 种群差异度
        gen, max_gen: 当前代/最大代
    
    Returns:
        offspring: (N, D) 子代种群
    """
    if rng is None:
        rng = np.random.default_rng()

    N, D = population.shape
    F, CR, strategy = adaptive_parameters(discrepancy, gen, max_gen)
    offspring = np.zeros_like(population)

    # 找到当前最优个体（第一层非支配前沿中拥挤距离最大的）
    feasible_mask = constraint_violations <= 0
    if feasible_mask.any():
        best_idx = np.argmin(objectives[feasible_mask, 0])
        best_idx = np.where(feasible_mask)[0][best_idx]
    else:
        best_idx = np.argmin(constraint_violations)

    for i in range(N):
        if strategy == 'convergence':
            # DE/current-to-best/1 → 向最优个体靠拢
            mutant = de_current_to_best_1(population, i, best_idx, F, rng)
        else:
            # DE/rand/1 → 随机探索
            mutant = de_rand_1(population, i, F, rng)

        # 利用维度敏感度调整：对关键维度施加额外扰动
        for j in range(D):
            if dim_sensitivity[j] > 0.5 and rng.random() < 0.3:
                # 关键维度：增加扰动以加强搜索
                scale = F * dim_sensitivity[j] * (problem.ub[j] - problem.lb[j]) * 0.1
                mutant[j] += rng.normal(0, scale)

        # 边界修复
        mutant = np.clip(mutant, problem.lb, problem.ub)

        # 二项式交叉
        trial = de_binomial_crossover(population[i], mutant, CR, rng)

        # 多项式变异（小概率）
        if rng.random() < 0.1:
            trial = polynomial_mutation(trial, problem.lb, problem.ub, eta=20, rng=rng)

        # 边界修复
        trial = np.clip(trial, problem.lb, problem.ub)
        offspring[i] = trial

    return offspring
