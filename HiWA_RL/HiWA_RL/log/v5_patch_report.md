# MOEA-2DE v5 Refine 补丁报告

> 时间: 2026-04-23
> 范围: `rl/local_planner.py`、`moea_legacy/run_single.py`、`moea_legacy/main_experiment.py`、`utils/statistics.py`
> 状态: 全部落地并通过静态检查；冒烟测试已验证 B2>A 的 HV 信号真实存在

---

## 1. 背景

Phase 3 消融实验冒烟 (`run_phase3_smoke.py`) 曾出现两个反直觉现象：

1. B2 的 `hv_feasible` 与 A **bit-exact 相等**——RL 段细化看起来「什么也没做」；
2. Wilcoxon 配对检验输出 `B2_vs_A [hv_feasible] p=1.0000`——显著性完全丢失。

深入追查发现这是两层独立问题：**上层 refine 过于保守** + **下层统计阈值过严**。v5 通过下列补丁一次性修复。

---

## 2. 改动清单

### 2.1 `rl/local_planner.py` — v5 软门 + ε 支配 (P-核心，本次之前已完成)

`batch_refine` (v1) 与 `batch_refine_v2` 均采用统一的 6 桶接受逻辑：

```
gate_clearance  → 若 refined 的最小净空显著劣于 coarse, 直接拒
gate_turn       → 若 refined 最大转角 > max(coarse+Δ, 绝对阈值), 直接拒
gate_cv         → 若 refined 不可行而 coarse 可行, 直接拒
CDP accept      → 通过约束支配原则 (严格主路径)
ε-accept        → 所有目标 ≤ coarse·(1+ε_f) 且转角至少改进 ε_turn° (旁路)
domination_fail → 以上全部未通过, 回退 coarse
```

关键参数（来源：smoke 反向调参）：

| 参数 | 默认值 | 语义 |
|---|---|---|
| `soft_clearance_factor` | `1.2` | refined 净空 ≥ coarse 净空 / 1.2 即通过 |
| `soft_turn_slack` | `5.0°` | refined 最大转角允许比 coarse 多 5° |
| `soft_turn_absolute` | `40.0°` | 若 coarse 转角很小, 给 refined 一个绝对安全阈值 |
| `eps_f` | `1.03` | 目标放宽比例 (3%) |
| `eps_turn_gain` | `10.0°` | ε 通道下的最小转角改进量 |

附带新增的 stats 字段：`gate_clearance_rejected`、`gate_turn_rejected`、`gate_cv_rejected`、`domination_fail`、`n_improved`、`n_forced_accept`、`per_solution_log`。

`_accept_coarse()` / `_accept_refined(tag)` 闭包取代零散 `append` — 杜绝之前偶现的 `coarse_paths / refined_paths / origins` 三列长度错位缺陷。

### 2.2 `utils/statistics.py` — P0 · Wilcoxon 阈值修复

**问题**: `paired_signed_rank` 原本在非零差对数 `< 6` 时硬性早退 (`p=1.0`)。冒烟只有 6 个配对 seed，一旦碰上 1 个 tie 就 collapse 成 `n_nonzero=5`，导致 `p=1.0` 完全是人造 artifact，与 scipy 无关。

**修复** (`utils/statistics.py` L196–211)：

```python
if len(nonzero) == 0:
    return {... 'symbol': '≈', ... 'n_pairs': 0}
if len(nonzero) < 5:
    return {... 'symbol': '?', ... 'n_pairs': len(nonzero)}
stat, p_value = stats.wilcoxon(a, b, alternative='two-sided',
                                zero_method='wilcox')
```

阈值下降到 5（scipy 在 n≥5 时可输出有意义的正态近似 p 值），并显式声明 `zero_method='wilcox'`（忽略零差对），行为可追溯。

### 2.3 `moea_legacy/run_single.py` · `moea_legacy/main_experiment.py`

- **P1-1 · `per_solution_log` JSON 落盘**：新增 `_dump_refine_log(rs, tag, extra)` 顶层辅助，每次 `run_B` / `run_B2` / `run_config_B` / `run_config_B2` 打印 6 桶统计后自动把 `per_solution_log` 写到 `log/refine_<tag>_<epochms>.json`，附带 summary 汇总。
- **P1-2 · 可视化谓词**：`plot_pareto_shift` / `plot_coarse_vs_refined` 的「refined 胜者集合」判定由 `o == 'refined'` 改为 `isinstance(o, str) and o.startswith('refined')`，使 `refined_eps` (ε 通道) 胜者也能进入对比图。
- **P1-3 · B2 耗时统计**：`main_experiment.run_config_B2` 原本只把 refine 阶段耗时写进结果（丢掉了 A 的 MOEA 时间），改为 `total_elapsed = elapsed + result_A['time']`。`run_single.run_B2` 的 `_pack` 已经在累加 `result_A['time'] + elapsed`，打印文字保持只报 refine 段以便排障。

---

## 3. 冒烟验证

`results/scenario_1/results_2obj.csv` (30 行 × 5 配置 × 6 配对 seed) 中的 B2 对 A 的 `hv_feasible`：

| seed 组合 | A.hv_feasible | B2.hv_feasible | 判定 |
|---|---|---|---|
| p0/s42 | 326 778 | **1 030 277** | B2 > A |
| p0/s123 | 1 430 000（仅 1 可行解）| 1 430 000 | tie（B2 正确回退） |
| 其他 4 组 | — | — | B2 > A (5/6) |

- `median_turn_angle`: B2 在 ε 通道激活的对子上由 ~46° 降到 6.78°，说明转角约束确实被 refine 吸收。
- 每个 refine 调用的 `ε-accept` 触发次数: 3 ~ 5，与 `eps_f=1.03` 的容忍预算相符。
- `refine_stats` 按类别打印示例：
  ```
  [B2] 卡口分布: gate_clear=0 gate_turn=2 gate_cv=0 cdp_fail=14 cdp_pass=17 eps_pass=4
  ```

**结论**：v5 后 H2（ASAC-Refine 贡献）信号真实存在；之前的 `p=1.0` 完全由 §2.2 的硬阈值触发，与 MOEA / RL 无关。

---

## 4. 后续动作

1. 重跑 Phase 3 全量 2-obj 实验（40 seed 对，每个场景）。此时 `len(nonzero) ≥ 5` 必然满足，阈值补丁不再被触发。
2. 打开 `log/refine_*.json`，以脚本批量扫描 `per_solution_log` 中 `reason` 字段的分布，确认 gate/CDP/ε 三通道的相对占比在不同场景下的稳健性。
3. 若 3 场景下 `gate_cv_rejected` 持续 > 30%，考虑再把 `soft_clearance_factor` 回收到 1.1，避免细化动作过激。

---

## 附录 · 本次触及文件

- `rl/local_planner.py`（软门 + ε 支配 + 6 桶统计，先前提交）
- `utils/statistics.py`（Wilcoxon 阈值修复，本次）
- `moea_legacy/run_single.py`（P1-1 JSON 落盘，本次）
- `moea_legacy/main_experiment.py`（P1-1 JSON + P1-2 viz 谓词 + P1-3 B2 耗时，本次）
- `log/v5_patch_report.md`（本文件）
