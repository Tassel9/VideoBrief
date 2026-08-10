# SAG RAG 重新基线评测结果

日期：2026-07-28
状态：离线评测完成，生产晋级未通过

## 1. 结论

旧 `rag_quant_*` 基线报告已删除，现行结果只以
[`reports/sag_rag_comparison.md`](../../reports/sag_rag_comparison.md) 及同批四份 JSON 为准。

SAG 当前不能直接替换 DocFlow 生产 RAG：

- `sag_vector` 的 Recall@5 为 `0.9850`，相比同策略 `policy_control` 仅提高 `0.0050`；综合宏指标反而降低 `2.40pp`，P95 延迟增加 `503.65%`。
- `sag_multi` 的 Recall@5 为 `0.9750`，比 `policy_control` 低 `0.0050`；综合宏指标提高 `1.04pp`，未达到 `2pp` 晋级线，P95 延迟为 `6140.54ms`。
- 两个候选的 100 case 都没有发现越权 chunk，但本轮只重复 1 次，稳定性证据不足 5 次。
- 生产配置继续保持 `SAG_RAG_MODE=disabled`。

## 2. 配对结果

四组使用相同的 100 条 case、相同的 12 个 canonical chunk 和相同的 DocFlow
`DocumentSkillService.search_handler` 路径。`policy_control` 用来隔离 DocFlow policy
本身的收益，因此 SAG 增量必须相对该组计算，不能只和旧 Hybrid 控制组比较。

| Arm | Recall@5 | Precision@5 | Context Recall@5 | Context Precision@5 | Hit@1 | MRR@5 | NDCG@5 | P50 ms | P95 ms |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `current_control` | 0.9217 | 0.2260 | 0.8917 | 0.2780 | 0.6000 | 0.7238 | 0.8175 | 20.81 | 73.40 |
| `policy_control` | 0.9800 | 0.2360 | 0.9517 | 0.5158 | 0.8700 | 0.9158 | 0.9710 | 20.74 | 41.07 |
| `sag_vector` | 0.9850 | 0.2400 | 0.9517 | 0.3607 | 0.8700 | 0.9178 | 0.9784 | 199.38 | 247.92 |
| `sag_multi` | 0.9750 | 0.2340 | 0.9317 | 0.6035 | 0.8700 | 0.9175 | 0.9650 | 4810.72 | 6140.54 |

运行环境：`zleap-sag 0.7.1`、MySQL 8.4、Elasticsearch 8.17.6、
`text-embedding-v4`、`qwen-turbo`。SAG 从 11 份文档、12 个 chunk 中抽取了 63 个事件。

## 3. 安全与数据生命周期

跨租户投毒探针通过：当前租户没有看到其他租户的 poison chunk，错误租户也没有看到
当前租户 chunk。评测结束后，MySQL 的 scope/source/event 记录和 Elasticsearch 的
`source_chunks`、`event_vectors` 查询结果均归零。

仍有一个阻塞项：隔离环境多轮评测后残留 341 个 entity 行、341 个 entity vector 和
599 个 event-entity vector。当前删除实现明确把共享 entity 清理推迟给维护任务，但仓库内
尚未找到该维护任务。因此“作用域隔离通过”不等于“租户数据已物理擦除”，在补齐引用计数、
按租户安全 GC 和删除审计前，不能把删除一致性标为完成。

## 4. 指标边界

- Recall、Precision、MRR、NDCG 是离线检索指标。
- `answer_correctness`、`faithfulness` 是确定性规则代理，不是独立 LLM Judge 或人工签字。
- 本轮不是生产流量 Shadow，也没有覆盖 Canary、回滚演练和成本签字。
- 正式晋级至少还需要 5 次稳定性重复、真实业务 Shadow、P95/成本预算和实体派生数据 GC。

## 5. 复现

```powershell
python scripts/run_sag_rag_eval.py `
  --stability-runs 5 `
  --timeout-seconds 600 `
  --output-dir reports `
  --skip-generate
```

评测器默认生成：

- `reports/sag_rag_current_control.json`
- `reports/sag_rag_policy_control.json`
- `reports/sag_rag_vector.json`
- `reports/sag_rag_multi.json`
- `reports/sag_rag_comparison.md`
