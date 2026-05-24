"""
单配置快速测试脚本 —— 编辑下方参数，直接 F5 运行。
用于快速迭代 MOEA-2DE / RL 各配置，无需跑全部 A/B/C。

使用方法
--------
1. 修改下方 "参数区" 中的变量（约第 36~43 行）：
   - RUN:  要运行的配置，可选 'A' | 'B' | 'B1' | 'B2' | 'C'
           A  = 纯 MOEA-2DE（论文基线）
           B  = MOEA-2DE (RL 初始化) + RL 段细化（完整分层方案）
           B1 = 消融：仅 RL 初始化，不做段细化
           B2 = 消融：纯随机初始化 MOEA (先跑 A) + RL 段细化
           C  = 纯 RL 端到端（无 MOEA）
   - S:    地形场景编号，1~4
   - OBJ:  目标数，2 (路径长度 + 飞行高度和) 或 3 (+ 平滑度)
   - SEED: 随机种子
   - N:    MOEA 种群规模（A/B/B1 用，C 固定用 Config.POP_SIZE=100）
   - G:    MOEA 最大迭代代数（A/B/B1 用）
2. 直接 F5 运行（或命令行 python run_single.py）。
3. 结果表打印到终端，图表保存到 results/scenario_X/single_runs/。

注意
----
- B/B1/B2/C 需要预训练 RL 模型（rl_models/asac_actor_sX.pth），
  若不存在请先运行 train_single_model.py 或 train_all_models.py。
- 快速冒烟测试可设 N=10, G=5。
"""
import _path_setup  # noqa: F401
import sys, os, time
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
from rl.environment import UAVSegmentEnv
from rl.lightweight_policy import SegmentPolicy
from rl.train_policy import load_asac_policy, load_segment_policy
from rl.local_planner import batch_refine
from utils.metrics import hypervolume, spacing, max_turn_angle, min_clearance, path_smoothness_score
from utils.visualization import (
    plot_terrain_3d, plot_pareto_front, plot_terrain_2d_contour,
    plot_coarse_vs_refined,
)


def _dump_refine_log(rs, tag, extra=None):
    """v5 P1-1: 将 per_solution_log 写入 log/ 供后期分析。

    v5.2 P1-NEW-F: 文件名含 scenario/pair/seed/pid, 方便多进程分片并行时
    独立识别每条 refine log。
    """
    try:
        import json as _json
        _root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        _log_dir = os.path.join(_root, 'log')
        os.makedirs(_log_dir, exist_ok=True)
        _ts = int(time.time() * 1000)
        _safe_tag = str(tag).replace(':', '').replace(' ', '_').replace('/', '_')
        _ex = extra or {}
        _sid = _ex.get('scenario', 'x')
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

# =====================================================================
#  在这里修改参数，然后 F5 运行
# =====================================================================
RUN         = 'B'       # 'A' | 'B' | 'B1' | 'B2' | 'C'
S           = 1         # 场景 1~4
OBJ         = 2         # 目标数 2 或 3
SEED        = 42        # 随机种子
N           = 50        # 种群规模 (A/B/B1 用, C 用 Config.POP_SIZE)
G           = 200       # 最大代数 (A/B/B1 用)
SKIP_REFINE = False     # B1 专用: True = 跳过 RL 段细化
NO_PLOT     = False     # True = 不画图
# =====================================================================

TERRAIN_FN = {
    1: create_terrain_scenario_1,
    2: create_terrain_scenario_2,
    3: create_terrain_scenario_3,
    4: create_terrain_scenario_4,
}


def _problem(terrain, num_obj):
    """创建 UAVPathProblem（论文模式）。"""
    return UAVPathProblem(
        terrain=terrain, start=PaperConfig.START, end=PaperConfig.END,
        num_waypoints=PaperConfig.RUGGED_WAYPOINTS,
        z_min=PaperConfig.Z_MIN, z_max=PaperConfig.Z_MAX,
        num_objectives=num_obj,
        n_trajectory=PaperConfig.RUGGED_TRAJECTORY,
        paper_mode=True,
    )


def _load_policy(terrain, scenario_id):
    """加载段级 RL 策略。"""
    model_dir = Config.RL_MODEL_DIR
    asac_path = os.path.join(model_dir, f"asac_actor_s{scenario_id}.pth")
    reinforce_path = os.path.join(model_dir, f"segment_policy_s{scenario_id}.pth")
    if os.path.exists(asac_path):
        print(f"  加载 ASAC 策略: {asac_path}")
        return load_asac_policy(asac_path, state_dim=Config.RL_STATE_DIM)
    elif os.path.exists(reinforce_path):
        print(f"  加载 REINFORCE 策略: {reinforce_path}")
        return load_segment_policy(reinforce_path, state_dim=Config.RL_STATE_DIM)
    else:
        raise FileNotFoundError(
            f"未找到场景 {scenario_id} 的 RL 模型，请先运行训练。\n"
            f"  期望路径: {asac_path} 或 {reinforce_path}"
        )


def _pack(label, pareto_pop, pareto_obj, history, elapsed, problem, terrain, paths):
    """打包结果字典 + 打印摘要。HV 为 preliminary（基于自身 max），最终统一参考点在调用层重算。"""
    if pareto_pop is None:
        pareto_pop = np.zeros((len(pareto_obj), problem.n_var))
    M = problem.num_objectives
    ref = np.array([pareto_obj[:, i].max() * 1.2 + 1e-6 for i in range(M)])
    hv = hypervolume(pareto_obj, ref)
    sp = spacing(pareto_obj)
    turn_angles = [max_turn_angle(p) for p in paths]
    clearances  = [min_clearance(p, terrain) for p in paths]
    smoothness  = [path_smoothness_score(p) for p in paths]

    result = dict(
        label=label, pareto_pop=pareto_pop, pareto_obj=pareto_obj,
        history=history, hv=hv, sp=sp,
        n_solutions=len(pareto_obj), time=elapsed,
        problem=problem, terrain=terrain, paths=paths,
        median_turn_angle=float(np.median(turn_angles)) if turn_angles else 0,
        median_clearance=float(np.median(clearances)) if clearances else 0,
        median_smoothness=float(np.median(smoothness)) if smoothness else 0,
    )
    print(f"\n  [{label}] HV(prelim)={hv:.4f}, SP={sp:.4f}, "
          f"解数={len(pareto_obj)}, 耗时={elapsed:.1f}s, "
          f"转角={result['median_turn_angle']:.1f}°, "
          f"净空={result['median_clearance']:.1f}")
    return result


# =====================================================================
# 各配置运行函数
# =====================================================================
def run_A(terrain, num_obj):
    from utils.moo_utils import fast_non_dominated_sort_with_constraints
    problem = _problem(terrain, num_obj)
    algo = MOEA2DE(
        problem=problem, pop_size=N, max_gen=G, seed=SEED,
        paper_mode=True, SD=PaperConfig.SD,
        eta_c=PaperConfig.ETA_C, eta_m=PaperConfig.ETA_M,
    )
    t0 = time.time()
    pop, obj = algo.run(verbose=True)
    elapsed = time.time() - t0
    # B-spline 轨迹 + evaluate_path 统一评估
    paths = [problem.get_trajectory(problem.decode(pop[i])) for i in range(len(pop))]
    unified_results = [problem.evaluate_path(p, n_resample=PaperConfig.EVAL_RESAMPLE_N)
                       for p in paths]
    unified_obj = np.array([r[0] for r in unified_results])
    unified_cv = np.array([r[1] for r in unified_results])
    n_flipped = int((unified_cv > 0).sum())
    if n_flipped > 0:
        print(f"  [A] 重评估翻转: {n_flipped}/{len(unified_cv)} 条解从可行变不可行")
    # 重评估后用约束感知非支配排序过滤
    fronts, _rank = fast_non_dominated_sort_with_constraints(unified_obj, unified_cv)
    nd_idx = fronts[0]
    pop = pop[nd_idx]
    moea_obj = obj[nd_idx]  # MOEA evaluate() 原始目标值（诊断用）
    unified_obj = unified_obj[nd_idx]
    paths = [paths[i] for i in nd_idx]
    result = _pack("A: Pure MOEA", pop, unified_obj, algo.history, elapsed,
                   problem, terrain, paths)
    result['moea_obj'] = moea_obj
    return result


def run_B(terrain, num_obj, policy, skip_refine=False):
    problem = _problem(terrain, num_obj)
    algo = MOEA2DE(
        problem=problem, pop_size=N, max_gen=G, seed=SEED,
        paper_mode=True, SD=PaperConfig.SD,
        eta_c=PaperConfig.ETA_C, eta_m=PaperConfig.ETA_M,
        rl_policy=policy, rl_terrain=terrain, rl_init_ratio=0.15,
        rl_step_size=Config.RL_STEP_SIZE,
        rl_max_steps=Config.RL_MAX_STEPS,
        rl_max_turn_angle=Config.MAX_TURN_ANGLE,
    )
    t0 = time.time()
    pop, obj = algo.run(verbose=True)
    moea_time = time.time() - t0

    if skip_refine:
        from utils.moo_utils import fast_non_dominated_sort_with_constraints
        paths = [problem.get_trajectory(problem.decode(pop[i])) for i in range(len(pop))]
        unified_results = [problem.evaluate_path(p, n_resample=PaperConfig.EVAL_RESAMPLE_N)
                           for p in paths]
        unified_obj = np.array([r[0] for r in unified_results])
        unified_cv = np.array([r[1] for r in unified_results])
        n_flipped = int((unified_cv > 0).sum())
        if n_flipped > 0:
            print(f"  [B1] 重评估翻转: {n_flipped}/{len(unified_cv)} 条解从可行变不可行")
        fronts, _rank = fast_non_dominated_sort_with_constraints(unified_obj, unified_cv)
        nd_idx = fronts[0]
        pop = pop[nd_idx]
        moea_obj = obj[nd_idx]  # MOEA evaluate() 原始目标值（诊断用）
        unified_obj = unified_obj[nd_idx]
        paths = [paths[i] for i in nd_idx]
        result = _pack("B1: MOEA+RL Init Only", pop, unified_obj, algo.history,
                        moea_time, problem, terrain, paths)
        result['moea_obj'] = moea_obj
        return result

    # RL 段细化
    print(f"  [B] RL 段细化 ({len(pop)} 条路径) ...")
    t1 = time.time()
    refined_paths, refined_obj, coarse_paths, seg_infos, origins, refine_stats = batch_refine(
        pop, obj, problem, terrain, policy,
        step_size=Config.RL_STEP_SIZE,
        max_steps=Config.RL_MAX_STEPS,
        max_turn_angle=Config.MAX_TURN_ANGLE,
        n_resample=PaperConfig.EVAL_RESAMPLE_N,
        refine_feasible=True,
    )
    rl_time = time.time() - t1
    elapsed = moea_time + rl_time

    rs = refine_stats
    print(f"  [B] RL 细化: 跳过 {rs['skipped_feasible']} 条可行解, "
          f"尝试 {rs['attempted_refine']} 条, "
          f"段成功 {rs['rl_success_segs']}/{rs['total_segs']}, RL 耗时 {rl_time:.1f}s")
    print(f"  [B] 卡口分布: gate_clear={rs.get('gate_clearance_rejected', 0)} "
          f"gate_turn={rs.get('gate_turn_rejected', 0)} "
          f"gate_cv={rs.get('gate_cv_rejected', 0)} "
          f"cdp_fail={rs.get('domination_fail', 0)} "
          f"cdp_pass={rs['n_improved']} "
          f"eps_pass={rs.get('n_forced_accept', 0)}")
    _dump_refine_log(rs, tag='B', extra={'scenario': S, 'seed': SEED, 'num_obj': OBJ})

    result = _pack("B: MOEA+RL Hierarchical", None, refined_obj, algo.history,
                    elapsed, problem, terrain, refined_paths)
    # coarse_obj 也统一为 evaluate_path 标尺
    coarse_unified = np.array([problem.evaluate_path(
        problem.get_trajectory(problem.decode(pop[i])),
        n_resample=PaperConfig.EVAL_RESAMPLE_N)[0] for i in range(len(pop))])
    result['coarse_obj'] = coarse_unified
    result['coarse_paths'] = coarse_paths
    result['refined_paths'] = refined_paths
    result['segment_infos'] = seg_infos
    result['selected_origins'] = origins
    result['rl_success_rate'] = rs['rl_success_segs'] / rs['total_segs'] if rs['total_segs'] > 0 else 0
    result['refine_stats'] = refine_stats
    return result


def run_B1(terrain, num_obj, policy):
    """消融 B1：RL 初始化 + MOEA，但跳过 RL 段细化。"""
    return run_B(terrain, num_obj, policy, skip_refine=True)


def run_B2(terrain, num_obj, policy):
    """消融 B2：纯随机初始化 MOEA (先跑 A) + RL 段细化后处理。"""
    print("  [B2] 先运行 Config A 获取 Pareto 解 ...")
    result_A = run_A(terrain, num_obj)
    problem = result_A['problem']

    print(f"  [B2] RL 段细化 A 的 Pareto 解 ({result_A['n_solutions']} 条) ...")
    t0 = time.time()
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
    print(f"  [B2] RL 细化: 跳过 {rs['skipped_feasible']} 条可行解, "
          f"尝试 {rs['attempted_refine']} 条, "
          f"段成功 {rs['rl_success_segs']}/{rs['total_segs']}, 耗时 {elapsed:.1f}s")
    print(f"  [B2] 卡口分布: gate_clear={rs.get('gate_clearance_rejected', 0)} "
          f"gate_turn={rs.get('gate_turn_rejected', 0)} "
          f"gate_cv={rs.get('gate_cv_rejected', 0)} "
          f"cdp_fail={rs.get('domination_fail', 0)} "
          f"cdp_pass={rs['n_improved']} "
          f"eps_pass={rs.get('n_forced_accept', 0)}")
    _dump_refine_log(rs, tag='B2', extra={'scenario': S, 'seed': SEED, 'num_obj': OBJ})

    result = _pack("B2: MOEA+RL Refine Only", None, refined_obj,
                    result_A['history'], result_A['time'] + elapsed,
                    problem, terrain, refined_paths)
    result['coarse_obj'] = result_A['pareto_obj']
    result['coarse_paths'] = coarse_paths
    result['refined_paths'] = refined_paths
    result['segment_infos'] = seg_infos
    result['selected_origins'] = origins
    return result


def run_C(terrain, num_obj, policy):
    """纯 RL 端到端。"""
    problem = _problem(terrain, num_obj)
    n_paths = Config.POP_SIZE

    coarse_wp = np.zeros((problem.D + 2, 3))
    coarse_wp[0] = problem.start
    coarse_wp[-1] = problem.end
    for i in range(problem.D):
        t = (i + 1) / (problem.D + 1)
        coarse_wp[i + 1] = problem.start * (1 - t) + problem.end * t

    env = UAVSegmentEnv(terrain, step_size=Config.RL_STEP_SIZE,
                        max_steps=Config.RL_MAX_STEPS,
                        max_turn_angle=Config.MAX_TURN_ANGLE)

    t0 = time.time()
    all_paths, all_objs, all_cvs = [], [], []
    for i in range(n_paths):
        noise = 0.05 + 0.4 * (i / n_paths)
        full_path = [coarse_wp[0].copy()]
        for seg_idx in range(len(coarse_wp) - 1):
            state = env.reset(coarse_wp[seg_idx], coarse_wp[seg_idx + 1])
            done = False
            while not done:
                action = policy.get_action(state, noise_std=noise)
                state, _, done, _ = env.step(action)
            for pt in env.get_sub_path():
                full_path.append(pt)
        full_path.append(coarse_wp[-1].copy())
        path = np.array(full_path)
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
    pareto_paths = [all_paths[i] for i in nd_idx]
    n_feasible = int((all_cvs <= 0).sum())

    pop = np.zeros((len(pareto_obj), problem.n_var))
    history = {'objectives': [], 'discrepancy': [], 'strategy': [],
               'best_f1': [], 'best_f2': [], 'best_f3': [], 'feasible_ratio': []}

    print(f"  [C] 生成 {n_paths} 条, 可行 {n_feasible}, 非支配 {len(pareto_obj)}")
    return _pack("C: Pure RL E2E", pop, pareto_obj, history, elapsed,
                  problem, terrain, pareto_paths)


# =====================================================================
# 可视化
# =====================================================================
def _plot(result, terrain, save_dir):
    """为单次运行结果生成图表。"""
    suffix = f"{result['problem'].num_objectives}obj"
    os.makedirs(save_dir, exist_ok=True)

    # Pareto 前沿
    plot_pareto_front(
        [result['pareto_obj']], labels=[result['label']],
        title=f"S{S} {result['label']}",
        save_path=os.path.join(save_dir, f"pareto_{RUN}_{suffix}.png"),
    )

    # Coarse vs Refined (B only)
    if 'coarse_paths' in result and result['paths']:
        idx0 = np.argmin(result['pareto_obj'][:, 0])
        plot_coarse_vs_refined(
            terrain,
            np.array(result['coarse_paths'][idx0]),
            result['paths'][idx0],
            title=f"S{S} Coarse vs Refined",
            save_path=os.path.join(save_dir, f"coarse_vs_refined_{RUN}_{suffix}.png"),
        )

    # 3D 地形 + 最优路径
    if result['paths']:
        idx_f1 = np.argmin(result['pareto_obj'][:, 0])
        plot_terrain_3d(
            terrain, [result['paths'][idx_f1]], [f"Best f1 ({result['label']})"],
            title=f"S{S} Best Path",
            save_path=os.path.join(save_dir, f"terrain_3d_{RUN}_{suffix}.png"),
        )
        plot_terrain_2d_contour(
            terrain, [result['paths'][idx_f1]], [f"Best f1"],
            title=f"S{S} Top View",
            save_path=os.path.join(save_dir, f"terrain_2d_{RUN}_{suffix}.png"),
        )


# =====================================================================
# 结果展示
# =====================================================================
def _print_table(result):
    """打印单次运行结果表。"""
    r = result
    print("\n" + "=" * 70)
    print(f"  {r['label']}  |  场景 S{S}  |  {OBJ}目标  |  seed={SEED}")
    print("=" * 70)
    print(f"  {'指标':<20} {'值':>15}")
    print(f"  {'-'*20} {'-'*15}")
    for k, fmt in [('hv (prelim)', '.4f'), ('sp', '.4f'), ('n_solutions', 'd'),
                    ('time', '.1f'), ('median_turn_angle', '.1f'),
                    ('median_clearance', '.1f'), ('median_smoothness', '.4f')]:
        key = k.split(' ')[0]  # strip label suffix for dict lookup
        v = r[key] if key in r else r[k]
        print(f"  {k:<20} {v:>15{fmt}}")
    if 'rl_success_rate' in r:
        print(f"  {'rl_success_rate':<20} {r['rl_success_rate']:>15.2%}")
    print("=" * 70)


# =====================================================================
# main
# =====================================================================
def main():
    print(f"\n  run_single: RUN={RUN}, S={S}, OBJ={OBJ}, SEED={SEED}, N={N}, G={G}")
    print(f"  {'SKIP_REFINE=True' if SKIP_REFINE else ''}")

    terrain = TERRAIN_FN[S]()
    policy = None

    # 需要 RL 策略的配置
    if RUN in ('B', 'B1', 'B2', 'C'):
        policy = _load_policy(terrain, S)

    # 分发
    dispatch = {
        'A':  lambda: run_A(terrain, OBJ),
        'B':  lambda: run_B(terrain, OBJ, policy),
        'B1': lambda: run_B1(terrain, OBJ, policy),
        'B2': lambda: run_B2(terrain, OBJ, policy),
        'C':  lambda: run_C(terrain, OBJ, policy),
    }
    if RUN not in dispatch:
        print(f"  未知 RUN={RUN}，可选: {list(dispatch.keys())}")
        return

    result = dispatch[RUN]()
    _print_table(result)

    if not NO_PLOT:
        save_dir = os.path.join(PaperConfig.RESULTS_DIR, f"scenario_{S}", "single_runs")
        _plot(result, terrain, save_dir)
        print(f"\n  图表已保存到 {save_dir}/")


if __name__ == "__main__":
    main()
