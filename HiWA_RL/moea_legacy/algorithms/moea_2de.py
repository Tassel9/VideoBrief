"""
MOEA-2DE: 基于维度探索和差异性进化的多目标进化算法

主循环：
1. 初始化种群 → 评估
2. 每隔若干代：维度扰动 → 识别关键维度
3. 每代：计算种群差异度 → 自适应进化策略
4. 生成子代 → 合并 → 环境选择
5. 记录性能指标
"""
import numpy as np
import time

from utils.moo_utils import environmental_selection
from operators.dimensional_perturbation import (
    compute_population_sensitivity,
    identify_key_dimensions,
)
from operators.discrepancy_evolution import (
    compute_population_discrepancy,
    generate_offspring_adaptive,
    compute_kld,
    determine_strategy,
    generate_offspring_paper,
)


class MOEA2DE:
    """MOEA-2DE 多目标进化算法"""

    def __init__(self, problem, pop_size=100, max_gen=200,
                 perturbation_interval=10, seed=None,
                 rl_policy=None, rl_terrain=None, rl_init_ratio=0.3,
                 rl_step_size=2.0, rl_max_steps=100, rl_max_turn_angle=15.0,
                 paper_mode=False, SD=0.3, eta_c=0.9, eta_m=0.1,
                 rl_planner_actor=None):
        """
        Parameters:
            problem: UAVPathProblem 实例
            pop_size: 种群规模
            max_gen: 最大迭代代数
            perturbation_interval: 每隔多少代执行一次维度扰动
            seed: 随机种子
            rl_policy: 训练好的 RL 策略 (v1: SegmentPolicy/ASACActor, 10D)
            rl_terrain: Terrain 对象
            rl_init_ratio: RL 个体占初始种群的比例
            rl_step_size, rl_max_steps, rl_max_turn_angle: RL 环境参数 (v1)
            paper_mode: True=论文逻辑(KLD+Eq.12-13), False=旧逻辑(spread+DE)
            SD: 非关键维度随机替换概率 (paper_mode=True)
            eta_c: 交叉概率 (paper_mode=True)
            eta_m: 变异概率 (paper_mode=True)
            rl_planner_actor: v2 WaypointPlanner actor (有则优先用 v2 初始化)
        """
        self.problem = problem
        self.pop_size = pop_size
        self.max_gen = max_gen
        self.perturbation_interval = perturbation_interval
        self.rng = np.random.default_rng(seed)
        self.paper_mode = paper_mode
        self.SD = SD
        self.eta_c = eta_c
        self.eta_m = eta_m

        # RL-guided initialization params
        self.rl_policy = rl_policy
        self.rl_terrain = rl_terrain
        self.rl_init_ratio = rl_init_ratio
        self.rl_step_size = rl_step_size
        self.rl_max_steps = rl_max_steps
        self.rl_max_turn_angle = rl_max_turn_angle
        self.rl_planner_actor = rl_planner_actor

        # 记录历史
        self.history = {
            'objectives': [],       # 每代的Pareto前沿目标值
            'discrepancy': [],      # 每代的种群差异度
            'strategy': [],         # 每代的进化策略
            'best_f1': [],          # 每代最优f1
            'best_f2': [],          # 每代最优f2
            'best_f3': [],          # 每代最优f3 (if 3-obj)
            'feasible_ratio': [],   # 可行解比例
        }

    def run(self, verbose=True):
        """
        运行 MOEA-2DE 算法
        
        Returns:
            pareto_pop: 最终Pareto前沿种群
            pareto_obj: 最终Pareto前沿目标值
        """
        problem = self.problem
        N = self.pop_size
        rng = self.rng

        # === 初始化 ===
        if verbose:
            print("=" * 60)
            print("MOEA-2DE 开始运行")
            print(f"  种群规模: {N}, 最大代数: {self.max_gen}")
            print(f"  决策变量维度: {problem.n_var}")
            print(f"  路径节点数: {problem.D}")
            print("=" * 60)

        # 种群初始化：RL 增强或纯随机
        if self.rl_planner_actor is not None and self.rl_terrain is not None:
            population = problem.rl_enhanced_population_v2(
                self.rl_planner_actor, self.rl_terrain, N,
                rl_ratio=self.rl_init_ratio, rng=rng,
            )
            if verbose:
                n_rl = int(N * self.rl_init_ratio)
                print(f"  RL 增强初始化 (v2 planner): {n_rl} RL + {N - n_rl} 随机")
        elif self.rl_policy is not None and self.rl_terrain is not None:
            population = problem.rl_enhanced_population(
                self.rl_policy, self.rl_terrain, N,
                rl_ratio=self.rl_init_ratio,
                step_size=self.rl_step_size,
                max_steps=self.rl_max_steps,
                max_turn_angle=self.rl_max_turn_angle,
                rng=rng,
            )
            if verbose:
                n_rl = int(N * self.rl_init_ratio)
                print(f"  RL 增强初始化 (v1): {n_rl} RL + {N - n_rl} 随机")
        else:
            population = problem.random_population(N, rng)
        objectives, cvs = problem.evaluate_population(population)

        start_time = time.time()

        # === 主循环 ===
        if self.paper_mode:
            # === 论文模式: 维度探索 + KLD 策略切换 ===
            dim_sensitivity = compute_population_sensitivity(
                population, problem, sample_ratio=0.3,
                delta_ratio=0.01, rng=rng
            )
            key_dims, non_key_dims = identify_key_dimensions(dim_sensitivity)
            if verbose:
                print(f"  关键维度: {len(key_dims)}/{problem.n_var}")

            prev_population = population.copy()
            diff_history = []

            for gen in range(self.max_gen):
                # 0. 周期性重算维度敏感度（每 perturbation_interval 代）
                if gen > 0 and gen % self.perturbation_interval == 0:
                    dim_sensitivity = compute_population_sensitivity(
                        population, problem, sample_ratio=0.3,
                        delta_ratio=0.01, rng=rng
                    )
                    key_dims, non_key_dims = identify_key_dimensions(dim_sensitivity)

                # 1. 计算 KLD (Eq.11)
                kld = compute_kld(prev_population, population)
                diff_history.append(kld)

                # 2. 判断策略 S
                S = determine_strategy(diff_history)

                # 3. 生成子代 (Algorithm 1 第 4-13 行)
                offspring = generate_offspring_paper(
                    population, objectives, cvs, problem,
                    key_dims, S, self.SD, self.eta_c, self.eta_m, rng
                )

                # 4. 评估子代
                off_objectives, off_cvs = problem.evaluate_population(offspring)

                # 5. 合并 + 环境选择
                prev_population = population.copy()
                merged_pop = np.vstack([population, offspring])
                merged_obj = np.vstack([objectives, off_objectives])
                merged_cv = np.concatenate([cvs, off_cvs])
                population, objectives, cvs = environmental_selection(
                    merged_pop, merged_obj, merged_cv, N
                )

                # 5.5 多样性保护：每 20 代检测并注入多样性（保护第一非支配层）
                if (gen + 1) % 20 == 0:
                    diag = np.linalg.norm(problem.ub - problem.lb)
                    dup_threshold = diag * 0.01
                    replace_indices = []
                    for ii in range(N):
                        for jj in range(ii + 1, N):
                            if np.linalg.norm(population[ii] - population[jj]) < dup_threshold:
                                replace_indices.append(jj)
                                break
                    if len(replace_indices) > N // 5:
                        replace_indices = replace_indices[:N // 5]
                    # 保护第一非支配前沿的个体
                    if replace_indices:
                        from utils.moo_utils import fast_non_dominated_sort_with_constraints as _nds_c
                        _fronts, _ = _nds_c(objectives, cvs)
                        protected = set(_fronts[0])
                        replace_indices = [idx for idx in replace_indices if idx not in protected]
                    if replace_indices:
                        for idx in replace_indices:
                            ind = problem.random_individual(rng)
                            population[idx] = problem.adjust_constraints(ind, rng)
                        objectives[replace_indices], cvs[replace_indices] = (
                            problem.evaluate_population(population[replace_indices])
                        )

                # 6. 记录历史
                feasible_mask = cvs <= 0
                feasible_ratio = feasible_mask.sum() / N
                self.history['discrepancy'].append(kld)
                self.history['strategy'].append('convergence' if S else 'diversity')
                self.history['feasible_ratio'].append(feasible_ratio)
                if feasible_mask.any():
                    feasible_obj = objectives[feasible_mask]
                    self.history['best_f1'].append(feasible_obj[:, 0].min())
                    self.history['best_f2'].append(feasible_obj[:, 1].min())
                    if feasible_obj.shape[1] >= 3:
                        self.history['best_f3'].append(feasible_obj[:, 2].min())
                else:
                    self.history['best_f1'].append(float('inf'))
                    self.history['best_f2'].append(float('inf'))
                    if problem.num_objectives >= 3:
                        self.history['best_f3'].append(float('inf'))

                if verbose and (gen + 1) % 20 == 0:
                    elapsed = time.time() - start_time
                    s_str = 'C' if S else 'D'
                    print(f"  [Gen {gen + 1}/{self.max_gen}] "
                          f"可行解: {feasible_ratio:.1%}, "
                          f"KLD: {kld:.4f}, S={s_str}, "
                          f"最优f1: {self.history['best_f1'][-1]:.2f}, "
                          f"最优f2: {self.history['best_f2'][-1]:.2f}, "
                          f"耗时: {elapsed:.1f}s")

        else:
            # === 旧模式: spread 差异度 + DE 变异 ===
            dim_sensitivity = np.ones(problem.n_var) * 0.5

            for gen in range(self.max_gen):
                # 1. 周期性维度扰动
                if gen % self.perturbation_interval == 0:
                    dim_sensitivity = compute_population_sensitivity(
                        population, problem, sample_ratio=0.3,
                        delta_ratio=0.01, rng=rng
                    )
                    key_dims, non_key_dims = identify_key_dimensions(dim_sensitivity)
                    if verbose and gen % 50 == 0:
                        print(f"  [Gen {gen}] 关键维度: {len(key_dims)}/{problem.n_var}")

                # 2. 计算种群差异度
                discrepancy = compute_population_discrepancy(population, objectives)

                # 3. 自适应生成子代
                offspring = generate_offspring_adaptive(
                    population, objectives, cvs, problem,
                    dim_sensitivity, discrepancy, gen, self.max_gen, rng
                )

                # 4. 评估子代
                off_objectives, off_cvs = problem.evaluate_population(offspring)

                # 5. 合并种群
                merged_pop = np.vstack([population, offspring])
                merged_obj = np.vstack([objectives, off_objectives])
                merged_cv = np.concatenate([cvs, off_cvs])

                # 6. 环境选择
                population, objectives, cvs = environmental_selection(
                    merged_pop, merged_obj, merged_cv, N
                )

                # 6.5 多样性保护：每 20 代检测并注入多样性（保护第一非支配层）
                if (gen + 1) % 20 == 0:
                    diag = np.linalg.norm(problem.ub - problem.lb)
                    dup_threshold = diag * 0.01
                    replace_indices = []
                    for ii in range(N):
                        for jj in range(ii + 1, N):
                            if np.linalg.norm(population[ii] - population[jj]) < dup_threshold:
                                replace_indices.append(jj)
                                break
                    cur_disc = compute_population_discrepancy(population, objectives)
                    if cur_disc < 0.1:
                        n_inject = max(1, N // 10)
                        candidates = list(set(range(N)) - set(replace_indices))
                        extra = rng.choice(candidates, size=min(n_inject, len(candidates)), replace=False).tolist()
                        replace_indices.extend(extra)
                    replace_indices = list(set(replace_indices))
                    # 保护第一非支配前沿的个体
                    if replace_indices:
                        from utils.moo_utils import fast_non_dominated_sort_with_constraints as _nds_c
                        _fronts, _ = _nds_c(objectives, cvs)
                        protected = set(_fronts[0])
                        replace_indices = [idx for idx in replace_indices if idx not in protected]
                    if replace_indices:
                        for idx in replace_indices:
                            population[idx] = problem.random_individual(rng)
                        objectives[replace_indices], cvs[replace_indices] = (
                            problem.evaluate_population(population[replace_indices])
                        )
                        if verbose and gen % 50 == 0:
                            print(f"  [Gen {gen+1}] 多样性注入: 替换 {len(replace_indices)} 个体, disc={cur_disc:.3f}")

                # 7. 记录历史
                feasible_mask = cvs <= 0
                feasible_ratio = feasible_mask.sum() / N
                self.history['discrepancy'].append(discrepancy)
                self.history['feasible_ratio'].append(feasible_ratio)

                if feasible_mask.any():
                    feasible_obj = objectives[feasible_mask]
                    self.history['best_f1'].append(feasible_obj[:, 0].min())
                    self.history['best_f2'].append(feasible_obj[:, 1].min())
                    if feasible_obj.shape[1] >= 3:
                        self.history['best_f3'].append(feasible_obj[:, 2].min())
                else:
                    self.history['best_f1'].append(float('inf'))
                    self.history['best_f2'].append(float('inf'))
                    if problem.num_objectives >= 3:
                        self.history['best_f3'].append(float('inf'))

                if verbose and (gen + 1) % 20 == 0:
                    elapsed = time.time() - start_time
                    print(f"  [Gen {gen + 1}/{self.max_gen}] "
                          f"可行解: {feasible_ratio:.1%}, "
                          f"差异度: {discrepancy:.3f}, "
                          f"最优f1: {self.history['best_f1'][-1]:.2f}, "
                          f"最优f2: {self.history['best_f2'][-1]:.2f}, "
                          f"耗时: {elapsed:.1f}s")

        # === 提取最终 Pareto 前沿 ===
        feasible_mask = cvs <= 0
        if feasible_mask.any():
            feasible_pop = population[feasible_mask]
            feasible_obj = objectives[feasible_mask]

            # 非支配排序筛选真正的 Pareto 前沿
            from utils.moo_utils import fast_non_dominated_sort as _nds
            nds_fronts, _ = _nds(feasible_obj)
            nd_indices = np.array(nds_fronts[0])  # 第一前沿
            pareto_pop = feasible_pop[nd_indices]
            pareto_obj = feasible_obj[nd_indices]
        else:
            # 没有可行解，返回约束违反最小的解
            if verbose:
                print("警告：没有找到完全可行的解，返回约束违反最小的解")
            sorted_idx = np.argsort(cvs)[:N // 2]
            pareto_pop = population[sorted_idx]
            pareto_obj = objectives[sorted_idx]

        total_time = time.time() - start_time
        if verbose:
            print("=" * 60)
            print(f"MOEA-2DE 运行完成，总耗时: {total_time:.1f}s")
            print(f"  最终可行解数: {pareto_pop.shape[0]}")
            print(f"  Pareto前沿 f1 范围: [{pareto_obj[:, 0].min():.2f}, {pareto_obj[:, 0].max():.2f}]")
            print(f"  Pareto前沿 f2 范围: [{pareto_obj[:, 1].min():.2f}, {pareto_obj[:, 1].max():.2f}]")
            print("=" * 60)

        return pareto_pop, pareto_obj
