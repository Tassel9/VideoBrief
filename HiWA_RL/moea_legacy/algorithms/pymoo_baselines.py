"""
外部 SOTA 多目标演化基线：通过 pymoo 官方库接入 NSGA-II / NSGA-III / MOEA/D。

设计原则
----------
1. **接口对齐**：构造签名 ``(problem, pop_size, max_gen, seed=...)``、运行入口
   ``run(verbose=True) -> (pareto_pop, pareto_obj)``，与
   ``moea_legacy/algorithms/nsga2.py`` 中的 ``NSGA2`` / ``MOEA_2DE`` 完全一致，
   ``main_experiment.py`` 中注册 config 时只需在字典里加一条即可。
2. **约束口径对齐**：``UAVPathProblem.evaluate(x)`` 返回 ``(objectives, cv)``，
   其中 ``cv >= 0`` 代表违约，``cv == 0`` 代表可行。pymoo 使用
   ``G <= 0`` 代表可行，因此直接用 ``G = cv`` 即可，无需额外缩放。
3. **HV 公平性**：与原 NSGA2.run 一致，优先返回可行子集；若整代无可行解，
   退化为 ``argsort(cv)[:N//2]``，保证 per-pair HV 参考点构造不崩。

依赖
----
``pip install pymoo``（>=0.6）。若未安装，本模块在 import 时抛出明确错误，
不会静默破坏主线 MOEA+ASAC 流程。
"""
from __future__ import annotations

import time
import numpy as np

try:
    from pymoo.core.problem import ElementwiseProblem
    from pymoo.optimize import minimize
    from pymoo.algorithms.moo.nsga2 import NSGA2 as _PymooNSGA2
    from pymoo.algorithms.moo.nsga3 import NSGA3 as _PymooNSGA3
    from pymoo.algorithms.moo.moead import MOEAD as _PymooMOEAD
    from pymoo.operators.sampling.rnd import FloatRandomSampling
    from pymoo.operators.crossover.sbx import SBX
    from pymoo.operators.mutation.pm import PM
    from pymoo.util.ref_dirs import get_reference_directions
    _PYMOO_AVAILABLE = True
    _PYMOO_IMPORT_ERROR = None
except ImportError as e:  # pragma: no cover - 只在未装 pymoo 时触发
    _PYMOO_AVAILABLE = False
    _PYMOO_IMPORT_ERROR = e


# =====================================================================
#  适配器：UAVPathProblem -> pymoo.ElementwiseProblem
# =====================================================================

class _UAVPymooProblem(ElementwiseProblem if _PYMOO_AVAILABLE else object):
    """将 UAVPathProblem 包装为 pymoo 的 ElementwiseProblem。

    - 决策变量维度与边界直接复用 UAVPathProblem.n_var / lb / ub。
    - 目标数量复用 UAVPathProblem.num_objectives。
    - 约束：只有一条聚合 CV（总违约度），pymoo 规则 ``G <= 0`` 可行。
    """

    def __init__(self, uav_problem):
        if not _PYMOO_AVAILABLE:
            raise ImportError(
                "pymoo 未安装，无法使用 pymoo_baselines。请执行: pip install pymoo"
            ) from _PYMOO_IMPORT_ERROR
        self.uav = uav_problem
        super().__init__(
            n_var=uav_problem.n_var,
            n_obj=uav_problem.num_objectives,
            n_ieq_constr=1,
            xl=np.asarray(uav_problem.lb, dtype=float),
            xu=np.asarray(uav_problem.ub, dtype=float),
        )

    def _evaluate(self, x, out, *args, **kwargs):
        objectives, cv = self.uav.evaluate(np.asarray(x, dtype=float))
        out["F"] = np.asarray(objectives, dtype=float)
        # pymoo: G <= 0 feasible. UAVPathProblem: cv >= 0, cv==0 feasible.
        out["G"] = np.array([float(cv)], dtype=float)


class _UAVPymooProblemPenalty(ElementwiseProblem if _PYMOO_AVAILABLE else object):
    """无约束版本: 把 cv 以惩罚形式直接加到所有目标上。

    仅用于 pymoo MOEA/D —— pymoo 0.6.x 的 MOEAD 实现明确不支持 ieq constraints
    (``assert not problem.has_constraints()``)。这里采用标准惩罚做法:
      F_pen_i = F_i + PENALTY * cv   (对每个目标维度加同等惩罚)
    cv==0 时等价原目标; cv>0 时推离 Pareto 前沿。下游 run_config_pymoo 仍会
    基于 UAVPathProblem.evaluate_path 重新算真实 (objectives, cv), 再做
    feasibility-aware 非支配筛选, 因此惩罚常数只影响搜索方向, 不影响最终报告。
    """

    # 惩罚足够大以把不可行解推到 Pareto 最前沿之外；不需要过大以免数值不稳。
    PENALTY = 1e4

    def __init__(self, uav_problem):
        if not _PYMOO_AVAILABLE:
            raise ImportError(
                "pymoo 未安装，无法使用 pymoo_baselines。请执行: pip install pymoo"
            ) from _PYMOO_IMPORT_ERROR
        self.uav = uav_problem
        super().__init__(
            n_var=uav_problem.n_var,
            n_obj=uav_problem.num_objectives,
            n_ieq_constr=0,
            xl=np.asarray(uav_problem.lb, dtype=float),
            xu=np.asarray(uav_problem.ub, dtype=float),
        )

    def _evaluate(self, x, out, *args, **kwargs):
        objectives, cv = self.uav.evaluate(np.asarray(x, dtype=float))
        pen = self.PENALTY * max(float(cv), 0.0)
        out["F"] = np.asarray(objectives, dtype=float) + pen


# =====================================================================
#  通用运行器基类
# =====================================================================

class _PymooRunnerBase:
    """与 legacy NSGA2 / MOEA_2DE 完全同签名的运行器外壳。"""

    algo_name: str = "pymoo"
    # 子类覆盖: 是否改用惩罚式无约束 problem 包装 (仅 MOEAD 需要)
    use_penalty_problem: bool = False

    def __init__(self, problem, pop_size=100, max_gen=200, seed=None, **kwargs):
        if not _PYMOO_AVAILABLE:
            raise ImportError(
                "pymoo 未安装，无法使用 pymoo_baselines。请执行: pip install pymoo"
            ) from _PYMOO_IMPORT_ERROR
        self.problem = problem
        self.pop_size = int(pop_size)
        self.max_gen = int(max_gen)
        self.seed = seed
        self.extra_kwargs = kwargs

        # history 字段保持与 legacy NSGA2 一致，供 main_experiment 汇总（即便
        # 这里只填最终一代也不会破坏调用方，因为 main_experiment 只读最终
        # pareto 结果；history 字段存在即可）。
        self.history = {
            'best_f1': [], 'best_f2': [], 'best_f3': [],
            'feasible_ratio': [],
        }

    # --- 子类必须实现：返回 pymoo.Algorithm 实例 ---
    def _build_algorithm(self):  # pragma: no cover
        raise NotImplementedError

    def run(self, verbose=True):
        uav = self.problem
        if self.use_penalty_problem:
            pymoo_problem = _UAVPymooProblemPenalty(uav)
        else:
            pymoo_problem = _UAVPymooProblem(uav)
        algorithm = self._build_algorithm()

        if verbose:
            print("=" * 60)
            print(f"{self.algo_name} 开始运行 "
                  f"(N={self.pop_size}, gen={self.max_gen}, seed={self.seed})")
            print("=" * 60)

        t0 = time.time()
        res = minimize(
            pymoo_problem,
            algorithm,
            termination=("n_gen", self.max_gen),
            seed=self.seed,
            verbose=False,
            save_history=False,
        )
        total = time.time() - t0

        # 末代种群（已排序，但此处取全部非支配+其它个体用于 HV 兼容）
        if res.pop is not None:
            final_pop = np.asarray(res.pop.get("X"), dtype=float)
            final_F = np.asarray(res.pop.get("F"), dtype=float)
            if self.use_penalty_problem:
                # 惩罚模式下 G 为空; 下游会用 UAVPathProblem.evaluate_path
                # 重新计算 cv, 这里先置 0, 让全部保留进入 CDP NDS。
                final_G = np.zeros(len(final_pop))
            else:
                final_G = np.asarray(res.pop.get("G"), dtype=float).reshape(-1)
        elif res.X is not None:
            # 早期 pymoo 无 pop 暴露时的退化路径
            final_pop = np.atleast_2d(np.asarray(res.X, dtype=float))
            final_F = np.atleast_2d(np.asarray(res.F, dtype=float))
            final_G = np.zeros(len(final_pop))
        else:
            if verbose:
                print(f"{self.algo_name} 未返回任何解。")
            return (np.zeros((0, uav.n_var)),
                    np.zeros((0, uav.num_objectives)))

        # 约束口径还原：cv = max(G, 0)；pymoo 返回的 G 有可能为原始值
        cvs = np.clip(final_G, 0.0, None)
        feasible_mask = cvs <= 1e-9

        if feasible_mask.any():
            pareto_pop = final_pop[feasible_mask]
            pareto_obj = final_F[feasible_mask]
        else:
            k = max(1, len(final_pop) // 2)
            idx = np.argsort(cvs)[:k]
            pareto_pop = final_pop[idx]
            pareto_obj = final_F[idx]

        # 填充 history 最终值，避免调用方读取空列表
        if feasible_mask.any():
            fo = final_F[feasible_mask]
            self.history['best_f1'].append(float(fo[:, 0].min()))
            self.history['best_f2'].append(float(fo[:, 1].min()))
            if fo.shape[1] >= 3:
                self.history['best_f3'].append(float(fo[:, 2].min()))
            self.history['feasible_ratio'].append(
                float(feasible_mask.sum()) / len(final_pop))
        else:
            self.history['best_f1'].append(float('inf'))
            self.history['best_f2'].append(float('inf'))
            if uav.num_objectives >= 3:
                self.history['best_f3'].append(float('inf'))
            self.history['feasible_ratio'].append(0.0)

        if verbose:
            print(f"{self.algo_name} 完成, 耗时: {total:.1f}s, "
                  f"Pareto 解数: {len(pareto_pop)}")
        return pareto_pop, pareto_obj


# =====================================================================
#  具体运行器：NSGA-II / NSGA-III / MOEA/D
# =====================================================================

def _default_operators():
    """与 legacy NSGA2 默认的 SBX(η=20) + PM(η=20) 完全对齐。"""
    return dict(
        sampling=FloatRandomSampling(),
        crossover=SBX(prob=0.9, eta=20),
        mutation=PM(eta=20),
    )


class PymooNSGA2(_PymooRunnerBase):
    """pymoo 版 NSGA-II（可作与自研 NSGA2 的对照检查）。"""
    algo_name = "pymoo-NSGA-II"

    def _build_algorithm(self):
        return _PymooNSGA2(pop_size=self.pop_size, **_default_operators())


class PymooNSGA3(_PymooRunnerBase):
    """pymoo 版 NSGA-III（二区论文主表推荐外部基线之一）。

    参考方向采用 Das-Dennis 均匀划分：
        - M=2 时 n_partitions=self.pop_size-1 (约等于 pop_size 个方向)
        - M=3 时 n_partitions 选为使方向数 ≈ pop_size 的整数
    """
    algo_name = "pymoo-NSGA-III"

    def _build_algorithm(self):
        M = self.problem.num_objectives
        if M == 2:
            n_partitions = max(self.pop_size - 1, 1)
        elif M == 3:
            # C(n+M-1, M-1) ≈ pop_size  ->  近似 sqrt(2*pop_size)
            n_partitions = max(int(round(np.sqrt(2 * self.pop_size))), 4)
        else:
            n_partitions = max(int(round(self.pop_size ** (1.0 / (M - 1)))), 2)
        ref_dirs = get_reference_directions(
            "das-dennis", M, n_partitions=n_partitions)
        # pymoo 的 NSGA3 种群大小由 ref_dirs 数量决定；此处不再强行对齐
        # pop_size，HV 比较仍然公平（per-pair HV 参考点来自并集）。
        return _PymooNSGA3(ref_dirs=ref_dirs, **_default_operators())


class PymooMOEAD(_PymooRunnerBase):
    """pymoo 版 MOEA/D（Tchebycheff 分解，常与 NSGA-II 并列作外部基线）。

    注意: pymoo 0.6.x 的 MOEAD 实现明确断言 ``not problem.has_constraints()``,
    因此本适配器改用 ``_UAVPymooProblemPenalty`` (目标+惩罚) 做搜索引导;
    ``run_config_pymoo`` 再基于 UAVPathProblem.evaluate_path 做一次真实重
    评估与 feasibility-aware 非支配筛选, 与 A/B/E 完全一致。
    """
    algo_name = "pymoo-MOEA/D"
    use_penalty_problem = True

    def _build_algorithm(self):
        M = self.problem.num_objectives
        if M == 2:
            n_partitions = max(self.pop_size - 1, 1)
        else:
            n_partitions = max(int(round(np.sqrt(2 * self.pop_size))), 4)
        ref_dirs = get_reference_directions(
            "das-dennis", M, n_partitions=n_partitions)
        # MOEA/D 不接受 sampling 关键字；仅传交叉/变异。
        return _PymooMOEAD(
            ref_dirs=ref_dirs,
            n_neighbors=min(15, len(ref_dirs)),
            prob_neighbor_mating=0.9,
            crossover=SBX(prob=0.9, eta=20),
            mutation=PM(eta=20),
        )


# =====================================================================
#  诊断
# =====================================================================

def is_available() -> bool:
    """供上层在注册 config 之前做环境探测，避免无 pymoo 时硬崩。"""
    return _PYMOO_AVAILABLE


def import_error() -> Exception | None:
    return _PYMOO_IMPORT_ERROR


__all__ = [
    "PymooNSGA2",
    "PymooNSGA3",
    "PymooMOEAD",
    "is_available",
    "import_error",
]
