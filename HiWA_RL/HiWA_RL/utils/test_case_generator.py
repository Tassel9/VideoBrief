"""
固定测试用例生成器 — 为每个场景生成 N 对 (start, end) 并持久化。

约束条件（与 EXPERIMENT_DESIGN.md §3.6 一致）:
  1. 起终点直线距离 > 域对角线 30% (~424m)
  2. 起终点直线穿越至少 1 个 building/skybridge
  3. 采样点无碰撞
  4. 高度 z ∈ [Z_MIN+10, Z_MAX-10]

用法:
  python utils/test_case_generator.py          # 生成并保存到 results/test_cases.json
  python utils/test_case_generator.py --check  # 只加载并打印摘要
"""
import json
import os
import sys
import argparse
import numpy as np

# 确保项目根目录在 sys.path
_project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

from config import PaperConfig
from problem.terrain import (
    create_terrain_scenario_1,
    create_terrain_scenario_2,
    create_terrain_scenario_3,
    create_terrain_scenario_4,
)

SCENARIOS = {
    1: create_terrain_scenario_1,
    2: create_terrain_scenario_2,
    3: create_terrain_scenario_3,
    4: create_terrain_scenario_4,
}

# 采样参数
N_PAIRS = 30
MIN_DIST_RATIO = 0.30  # 占域对角线
Z_LO = PaperConfig.Z_MIN + 10   # 15
Z_HI = PaperConfig.Z_MAX - 10   # 110
DOMAIN_DIAG = np.sqrt(1000**2 + 1000**2)  # ~1414m
MIN_DIST = DOMAIN_DIAG * MIN_DIST_RATIO   # ~424m
XY_MIN = 20.0   # 避开域边界
XY_MAX = 980.0
MASTER_SEED = 2026_0421  # 与日期绑定，可复现


def _line_intersects_obstacle(p0, p1, terrain, n_check=200):
    """检查线段 p0→p1 是否穿越至少 1 个 building 或 skybridge 的 XY 投影范围。"""
    for t in np.linspace(0, 1, n_check):
        pt = p0 + t * (p1 - p0)
        x, y, z = pt
        # 检查 building
        for b in terrain.buildings:
            if b.covers_xy(x, y) and z <= b.height:
                return True
        # 检查 skybridge
        for sb in getattr(terrain, 'skybridges', []):
            if sb.covers_xy(x, y) and sb.z_base <= z <= sb.z_top:
                return True
    return False


def _sample_point(rng, terrain):
    """采样一个无碰撞点。"""
    for _ in range(5000):
        x = rng.uniform(XY_MIN, XY_MAX)
        y = rng.uniform(XY_MIN, XY_MAX)
        z = rng.uniform(Z_LO, Z_HI)
        if not terrain.is_collision(x, y, z):
            return np.array([x, y, z])
    raise RuntimeError("无法在 5000 次内采样到无碰撞点")


def generate_pairs(scenario_id, terrain, rng, n_pairs=N_PAIRS):
    """为单个场景生成 n_pairs 对有效 (start, end)。"""
    pairs = []
    attempts = 0
    max_attempts = n_pairs * 200
    while len(pairs) < n_pairs and attempts < max_attempts:
        attempts += 1
        try:
            start = _sample_point(rng, terrain)
            end = _sample_point(rng, terrain)
        except RuntimeError:
            continue
        dist = np.linalg.norm(end - start)
        if dist < MIN_DIST:
            continue
        if not _line_intersects_obstacle(start, end, terrain):
            continue
        pairs.append((start.tolist(), end.tolist()))

    if len(pairs) < n_pairs:
        print(f"  [WARN] S{scenario_id}: 仅采样到 {len(pairs)}/{n_pairs} 对 "
              f"({attempts} 次尝试)")
    else:
        print(f"  S{scenario_id}: {n_pairs} 对生成完毕 ({attempts} 次尝试)")
    return pairs


def generate_all(output_path=None):
    """生成全部 4 场景 × 30 对，保存为 JSON。"""
    if output_path is None:
        output_path = os.path.join(_project_root, 'results', 'test_cases.json')

    rng = np.random.default_rng(MASTER_SEED)
    all_cases = {}
    for sid, factory in SCENARIOS.items():
        terrain = factory()
        pairs = generate_pairs(sid, terrain, rng)
        all_cases[str(sid)] = pairs

    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    with open(output_path, 'w') as f:
        json.dump({
            'meta': {
                'master_seed': MASTER_SEED,
                'n_pairs': N_PAIRS,
                'min_dist': float(MIN_DIST),
                'z_range': [Z_LO, Z_HI],
                'generated_by': 'utils/test_case_generator.py',
            },
            'cases': all_cases,
        }, f, indent=2)

    print(f"\n测试用例已保存: {output_path}")
    return all_cases


def load_test_cases(path=None):
    """加载已有测试用例。返回 {scenario_id(int): [(start, end), ...]}"""
    if path is None:
        path = os.path.join(_project_root, 'results', 'test_cases.json')
    with open(path) as f:
        data = json.load(f)
    cases = {}
    for sid_str, pairs in data['cases'].items():
        cases[int(sid_str)] = [
            (np.array(s), np.array(e)) for s, e in pairs
        ]
    return cases


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--check', action='store_true', help='只加载并打印摘要')
    parser.add_argument('--output', default=None, help='输出路径')
    args = parser.parse_args()

    if args.check:
        cases = load_test_cases(args.output)
        for sid, pairs in sorted(cases.items()):
            dists = [np.linalg.norm(e - s) for s, e in pairs]
            print(f"  S{sid}: {len(pairs)} 对, 距离 {min(dists):.0f}~{max(dists):.0f}m")
    else:
        generate_all(args.output)
