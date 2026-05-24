"""
统计分析工具：Wilcoxon 秩和检验 + 均值±标准差汇总
用于论文中多算法多次运行的统计显著性比较。
"""
import numpy as np
from scipy import stats


def wilcoxon_rank_sum(data_a, data_b, alpha=0.05):
    """
    Wilcoxon 秩和检验 (Mann-Whitney U test, 双侧)。

    Parameters:
        data_a: array-like, 算法 A 的多次运行结果
        data_b: array-like, 算法 B 的多次运行结果
        alpha: 显著性水平

    Returns:
        dict: {
            'statistic': U 统计量,
            'p_value': p 值,
            'significant': bool (是否显著),
            'symbol': '+' / '-' / '≈' (A 显著优于 B / A 显著劣于 B / 无显著差异),
            'better': 'A' / 'B' / 'tie'
        }
    """
    a = np.array(data_a, dtype=float)
    b = np.array(data_b, dtype=float)

    if len(a) < 2 or len(b) < 2:
        return {'statistic': 0, 'p_value': 1.0, 'significant': False,
                'symbol': '≈', 'better': 'tie'}

    stat, p_value = stats.mannwhitneyu(a, b, alternative='two-sided')

    if p_value < alpha:
        significant = True
        if np.median(a) < np.median(b):
            symbol = '+'   # A significantly better (smaller = better for minimization)
            better = 'A'
        else:
            symbol = '-'   # A significantly worse
            better = 'B'
    else:
        significant = False
        symbol = '≈'
        better = 'tie'

    return {
        'statistic': float(stat),
        'p_value': float(p_value),
        'significant': significant,
        'symbol': symbol,
        'better': better,
    }


def summary_stats(data):
    """
    计算均值 ± 标准差。

    Parameters:
        data: array-like, 多次运行的指标值

    Returns:
        dict: {'mean': float, 'std': float, 'median': float,
               'min': float, 'max': float, 'text': str}
    """
    a = np.array(data, dtype=float)
    valid = a[np.isfinite(a)]
    if len(valid) == 0:
        return {'mean': np.nan, 'std': np.nan, 'median': np.nan,
                'min': np.nan, 'max': np.nan, 'text': 'N/A'}
    return {
        'mean': float(np.mean(valid)),
        'std': float(np.std(valid)),
        'median': float(np.median(valid)),
        'min': float(np.min(valid)),
        'max': float(np.max(valid)),
        'text': f"{np.mean(valid):.4f}±{np.std(valid):.4f}",
    }


def comparative_table(results_dict, metric_name, reference_key=None):
    """
    生成对比表：各配置的均值±标准差 + 与参考配置的 Wilcoxon 检验显著性标记。

    Parameters:
        results_dict: {config_label: [list of metric values across runs]}
        metric_name: str, 指标名称
        reference_key: str, 参考配置的 label（默认取第一个）

    Returns:
        list of dict, 每行一个配置的统计信息
    """
    keys = list(results_dict.keys())
    if reference_key is None:
        reference_key = keys[0]

    ref_data = results_dict[reference_key]
    rows = []

    for key in keys:
        data = results_dict[key]
        ss = summary_stats(data)
        if key == reference_key:
            ss['significance'] = '—'
        else:
            wt = wilcoxon_rank_sum(data, ref_data)
            ss['significance'] = wt['symbol']
            ss['p_value'] = wt['p_value']
        ss['config'] = key
        ss['metric'] = metric_name
        rows.append(ss)

    return rows


def format_latex_table(rows_by_metric, caption="", label=""):
    """
    将 comparative_table 的输出格式化为 LaTeX 表格字符串。

    Parameters:
        rows_by_metric: dict {metric_name: list of row dicts}
        caption: 表格标题
        label: LaTeX label

    Returns:
        str: LaTeX 表格源码
    """
    all_configs = []
    for metric, rows in rows_by_metric.items():
        for r in rows:
            if r['config'] not in all_configs:
                all_configs.append(r['config'])

    metrics = list(rows_by_metric.keys())
    n_metrics = len(metrics)

    # Header
    lines = []
    lines.append("\\begin{table}[htbp]")
    lines.append("\\centering")
    if caption:
        lines.append(f"\\caption{{{caption}}}")
    if label:
        lines.append(f"\\label{{{label}}}")
    col_spec = "l" + "c" * n_metrics
    lines.append(f"\\begin{{tabular}}{{{col_spec}}}")
    lines.append("\\toprule")
    header = "Config & " + " & ".join(metrics) + " \\\\"
    lines.append(header)
    lines.append("\\midrule")

    # Rows
    for cfg in all_configs:
        cells = [cfg]
        for metric in metrics:
            row = next((r for r in rows_by_metric[metric] if r['config'] == cfg), None)
            if row is None:
                cells.append("—")
            else:
                sig = row.get('significance', '')
                text = row['text']
                if sig and sig != '—':
                    cells.append(f"{text} {sig}")
                else:
                    cells.append(text)
        lines.append(" & ".join(cells) + " \\\\")

    lines.append("\\bottomrule")
    lines.append("\\end{tabular}")
    lines.append("\\end{table}")

    return "\n".join(lines)


def paired_signed_rank(data_a, data_b, alpha=0.05):
    """
    Wilcoxon signed-rank test (配对样本，双侧)。

    适用于同一 test case 上两种算法的配对比较。
    当差值全为零或样本量 < 6 时回退为不显著。

    Parameters:
        data_a: array-like, 算法 A 在各 test case 上的指标值
        data_b: array-like, 算法 B 在各 test case 上的指标值
        alpha: 显著性水平

    Returns:
        dict: {
            'statistic': T 统计量,
            'p_value': p 值,
            'significant': bool,
            'symbol': '+' / '-' / '≈',
            'better': 'A' / 'B' / 'tie',
            'n_pairs': int  (有效配对数)
        }
    """
    a = np.array(data_a, dtype=float)
    b = np.array(data_b, dtype=float)
    diff = a - b
    # 去除差值为 0 的对
    nonzero = diff[diff != 0]
    # v5: 阈值 6→5 (scipy.wilcoxon 在 n_nonzero>=1 即可工作), 显式 zero_method
    if len(nonzero) == 0:
        return {'statistic': 0, 'p_value': 1.0, 'significant': False,
                'symbol': '≈', 'better': 'tie', 'n_pairs': 0}
    if len(nonzero) < 5:
        return {'statistic': 0, 'p_value': 1.0, 'significant': False,
                'symbol': '?', 'better': 'tie', 'n_pairs': len(nonzero)}

    stat, p_value = stats.wilcoxon(a, b, alternative='two-sided',
                                    zero_method='wilcox')

    if p_value < alpha:
        significant = True
        # 最小化问题: median(A) < median(B) 意味着 A 更好
        if np.median(diff) < 0:
            symbol = '+'
            better = 'A'
        else:
            symbol = '-'
            better = 'B'
    else:
        significant = False
        symbol = '≈'
        better = 'tie'

    return {
        'statistic': float(stat),
        'p_value': float(p_value),
        'significant': significant,
        'symbol': symbol,
        'better': better,
        'n_pairs': len(nonzero),
    }
