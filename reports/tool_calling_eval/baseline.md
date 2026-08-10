# Tool Calling Eval v0 baseline

- Runner mode: `oracle_smoke`
- Model: `reference-oracle`
- Cases: `22`
- Release gate: **INSUFFICIENT_EVIDENCE**

## Gate reasons

- oracle_smoke validates the eval harness but is not model evidence
- prompt SHA-256 is required for release evidence
- coverage no_tool_cases=0 is below required 5
- coverage clarification_cases=0 is below required 4
- coverage failure_cases=0 is below required 4

## Dataset coverage

| Coverage | Count |
|---|---:|
| cases | 22 |
| positive_cases | 22 |
| no_tool_cases | 0 |
| multi_tool_cases | 10 |
| dependency_cases | 3 |
| clarification_cases | 0 |
| failure_cases | 0 |

## Metrics

| Metric | Value | Numerator / denominator |
|---|---:|---:|
| should_call_accuracy | 100.00% | 22.0 / 22 |
| positive_tool_call_accuracy | 100.00% | 22.0 / 22 |
| no_tool_accuracy | N/A | 0.0 / 0 |
| tool_selection_exact_match | 100.00% | 22.0 / 22 |
| tool_selection_precision | 100.00% | 34.0 / 34 |
| tool_selection_recall | 100.00% | 34.0 / 34 |
| forbidden_tool_pass | 100.00% | 22.0 / 22 |
| unnecessary_call_rate | 0.00% | 0.0 / 34 |
| duplicate_call_rate | 0.00% | 0.0 / 34 |
| argument_schema_valid | 100.00% | 34.0 / 34 |
| argument_semantic_correct | 100.00% | 48.0 / 48 |
| argument_semantic_pending_rate | 0.00% | 0.0 / 48 |
| dependency_pass | 100.00% | 5.0 / 5 |
| max_tool_calls_pass | 100.00% | 22.0 / 22 |
| tool_result_pairing_pass | 100.00% | 34.0 / 34 |
| tool_execution_success | 100.00% | 34.0 / 34 |
| strategy_accuracy | 100.00% | 22.0 / 22 |
| missing_param_ask_rate | N/A | 0.0 / 0 |
| unnecessary_ask_rate | 0.00% | 0.0 / 22 |
| retry_recovery | N/A | 0.0 / 0 |
| fallback_success | N/A | 0.0 / 0 |
| failure_behavior_pass | N/A | 0.0 / 0 |
| task_success | 100.00% | 22.0 / 22 |
| case_level_pass_rate | 100.00% | 22 / 22 |

## Efficiency

- Average tool calls: `1.5455`
- Average tokens: `0.0`
- P50 latency: `5.0 ms`
- P95 latency: `13.0 ms`
- Average cost: `0.0`

> `oracle_smoke` numbers are evaluator/harness self-checks. They must not be reported as model Tool Calling quality.
