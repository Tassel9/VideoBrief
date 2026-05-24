"""
维度扰动探索 (Dimensional Perturbation) — MOEA-2DE 核心创新 1

基本思路：
1. 对个体的每个维度施加小扰动（delta）
2. 评估扰动前后目标值的变化量
3. 变化量大的维度 = "关键维度"（对目标函数影响大）
4. 后续进化中对关键维度分配更大搜索步长

这实现了"有针对性的探索"而非盲目地在所有维度上均匀搜索。
"""
import numpy as np


def compute_dimension_sensitivity(individual, problem, delta_ratio=0.01, rng=None):
    """
    通过维度扰动计算各维度的敏感度
    
    Parameters:
        individual: (D,) 当前个体的决策变量
        problem: UAVPathProblem 实例
        delta_ratio: 扰动比例（占搜索范围的比例）
    
    Returns:
        sensitivity: (D,) 各维度敏感度 ∈ [0, 1]（归一化后）
    """
    if rng is None:
        rng = np.random.default_rng()

    D = len(individual)
    base_obj, base_cv = problem.evaluate(individual)

    # 用归一化二范数作为标量化目标值，避免 f2 量级远大于 f1 导致敏感度偏斜
    obj_scale = np.abs(base_obj) + 1e-8          # 每个目标自身量级
    base_scalar = np.linalg.norm(base_obj / obj_scale) + 10.0 * base_cv

    sensitivity = np.zeros(D)

    for j in range(D):
        # 计算扰动量
        delta = delta_ratio * (problem.ub[j] - problem.lb[j])

        # 正向扰动
        perturbed = individual.copy()
        perturbed[j] = np.clip(perturbed[j] + delta, problem.lb[j], problem.ub[j])
        obj_plus, cv_plus = problem.evaluate(perturbed)
        scalar_plus = np.linalg.norm(obj_plus / obj_scale) + 10.0 * cv_plus

        # 负向扰动
        perturbed = individual.copy()
        perturbed[j] = np.clip(perturbed[j] - delta, problem.lb[j], problem.ub[j])
        obj_minus, cv_minus = problem.evaluate(perturbed)
        scalar_minus = np.linalg.norm(obj_minus / obj_scale) + 10.0 * cv_minus

        # 敏感度 = 目标值变化的绝对值
        sensitivity[j] = abs(scalar_plus - base_scalar) + abs(scalar_minus - base_scalar)

    # 归一化到 [0, 1]
    s_min = sensitivity.min()
    s_max = sensitivity.max()
    if s_max - s_min > 1e-12:
        sensitivity = (sensitivity - s_min) / (s_max - s_min)
    else:
        sensitivity = np.ones(D) * 0.5

    return sensitivity


def compute_population_sensitivity(population, problem, sample_ratio=0.3,
                                   delta_ratio=0.01, rng=None):
    """
    对种群中部分个体进行维度扰动，获取全局维度敏感度
    （全部个体都扰动代价太高，所以采样一部分）
    
    Parameters:
        population: (N, D) 种群
        problem: UAVPathProblem
        sample_ratio: 采样比例
        delta_ratio: 扰动比例
    
    Returns:
        avg_sensitivity: (D,) 种群平均维度敏感度
    """
    if rng is None:
        rng = np.random.default_rng()

    N, D = population.shape
    n_samples = max(3, int(N * sample_ratio))
    sample_indices = rng.choice(N, n_samples, replace=False)

    sensitivities = np.zeros((n_samples, D))
    for k, idx in enumerate(sample_indices):
        sensitivities[k] = compute_dimension_sensitivity(
            population[idx], problem, delta_ratio, rng
        )

    avg_sensitivity = sensitivities.mean(axis=0)

    # 再次归一化
    s_min = avg_sensitivity.min()
    s_max = avg_sensitivity.max()
    if s_max - s_min > 1e-12:
        avg_sensitivity = (avg_sensitivity - s_min) / (s_max - s_min)
    else:
        avg_sensitivity = np.ones(D) * 0.5

    return avg_sensitivity


def identify_key_dimensions(sensitivity, threshold=None):
    """
    识别关键维度（敏感度高于阈值的维度）
    论文 Algorithm 2 第 7-8 行: 以均值为阈值
    
    Parameters:
        sensitivity: (D,) 维度敏感度
        threshold: 阈值，None 时使用 mean(sensitivity)
    
    Returns:
        key_dims: 关键维度索引数组
        non_key_dims: 非关键维度索引数组
    """
    if threshold is None:
        threshold = np.mean(sensitivity)
    key_dims = np.where(sensitivity >= threshold)[0]
    non_key_dims = np.where(sensitivity < threshold)[0]

    # 至少保留 1 个关键维度
    if len(key_dims) == 0:
        top_idx = np.argmax(sensitivity)
        key_dims = np.array([top_idx])
        non_key_dims = np.array([i for i in range(len(sensitivity)) if i != top_idx])

    return key_dims, non_key_dims
