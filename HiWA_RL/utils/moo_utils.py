"""
多目标优化基础工具：非支配排序、拥挤距离、环境选择
"""
import numpy as np


def dominates(obj_a, obj_b):
    """判断 a 是否支配 b（所有目标最小化）"""
    return np.all(obj_a <= obj_b) and np.any(obj_a < obj_b)


def fast_non_dominated_sort(objectives):
    """
    快速非支配排序 (NSGA-II)
    Parameters:
        objectives: (N, M) 目标值矩阵，N个个体，M个目标，均最小化
    Returns:
        fronts: list of list，每层包含该层个体的索引
    """
    N = objectives.shape[0]
    domination_count = np.zeros(N, dtype=int)   # 被支配计数
    dominated_set = [[] for _ in range(N)]       # 支配的个体集合
    rank = np.zeros(N, dtype=int)
    fronts = [[]]

    for p in range(N):
        for q in range(N):
            if p == q:
                continue
            if dominates(objectives[p], objectives[q]):
                dominated_set[p].append(q)
            elif dominates(objectives[q], objectives[p]):
                domination_count[p] += 1

        if domination_count[p] == 0:
            rank[p] = 0
            fronts[0].append(p)

    i = 0
    while fronts[i]:
        next_front = []
        for p in fronts[i]:
            for q in dominated_set[p]:
                domination_count[q] -= 1
                if domination_count[q] == 0:
                    rank[q] = i + 1
                    next_front.append(q)
        i += 1
        fronts.append(next_front)

    # 移除最后一个空列表
    if not fronts[-1]:
        fronts.pop()
    return fronts, rank


def crowding_distance(objectives, front_indices):
    """
    计算某一层非支配前沿中各个体的拥挤距离
    Parameters:
        objectives: (N, M) 全部个体目标值矩阵
        front_indices: 该层个体索引列表
    Returns:
        distances: dict {index: distance}
    """
    n = len(front_indices)
    if n == 0:
        return {}

    distances = {idx: 0.0 for idx in front_indices}

    if n <= 2:
        for idx in front_indices:
            distances[idx] = float('inf')
        return distances

    M = objectives.shape[1]
    for m in range(M):
        # 按第 m 个目标排序
        sorted_indices = sorted(front_indices, key=lambda i: objectives[i, m])
        obj_min = objectives[sorted_indices[0], m]
        obj_max = objectives[sorted_indices[-1], m]

        # 边界个体给无穷大
        distances[sorted_indices[0]] = float('inf')
        distances[sorted_indices[-1]] = float('inf')

        if obj_max - obj_min < 1e-12:
            continue

        for k in range(1, n - 1):
            distances[sorted_indices[k]] += (
                (objectives[sorted_indices[k + 1], m] - objectives[sorted_indices[k - 1], m])
                / (obj_max - obj_min)
            )
    return distances


def constraint_domination(obj_a, cv_a, obj_b, cv_b):
    """
    约束支配关系（CDP原则）：
    1. 两个都可行 → 普通支配
    2. 一个可行一个不可行 → 可行的胜
    3. 两个都不可行 → 约束违反度小的胜
    cv: 约束违反度 (>=0, 0表示可行)
    """
    a_feasible = cv_a <= 0
    b_feasible = cv_b <= 0

    if a_feasible and not b_feasible:
        return True
    if not a_feasible and b_feasible:
        return False
    if not a_feasible and not b_feasible:
        return cv_a < cv_b
    # 两个都可行
    return dominates(obj_a, obj_b)


def fast_non_dominated_sort_with_constraints(objectives, constraint_violations):
    """
    带约束的快速非支配排序
    Parameters:
        objectives: (N, M) 目标值
        constraint_violations: (N,) 约束违反度
    Returns:
        fronts, rank
    """
    N = objectives.shape[0]
    domination_count = np.zeros(N, dtype=int)
    dominated_set = [[] for _ in range(N)]
    rank = np.zeros(N, dtype=int)
    fronts = [[]]

    for p in range(N):
        for q in range(N):
            if p == q:
                continue
            if constraint_domination(objectives[p], constraint_violations[p],
                                     objectives[q], constraint_violations[q]):
                dominated_set[p].append(q)
            elif constraint_domination(objectives[q], constraint_violations[q],
                                       objectives[p], constraint_violations[p]):
                domination_count[p] += 1

        if domination_count[p] == 0:
            rank[p] = 0
            fronts[0].append(p)

    i = 0
    while fronts[i]:
        next_front = []
        for p in fronts[i]:
            for q in dominated_set[p]:
                domination_count[q] -= 1
                if domination_count[q] == 0:
                    rank[q] = i + 1
                    next_front.append(q)
        i += 1
        fronts.append(next_front)

    if not fronts[-1]:
        fronts.pop()
    return fronts, rank


def environmental_selection(population, objectives, constraint_violations, N):
    """
    环境选择：从合并种群中选出 N 个个体
    使用带约束的非支配排序 + 拥挤距离截断
    Parameters:
        population: (2N, D) 合并种群决策变量
        objectives: (2N, M) 合并种群目标值
        constraint_violations: (2N,) 约束违反度
        N: 选出的个体数
    Returns:
        selected_pop, selected_obj, selected_cv: 选出的种群
    """
    fronts, rank = fast_non_dominated_sort_with_constraints(objectives, constraint_violations)

    selected = []
    for front in fronts:
        if len(selected) + len(front) <= N:
            selected.extend(front)
        else:
            # 需要截断：用拥挤距离排序
            remaining = N - len(selected)
            dist = crowding_distance(objectives, front)
            sorted_front = sorted(front, key=lambda i: dist[i], reverse=True)
            selected.extend(sorted_front[:remaining])
            break

    selected = np.array(selected)
    return population[selected], objectives[selected], constraint_violations[selected]
