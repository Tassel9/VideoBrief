"""
分层规划三路对比实验

配置 A: 纯 MOEA-2DE（基线）
配置 B: MOEA-2DE + RL 分层规划（MOEA 全局航路点 + RL 段平滑）
配置 C: 纯 RL 端到端（仅 RL 从起点飞到终点，无 MOEA）

在 4 个地形场景 × 2/3 目标上分别运行并记录指标
"""
import _path_setup  # noqa: F401
import sys
import os
import time
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context
import numpy as np

import matplotlib
matplotlib.use('Agg')

from config import Config, PaperConfig
from problem.terrain import (
    create_terrain_scenario_1, create_terrain_scenario_2,
    create_terrain_scenario_3, create_terrain_scenario_4,
)
from problem.uav_problem import UAVPathProblem
from algorithms.moea_2de import MOEA2DE
try:
    # 外部 SOTA 基线 (E: NSGA-III, F: MOEA/D) —— 可选依赖 pymoo
    from algorithms.pymoo_baselines import (
        PymooNSGA3, PymooMOEAD, is_available as pymoo_available,
    )
except Exception:  # pragma: no cover
    PymooNSGA3 = None
    PymooMOEAD = None

    def pymoo_available():  # type: ignore
        return False
from rl.environment import UAVSegmentEnv
from rl.lightweight_policy import SegmentPolicy
from rl.train_policy import train_segment_policy, load_segment_policy, train_asac_policy, load_asac_policy
from rl.local_planner import batch_refine, refine_path, batch_refine_v2
from rl.hierarchical_planner import HierarchicalPlanner
from rl.train_planner import load_planner
from utils.metrics import (hypervolume, hypervolume_feasible, build_feasible_ref,
                           spacing, max_turn_angle, min_clearance, path_smoothness_score)
from utils.visualization import (
    plot_terrain_3d,
    plot_pareto_front,
    plot_pareto_front_3d,
    plot_convergence,
    plot_terrain_2d_contour,
    plot_parallel_coordinates,
    plot_pareto_shift,
    plot_coarse_vs_refined,
)


def _dump_refine_log(rs, tag, extra=None):
    """v5 P1-1: 将 per_solution_log 写入 log/ 供后期分析。

    v5.2 P1-NEW-F: 文件名加入 scenario/pair/seed/pid, 便于多 shard 并行时
    按 (场景,对,种子) 追踪, 而非仅靠时间戳碰撞。
    """
    try:
        import json as _json
        _root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        _log_dir = os.path.join(_root, 'log')
        os.makedirs(_log_dir, exist_ok=True)
        _ts = int(time.time() * 1000)
        _safe_tag = str(tag).replace(':', '').replace(' ', '_').replace('/', '_')
        _ex = extra or {}
        _sid = _ex.get('scenario', _ex.get('scenario_id', 'x'))
        _pid_id = _ex.get('pair_id', 'x')
        _seed = _ex.get('seed', 'x')
        _proc = os.getpid()
        _payload = {
            'tag': tag,
            'extra': _ex,
            'per_solution_log': rs.get('per_solution_log', []),
            'summary': {k: rs.get(k) for k in (
                'skipped_feasible', 'attempted_refine', 'rl_success_segs',
                'total_segs', 'n_improved', 'n_forced_accept',
                'gate_clearance_rejected', 'gate_turn_rejected',
                'gate_cv_rejected', 'domination_fail'
            )},
        }
        _fname = (f'refine_{_safe_tag}_s{_sid}_p{_pid_id}_'
                  f'seed{_seed}_pid{_proc}_{_ts}.json')
        _fp = os.path.join(_log_dir, _fname)
        with open(_fp, 'w', encoding='utf-8') as _f:
            _json.dump(_payload, _f, indent=2, default=str)
    except Exception as _e:
        print(f"  [warn] _dump_refine_log failed: {_e}")


SCENARIOS = {
    1: create_terrain_scenario_1,
    2: create_terrain_scenario_2,
    3: create_terrain_scenario_3,
    4: create_terrain_scenario_4,
}


# =====================================================================
# A: 纯 MOEA-2DE
# =====================================================================
def run_config_A(terrain, num_objectives, seed=None, label="A: Pure MOEA",
                 start=None, end=None):
    """配置 A — 纯 MOEA-2DE (论文模式)"""
    if seed is None:
        seed = PaperConfig.SEED
    if start is None:
        start = PaperConfig.START
    if end is None:
        end = PaperConfig.END
    problem = UAVPathProblem(
        terrain=terrain, start=start, end=end,
        num_waypoints=PaperConfig.RUGGED_WAYPOINTS,
        z_min=PaperConfig.Z_MIN, z_max=PaperConfig.Z_MAX,
        num_objectives=num_objectives,
        n_trajectory=PaperConfig.RUGGED_TRAJECTORY,
        paper_mode=True,
    )
    algo = MOEA2DE(
        problem=problem, pop_size=PaperConfig.POP_SIZE,
        max_gen=PaperConfig.MAX_GEN,
        seed=seed,
        paper_mode=True,
        SD=PaperConfig.SD,
        eta_c=PaperConfig.ETA_C,
        eta_m=PaperConfig.ETA_M,
    )
    t0 = time.time()
    pareto_pop, pareto_obj = algo.run(verbose=True)
    elapsed = time.time() - t0

    # v5.2 P0-NEW-A: 统一走 _finalize_front (含 exact-dedup), 与 B/B2 口径对齐
    # 防止 MOEA 基因型副本占据重复前沿点, 污染 n_feasible 和 SP
    paths = [problem.get_trajectory(problem.decode(pareto_pop[i]))
             for i in range(len(pareto_pop))]
    sel_paths, sel_obj, sel_cv, _all_obj, _all_cv, nd_idx = _finalize_front(
        paths, problem, PaperConfig.EVAL_RESAMPLE_N)
    n_flipped = int((_all_cv > 0).sum())
    if n_flipped > 0:
        print(f"  [{label}] 重评估翻转: {n_flipped}/{len(_all_cv)} 条解从可行变不可行")
    # pareto_pop 只包含前沿对应的基因 (索引为 nd_idx 在 paths 中的位置)
    sel_pareto_pop = pareto_pop[nd_idx] if len(nd_idx) > 0 else np.zeros((0, problem.n_var))
    moea_obj = pareto_obj[nd_idx] if len(nd_idx) > 0 else np.zeros((0, num_objectives))

    result = _pack_result(label, sel_pareto_pop, sel_obj, algo.history,
                          elapsed, num_objectives, problem, terrain, sel_paths,
                          selected_cv=sel_cv)
    result['moea_obj'] = moea_obj
    result['seed'] = seed  # v5.1 P0-1: 供 B2 复用时 _reseed
    return result


# =====================================================================
# E / F: 外部 SOTA 基线 (pymoo)
# =====================================================================
def run_config_pymoo(terrain, num_objectives, algo_cls, seed=None,
                     label="E: pymoo-NSGA-III", start=None, end=None):
    """外部 SOTA 基线通用入口 (NSGA-III / MOEA/D)。

    与 ``run_config_A`` 结构一致：
      - 同一 UAVPathProblem (paper_mode=True, 同 waypoints/轨迹点数/边界)
      - 同一 B-spline + evaluate_path 统一重评估
      - 同一 feasibility-aware 非支配筛选与 _pack_result 打包
    保证 HV / SP / signed-rank 的口径与 A/B/B1/B2/D 完全对齐。
    """
    if algo_cls is None:
        raise RuntimeError(
            "pymoo 不可用; 请先 `pip install pymoo` 或关闭 --sota 选项。"
        )
    if seed is None:
        seed = PaperConfig.SEED
    if start is None:
        start = PaperConfig.START
    if end is None:
        end = PaperConfig.END
    problem = UAVPathProblem(
        terrain=terrain, start=start, end=end,
        num_waypoints=PaperConfig.RUGGED_WAYPOINTS,
        z_min=PaperConfig.Z_MIN, z_max=PaperConfig.Z_MAX,
        num_objectives=num_objectives,
        n_trajectory=PaperConfig.RUGGED_TRAJECTORY,
        paper_mode=True,
    )
    algo = algo_cls(
        problem=problem,
        pop_size=PaperConfig.POP_SIZE,
        max_gen=PaperConfig.MAX_GEN,
        seed=seed,
    )
    t0 = time.time()
    pareto_pop, pareto_obj = algo.run(verbose=True)
    elapsed = time.time() - t0

    if len(pareto_pop) == 0:
        # 极端退化：pymoo 整代无解，直接返回空 _pack_result
        empty_paths = []
        return _pack_result(label, np.zeros((0, problem.n_var)),
                            np.zeros((0, num_objectives)), algo.history,
                            elapsed, num_objectives, problem, terrain,
                            empty_paths, selected_cv=np.zeros((0,)))

    from utils.moo_utils import fast_non_dominated_sort_with_constraints
    paths = [problem.get_trajectory(problem.decode(pareto_pop[i]))
             for i in range(len(pareto_pop))]
    # v5.2 P0-NEW-A: 统一走 _finalize_front, 与 A/B/B1/B2 口径对齐
    sel_paths, sel_obj, sel_cv, _all_obj, _all_cv, nd_idx = _finalize_front(
        paths, problem, PaperConfig.EVAL_RESAMPLE_N)
    n_flipped = int((_all_cv > 0).sum())
    if n_flipped > 0:
        print(f"  [{label}] 重评估翻转: "
              f"{n_flipped}/{len(_all_cv)} 条解从可行变不可行")
    sel_pareto_pop = pareto_pop[nd_idx] if len(nd_idx) > 0 else np.zeros((0, problem.n_var))
    pymoo_raw_obj = pareto_obj[nd_idx] if len(nd_idx) > 0 else np.zeros((0, num_objectives))

    result = _pack_result(label, sel_pareto_pop, sel_obj, algo.history,
                          elapsed, num_objectives, problem, terrain, sel_paths,
                          selected_cv=sel_cv)
    result['moea_obj'] = pymoo_raw_obj
    return result


# =====================================================================
# B: MOEA + RL 分层规划
# =====================================================================
def run_config_B(terrain, num_objectives, policy, seed=None, label="B: MOEA+RL Hierarchical",
                 planner_actor=None, start=None, end=None,
                 scenario_id=None, pair_id=None):
    """配置 B — MOEA 全局(RL增强初始化) + RL 段平滑
    与 A 使用相同的 MOEA 内核 (paper_mode=True) 和问题定义，
    唯一差异: RL 增强初始化 + RL 段细化后处理。
    当 planner_actor 不为 None 时使用 v2 (WaypointPlannerEnv + ASACActor)。
    """
    if seed is None:
        seed = PaperConfig.SEED
    if start is None:
        start = PaperConfig.START
    if end is None:
        end = PaperConfig.END
    problem = UAVPathProblem(
        terrain=terrain, start=start, end=end,
        num_waypoints=PaperConfig.RUGGED_WAYPOINTS,
        z_min=PaperConfig.Z_MIN, z_max=PaperConfig.Z_MAX,
        num_objectives=num_objectives,
        n_trajectory=PaperConfig.RUGGED_TRAJECTORY,
        paper_mode=True,
    )
    algo = MOEA2DE(
        problem=problem, pop_size=PaperConfig.POP_SIZE,
        max_gen=PaperConfig.MAX_GEN,
        seed=seed,
        paper_mode=True,
        SD=PaperConfig.SD,
        eta_c=PaperConfig.ETA_C,
        eta_m=PaperConfig.ETA_M,
        rl_policy=policy, rl_terrain=terrain, rl_init_ratio=0.15,
        rl_step_size=Config.RL_STEP_SIZE,
        rl_max_steps=Config.RL_MAX_STEPS,
        rl_max_turn_angle=Config.MAX_TURN_ANGLE,
        rl_planner_actor=planner_actor,
    )
    t0 = time.time()
    pareto_pop, pareto_obj = algo.run(verbose=True)
    moea_time = time.time() - t0

    # RL 段细化
    print(f"  [B] RL 段细化 Pareto 前沿 ({len(pareto_pop)} 条路径) ...")
    t1 = time.time()
    if planner_actor is not None:
        refined_paths, refined_obj, coarse_paths, seg_infos, origins, refine_stats = batch_refine_v2(
            pareto_pop, pareto_obj, problem, terrain, planner_actor,
            n_resample=PaperConfig.EVAL_RESAMPLE_N,
            refine_feasible=True,
        )
    else:
        refined_paths, refined_obj, coarse_paths, seg_infos, origins, refine_stats = batch_refine(
            pareto_pop, pareto_obj, problem, terrain, policy,
            step_size=Config.RL_STEP_SIZE,
            max_steps=Config.RL_MAX_STEPS,
            max_turn_angle=Config.MAX_TURN_ANGLE,
            n_resample=PaperConfig.EVAL_RESAMPLE_N,
            refine_feasible=True,
        )
    rl_time = time.time() - t1
    elapsed = moea_time + rl_time

    # 统计 RL 成功率
    rs = refine_stats
    refine_tag = 'v2' if planner_actor is not None else 'v1'
    print(f"  [B] RL 细化完成 ({refine_tag}): 跳过 {rs['skipped_feasible']} 条可行解, "
          f"尝试 {rs['attempted_refine']} 条, "
          f"段成功 {rs['rl_success_segs']}/{rs['total_segs']}, RL 耗时 {rl_time:.1f}s")
    print(f"  [B] 卡口分布: gate_clear={rs.get('gate_clearance_rejected', 0)} "
          f"gate_turn={rs.get('gate_turn_rejected', 0)} "
          f"gate_cv={rs.get('gate_cv_rejected', 0)} "
          f"cdp_fail={rs.get('domination_fail', 0)} "
          f"cdp_pass={rs['n_improved']} "
          f"eps_pass={rs.get('n_forced_accept', 0)}")
    _dump_refine_log(rs, tag=label, extra={
        'num_obj': num_objectives, 'refine_tag': refine_tag,
        'scenario': scenario_id, 'pair_id': pair_id, 'seed': seed,
    })

    # Step 5 (fixed): batch_refine 返回的 refined_paths 实际是 winner-set
    # (每条解逐个 CDP 比较后保留的胜者, 其中未改进的仍是 coarse path 本身)。
    # 只需对该 winner-set 再做一次全局 CDP NDS, 避免把 coarse path 重复送入。
    candidates = list(refined_paths)
    sel_paths, sel_obj, sel_cv, _all_obj, _all_cv, nd_idx = _finalize_front(
        candidates, problem, PaperConfig.EVAL_RESAMPLE_N)

    # 元数据重对齐 (按 nd_idx 过滤到前沿规模, 保证索引一致)
    sel_coarse_paths = [coarse_paths[i] for i in nd_idx]
    sel_refined_paths = [refined_paths[i] for i in nd_idx]
    sel_seg_infos = [seg_infos[i] for i in nd_idx]
    sel_origins = [origins[i] for i in nd_idx]

    result = _pack_result(label, None, sel_obj, algo.history,
                          elapsed, num_objectives, problem, terrain, sel_paths,
                          selected_cv=sel_cv)
    result['coarse_obj'] = pareto_obj
    result['coarse_paths'] = sel_coarse_paths
    result['refined_paths'] = sel_refined_paths
    result['segment_infos'] = sel_seg_infos
    result['selected_origins'] = sel_origins
    # 诊断用: 重筛前的原始 N 条对齐数组
    result['_pre_front_coarse_paths'] = coarse_paths
    result['_pre_front_refined_paths'] = refined_paths
    result['_pre_front_origins'] = origins
    result['rl_success_rate'] = rs['rl_success_segs'] / rs['total_segs'] if rs['total_segs'] > 0 else 0
    result['refine_stats'] = refine_stats
    result['moea_time'] = moea_time
    result['rl_time'] = rl_time
    return result


# =====================================================================
# C: 纯 RL 端到端
# =====================================================================
def run_config_C(terrain, num_objectives, policy, label="C: Pure RL E2E",
                 start=None, end=None):
    """配置 C — 纯 RL 端到端，不经过 MOEA。
    用 RL 段策略逐段走完全程，生成 POP_SIZE 条路径（不同噪声），筛选非支配解。
    使用 paper_mode=True 保证 f2 定义与 A/B 一致。
    """
    if start is None:
        start = PaperConfig.START
    if end is None:
        end = PaperConfig.END
    problem = UAVPathProblem(
        terrain=terrain, start=start, end=end,
        num_waypoints=PaperConfig.RUGGED_WAYPOINTS,
        z_min=PaperConfig.Z_MIN, z_max=PaperConfig.Z_MAX,
        num_objectives=num_objectives,
        paper_mode=True,
    )
    N = PaperConfig.POP_SIZE
    coarse_waypoints = _generate_coarse_waypoints(problem)

    t0 = time.time()
    all_paths = []
    all_objs = []
    all_cvs = []

    for i in range(N):
        noise = 0.05 + 0.4 * (i / N)  # 不同噪声产生多样路径
        path = _rl_end_to_end(terrain, policy, coarse_waypoints, noise)
        obj, cv = problem.evaluate_path(path)
        all_paths.append(path)
        all_objs.append(obj)
        all_cvs.append(cv)

    elapsed = time.time() - t0
    all_objs = np.array(all_objs)
    all_cvs = np.array(all_cvs)

    # 约束感知非支配排序（CDP：可行 > 不可行，同类比目标/cv）
    from utils.moo_utils import fast_non_dominated_sort_with_constraints
    fronts, _rank = fast_non_dominated_sort_with_constraints(all_objs, all_cvs)
    nd_idx = np.array(fronts[0])
    pareto_obj = all_objs[nd_idx]
    pareto_cv = all_cvs[nd_idx]
    pareto_paths = [all_paths[i] for i in nd_idx]
    n_feasible = int((all_cvs <= 0).sum())

    # 伪 population（C 无真正种群，用 0 填充）
    pareto_pop = np.zeros((len(pareto_obj), problem.n_var))
    history = {'objectives': [], 'discrepancy': [], 'strategy': [],
               'best_f1': [], 'best_f2': [], 'best_f3': [], 'feasible_ratio': []}

    print(f"  [{label}] 生成 {N} 条路径, 可行 {n_feasible}, "
          f"非支配 {len(pareto_obj)}, 耗时 {elapsed:.1f}s")

    return _pack_result(label, pareto_pop, pareto_obj, history,
                        elapsed, num_objectives, problem, terrain, pareto_paths,
                        selected_cv=pareto_cv)


# =====================================================================
# D: LH-RL (Lightweight Hierarchical RL — Waypoint Planner)
# =====================================================================
def run_config_D(terrain, num_objectives, planner_actor, navigator_policy=None,
                 label="D: LH-RL Waypoint", start=None, end=None):
    """配置 D — 纯分层 RL: Waypoint Planner 生成多路径, 约束感知 NDS。
    不经过 MOEA, 纯 RL 方案。与 Config C 相同的评估流程 (CDP)。
    """
    if start is None:
        start = PaperConfig.START
    if end is None:
        end = PaperConfig.END
    problem = UAVPathProblem(
        terrain=terrain, start=start, end=end,
        num_waypoints=PaperConfig.RUGGED_WAYPOINTS,
        z_min=PaperConfig.Z_MIN, z_max=PaperConfig.Z_MAX,
        num_objectives=num_objectives,
        paper_mode=True,
    )
    N = PaperConfig.POP_SIZE

    hp = HierarchicalPlanner(terrain, actor=planner_actor)

    t0 = time.time()
    noise_stds = np.linspace(0.0, 0.35, N)
    all_paths = []
    all_objs = []
    all_cvs = []

    for ns in noise_stds:
        path = hp.plan_single(noise_std=float(ns), start=start, end=end)
        if path is None:
            continue
        obj, cv = problem.evaluate_path(path, n_resample=PaperConfig.EVAL_RESAMPLE_N)
        all_paths.append(path)
        all_objs.append(obj)
        all_cvs.append(cv)

    elapsed = time.time() - t0

    if len(all_paths) == 0:
        print(f"  [{label}] 未生成有效路径!")
        pareto_obj = np.empty((0, num_objectives))
        pareto_cv = np.empty((0,))
        pareto_pop = np.zeros((0, problem.n_var))
        paths = []
    else:
        # v5.2 P0-NEW-A: 统一走 _finalize_front (含 exact-dedup)
        sel_paths, sel_obj, sel_cv, all_obj_arr, all_cv_arr, _nd_idx = _finalize_front(
            all_paths, problem, PaperConfig.EVAL_RESAMPLE_N)
        pareto_obj = sel_obj
        pareto_cv = sel_cv
        paths = sel_paths
        pareto_pop = np.zeros((len(pareto_obj), problem.n_var))
        n_feasible_all = int((all_cv_arr <= 0).sum())
        print(f"  [{label}] 候选 {len(all_paths)}/{N} 条到达, "
              f"可行 {n_feasible_all}, 非支配 {len(pareto_obj)}, 耗时 {elapsed:.1f}s")

    history = {'objectives': [], 'discrepancy': [], 'strategy': [],
               'best_f1': [], 'best_f2': [], 'best_f3': [], 'feasible_ratio': []}

    return _pack_result(label, pareto_pop, pareto_obj, history,
                        elapsed, num_objectives, problem, terrain, paths,
                        selected_cv=pareto_cv)


def prepare_planner(terrain=None):
    """加载或训练 Waypoint Planner Actor (LH-RL D 配置用)。"""
    from config import PlannerConfig
    model_path = os.path.join(PlannerConfig.MODEL_DIR, 'planner_actor.pth')
    if os.path.exists(model_path):
        print(f"  [Planner] 加载已有模型: {model_path}")
        return load_planner(model_path)
    else:
        print(f"  [Planner] 模型不存在, 训练中...")
        from rl.train_planner import train_planner
        terrains = {sid: SCENARIOS[sid]() for sid in SCENARIOS}
        actor = train_planner(terrains, verbose=True)
        return actor


# =====================================================================
# 消融实验: B1 = RL 初始化 only, B2 = RL 段细化 only
# =====================================================================
def run_config_B1(terrain, num_objectives, policy, seed=None, label="B1: MOEA+RL Init Only",
                  planner_actor=None, start=None, end=None):
    """消融: MOEA 用 RL 增强初始化，但不做 RL 段细化。"""
    if seed is None:
        seed = PaperConfig.SEED
    if start is None:
        start = PaperConfig.START
    if end is None:
        end = PaperConfig.END
    problem = UAVPathProblem(
        terrain=terrain, start=start, end=end,
        num_waypoints=PaperConfig.RUGGED_WAYPOINTS,
        z_min=PaperConfig.Z_MIN, z_max=PaperConfig.Z_MAX,
        num_objectives=num_objectives,
        n_trajectory=PaperConfig.RUGGED_TRAJECTORY,
        paper_mode=True,
    )
    algo = MOEA2DE(
        problem=problem, pop_size=PaperConfig.POP_SIZE,
        max_gen=PaperConfig.MAX_GEN,
        seed=seed,
        paper_mode=True,
        SD=PaperConfig.SD,
        eta_c=PaperConfig.ETA_C,
        eta_m=PaperConfig.ETA_M,
        rl_policy=policy, rl_terrain=terrain, rl_init_ratio=0.15,
        rl_step_size=Config.RL_STEP_SIZE,
        rl_max_steps=Config.RL_MAX_STEPS,
        rl_max_turn_angle=Config.MAX_TURN_ANGLE,
        rl_planner_actor=planner_actor,
    )
    t0 = time.time()
    pareto_pop, pareto_obj = algo.run(verbose=True)
    elapsed = time.time() - t0

    # v5.2 P0-NEW-A: 统一走 _finalize_front, 与 A/B/B2 口径对齐
    paths = [problem.get_trajectory(problem.decode(pareto_pop[i]))
             for i in range(len(pareto_pop))]
    sel_paths, sel_obj, sel_cv, _all_obj, _all_cv, nd_idx = _finalize_front(
        paths, problem, PaperConfig.EVAL_RESAMPLE_N)
    n_flipped = int((_all_cv > 0).sum())
    if n_flipped > 0:
        print(f"  [{label}] 重评估翻转: {n_flipped}/{len(_all_cv)} 条解从可行变不可行")
    sel_pareto_pop = pareto_pop[nd_idx] if len(nd_idx) > 0 else np.zeros((0, problem.n_var))
    moea_obj = pareto_obj[nd_idx] if len(nd_idx) > 0 else np.zeros((0, num_objectives))

    result = _pack_result(label, sel_pareto_pop, sel_obj, algo.history,
                          elapsed, num_objectives, problem, terrain, sel_paths,
                          selected_cv=sel_cv)
    result['moea_obj'] = moea_obj
    return result


def run_config_B2(terrain, num_objectives, policy, result_A, label="B2: MOEA+RL Refine Only",
                  planner_actor=None, start=None, end=None,
                  scenario_id=None, pair_id=None):
    """消融: 纯随机初始化 MOEA (复用 A 的 Pareto 解) + RL 段细化后处理。"""
    problem = result_A['problem']

    t0 = time.time()
    if planner_actor is not None:
        refined_paths, refined_obj, coarse_paths, seg_infos, origins, refine_stats = batch_refine_v2(
            result_A['pareto_pop'], result_A['pareto_obj'], problem, terrain, planner_actor,
            n_resample=PaperConfig.EVAL_RESAMPLE_N,
            refine_feasible=True,
        )
    else:
        refined_paths, refined_obj, coarse_paths, seg_infos, origins, refine_stats = batch_refine(
            result_A['pareto_pop'], result_A['pareto_obj'], problem, terrain, policy,
            step_size=Config.RL_STEP_SIZE,
            max_steps=Config.RL_MAX_STEPS,
            max_turn_angle=Config.MAX_TURN_ANGLE,
            n_resample=PaperConfig.EVAL_RESAMPLE_N,
            refine_feasible=True,
        )
    elapsed = time.time() - t0

    rs = refine_stats
    refine_tag = 'v2' if planner_actor is not None else 'v1'
    print(f"  [B2] RL 细化 ({refine_tag}): 跳过 {rs['skipped_feasible']} 条可行解, "
          f"尝试 {rs['attempted_refine']} 条, "
          f"段成功 {rs['rl_success_segs']}/{rs['total_segs']}, 耗时 {elapsed:.1f}s")
    print(f"  [B2] 卡口分布: gate_clear={rs.get('gate_clearance_rejected', 0)} "
          f"gate_turn={rs.get('gate_turn_rejected', 0)} "
          f"gate_cv={rs.get('gate_cv_rejected', 0)} "
          f"cdp_fail={rs.get('domination_fail', 0)} "
          f"cdp_pass={rs['n_improved']} "
          f"eps_pass={rs.get('n_forced_accept', 0)}")
    _dump_refine_log(rs, tag=label, extra={
        'num_obj': num_objectives, 'refine_tag': refine_tag,
        'scenario': scenario_id, 'pair_id': pair_id,
        'seed': result_A.get('seed'),
    })

    # Step 5 (fixed): 见 run_config_B 同注释
    candidates = list(refined_paths)
    sel_paths, sel_obj, sel_cv, _all_obj, _all_cv, nd_idx = _finalize_front(
        candidates, problem, PaperConfig.EVAL_RESAMPLE_N)

    sel_coarse_paths = [coarse_paths[i] for i in nd_idx]
    sel_refined_paths = [refined_paths[i] for i in nd_idx]
    sel_seg_infos = [seg_infos[i] for i in nd_idx]
    sel_origins = [origins[i] for i in nd_idx]

    # v5 P1-3: B2 应累计 A 的 MOEA 时间 (不是只统计 refine 时间)
    total_elapsed = elapsed + result_A.get('time', 0.0)
    result = _pack_result(label, None, sel_obj,
                          result_A['history'], total_elapsed, num_objectives,
                          problem, terrain, sel_paths, selected_cv=sel_cv)
    result['coarse_obj'] = result_A['pareto_obj']
    result['coarse_paths'] = sel_coarse_paths
    result['refined_paths'] = sel_refined_paths
    result['segment_infos'] = sel_seg_infos
    result['selected_origins'] = sel_origins
    result['_pre_front_coarse_paths'] = coarse_paths
    result['_pre_front_refined_paths'] = refined_paths
    result['_pre_front_origins'] = origins
    result['refine_stats'] = refine_stats
    return result


def _generate_coarse_waypoints(problem):
    """生成线性插值的粗航路点（给纯 RL 端到端用）"""
    path = np.zeros((problem.D + 2, 3))
    path[0] = problem.start
    path[-1] = problem.end
    for i in range(problem.D):
        t = (i + 1) / (problem.D + 1)
        path[i + 1] = problem.start * (1 - t) + problem.end * t
    return path


def _rl_end_to_end(terrain, policy, waypoints, noise_std=0.1):
    """用 RL 段策略逐段走完全程"""
    env = UAVSegmentEnv(terrain, step_size=Config.RL_STEP_SIZE,
                        max_steps=Config.RL_MAX_STEPS,
                        max_turn_angle=Config.MAX_TURN_ANGLE)
    full_path = [waypoints[0].copy()]
    for seg_idx in range(len(waypoints) - 1):
        state = env.reset(waypoints[seg_idx], waypoints[seg_idx + 1])
        done = False
        while not done:
            action = policy.get_action(state, noise_std=noise_std)
            state, _, done, _ = env.step(action)
        for pt in env.get_sub_path():
            full_path.append(pt)
    full_path.append(waypoints[-1].copy())
    return np.array(full_path)


def _non_dominated_filter(objs):
    """简易非支配排序，返回非支配解的索引"""
    N = len(objs)
    is_dominated = np.zeros(N, dtype=bool)
    for i in range(N):
        for j in range(N):
            if i == j:
                continue
            if np.all(objs[j] <= objs[i]) and np.any(objs[j] < objs[i]):
                is_dominated[i] = True
                break
    return np.where(~is_dominated)[0]


# =====================================================================
# 工具函数
# =====================================================================
def _finalize_front(paths, problem, n_resample):
    """对候选路径集做统一评估 + 约束感知非支配筛选, 返回最终前沿 (Step 5)。

    Returns: (sel_paths, sel_obj, sel_cv, all_obj, all_cv, nd_idx)
        sel_*: CDP 非支配前沿 (fronts[0])
        all_*: 输入候选 *去重后* 的评估结果 (供诊断/coarse_obj 保留)
        nd_idx: 前沿在 *去重后输入候选* 中的索引 list (供元数据对齐)

    NOTE: 对 paths 做 exact-dedup (相同 waypoints 视为同一候选, 保留首次出现),
    避免 NSGA-II 种群中同基因型副本在前沿中出现重复点污染 SP / n_feasible。
    """
    from utils.moo_utils import fast_non_dominated_sort_with_constraints
    if len(paths) == 0:
        M = problem.num_objectives
        empty_obj = np.empty((0, M))
        empty_cv = np.empty((0,))
        return [], empty_obj, empty_cv, empty_obj, empty_cv, []

    # exact-dedup: 保留去重后路径及其在原 paths 中的首次索引
    unique_paths = []
    unique_src_idx = []  # 去重后第 k 条路径在原 paths 中的首次索引
    seen_keys = []
    for i, p in enumerate(paths):
        arr = np.asarray(p)
        dup = False
        for k, prev in enumerate(seen_keys):
            if prev.shape == arr.shape and np.allclose(prev, arr, atol=1e-9):
                dup = True
                break
        if not dup:
            seen_keys.append(arr)
            unique_paths.append(p)
            unique_src_idx.append(i)

    all_obj = np.zeros((len(unique_paths), problem.num_objectives))
    all_cv = np.zeros(len(unique_paths))
    for i, p in enumerate(unique_paths):
        o, c = problem.evaluate_path(p, n_resample=n_resample)
        all_obj[i] = o
        all_cv[i] = c
    fronts, _rank = fast_non_dominated_sort_with_constraints(all_obj, all_cv)
    uniq_nd_idx = list(fronts[0])
    sel_paths = [unique_paths[i] for i in uniq_nd_idx]
    sel_obj = all_obj[uniq_nd_idx]
    sel_cv = all_cv[uniq_nd_idx]
    # 把前沿索引映射回原 paths 索引 (用于元数据对齐)
    nd_idx = [unique_src_idx[i] for i in uniq_nd_idx]
    return sel_paths, sel_obj, sel_cv, all_obj, all_cv, nd_idx


def _pack_result(label, pareto_pop, selected_obj, history, elapsed,
                 num_objectives, problem, terrain, selected_paths,
                 selected_cv=None):
    """打包结果字典 (feasibility-aware schema, Step 4)。

    主字段 (新):
      selected_obj, selected_cv, selected_paths, n_total, n_feasible,
      hv_feasible, sp_feasible,
      median_terrain_clearance, median_turn_angle, median_smoothness

    向后兼容别名 (旧名 = 新值, 语义已切到 feasibility-aware):
      pareto_obj → selected_obj
      paths → selected_paths
      hv → hv_feasible (preliminary, 最终由 pair-level ref 重算)
      sp → sp_feasible
      n_solutions → n_total
      median_clearance → median_terrain_clearance

    HV 为 preliminary (自 feasible 子集构造 ref); 最终统一 ref 在
    run_scenario 的 pair-level 循环中重算。
    """
    if pareto_pop is None:
        pareto_pop = np.zeros((len(selected_obj), problem.n_var))
    if selected_cv is None:
        # 回退: 从路径重评估 cv (仅旧调用点残留时走这条; 新路径显式传 cv)
        selected_cv = np.zeros(len(selected_obj))
        for i, p in enumerate(selected_paths):
            _o, c = problem.evaluate_path(p, n_resample=PaperConfig.EVAL_RESAMPLE_N)
            selected_cv[i] = c
    selected_cv = np.asarray(selected_cv, dtype=float)

    n_total = len(selected_obj)
    n_feasible = int((selected_cv <= 0).sum())

    # Preliminary HV (feasibility-aware) — 最终 ref 在 run_scenario 重算
    ref_prelim = build_feasible_ref(selected_obj, selected_cv)
    hv_feas = hypervolume_feasible(selected_obj, selected_cv, ref_prelim) if ref_prelim is not None else 0.0

    # SP: 仅对可行子集
    if n_feasible > 0:
        sp_feas = spacing(selected_obj[selected_cv <= 0])
    else:
        sp_feas = 0.0

    # 路径质量指标 (中位数): 仍对全选定集计算, 便于诊断
    turn_angles = [max_turn_angle(p) for p in selected_paths]
    clearances = [min_clearance(p, terrain) for p in selected_paths]
    smoothness = [path_smoothness_score(p) for p in selected_paths]

    median_turn = float(np.median(turn_angles)) if turn_angles else 0.0
    median_tc = float(np.median(clearances)) if clearances else 0.0
    median_sm = float(np.median(smoothness)) if smoothness else 0.0

    result = {
        'label': label,
        'pareto_pop': pareto_pop,
        # 新 schema
        'selected_obj': selected_obj,
        'selected_cv': selected_cv,
        'selected_paths': selected_paths,
        'n_total': n_total,
        'n_feasible': n_feasible,
        'feasible_ratio': (n_feasible / n_total) if n_total > 0 else 0.0,
        'hv_feasible': hv_feas,
        'sp_feasible': sp_feas,
        'median_terrain_clearance': median_tc,
        'median_turn_angle': median_turn,
        'median_smoothness': median_sm,
        # 向后兼容别名
        'pareto_obj': selected_obj,
        'paths': selected_paths,
        'hv': hv_feas,
        'sp': sp_feas,
        'n_solutions': n_total,
        'median_clearance': median_tc,
        # 保留元数据
        'history': history,
        'time': elapsed,
        'num_objectives': num_objectives,
        'problem': problem,
    }
    print(f"\n  [{label}] HV_feas(prelim)={hv_feas:.4f}, SP_feas={sp_feas:.4f}, "
          f"n_feas/n_tot={n_feasible}/{n_total}, 耗时={elapsed:.1f}s, "
          f"中位转角={median_turn:.1f}°, 中位地形净空={median_tc:.1f}")
    return result


def prepare_segment_policy(terrain, scenario_id):
    """训练或加载段级 RL 策略（优先 ASAC，回退 REINFORCE）。
    v1 策略仅 Config C (纯 RL 端到端) 需要; v2 管线已由 planner_actor 接管。
    加载失败时返回 None（asac_actor_sN.pth 可能是 37D planner 权重, 与 10D SegmentPolicy 不兼容）。
    """
    model_dir = Config.RL_MODEL_DIR
    asac_path = os.path.join(model_dir, f"asac_actor_s{scenario_id}.pth")
    reinforce_path = os.path.join(model_dir, f"segment_policy_s{scenario_id}.pth")

    try:
        if os.path.exists(asac_path):
            print(f"  [RL] 加载已有 ASAC 策略: {asac_path}")
            policy = load_asac_policy(asac_path, state_dim=Config.RL_STATE_DIM)
        elif os.path.exists(reinforce_path):
            print(f"  [RL] 加载已有 REINFORCE 策略: {reinforce_path}")
            policy = load_segment_policy(reinforce_path, state_dim=Config.RL_STATE_DIM)
        else:
            print(f"  [RL] 无可用 v1 策略模型 (场景{scenario_id}), 跳过 Config C")
            return None
        return policy
    except Exception as e:
        print(f"  [RL] v1 策略加载失败 ({e.__class__.__name__}), 跳过 Config C")
        return None


SEEDS = [42, 123, 456, 789, 1024]


def run_scenario_single_seed(scenario_id, num_objectives, terrain, policy,
                              seed, include_ablation=False, planner_actor=None,
                              start=None, end=None, enable_c=False, enable_d=True,
                              enable_sota=False, pair_id=None):
    """单 seed 单场景运行 A/B/D (+ 可选消融 B1/B2, 可选 C, 可选外部 SOTA E/F)。

    Parameters
    ----------
    start, end : tuple or None
        如为 None 则回退到 PaperConfig.START/END (各 run_config 内部处理)。
    enable_c : bool
        默认 False (论文主实验已 retire Config C)。仅在 reproducibility 检查
        或旧实验对拍时置 True。
    enable_sota : bool
        是否跑外部 SOTA 基线 E (pymoo-NSGA-III) 与 F (pymoo-MOEA/D)。
        默认 False 以保证向后兼容; 要启用需先 `pip install pymoo`。
    """
    results = {}

    results['A'] = run_config_A(terrain, num_objectives, seed=seed,
                                start=start, end=end)

    # B/B1/B2: v2 管线只需 planner_actor; policy 仅作 fallback (v1)
    if planner_actor is not None or policy is not None:
        results['B'] = run_config_B(terrain, num_objectives, policy, seed=seed,
                                      planner_actor=planner_actor,
                                      start=start, end=end,
                                      scenario_id=scenario_id, pair_id=pair_id)

        if include_ablation:
            results['B1'] = run_config_B1(terrain, num_objectives, policy, seed=seed,
                                          planner_actor=planner_actor,
                                          start=start, end=end)
            results['B2'] = run_config_B2(terrain, num_objectives, policy, results['A'],
                                          planner_actor=planner_actor,
                                          start=start, end=end,
                                          scenario_id=scenario_id, pair_id=pair_id)

    # C: 纯 RL 端到端 (需要 v1 段策略); 默认关闭
    if enable_c and policy is not None:
        results['C'] = run_config_C(terrain, num_objectives, policy,
                                    start=start, end=end)

    # D: 纯分层 RL (Waypoint Planner) — 附录级基线
    if enable_d and planner_actor is not None:
        results['D'] = run_config_D(
            terrain, num_objectives, planner_actor,
            navigator_policy=policy,
            start=start, end=end)

    # E / F: 外部 SOTA 基线 (pymoo) — 主表强对比
    if enable_sota:
        if not pymoo_available():
            print("  [SOTA] pymoo 不可用, 跳过 E / F; "
                  "请先 `pip install pymoo` 再启用 --sota.")
        else:
            results['E'] = run_config_pymoo(
                terrain, num_objectives, PymooNSGA3, seed=seed,
                label="E: pymoo-NSGA-III", start=start, end=end)
            results['F'] = run_config_pymoo(
                terrain, num_objectives, PymooMOEAD, seed=seed,
                label="F: pymoo-MOEA/D", start=start, end=end)

    # 统一 HV 参考点 (feasibility-aware)
    all_objs_list = [r['selected_obj'] for r in results.values() if len(r['selected_obj']) > 0]
    all_cvs_list = [r['selected_cv'] for r in results.values() if len(r['selected_obj']) > 0]
    if all_objs_list:
        all_objs = np.vstack(all_objs_list)
        all_cvs = np.concatenate(all_cvs_list)
        unified_ref = build_feasible_ref(all_objs, all_cvs)
    else:
        unified_ref = None
    for key, r in results.items():
        hv_val = hypervolume_feasible(r['selected_obj'], r['selected_cv'], unified_ref) \
            if unified_ref is not None and len(r['selected_obj']) > 0 else 0.0
        r['hv_feasible'] = hv_val
        r['hv'] = hv_val  # 向后兼容别名

    return results


def _run_scenario_single_seed_worker(args):
    """Windows spawn-safe worker for per-pair seed parallelism."""
    import torch

    (scenario_id, num_objectives, seed, include_ablation,
     start_t, end_t, enable_sota, pair_id) = args

    terrain = SCENARIOS[scenario_id]()
    policy = prepare_segment_policy(terrain, scenario_id) if Config.RL_ENABLED else None
    planner_actor = prepare_planner()

    np.random.seed(seed)
    torch.manual_seed(seed)

    return run_scenario_single_seed(
        scenario_id, num_objectives, terrain, policy, seed,
        include_ablation=include_ablation,
        planner_actor=planner_actor,
        start=start_t, end=end_t,
        enable_sota=enable_sota,
        pair_id=pair_id,
    )


def run_scenario(scenario_id, num_objectives=2, seeds=None,
                 include_ablation=False, test_cases=None, enable_sota=False,
                 save_dir=None, pair_ids=None, seed_workers=1):
    """在一个场景上多 (start,end) × 多 seed 运行并计算统计量。

    Parameters
    ----------
    test_cases : list of (start, end) or None
        若 None，使用 results/test_cases.json 中的固定测试集。
        若仍无法加载，则回退到单对 PaperConfig.START/END。
    enable_sota : bool
        启用外部 SOTA 基线 E/F (pymoo-NSGA-III / pymoo-MOEA/D)，默认 False。
    save_dir : str or None
        结果输出目录。None 时默认 results/scenario_{id}/。用于 pair 分片并行时
        将每个进程写到独立的 shard 子目录。
    pair_ids : list[int] or None
        每个 test_case 对应的全局 pair 索引 (0-based)，写入 CSV 的 pair_id 列。
        None 时默认 [0, 1, ..., len(test_cases)-1]。
    seed_workers : int
        每个 pair 内部并行跑 seed 的 worker 数。>1 时不改变 pair 级 HV 口径。
    """
    import torch
    if seeds is None:
        seeds = SEEDS

    # 加载固定测试集
    if test_cases is None:
        try:
            from utils.test_case_generator import load_test_cases
            all_tc = load_test_cases()
            test_cases = all_tc.get(scenario_id, None)
        except Exception:
            test_cases = None
    if test_cases is None:
        # 回退: 单对
        test_cases = [(np.array(PaperConfig.START), np.array(PaperConfig.END))]

    n_pairs = len(test_cases)
    if pair_ids is None:
        pair_ids = list(range(n_pairs))
    elif len(pair_ids) != n_pairs:
        raise ValueError(
            f"pair_ids 长度 {len(pair_ids)} != test_cases 长度 {n_pairs}")

    print(f"\n{'#' * 60}")
    print(f"# 场景 {scenario_id}  ({num_objectives} 目标, {len(seeds)} seeds, {n_pairs} pairs)")
    if pair_ids != list(range(n_pairs)):
        print(f"# 全局 pair_ids: {pair_ids}")
    print(f"{'#' * 60}")

    terrain = SCENARIOS[scenario_id]()
    if save_dir is None:
        save_dir = os.path.join(Config.RESULTS_DIR, f"scenario_{scenario_id}")
    os.makedirs(save_dir, exist_ok=True)

    policy = None
    if Config.RL_ENABLED:
        policy = prepare_segment_policy(terrain, scenario_id)

    planner_actor = prepare_planner()

    # 结构: all_pair_results[pair_idx][seed_idx] = {cfg: result}
    all_pair_results = []
    for pair_idx, (start, end) in enumerate(test_cases):
        global_pid = pair_ids[pair_idx]
        start_t = tuple(start) if not isinstance(start, tuple) else start
        end_t = tuple(end) if not isinstance(end, tuple) else end
        print(f"\n  === pair {pair_idx+1}/{n_pairs} (global_id={global_pid}): "
              f"({start_t[0]:.0f},{start_t[1]:.0f},{start_t[2]:.0f})"
              f"→({end_t[0]:.0f},{end_t[1]:.0f},{end_t[2]:.0f}) ===")

        pair_seed_results = []
        if int(seed_workers) > 1 and len(seeds) > 1:
            worker_count = min(int(seed_workers), len(seeds))
            print(f"    [pair-parallel] seed_workers={worker_count}")
            job_args = [
                (scenario_id, num_objectives, seed, include_ablation,
                 start_t, end_t, enable_sota, global_pid)
                for seed in seeds
            ]
            with ProcessPoolExecutor(
                    max_workers=worker_count,
                    mp_context=get_context('spawn')) as ex:
                pair_seed_results = list(ex.map(_run_scenario_single_seed_worker, job_args))
        else:
            for seed in seeds:
                # M6: 种子控制 — 确保可复现
                np.random.seed(seed)
                torch.manual_seed(seed)

                print(f"\n    --- seed={seed} ---")
                r = run_scenario_single_seed(
                    scenario_id, num_objectives, terrain, policy, seed,
                    include_ablation=include_ablation,
                    planner_actor=planner_actor,
                    start=start_t, end=end_t,
                    enable_sota=enable_sota,
                    pair_id=global_pid,
                )
                pair_seed_results.append(r)

        # M2: per-pair HV (feasibility-aware) — 同一对 start/end 的所有 config × seed
        # 共享由可行子集并集构造的参考点; 无可行解时 hv=0 (安全回退)
        non_empty_objs = [
            r['selected_obj'] for run in pair_seed_results for r in run.values()
            if len(r['selected_obj']) > 0
        ]
        non_empty_cvs = [
            r['selected_cv'] for run in pair_seed_results for r in run.values()
            if len(r['selected_obj']) > 0
        ]
        if non_empty_objs:
            pair_all_objs = np.vstack(non_empty_objs)
            pair_all_cvs = np.concatenate(non_empty_cvs)
            pair_ref = build_feasible_ref(pair_all_objs, pair_all_cvs)
            for run in pair_seed_results:
                for r in run.values():
                    if pair_ref is None or len(r['selected_obj']) == 0:
                        hv_val = 0.0
                    else:
                        hv_val = hypervolume_feasible(
                            r['selected_obj'], r['selected_cv'], pair_ref)
                    r['hv_feasible'] = hv_val
                    r['hv'] = hv_val

        all_pair_results.append(pair_seed_results)

    # 将 all_pair_results 展平为统一 list，每个元素是一次 (pair, seed) 的结果 dict
    flat_results = [run for pair in all_pair_results for run in pair]

    # 聚合统计
    stats = compute_statistics(flat_results)

    # 用第一对第一个 seed 的结果做可视化（代表性图）
    first = all_pair_results[0][0]
    _visualize_scenario(scenario_id, num_objectives, terrain, first, save_dir)

    # 保存 CSV
    _save_csv(scenario_id, num_objectives, all_pair_results, stats, save_dir,
              test_cases=test_cases, seeds=seeds, pair_ids=pair_ids)

    return {'stats': stats, 'pairs': all_pair_results}


def compute_statistics(all_results):
    """对多 (pair×seed) 结果计算 mean±std 和 Wilcoxon signed-rank 检验。

    Parameters
    ----------
    all_results : list of dict
        每个 dict 是 {config_key: result_dict}，来自 run_scenario_single_seed 的返回。
        列表长度 = n_pairs × n_seeds。
    """
    from utils.statistics import paired_signed_rank

    configs = list(all_results[0].keys())
    # feasibility-aware 主指标 + 新 schema
    metrics = ['hv_feasible', 'sp_feasible', 'n_total', 'n_feasible', 'time',
               'median_turn_angle', 'median_terrain_clearance', 'median_smoothness']

    # 收集每个 config 的 metric 列表
    data = {}
    for cfg in configs:
        data[cfg] = {}
        for m in metrics:
            vals = [run[cfg][m] for run in all_results if cfg in run]
            data[cfg][m] = np.array(vals)

    # mean ± std
    stats = {}
    for cfg in configs:
        stats[cfg] = {}
        for m in metrics:
            v = data[cfg][m]
            stats[cfg][m] = {'mean': float(np.mean(v)), 'std': float(np.std(v)),
                             'values': v.tolist()}

    # Wilcoxon signed-rank: 配对检验 (论文已 retire C, 仅与 A 比较)
    # 主线对比: B/B1/B2/D vs A; 可选外部 SOTA: E/F vs A (pymoo 基线, 仅在 enable_sota 时产生)
    comparisons = [('B', 'A'), ('B1', 'A'), ('B2', 'A'), ('D', 'A'),
                   ('E', 'A'), ('F', 'A')]
    stats['signed_rank'] = {}
    for cfg1, cfg2 in comparisons:
        if cfg1 not in data or cfg2 not in data:
            continue
        key = f"{cfg1}_vs_{cfg2}"
        stats['signed_rank'][key] = {}
        for m in metrics:
            v1 = data[cfg1][m]
            v2 = data[cfg2][m]
            if len(v1) >= 6 and len(v2) >= 6 and len(v1) == len(v2):
                result = paired_signed_rank(v1, v2)
                stats['signed_rank'][key][m] = result

    return stats


def _save_csv(scenario_id, num_objectives, all_pair_results, stats, save_dir,
              test_cases=None, seeds=None, pair_ids=None):
    """保存每 pair × seed 详细结果到 CSV。

    Parameters
    ----------
    all_pair_results : list of list of dict
        all_pair_results[pair_idx][seed_idx] = {cfg: result}
    test_cases : list of (start, end)
    seeds : list of int
    pair_ids : list of int or None
        每个 pair 对应的全局索引 (写入 CSV 的 pair_id 列)。None 时使用局部
        enumerate 索引 (仅当单进程整体跑时一致)。
    """
    import csv
    csv_path = os.path.join(save_dir, f"results_{num_objectives}obj.csv")
    fieldnames = ['scenario', 'num_obj', 'config', 'pair_id', 'seed_idx', 'seed',
                  'start_x', 'start_y', 'start_z', 'end_x', 'end_y', 'end_z',
                  # feasibility-aware 主字段
                  'hv_feasible', 'sp_feasible', 'n_total', 'n_feasible',
                  'time',
                  'median_turn_angle', 'median_terrain_clearance', 'median_smoothness']
    # v5.2 P1-NEW-E: 移除别名旧字段 (hv/sp/n_solutions/median_clearance),
    # 外部读取统一用 feasibility-aware 名称, 避免误读 HV 含义。

    if seeds is None:
        seeds = SEEDS
    if pair_ids is None:
        pair_ids = list(range(len(all_pair_results)))

    with open(csv_path, 'w', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for pair_idx, pair_runs in enumerate(all_pair_results):
            global_pid = pair_ids[pair_idx]
            if test_cases is not None and pair_idx < len(test_cases):
                s, e = test_cases[pair_idx]
            else:
                s, e = [0, 0, 0], [0, 0, 0]
            for seed_idx, run in enumerate(pair_runs):
                seed_val = seeds[seed_idx] if seed_idx < len(seeds) else seed_idx
                for cfg, r in run.items():
                    writer.writerow({
                        'scenario': scenario_id,
                        'num_obj': num_objectives,
                        'config': r['label'],
                        'pair_id': global_pid,
                        'seed_idx': seed_idx,
                        'seed': seed_val,
                        'start_x': f"{s[0]:.1f}", 'start_y': f"{s[1]:.1f}", 'start_z': f"{s[2]:.1f}",
                        'end_x': f"{e[0]:.1f}", 'end_y': f"{e[1]:.1f}", 'end_z': f"{e[2]:.1f}",
                        'hv_feasible': f"{r['hv_feasible']:.6f}",
                        'sp_feasible': f"{r['sp_feasible']:.6f}",
                        'n_total': r['n_total'],
                        'n_feasible': r['n_feasible'],
                        'time': f"{r['time']:.2f}",
                        'median_turn_angle': f"{r['median_turn_angle']:.2f}",
                        'median_terrain_clearance': f"{r['median_terrain_clearance']:.2f}",
                        'median_smoothness': f"{r['median_smoothness']:.2f}",
                    })
    print(f"  CSV 已保存: {csv_path}")


def _visualize_scenario(scenario_id, num_objectives, terrain, results, save_dir):
    """对单次结果做可视化（用第一个 seed 的结果代表）。"""
    suffix = f"{num_objectives}obj"

    obj_list = [r['pareto_obj'] for r in results.values()]
    lbl_list = [r['label'] for r in results.values()]

    if num_objectives == 2:
        plot_pareto_front(
            obj_list, labels=lbl_list,
            title=f"Scenario {scenario_id}: {num_objectives}-Obj Pareto Comparison",
            save_path=os.path.join(save_dir, f"pareto_{suffix}_compare.png"),
        )
        # Step 5 修复后: shift 图仅对 origin=='refined' 子集画箭头
        # (同索引 coarse[i] ↔ refined[i] 的配对语义现在只对前沿中 refined 胜者成立)
        if 'B' in results and 'coarse_obj' in results['B']:
            origins_B = results['B'].get('selected_origins', [])
            # v5: refined_eps 也算 refined 胜者 (ε-支配通道)
            refined_mask = [isinstance(o, str) and o.startswith('refined') for o in origins_B]
            if any(refined_mask):
                # coarse_obj 是重筛前 N 条 (长度与 selected_paths 前的对齐数组一致);
                # 这里只取前沿内标记为 refined 的那部分对应 pair 的对比。
                sel_obj = results['B']['pareto_obj']
                sel_coarse_paths = results['B']['coarse_paths']  # 已过滤到前沿规模
                problem_B = results['B']['problem']
                n_resample = PaperConfig.EVAL_RESAMPLE_N
                refined_idx = [i for i, m in enumerate(refined_mask) if m]
                refined_obj_sub = sel_obj[refined_idx]
                coarse_obj_sub = np.array([
                    problem_B.evaluate_path(sel_coarse_paths[i], n_resample=n_resample)[0]
                    for i in refined_idx
                ])
                plot_pareto_shift(
                    coarse_obj_sub, refined_obj_sub,
                    title=f"Scenario {scenario_id}: Pareto Shift (refined subset only)",
                    save_path=os.path.join(save_dir, f"pareto_shift_{suffix}.png"),
                )
            else:
                print(f"  [viz] skip Pareto Shift: B 前沿全为 coarse (无 refined 胜者)")
    elif num_objectives == 3:
        plot_pareto_front_3d(
            obj_list, labels=lbl_list,
            title=f"Scenario {scenario_id}: 3-Obj Pareto Comparison",
            save_path=os.path.join(save_dir, f"pareto_{suffix}_compare.png"),
        )

    best_key = 'B' if 'B' in results else 'A'
    res = results[best_key]
    if res['paths']:
        pobj = res['pareto_obj']
        idx_f1 = np.argmin(pobj[:, 0])
        best_path = res['paths'][idx_f1]

        all_vis_paths = [best_path]
        all_vis_labels = [f"Best f1 ({res['label']})"]

        if 'B' in results and 'coarse_paths' in results['B']:
            # Step 5 修复后: coarse_vs_refined 代表图选择前沿中第一条 origin=='refined' 的 path
            origins_B = results['B'].get('selected_origins', [])
            # v5: refined_eps 也算 refined 胜者
            ref_idx_list = [i for i, o in enumerate(origins_B)
                            if isinstance(o, str) and o.startswith('refined')]
            if ref_idx_list:
                vi = ref_idx_list[0]
                coarse = results['B']['coarse_paths'][vi]
                refined = results['B']['paths'][vi]
                plot_coarse_vs_refined(
                    terrain, np.array(coarse), np.array(refined),
                    title=f"Scenario {scenario_id}: Coarse vs Refined (front idx {vi})",
                    save_path=os.path.join(save_dir, f"coarse_vs_refined_{suffix}.png"),
                )
            else:
                print(f"  [viz] skip coarse_vs_refined: B 前沿无 refined 胜者")

        plot_terrain_3d(
            terrain, all_vis_paths, all_vis_labels,
            title=f"Scenario {scenario_id}: Best Path ({res['label']})",
            save_path=os.path.join(save_dir, f"terrain_3d_{suffix}.png"),
        )
        plot_terrain_2d_contour(
            terrain, all_vis_paths, all_vis_labels,
            title=f"Scenario {scenario_id}: Top View ({res['label']})",
            save_path=os.path.join(save_dir, f"terrain_2d_{suffix}.png"),
        )

    for key in ['A', 'B']:
        if key in results and results[key]['history'].get('best_f1'):
            plot_convergence(
                results[key]['history'],
                title=f"Scenario {scenario_id}: {results[key]['label']} Convergence",
                save_path=os.path.join(save_dir, f"convergence_{key}_{suffix}.png"),
            )

    if num_objectives == 3:
        for key, r in results.items():
            if len(r['pareto_obj']) > 0:
                plot_parallel_coordinates(
                    r['pareto_obj'],
                    labels_obj=['Path Length', 'Flight Height Sum', 'Smoothness'],
                    title=f"Scenario {scenario_id}: {r['label']}",
                    save_path=os.path.join(save_dir, f"parallel_{key}_{suffix}.png"),
                )


def print_summary(all_results):
    """打印多 seed 统计汇总表"""
    print("\n" + "=" * 120)
    print("  分层规划三路对比实验结果汇总 (mean ± std)")
    print("=" * 120)
    header = (f"{'场景':>4} | {'目标':>3} | {'配置':<28} | "
              f"{'HV_feas':>18} | {'n_feas/n_tot':>14} | {'SP_feas':>14} | "
              f"{'turn°':>8} | {'terr_cl':>10} | {'耗时s':>12}")
    print(header)
    print("-" * 140)
    for key, scenario_data in all_results.items():
        sid, nobj = key
        stats = scenario_data['stats']
        for cfg in sorted(stats.keys()):
            if cfg in ('wilcoxon', 'signed_rank'):
                continue
            s = stats[cfg]
            hv_str = f"{s['hv_feasible']['mean']:.4f}±{s['hv_feasible']['std']:.4f}"
            nfeas_str = f"{s['n_feasible']['mean']:.1f}/{s['n_total']['mean']:.1f}"
            sp_str = f"{s['sp_feasible']['mean']:.4f}±{s['sp_feasible']['std']:.4f}"
            turn_str = f"{s['median_turn_angle']['mean']:.1f}"
            tc_str = f"{s['median_terrain_clearance']['mean']:.1f}"
            t_str = f"{s['time']['mean']:.1f}±{s['time']['std']:.1f}"
            print(f"  S{sid}  | {nobj:>3} | {cfg:<28} | "
                  f"{hv_str:>18} | {nfeas_str:>14} | {sp_str:>14} | "
                  f"{turn_str:>8} | {tc_str:>10} | {t_str:>12}")

        # Wilcoxon signed-rank 检验结果
        sr = stats.get('signed_rank') or stats.get('wilcoxon')
        if sr:
            for comp, mdata in sr.items():
                for metric, v in mdata.items():
                    p = v.get('p_value', v.get('p', 1.0))
                    sig = "***" if p < 0.01 else "**" if p < 0.05 else "*" if p < 0.1 else "n.s."
                    print(f"        Wilcoxon {comp} [{metric}]: "
                          f"p={p:.4f} ({sig})")

    print("=" * 140)


def main():
    print("=" * 60)
    print("  分层规划对比实验 (多 seed, feasibility-aware HV)")
    print(f"  A=纯MOEA  B=MOEA+RL分层  B1=Init Only  B2=Refine Only  D=LH-RL Waypoint(附录)")
    print(f"  Seeds: {SEEDS}")
    print("  UAV 3D 路径规划多目标优化 (static dual-objective)")
    print("=" * 60)

    all_results = {}

    for sid in SCENARIOS:
        all_results[(sid, 2)] = run_scenario(
            sid, num_objectives=2, seeds=SEEDS, include_ablation=True)

    for sid in SCENARIOS:
        all_results[(sid, 3)] = run_scenario(
            sid, num_objectives=3, seeds=SEEDS, include_ablation=False)

    print_summary(all_results)
    print(f"\n  所有结果已保存到 {Config.RESULTS_DIR}/ 目录")


if __name__ == "__main__":
    main()
