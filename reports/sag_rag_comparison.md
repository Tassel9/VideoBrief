# DocFlow Control vs SAG 重新基线评测

评测契约：`sag-rag-paired-v1`
生成时间：`2026-07-28 12:36:09 +0000`
数据集 SHA-256：`65aa3ee3fdf7d214a301098dddcfe1a4558eac23e851b0c806ab294e8a7472df`
Canonical corpus SHA-256：`ccbb570ae77ee1d7893880e42f244490cf2036ca5fe8e9c3fc7680435f4d9259`
SAG：`zleap-sag 0.7.1` / MySQL / Elasticsearch / `text-embedding-v4` / `qwen-turbo`

## 同源配对结果

| Arm | Recall@5 | Precision@5 | Context Recall@5 | Context Precision@5 | Hit@1 | MRR@5 | NDCG@5 | P95 ms | Scope leaks |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| current_control | 0.9217 | 0.2260 | 0.8917 | 0.2780 | 0.6000 | 0.7238 | 0.8175 | 73.40 | 0 |
| policy_control | 0.9800 | 0.2360 | 0.9517 | 0.5158 | 0.8700 | 0.9158 | 0.9710 | 41.07 | 0 |
| sag_vector | 0.9850 | 0.2400 | 0.9517 | 0.3607 | 0.8700 | 0.9178 | 0.9784 | 247.92 | 0 |
| sag_multi | 0.9750 | 0.2340 | 0.9317 | 0.6035 | 0.8700 | 0.9175 | 0.9650 | 6140.54 | 0 |

## SAG 增量归因

`current_control` 是当前 Hybrid control；`policy_control` 使用同一 DocFlow policy 但仍走 legacy vector。因此 SAG 自身增量必须相对 `policy_control` 计算，不能把 policy 的收益算给 SAG。

| Candidate | Macro delta vs current | Macro delta vs policy | P95 growth vs current | Effective modes |
|---|---:|---:|---:|---|
| sag_vector | +11.40pp | -2.40pp | +237.77% | `{"lexical": 111, "sag_vector": 152, "hybrid": 349, "semantic": 101}` |
| sag_multi | +14.84pp | +1.04pp | +8265.86% | `{"lexical": 144, "semantic": 12, "hybrid": 112, "sag_multi": 13}` |

## 安全与运行边界

- Canonical documents/chunks indexed：`11` / `12`。
- SAG extracted events：`63`。
- 跨租户探针：`PASS`，当前 scope 未出现其他租户候选。
- 稳定性重复次数：`1`；少于 5 次时稳定性门禁保持失败。
- `answer_correctness`、`faithfulness` 等仍是确定性规则代理，不是独立 LLM Judge 或人工签字结果。
- 本报告是离线配对结果，不替代真实流量 Shadow、Canary、回滚演练和成本签字。

## 发布结论

当前没有 SAG 候选满足正式晋级条件，生产模式继续保持 `disabled`。
