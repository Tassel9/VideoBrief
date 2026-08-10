# evaluation/baseline_runner.py — 基线评测主入口
"""
一键运行基线评测：加载用例 → 执行 → 评分 → 输出报告。

用法:
    python -m evaluation.baseline_runner                 # 全量运行
    python -m evaluation.baseline_runner --dry-run       # 仅验证用例格式
    python -m evaluation.baseline_runner --category precise_recall
    python -m evaluation.baseline_runner --compare data/eval/baselines/baseline_2026-06-10.json
    python -m evaluation.baseline_runner --ci --threshold 0.85
"""
import argparse
import asyncio
import json
import logging
import os
import sys
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from evaluation.eval_loader import EvalCaseLoader
from evaluation.eval_models import BaselineReport, EvalCase, EvalCaseResult

logger = logging.getLogger(__name__)


# ── CLI 入口 ──────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="DocFlow 基线评测 — 一键运行全量评测用例",
    )
    parser.add_argument(
        "--category", type=str, default=None,
        help="只运行指定分类的用例（如 precise_recall）",
    )
    parser.add_argument(
        "--case-ids", type=str, default=None,
        help="只运行指定 case_id 的用例，逗号分隔",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="仅验证用例 YAML 格式，不调用 LLM",
    )
    parser.add_argument(
        "--compare", type=str, default=None,
        help="与历史基线 JSON 文件对比",
    )
    parser.add_argument(
        "--ci", action="store_true",
        help="CI 模式：返回退出码（通过=0，失败=1）",
    )
    parser.add_argument(
        "--threshold", type=float, default=0.75,
        help="通过阈值（默认 0.75）",
    )
    parser.add_argument(
        "--output-dir", type=str, default=None,
        help="输出目录（默认 data/eval/baselines/）",
    )
    parser.add_argument(
        "--verbose", "-v", action="store_true",
        help="详细输出",
    )

    args = parser.parse_args()

    # 日志级别
    log_level = logging.DEBUG if args.verbose else logging.INFO
    logging.basicConfig(
        level=log_level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    # 执行
    exit_code = asyncio.run(_run(args))
    if args.ci:
        sys.exit(exit_code)


# ── 核心逻辑 ──────────────────────────────────────────────────────────────────

async def _run(args: argparse.Namespace) -> int:
    """执行评测并返回退出码。"""
    loader = EvalCaseLoader()

    # --dry-run: 仅验证格式
    if args.dry_run:
        return _cmd_dry_run(loader)

    # 加载用例
    if args.case_ids:
        ids = [cid.strip() for cid in args.case_ids.split(",")]
        cases = loader.load_by_ids(ids)
    elif args.category:
        cases = loader.load_by_category(args.category)
    else:
        cases = loader.load_all()

    if not cases:
        logger.error("未找到任何评测用例。请先创建 doc/eval_cases/*.yaml 文件。")
        return 1

    logger.info(f"已加载 {len(cases)} 条评测用例")

    # 执行评测
    report = await run_baseline(cases, compare_path=args.compare)

    # 输出
    output_dir = args.output_dir or _default_output_dir()
    os.makedirs(output_dir, exist_ok=True)
    _write_outputs(report, output_dir)

    # 判断通过/失败
    passed = report.pass_rate >= args.threshold
    if passed:
        logger.info(
            f"✅ 基线评测通过: pass_rate={report.pass_rate:.1%} "
            f"(threshold={args.threshold:.0%})"
        )
    else:
        logger.warning(
            f"❌ 基线评测未通过: pass_rate={report.pass_rate:.1%} "
            f"(threshold={args.threshold:.0%})"
        )

    return 0 if passed else 1


def _cmd_dry_run(loader: EvalCaseLoader) -> int:
    """--dry-run 模式：验证格式。"""
    validation = loader.validate_format()
    total = len(validation["valid"]) + len(validation["invalid"])

    print(f"\n{'='*60}")
    print(f"  Dry-run 格式验证")
    print(f"{'='*60}")
    print(f"  有效: {len(validation['valid'])}")
    print(f"  无效: {len(validation['invalid'])}")
    print(f"  警告: {len(validation['warnings'])}")

    if validation["invalid"]:
        print(f"\n  无效文件:")
        for item in validation["invalid"]:
            print(f"    ✗ {item}")

    if validation["warnings"]:
        print(f"\n  建议改进:")
        for item in validation["warnings"]:
            print(f"    ⚠ {item}")

    if validation["valid"]:
        print(f"\n  有效文件:")
        for item in validation["valid"]:
            print(f"    ✓ {item}")

    print(f"{'='*60}\n")
    return 0 if not validation["invalid"] else 1


# ── 主评测函数 ──────────────────────────────────────────────────────────────

async def run_baseline(
    cases: List[EvalCase],
    compare_path: Optional[str] = None,
) -> BaselineReport:
    """运行全量基线评测。

    Args:
        cases: 评测用例列表
        compare_path: 可选的历史基线 JSON 路径，用于对比

    Returns:
        BaselineReport: 包含所有用例结果的汇总报告

    注意：当前版本执行答案质量评估（LLMJudge）。
          Phase 2 将加入轨迹评估，Phase 3 将加入路由评估。
    """
    t_start = time.monotonic()
    results: List[EvalCaseResult] = []

    # Phase 1: 答案质量评估
    for i, case in enumerate(cases):
        logger.info(f"[{i+1}/{len(cases)}] 评测 {case.case_id}: {case.description or case.question[:40]}...")
        try:
            result = await _evaluate_case(case)
        except Exception as ex:
            logger.error(f"评测 {case.case_id} 失败: {ex}")
            result = EvalCaseResult(
                case_id=case.case_id,
                passed=False,
                error=str(ex),
                latency_ms=(time.monotonic() - t_start) * 1000,
            )
        results.append(result)

    # 汇总
    passed_count = sum(1 for r in results if r.passed)
    total = len(results)

    # 计算平均质量分
    avg_quality: Dict[str, float] = {}
    quality_scores = {
        "relevance": [], "accuracy": [], "completeness": [], "helpfulness": []
    }
    for r in results:
        if r.answer_quality and hasattr(r.answer_quality, '__dataclass_fields__'):
            for field_name in quality_scores:
                val = getattr(r.answer_quality, field_name, None)
                if val is not None:
                    quality_scores[field_name].append(val)
    for field_name, values in quality_scores.items():
        if values:
            avg_quality[field_name] = round(sum(values) / len(values), 4)

    # 对比检测
    regressions: List[str] = []
    if compare_path and os.path.exists(compare_path):
        regressions = _detect_regressions(results, compare_path)

    trajectory_scores = [
        float(r.trajectory["score"])
        for r in results
        if isinstance(r.trajectory, dict) and r.trajectory.get("score") is not None
    ]
    router_matches = [
        float(bool(r.router["matched"]))
        for r in results
        if isinstance(r.router, dict) and r.router.get("matched") is not None
    ]
    report = BaselineReport(
        timestamp=datetime.now(timezone.utc).isoformat(),
        total_cases=total,
        passed_cases=passed_count,
        pass_rate=passed_count / total if total else 0.0,
        avg_answer_quality=avg_quality,
        avg_trajectory_score=round(sum(trajectory_scores) / len(trajectory_scores), 4) if trajectory_scores else 0.0,
        router_accuracy=round(sum(router_matches) / len(router_matches), 4) if router_matches else 0.0,
        results=results,
        compared_to=compare_path,
        regressions=regressions,
    )

    elapsed = time.monotonic() - t_start
    logger.info(f"评测完成: {total} 条, 通过 {passed_count}, 耗时 {elapsed:.1f}s")
    return report


async def _evaluate_case(case: EvalCase) -> EvalCaseResult:
    """执行单条用例的答案质量评估。

    使用 LLMJudge 对 Agent 回答进行四维度评分。
    """
    t0 = time.monotonic()
    result = EvalCaseResult(case_id=case.case_id)

    # 初始化 LLM 客户端和 Orchestrator（自包含，不依赖 FastAPI）
    try:
        from core.llm_client import AsyncLLMClient
        from agents.harness import AgentHarness
        from agents.base import Request
        from evaluation.evaluator import LLMJudge

        api_key = os.getenv("DEEPSEEK_API_KEY")
        if not api_key:
            result.passed = False
            result.error = "未设置 DEEPSEEK_API_KEY 环境变量"
            return result

        base_url = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
        model = os.getenv("DEEPSEEK_MODEL", "deepseek-v4-flash")

        orchestrator = AgentHarness(api_key=api_key, base_url=base_url, model=model)

        judge_provider = os.getenv("PROMPT_EVAL_JUDGE_PROVIDER", "").strip()
        judge_model = os.getenv("PROMPT_EVAL_JUDGE_MODEL", "").strip()
        judge_api_key = os.getenv("PROMPT_EVAL_JUDGE_API_KEY", "").strip()
        judge_base_url = os.getenv("PROMPT_EVAL_JUDGE_BASE_URL", "").strip()
        answer_provider = os.getenv("PROMPT_EVAL_ANSWER_PROVIDER", "deepseek").strip()
        if not all((judge_provider, judge_model, judge_api_key, judge_base_url)):
            raise RuntimeError(
                "真实基线评测要求配置独立 Judge: PROMPT_EVAL_JUDGE_PROVIDER/MODEL/API_KEY/BASE_URL"
            )
        if judge_provider.lower() == answer_provider.lower() or judge_model.lower() == model.lower():
            raise RuntimeError("回答模型和 Judge 必须使用不同 provider 且不同 model")
        judge_client = AsyncLLMClient(api_key=judge_api_key, base_url=judge_base_url)

        # 构建请求
        req = Request(
            message=case.question,
            user_id="eval_baseline",
            conv_id=f"eval_{case.case_id}",
        )

        # 执行 Agent
        run = getattr(orchestrator, "run_with_router", orchestrator.run)
        orch_result = await run(req)
        answer = orch_result.response

        # LLMJudge 评分
        judge = LLMJudge(judge_client, judge_model)
        context = req.context or ""
        quality = await judge.judge(
            question=case.question,
            response=answer,
            context=context,
        )

        if quality.judge_failed:
            result.passed = False
            result.error = quality.error
        else:
            result.answer_quality = quality
            result.passed = quality.overall >= 0.6  # 及格线

        # 关键词检测
        if case.expected_answer_keywords and answer:
            hit_count = sum(
                1 for kw in case.expected_answer_keywords
                if kw.lower() in answer.lower()
            )
            result.keyword_hit_rate = (
                hit_count / len(case.expected_answer_keywords)
                if case.expected_answer_keywords else 1.0
            )

        traces = [
            trace.to_dict() if hasattr(trace, "to_dict") else dict(trace)
            for trace in (orch_result.react_traces or [])
        ]
        actual_tools = [
            str(trace.get("tool_name") or trace.get("tool") or "")
            for trace in traces
            if str(trace.get("tool_name") or trace.get("tool") or "")
        ]
        checks = []
        if case.expected_tools:
            checks.append(set(case.expected_tools).issubset(actual_tools))
        if case.forbidden_tools:
            checks.append(set(case.forbidden_tools).isdisjoint(actual_tools))
        checks.append(case.min_expected_steps <= len(traces) <= case.max_expected_steps)
        trajectory_score = sum(checks) / len(checks) if checks else 1.0
        result.trajectory = {
            "score": trajectory_score,
            "passed": trajectory_score == 1.0,
            "expected_tools": list(case.expected_tools),
            "forbidden_tools": list(case.forbidden_tools),
            "actual_tools": actual_tools,
            "step_count": len(traces),
            "min_expected_steps": case.min_expected_steps,
            "max_expected_steps": case.max_expected_steps,
            "traces": traces,
        }

        route = req.route_trace.get("execution_route", {}) if isinstance(req.route_trace, dict) else {}
        actual_strategy = str(route.get("strategy") or "").upper()
        expected_strategy = str(case.expected_strategy or "").upper()
        matched = None if not expected_strategy else actual_strategy == expected_strategy
        result.actual_strategy = actual_strategy or None
        result.router = {
            "expected_strategy": expected_strategy or None,
            "actual_strategy": actual_strategy or None,
            "matched": matched,
            "trace": route,
        }
        if result.passed and trajectory_score < 1.0:
            result.passed = False
        if result.passed and matched is False:
            result.passed = False

        result.latency_ms = (time.monotonic() - t0) * 1000

    except ImportError as ex:
        result.passed = False
        result.error = f"缺少依赖模块: {ex}"
    except Exception as ex:
        result.passed = False
        result.error = str(ex)
        logger.error(f"评测 {case.case_id} 异常: {ex}", exc_info=True)

    return result


# ── 输出 ──────────────────────────────────────────────────────────────────────

def _default_output_dir() -> str:
    """默认输出目录。"""
    return os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "data", "eval", "baselines",
    )


def _write_outputs(report: BaselineReport, output_dir: str) -> None:
    """写入 JSON 和 Markdown 报告。"""
    date_str = datetime.now().strftime("%Y-%m-%d")
    json_path = os.path.join(output_dir, f"baseline_{date_str}.json")
    md_path = os.path.join(output_dir, f"report_{date_str}.md")

    # JSON 输出
    json_data = {
        "timestamp": report.timestamp,
        "total_cases": report.total_cases,
        "passed_cases": report.passed_cases,
        "pass_rate": round(report.pass_rate, 4),
        "avg_answer_quality": report.avg_answer_quality,
        "avg_trajectory_score": report.avg_trajectory_score,
        "router_accuracy": report.router_accuracy,
        "compared_to": report.compared_to,
        "regressions": report.regressions,
        "results": [r.to_dict() for r in report.results],
    }
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(json_data, f, ensure_ascii=False, indent=2)
    logger.info(f"JSON 报告已保存: {json_path}")

    # Markdown 输出
    md_lines = [
        f"# DocFlow 基线评测报告",
        f"",
        f"**日期**: {date_str}",
        f"**通过率**: {report.pass_rate:.1%} ({report.passed_cases}/{report.total_cases})",
        f"",
        f"## 答案质量",
        f"",
        f"| 维度 | 平均分 |",
        f"|---|---|",
    ]
    for dim, score in report.avg_answer_quality.items():
        md_lines.append(f"| {dim} | {score:.3f} |")

    md_lines += [
        f"",
        f"## 用例详情",
        f"",
        f"| case_id | 通过 | 质量分 | 关键词命中 | 延迟 |",
        f"|---|---|---|---|---|",
    ]
    for r in report.results:
        quality_str = ""
        if r.answer_quality and hasattr(r.answer_quality, 'overall'):
            quality_str = f"{r.answer_quality.overall:.2f}"
        passed_str = "✅" if r.passed else "❌"
        md_lines.append(
            f"| {r.case_id} | {passed_str} | {quality_str} "
            f"| {r.keyword_hit_rate:.0%} | {r.latency_ms:.0f}ms |"
        )

    if report.regressions:
        md_lines += [
            f"",
            f"## ⚠️ 回归警告",
            f"",
        ]
        for reg in report.regressions:
            md_lines.append(f"- {reg}")

    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(md_lines))
    logger.info(f"Markdown 报告已保存: {md_path}")


def _detect_regressions(
    results: List[EvalCaseResult],
    compare_path: str,
) -> List[str]:
    """对比历史基线，检测退化。

    Args:
        results: 当前评测结果
        compare_path: 历史基线 JSON 路径

    Returns:
        List[str]: 发现退化的 case_id 列表
    """
    regressions: List[str] = []
    try:
        with open(compare_path, "r", encoding="utf-8") as f:
            baseline_data = json.load(f)
    except Exception as ex:
        logger.warning(f"无法加载历史基线 {compare_path}: {ex}")
        return regressions

    prev_results = {
        r.get("case_id"): r for r in baseline_data.get("results", [])
    }

    for current in results:
        prev = prev_results.get(current.case_id)
        if not prev:
            continue

        # 检查是否从通过变为不通过
        was_passed = prev.get("passed", True)
        if was_passed and not current.passed:
            regressions.append(
                f"{current.case_id}: 之前通过 → 现在不通过"
            )
        # 检查质量分是否下降 >0.2
        prev_quality = prev.get("answer_quality", {})
        curr_quality = None
        if current.answer_quality and hasattr(current.answer_quality, 'overall'):
            curr_quality = current.answer_quality.overall
        if isinstance(prev_quality, dict):
            prev_overall = prev_quality.get("overall", 1.0)
            if (curr_quality is not None and
                    prev_overall - curr_quality > 0.2):
                regressions.append(
                    f"{current.case_id}: 质量分下降 "
                    f"{prev_overall:.2f} → {curr_quality:.2f}"
                )

    return regressions


if __name__ == "__main__":
    main()
