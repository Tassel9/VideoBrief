# Tool Calling Eval

This package implements a trace-first evaluation pipeline:

```text
Dataset -> AgentRunner -> UnifiedTrace -> MockToolExecutor / FailureInjector
        -> deterministic graders -> metrics -> release gate
```

## Two execution modes

- `--trace-input`: grades captured model/agent traces. This is the mode that can provide model-quality evidence.
- `--oracle-smoke`: executes the dataset's reference plan against deterministic mock tools. It verifies dataset, executor, failure injection, graders, reporting, and lock reproducibility only.

`oracle_smoke` always produces `INSUFFICIENT_EVIDENCE` when the release configuration requires non-oracle evidence. Its 100% scores must never be presented as model Tool Calling accuracy.

## Run

```powershell
# Evaluator/harness smoke
py -3.13 scripts/run_tool_calling_eval.py --oracle-smoke

# Grade recorded provider-neutral UnifiedTrace JSONL
py -3.13 scripts/run_tool_calling_eval.py `
  --trace-input data/evaluation/tool_calling/candidate_traces.jsonl `
  --model your-model-name `
  --prompt-version your-prompt-version `
  --prompt-sha256 your-prompt-sha256
```

The CLI exit codes are:

- `0`: PASS
- `1`: BLOCK
- `2`: INSUFFICIENT_EVIDENCE

## Dataset and trace contracts

The dataset uses dependency edges instead of one strict total order. Argument matchers support `exact`, `type`, `enum`, `subset`, `context_ref`, `regex`, `predicate`, `semantic`, and `ignore`. A `semantic` matcher is intentionally left pending until a calibrated judge is supplied.

All graders consume only `UnifiedTrace` events:

```json
{"case_id":"case-1","events":[
  {"type":"tool_call","call_id":"c1","tool":"doc_search","arguments":{"query":"risk"}},
  {"type":"tool_result","call_id":"c1","tool":"doc_search","status":"success"},
  {"type":"final_answer","content":"..."}
]}
```

Provider-specific responses and existing `agents.react_executor.ToolTrace` values must first pass through `TraceNormalizer`.

## Reproducibility and gates

- `config/evaluation/tool_calling.lock.json` pins the dataset and tool-registry SHA-256 values.
- `config/evaluation/tool_registry_snapshot.json` pins tool descriptions, input schemas, and deterministic mock outputs.
- `config/evaluation/tool_calling_gates.json` separates evidence coverage requirements from metric thresholds.

Insufficient category coverage, missing required metrics, lock drift, or oracle-only execution cannot become a release PASS.
