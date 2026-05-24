"""
[LEGACY] 论文图表生成脚本

本脚本使用 Phase 2 旧 schema (hv/sp/n_solutions/median_clearance) 通过兼容别名读取；
不建议作为 Phase 3 论文主表来源。Phase 3 出表请直接从 results_2obj.csv 的
新字段 (hv_feasible/n_total/n_feasible/median_terrain_clearance) 以及
stats['signed_rank'] 重新组装。

从 run_full_experiment.py 生成的 CSV 读取结果，
生成论文级表格 (LaTeX) 和图表。

用法:
  python generate_paper_figures.py                          # 从CSV生成
  python generate_paper_figures.py --csv results/experiment_results.csv
"""
import _path_setup  # noqa: F401
import sys
import os
import csv
import argparse
from collections import defaultdict
import numpy as np

import matplotlib
matplotlib.use('Agg')

from utils.statistics import wilcoxon_rank_sum, summary_stats, comparative_table, format_latex_table
from utils.visualization import (
    plot_hv_boxplot, plot_radar_chart,
    plot_pareto_front, plot_hv_convergence_multi,
)


def load_csv_results(csv_path):
    """
    加载 experiment_results.csv。

    Returns:
        data: {(scenario, config): [list of row dicts]}
    """
    data = defaultdict(list)
    with open(csv_path, 'r', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        for row in reader:
            key = (int(row['scenario']), row['config'])
            # Convert numeric fields
            for field in ['hv', 'sp', 'n_solutions', 'time',
                          'rl_success_rate', 'median_turn_angle',
                          'median_clearance', 'median_smoothness']:
                if field in row and row[field]:
                    row[field] = float(row[field])
            data[key].append(row)
    return dict(data)


def generate_table1_main_comparison(data, scenarios, configs, reference_config, output_dir):
    """
    表1: 全量指标对比 (4场景×主要配置 HV/SP 均值±标准差 + 显著性)
    """
    lines = []
    lines.append("=" * 120)
    lines.append("  Table 1: Main Comparison (HV / SP)")
    lines.append("=" * 120)

    latex_all = []

    for sid in scenarios:
        lines.append(f"\n--- Scenario {sid} ---")
        header = f"{'Config':<30} | {'HV':>24} | {'SP':>24} | {'#Solutions':>10} | {'Time(s)':>10}"
        lines.append(header)
        lines.append("-" * 120)

        hv_dict = {}
        sp_dict = {}

        for cfg in configs:
            key = (sid, cfg)
            if key not in data:
                continue
            runs = data[key]
            hvs = [r['hv'] for r in runs]
            sps = [r['sp'] for r in runs]
            ns = [r['n_solutions'] for r in runs]
            ts = [r['time'] for r in runs]

            hv_dict[cfg] = hvs
            sp_dict[cfg] = sps

            hv_s = summary_stats(hvs)
            sp_s = summary_stats(sps)

            # Significance
            ref_key = (sid, reference_config)
            sig = ""
            if ref_key in data and cfg != reference_config:
                ref_hvs = [r['hv'] for r in data[ref_key]]
                wt = wilcoxon_rank_sum(hvs, ref_hvs)
                sig = f" {wt['symbol']}"

            line = (f"{cfg:<30} | {hv_s['text']:>22}{sig:>2} | "
                    f"{sp_s['text']:>24} | {np.mean(ns):>10.1f} | {np.mean(ts):>10.1f}")
            lines.append(line)

        # LaTeX version
        if hv_dict and sp_dict:
            hv_rows = comparative_table(hv_dict, 'HV', reference_key=reference_config)
            sp_rows = comparative_table(sp_dict, 'SP', reference_key=reference_config)
            latex = format_latex_table(
                {'HV': hv_rows, 'SP': sp_rows},
                caption=f"Scenario {sid}: Multi-algorithm comparison",
                label=f"tab:main_s{sid}",
            )
            latex_all.append(f"% Scenario {sid}\n{latex}")

    # Save text
    text_path = os.path.join(output_dir, "table1_main_comparison.txt")
    with open(text_path, 'w', encoding='utf-8') as f:
        f.write("\n".join(lines))
    print(f"  Table 1 saved: {text_path}")

    # Save LaTeX
    latex_path = os.path.join(output_dir, "table1_main_comparison.tex")
    with open(latex_path, 'w', encoding='utf-8') as f:
        f.write("\n\n".join(latex_all))
    print(f"  Table 1 LaTeX saved: {latex_path}")


def generate_table2_ablation(data, scenarios, output_dir):
    """
    表2: 消融实验
    """
    ablation_configs = [c for c in set(k[1] for k in data.keys()) if 'Ablation' in c]
    if not ablation_configs:
        print("  No ablation data found, skipping Table 2")
        return

    ablation_configs.sort()
    lines = []
    lines.append("=" * 100)
    lines.append("  Table 2: Ablation Study")
    lines.append("=" * 100)

    for sid in scenarios:
        lines.append(f"\n--- Scenario {sid} ---")
        header = f"{'Config':<30} | {'HV':>24} | {'SP':>24}"
        lines.append(header)
        lines.append("-" * 80)

        ref_cfg = 'Ablation-Full' if 'Ablation-Full' in ablation_configs else ablation_configs[0]

        for cfg in ablation_configs:
            key = (sid, cfg)
            if key not in data:
                continue
            runs = data[key]
            hvs = [r['hv'] for r in runs]
            sps = [r['sp'] for r in runs]
            hv_s = summary_stats(hvs)
            sp_s = summary_stats(sps)

            sig = ""
            ref_key = (sid, ref_cfg)
            if ref_key in data and cfg != ref_cfg:
                ref_hvs = [r['hv'] for r in data[ref_key]]
                wt = wilcoxon_rank_sum(hvs, ref_hvs)
                sig = f" {wt['symbol']}"

            line = f"{cfg:<30} | {hv_s['text']:>22}{sig:>2} | {sp_s['text']:>24}"
            lines.append(line)

    text_path = os.path.join(output_dir, "table2_ablation.txt")
    with open(text_path, 'w', encoding='utf-8') as f:
        f.write("\n".join(lines))
    print(f"  Table 2 saved: {text_path}")


def generate_table3_path_quality(data, scenarios, configs, output_dir):
    """
    表3: 路径质量指标（中位转角/净空/平滑度）
    """
    lines = []
    lines.append("=" * 130)
    lines.append("  Table 3: Path Quality Metrics")
    lines.append("=" * 130)

    for sid in scenarios:
        lines.append(f"\n--- Scenario {sid} ---")
        header = (f"{'Config':<30} | {'Turn Angle(°)':>16} | "
                  f"{'Clearance(m)':>16} | {'Smoothness':>16} | {'RL SR':>10}")
        lines.append(header)
        lines.append("-" * 130)

        for cfg in configs:
            key = (sid, cfg)
            if key not in data:
                continue
            runs = data[key]
            ta = [r['median_turn_angle'] for r in runs]
            cl = [r['median_clearance'] for r in runs]
            sm = [r['median_smoothness'] for r in runs]
            sr = [r['rl_success_rate'] for r in runs]

            ta_s = summary_stats(ta)
            cl_s = summary_stats(cl)
            sm_s = summary_stats(sm)

            line = (f"{cfg:<30} | {ta_s['text']:>16} | "
                    f"{cl_s['text']:>16} | {sm_s['text']:>16} | {np.mean(sr):>10.2%}")
            lines.append(line)

    text_path = os.path.join(output_dir, "table3_path_quality.txt")
    with open(text_path, 'w', encoding='utf-8') as f:
        f.write("\n".join(lines))
    print(f"  Table 3 saved: {text_path}")


def generate_table5_parameters(output_dir):
    """
    表5: 算法参数设置
    """
    from config import Config

    lines = []
    lines.append("=" * 60)
    lines.append("  Table 5: Algorithm Parameters")
    lines.append("=" * 60)
    lines.append(f"{'Parameter':<35} | {'Value':<20}")
    lines.append("-" * 60)

    params = [
        ("Population size", str(Config.POP_SIZE)),
        ("Max generations", str(Config.MAX_GEN)),
        ("Num waypoints (D)", str(Config.NUM_WAYPOINTS)),
        ("Perturbation interval", str(Config.PERTURBATION_INTERVAL)),
        ("Z range", f"[{Config.Z_MIN}, {Config.Z_MAX}]"),
        ("Theta_H max", f"{Config.THETA_H_MAX}°"),
        ("Theta_V max", f"{Config.THETA_V_MAX}°"),
        ("RL step size", f"{Config.RL_STEP_SIZE}m"),
        ("RL max steps", str(Config.RL_MAX_STEPS)),
        ("RL learning rate", str(Config.RL_LR)),
        ("RL state dim", str(Config.RL_STATE_DIM)),
        ("Max turn angle (RL)", f"{Config.MAX_TURN_ANGLE}°"),
        ("ASAC hidden dim", "64"),
        ("ASAC γ", "0.99"),
        ("ASAC τ", "0.005"),
        ("ASAC batch size", "256"),
        ("ASAC λ₀", "0.1"),
        ("ASAC ι", "10000"),
        ("RL init ratio", "0.3"),
        ("Threat resample N", str(Config.THREAT_RESAMPLE_N)),
    ]

    for name, val in params:
        lines.append(f"{name:<35} | {val:<20}")

    # LaTeX version
    latex_lines = [
        "\\begin{table}[htbp]",
        "\\centering",
        "\\caption{Algorithm Parameters}",
        "\\label{tab:parameters}",
        "\\begin{tabular}{ll}",
        "\\toprule",
        "Parameter & Value \\\\",
        "\\midrule",
    ]
    for name, val in params:
        latex_lines.append(f"{name} & {val} \\\\")
    latex_lines.extend(["\\bottomrule", "\\end{tabular}", "\\end{table}"])

    text_path = os.path.join(output_dir, "table5_parameters.txt")
    with open(text_path, 'w', encoding='utf-8') as f:
        f.write("\n".join(lines))
        f.write("\n\n% LaTeX version:\n")
        f.write("\n".join(latex_lines))
    print(f"  Table 5 saved: {text_path}")


def generate_figures(data, scenarios, configs, output_dir):
    """生成所有论文级图表"""
    # Fig 1: HV 箱线图（每场景一张）
    for sid in scenarios:
        hv_dict = {}
        for cfg in configs:
            key = (sid, cfg)
            if key not in data:
                continue
            hvs = [r['hv'] for r in data[key]]
            hv_dict[cfg] = hvs

        if hv_dict:
            save_path = os.path.join(output_dir, f"scenario_{sid}", f"fig_hv_boxplot_s{sid}.png")
            plot_hv_boxplot(
                hv_dict,
                title=f"Scenario {sid}: HV Distribution",
                save_path=save_path,
            )
            print(f"  Fig HV boxplot S{sid}: {save_path}")

    # Fig 2: Radar chart (normalized, per scenario, last run's median metrics)
    for sid in scenarios:
        categories = ['HV', 'SP(inv)', 'Solutions', 'Speed(inv)', 'Clearance']
        metrics_dict = {}

        all_hvs, all_sps, all_ns, all_ts, all_cs = [], [], [], [], []
        for cfg in configs:
            key = (sid, cfg)
            if key not in data:
                continue
            runs = data[key]
            all_hvs.append(np.mean([r['hv'] for r in runs]))
            all_sps.append(np.mean([r['sp'] for r in runs]))
            all_ns.append(np.mean([r['n_solutions'] for r in runs]))
            all_ts.append(np.mean([r['time'] for r in runs]))
            all_cs.append(np.mean([r['median_clearance'] for r in runs]))

        if not all_hvs:
            continue

        # Normalize to [0, 1]
        for cfg in configs:
            key = (sid, cfg)
            if key not in data:
                continue
            runs = data[key]
            hv_val = np.mean([r['hv'] for r in runs])
            sp_val = np.mean([r['sp'] for r in runs])
            n_val = np.mean([r['n_solutions'] for r in runs])
            t_val = np.mean([r['time'] for r in runs])
            c_val = np.mean([r['median_clearance'] for r in runs])

            hv_range = max(all_hvs) - min(all_hvs) + 1e-10
            sp_range = max(all_sps) - min(all_sps) + 1e-10
            n_range = max(all_ns) - min(all_ns) + 1e-10
            t_range = max(all_ts) - min(all_ts) + 1e-10
            c_range = max(all_cs) - min(all_cs) + 1e-10

            short = cfg.split(':')[-1].strip() if ':' in cfg else cfg
            metrics_dict[short] = [
                (hv_val - min(all_hvs)) / hv_range,           # HV: bigger is better
                1.0 - (sp_val - min(all_sps)) / sp_range,     # SP: smaller is better
                (n_val - min(all_ns)) / n_range,               # Solutions: more is better
                1.0 - (t_val - min(all_ts)) / t_range,        # Time: less is better
                (c_val - min(all_cs)) / c_range,               # Clearance: more is better
            ]

        if metrics_dict:
            save_path = os.path.join(output_dir, f"scenario_{sid}", f"fig_radar_s{sid}.png")
            plot_radar_chart(
                metrics_dict, categories,
                title=f"Scenario {sid}: Algorithm Comparison",
                save_path=save_path,
            )
            print(f"  Fig Radar S{sid}: {save_path}")


def main():
    parser = argparse.ArgumentParser(description="生成论文图表")
    parser.add_argument('--csv', type=str, default='results/experiment_results.csv',
                        help='实验结果 CSV 路径')
    parser.add_argument('--output', type=str, default='results',
                        help='输出目录')
    args = parser.parse_args()

    if not os.path.exists(args.csv):
        print(f"CSV 文件不存在: {args.csv}")
        print("请先运行 run_full_experiment.py 生成实验数据。")
        return

    print(f"加载数据: {args.csv}")
    data = load_csv_results(args.csv)

    scenarios = sorted(set(k[0] for k in data.keys()))
    configs = sorted(set(k[1] for k in data.keys()))

    print(f"场景: {scenarios}")
    print(f"配置: {configs}")
    print(f"总记录数: {sum(len(v) for v in data.values())}")

    os.makedirs(args.output, exist_ok=True)

    # Determine reference config
    ref_candidates = ["B': Full Proposed", "B: MOEA-2DE+ASAC", configs[0]]
    reference_config = next((c for c in ref_candidates if c in configs), configs[0])
    print(f"参考配置: {reference_config}")

    # Generate tables
    print("\n--- 生成表格 ---")
    generate_table1_main_comparison(data, scenarios, configs, reference_config, args.output)
    generate_table2_ablation(data, scenarios, args.output)
    generate_table3_path_quality(data, scenarios, configs, args.output)
    generate_table5_parameters(args.output)

    # Generate figures
    print("\n--- 生成图表 ---")
    generate_figures(data, scenarios, configs, args.output)

    print("\n论文图表生成完成！")


if __name__ == '__main__':
    main()
