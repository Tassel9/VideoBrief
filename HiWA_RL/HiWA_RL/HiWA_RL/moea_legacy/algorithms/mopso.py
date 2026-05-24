"""
MOPSO: Multi-Objective Particle Swarm Optimization
外部存档 + Grid-based Leader 选择 + 惯性权重线性递减
作为对比基线算法。
"""
import numpy as np
import time

from utils.moo_utils import dominates


class MOPSO:
    """多目标粒子群优化算法"""

    def __init__(self, problem, pop_size=100, max_gen=200,
                 archive_size=100, n_grids=10,
                 w_start=0.9, w_end=0.4,
                 c1=1.5, c2=1.5,
                 seed=None):
        self.problem = problem
        self.pop_size = pop_size
        self.max_gen = max_gen
        self.archive_size = archive_size
        self.n_grids = n_grids
        self.w_start = w_start
        self.w_end = w_end
        self.c1 = c1
        self.c2 = c2
        self.rng = np.random.default_rng(seed)

        self.history = {
            'best_f1': [], 'best_f2': [], 'best_f3': [],
            'feasible_ratio': [],
        }

    def run(self, verbose=True):
        problem = self.problem
        N = self.pop_size
        rng = self.rng
        lb, ub = problem.lb, problem.ub
        v_max = (ub - lb) * 0.5

        if verbose:
            print("=" * 60)
            print(f"MOPSO 开始运行 (N={N}, gen={self.max_gen})")
            print("=" * 60)

        # Initialize particles
        positions = problem.random_population(N, rng)
        velocities = rng.uniform(-v_max, v_max, size=(N, problem.n_var))
        objectives, cvs = problem.evaluate_population(positions)

        # Personal bests
        pbest_pos = positions.copy()
        pbest_obj = objectives.copy()
        pbest_cv = cvs.copy()

        # External archive
        archive_pos, archive_obj = self._init_archive(positions, objectives, cvs)

        start_time = time.time()

        for gen in range(self.max_gen):
            w = self.w_start - (self.w_start - self.w_end) * gen / self.max_gen

            for i in range(N):
                # Select leader from archive
                leader = self._select_leader(archive_pos, archive_obj)

                # Update velocity
                r1, r2 = rng.random(problem.n_var), rng.random(problem.n_var)
                velocities[i] = (w * velocities[i]
                                 + self.c1 * r1 * (pbest_pos[i] - positions[i])
                                 + self.c2 * r2 * (leader - positions[i]))
                velocities[i] = np.clip(velocities[i], -v_max, v_max)

                # Update position
                positions[i] = positions[i] + velocities[i]
                positions[i] = np.clip(positions[i], lb, ub)

            # Evaluate
            objectives, cvs = problem.evaluate_population(positions)

            # Update personal bests
            for i in range(N):
                if self._is_better(objectives[i], cvs[i], pbest_obj[i], pbest_cv[i]):
                    pbest_pos[i] = positions[i].copy()
                    pbest_obj[i] = objectives[i].copy()
                    pbest_cv[i] = cvs[i]

            # Update archive
            archive_pos, archive_obj = self._update_archive(
                archive_pos, archive_obj, positions, objectives, cvs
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
                      f"存档: {len(archive_pos)}, "
                      f"最优f1: {self.history['best_f1'][-1]:.2f}, "
                      f"最优f2: {self.history['best_f2'][-1]:.2f}, "
                      f"耗时: {elapsed:.1f}s")

        total_time = time.time() - start_time
        if verbose:
            print(f"MOPSO 完成, 耗时: {total_time:.1f}s, 存档: {len(archive_pos)}")

        if len(archive_pos) == 0:
            # Fallback: return best particles by CV
            sorted_idx = np.argsort(cvs)[:N // 2]
            return positions[sorted_idx], objectives[sorted_idx]

        return archive_pos, archive_obj

    def _init_archive(self, positions, objectives, cvs):
        """Initialize archive with feasible non-dominated solutions."""
        feasible = cvs <= 0
        if not feasible.any():
            # Take top solutions by CV
            idx = np.argsort(cvs)[:min(self.archive_size, len(cvs))]
            return positions[idx].copy(), objectives[idx].copy()

        f_pos = positions[feasible]
        f_obj = objectives[feasible]
        nd_idx = self._non_dominated_indices(f_obj)
        if len(nd_idx) > self.archive_size:
            nd_idx = nd_idx[:self.archive_size]
        return f_pos[nd_idx].copy(), f_obj[nd_idx].copy()

    def _update_archive(self, archive_pos, archive_obj, new_pos, new_obj, new_cv):
        """Add feasible non-dominated solutions to archive, prune if over capacity."""
        # Collect feasible new solutions
        feasible = new_cv <= 0
        if not feasible.any():
            return archive_pos, archive_obj

        f_pos = new_pos[feasible]
        f_obj = new_obj[feasible]

        if len(archive_pos) == 0:
            merged_pos = f_pos
            merged_obj = f_obj
        else:
            merged_pos = np.vstack([archive_pos, f_pos])
            merged_obj = np.vstack([archive_obj, f_obj])

        # Non-dominated filtering
        nd_idx = self._non_dominated_indices(merged_obj)
        nd_pos = merged_pos[nd_idx]
        nd_obj = merged_obj[nd_idx]

        # Prune to archive_size using crowding distance
        if len(nd_pos) > self.archive_size:
            # Grid-based pruning: remove from most crowded cells
            grid_idx = self._grid_indices(nd_obj)
            # Count per cell
            unique, counts = np.unique(grid_idx, return_counts=True)
            cell_count = dict(zip(unique, counts))
            density = np.array([cell_count[g] for g in grid_idx])

            # Keep solutions with lowest density (most isolated)
            keep_order = np.argsort(density)[:self.archive_size]
            nd_pos = nd_pos[keep_order]
            nd_obj = nd_obj[keep_order]

        return nd_pos, nd_obj

    def _select_leader(self, archive_pos, archive_obj):
        """Grid-based leader selection (roulette on least crowded cells)."""
        if len(archive_pos) == 0:
            return self.problem.random_individual(self.rng)
        if len(archive_pos) == 1:
            return archive_pos[0].copy()

        grid_idx = self._grid_indices(archive_obj)
        unique, counts = np.unique(grid_idx, return_counts=True)
        cell_count = dict(zip(unique, counts))
        density = np.array([cell_count[g] for g in grid_idx])

        # Inverse density as selection probability
        inv_density = 1.0 / (density + 1e-6)
        probs = inv_density / inv_density.sum()
        chosen = self.rng.choice(len(archive_pos), p=probs)
        return archive_pos[chosen].copy()

    def _grid_indices(self, objectives):
        """Assign grid cell index to each solution."""
        if len(objectives) <= 1:
            return np.zeros(len(objectives), dtype=int)

        mins = objectives.min(axis=0)
        maxs = objectives.max(axis=0)
        ranges = maxs - mins
        ranges[ranges < 1e-12] = 1.0

        normalized = (objectives - mins) / ranges
        cells = np.floor(normalized * (self.n_grids - 1)).astype(int)
        cells = np.clip(cells, 0, self.n_grids - 1)

        # Compute unique cell index
        M = objectives.shape[1]
        multipliers = np.array([self.n_grids ** i for i in range(M)])
        return (cells * multipliers[None, :]).sum(axis=1)

    @staticmethod
    def _non_dominated_indices(objectives):
        N = len(objectives)
        is_dominated = np.zeros(N, dtype=bool)
        for i in range(N):
            if is_dominated[i]:
                continue
            for j in range(N):
                if i == j or is_dominated[j]:
                    continue
                if dominates(objectives[j], objectives[i]):
                    is_dominated[i] = True
                    break
        return np.where(~is_dominated)[0]

    @staticmethod
    def _is_better(obj_new, cv_new, obj_old, cv_old):
        """Constraint-domination comparison."""
        if cv_new <= 0 and cv_old > 0:
            return True
        if cv_new > 0 and cv_old <= 0:
            return False
        if cv_new > 0 and cv_old > 0:
            return cv_new < cv_old
        return dominates(obj_new, obj_old)
