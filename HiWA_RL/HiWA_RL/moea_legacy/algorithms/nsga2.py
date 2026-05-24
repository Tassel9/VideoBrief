"""
NSGA-II: Non-dominated Sorting Genetic Algorithm II
标准实现，作为对比基线算法。
SBX 交叉(η=20) + 多项式变异(η=20) + 非支配排序 + 拥挤距离选择
"""
import numpy as np
import time

from utils.moo_utils import environmental_selection


class NSGA2:
    """标准 NSGA-II 多目标优化算法"""

    def __init__(self, problem, pop_size=100, max_gen=200,
                 crossover_eta=20, mutation_eta=20,
                 crossover_prob=0.9, mutation_prob=None,
                 seed=None):
        self.problem = problem
        self.pop_size = pop_size
        self.max_gen = max_gen
        self.crossover_eta = crossover_eta
        self.mutation_eta = mutation_eta
        self.crossover_prob = crossover_prob
        self.mutation_prob = mutation_prob or (1.0 / problem.n_var)
        self.rng = np.random.default_rng(seed)

        self.history = {
            'best_f1': [], 'best_f2': [], 'best_f3': [],
            'feasible_ratio': [],
        }

    def run(self, verbose=True):
        problem = self.problem
        N = self.pop_size
        rng = self.rng

        if verbose:
            print("=" * 60)
            print(f"NSGA-II 开始运行 (N={N}, gen={self.max_gen})")
            print("=" * 60)

        population = problem.random_population(N, rng)
        objectives, cvs = problem.evaluate_population(population)
        start_time = time.time()

        for gen in range(self.max_gen):
            # Tournament selection + SBX crossover + Polynomial mutation
            offspring = self._generate_offspring(population, objectives, cvs)
            off_objectives, off_cvs = problem.evaluate_population(offspring)

            # Merge + environmental selection
            merged_pop = np.vstack([population, offspring])
            merged_obj = np.vstack([objectives, off_objectives])
            merged_cv = np.concatenate([cvs, off_cvs])

            population, objectives, cvs = environmental_selection(
                merged_pop, merged_obj, merged_cv, N
            )

            # History
            feasible_mask = cvs <= 0
            feasible_ratio = feasible_mask.sum() / N
            self.history['feasible_ratio'].append(feasible_ratio)
            if feasible_mask.any():
                fo = objectives[feasible_mask]
                self.history['best_f1'].append(fo[:, 0].min())
                self.history['best_f2'].append(fo[:, 1].min())
                if fo.shape[1] >= 3:
                    self.history['best_f3'].append(fo[:, 2].min())
            else:
                self.history['best_f1'].append(float('inf'))
                self.history['best_f2'].append(float('inf'))
                if problem.num_objectives >= 3:
                    self.history['best_f3'].append(float('inf'))

            if verbose and (gen + 1) % 20 == 0:
                elapsed = time.time() - start_time
                print(f"  [Gen {gen+1}/{self.max_gen}] "
                      f"可行解: {feasible_ratio:.1%}, "
                      f"最优f1: {self.history['best_f1'][-1]:.2f}, "
                      f"最优f2: {self.history['best_f2'][-1]:.2f}, "
                      f"耗时: {elapsed:.1f}s")

        # Extract Pareto front
        feasible_mask = cvs <= 0
        if feasible_mask.any():
            pareto_pop = population[feasible_mask]
            pareto_obj = objectives[feasible_mask]
        else:
            sorted_idx = np.argsort(cvs)[:N // 2]
            pareto_pop = population[sorted_idx]
            pareto_obj = objectives[sorted_idx]

        total_time = time.time() - start_time
        if verbose:
            print(f"NSGA-II 完成, 耗时: {total_time:.1f}s, "
                  f"Pareto 解数: {len(pareto_pop)}")

        return pareto_pop, pareto_obj

    def _generate_offspring(self, population, objectives, cvs):
        N = len(population)
        rng = self.rng
        offspring = np.zeros_like(population)

        for i in range(0, N, 2):
            # Binary tournament selection
            p1 = self._tournament(population, objectives, cvs)
            p2 = self._tournament(population, objectives, cvs)

            # SBX crossover
            if rng.random() < self.crossover_prob:
                c1, c2 = self._sbx_crossover(p1, p2)
            else:
                c1, c2 = p1.copy(), p2.copy()

            # Polynomial mutation
            c1 = self._polynomial_mutation(c1)
            c2 = self._polynomial_mutation(c2)

            offspring[i] = c1
            if i + 1 < N:
                offspring[i + 1] = c2

        return offspring

    def _tournament(self, population, objectives, cvs):
        rng = self.rng
        N = len(population)
        i, j = rng.integers(N, size=2)

        # Constraint-domination: feasible > infeasible; lower CV > higher CV
        if cvs[i] <= 0 and cvs[j] > 0:
            return population[i].copy()
        if cvs[j] <= 0 and cvs[i] > 0:
            return population[j].copy()
        if cvs[i] > 0 and cvs[j] > 0:
            return population[i].copy() if cvs[i] < cvs[j] else population[j].copy()

        # Both feasible: check domination
        if np.all(objectives[i] <= objectives[j]) and np.any(objectives[i] < objectives[j]):
            return population[i].copy()
        if np.all(objectives[j] <= objectives[i]) and np.any(objectives[j] < objectives[i]):
            return population[j].copy()

        # Non-dominated: random
        return population[rng.choice([i, j])].copy()

    def _sbx_crossover(self, p1, p2):
        rng = self.rng
        eta = self.crossover_eta
        lb, ub = self.problem.lb, self.problem.ub
        c1, c2 = p1.copy(), p2.copy()

        for k in range(len(p1)):
            if rng.random() > 0.5:
                continue
            if abs(p1[k] - p2[k]) < 1e-14:
                continue

            y1, y2 = min(p1[k], p2[k]), max(p1[k], p2[k])
            diff = y2 - y1

            beta1 = 1.0 + 2.0 * (y1 - lb[k]) / diff
            beta2 = 1.0 + 2.0 * (ub[k] - y2) / diff

            alpha1 = 2.0 - beta1 ** (-(eta + 1))
            alpha2 = 2.0 - beta2 ** (-(eta + 1))

            u = rng.random()

            def betaq(alpha_val, u_val):
                if u_val <= 1.0 / alpha_val:
                    return (u_val * alpha_val) ** (1.0 / (eta + 1))
                else:
                    return (1.0 / (2.0 - u_val * alpha_val)) ** (1.0 / (eta + 1))

            bq1 = betaq(alpha1, u)
            bq2 = betaq(alpha2, rng.random())

            c1[k] = 0.5 * ((y1 + y2) - bq1 * diff)
            c2[k] = 0.5 * ((y1 + y2) + bq2 * diff)

            c1[k] = np.clip(c1[k], lb[k], ub[k])
            c2[k] = np.clip(c2[k], lb[k], ub[k])

        return c1, c2

    def _polynomial_mutation(self, x):
        rng = self.rng
        eta = self.mutation_eta
        lb, ub = self.problem.lb, self.problem.ub
        y = x.copy()

        for k in range(len(x)):
            if rng.random() > self.mutation_prob:
                continue

            delta1 = (y[k] - lb[k]) / (ub[k] - lb[k] + 1e-30)
            delta2 = (ub[k] - y[k]) / (ub[k] - lb[k] + 1e-30)
            u = rng.random()

            if u < 0.5:
                xy = 1.0 - delta1
                val = 2.0 * u + (1.0 - 2.0 * u) * xy ** (eta + 1)
                deltaq = val ** (1.0 / (eta + 1)) - 1.0
            else:
                xy = 1.0 - delta2
                val = 2.0 * (1.0 - u) + 2.0 * (u - 0.5) * xy ** (eta + 1)
                deltaq = 1.0 - val ** (1.0 / (eta + 1))

            y[k] = y[k] + deltaq * (ub[k] - lb[k])
            y[k] = np.clip(y[k], lb[k], ub[k])

        return y
