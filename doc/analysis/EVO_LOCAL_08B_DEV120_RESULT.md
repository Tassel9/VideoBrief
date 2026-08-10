# EvoEmbedding-0.8B 本地 GPU 开发集实测

> V2 已完成意图分层、TemporalAuthorityPolicy、冻结挑战集和 LongMemEval 外部检索。Dev120 指标进一步改善，但 LongMemEval 外部门禁失败；当前完整结论以 [`EVO_RAG_V2_GENERALIZATION_RESULT.md`](EVO_RAG_V2_GENERALIZATION_RESULT.md) 为准。

> 运行日期：2026-07-16  
> 结论级别：`development_only`，不是 Release 成绩，不得写入项目亮点最终指标。

## 运行结论

真实 EvoEmbedding-0.8B 服务已经在本机 RTX 5080 上运行，并完成修正后的 120 条合成开发集评测。候选内分数校准解决了 Base 与余弦分数不可直接相加的问题；对明确询问“最新/当前”的查询，融合层同时使用 Evo 语义证据、可靠顺序和状态有效性。开发集时序门禁已通过，但结果仍不是 Release 成绩。

- 120 case，每条正确顺序重复 5 次并运行 1 次打乱顺序，共 720 次真实模型请求。
- 0 次 fallback；Top-5 Jaccard 为 1.0。
- 开发集质量宏平均从 0.203333 提升到 0.735278，提升 53.1944pp；Bootstrap 95% CI 为 `[+47.7685pp, +58.4870pp]`。
- 正确顺序相对打乱顺序增益为 56.6667pp，超过 10pp 开发集目标。
- 最新状态选择准确率为 1.0；Agent Memory Hit@3 和过期记忆抑制率均为 1.0。
- 标准 Agent Memory Precision@3 为 0.333333，但该开发集每题只有 1 个相关 ID，因此理论上限就是 1/3；不能拿它与 0.70 Release 门槛直接比较。
- 暖机后的客户端平均时延为 345.960ms，P95 为 422ms。

## 环境与模型身份

| 项目 | 实测值 |
|---|---|
| GPU | NVIDIA GeForce RTX 5080，16,303 MiB |
| 推理运行时 | PyTorch 2.7.1 + CUDA 12.8，SDPA |
| 模型 | `MiG-NJU/EvoEmbedding-0.8B` |
| 模型 revision | `d5b6c744808696915b7dc48d1f3b5bf4430418cd` |
| 模型快照 SHA-256 | `0699b87a29d8dff357eb62e76344b740dc7957b7ec60ea5d3418c1a19914a5b7` |
| Tokenizer | `Qwen/Qwen3.5-0.8B` |
| Tokenizer revision | `2fc06364715b967f1860aea9cf38778875588b17` |
| 上游代码 revision | `a040ef1e0023077eb8641175858f070ba9bb86cb` |
| Blackwell 推理补丁 SHA-256 | `66c4ec8ee4bdb35cc10fec32ddb541e14cb5aaa28d73c08eeacce067eaff9005` |
| GPU 显存占用 | 健康检查后约 6.2 GiB，推理后约 6.5 GiB |
| 本地服务 | `http://127.0.0.1:18081` |

本机 RTX 5080 需要 Blackwell 兼容运行时。演示镜像使用官方 PyTorch CUDA 12.8 基础镜像，并对锁定上游代码应用可审计的本地补丁：FlashAttention 2 改为 SDPA、隔离非推理客户端依赖。模型代码来源、模型 revision 和 tokenizer revision 均保持锁定。

## 指标对照

以下结果只来自 `evaluation/evo_dev_120.jsonl`，不能与历史 R-SE00 直接替换或混写。

| 指标 | Control | 0.8B Candidate | 变化 | 目标/判定 |
|---|---:|---:|---:|---|
| 开发集质量宏平均 | 0.203333 | 0.735278 | +53.1944pp | ≥+2pp 且 CI 下界 > 0：通过 |
| Recall@5 | 0.500000 | 1.000000 | +50pp | 仅开发集参考 |
| Precision@5 | 0.100000 | 0.200000 | +10pp | 每题仅 1 个相关 ID，理论上限 0.20；不适用 Release 门禁 |
| Precision@returned | 0.166667 | 0.166667 | 0pp | 固定返回 6 个且仅 1 个相关 ID；不适用 Release 门禁 |
| MRR | 0.183333 | 0.833333 | +65pp | 改善 |
| Agent Memory Precision@3 | 0.000000 | 0.333333 | +33.3333pp | 理论上限 1/3；门禁口径不兼容 |
| Agent Memory Hit@3 | 0.000000 | 1.000000 | +100pp | 开发集通过 |
| 最新状态选择准确率 | 0.000000 | 1.000000 | +100pp | 目标 ≥0.85：通过 |
| 过期记忆抑制率 | 0.000000 | 1.000000 | +100pp | 目标 ≥0.90：通过 |
| 正确顺序相对打乱顺序增益 | — | 0.566667 | +56.6667pp | 目标 ≥10pp：通过 |
| Top-5 Jaccard | — | 1.000000 | — | 目标 ≥0.95：通过 |
| 暖机后客户端 P95 | — | 422ms | — | 服务门禁 ≤3s：通过 |
| fallback | — | 0/720 请求 | — | 通过 |
| Scope/partition leakage | — | 未由本 Runner 测量 | — | 不得据此宣称通过 |

## 分 Surface 结果

| Surface | 指标 | Control | Candidate |
|---|---|---:|---:|
| Document | Recall@5 | 0.666667 | 1.000000 |
| Document | Precision@5 | 0.133333 | 0.200000 |
| Document | MRR | 0.188889 | 0.777778 |
| Agent Memory | Recall@5 | 0.000000 | 1.000000 |
| Agent Memory | Precision@3 | 0.000000 | 0.333333 |
| Agent Memory | Hit@3 | 0.000000 | 1.000000 |
| Agent Memory | MRR | 0.166667 | 1.000000 |
| Agent Memory | 最新状态准确率 | 0.000000 | 1.000000 |
| Agent Memory | 过期记忆抑制率 | 0.000000 | 1.000000 |

## 修正原因与边界

上一轮直接使用 `final=(1-w)×base+w×(cosine+1)/2`，把不同量纲、不同分布的分数硬相加；同时将 EvoEmbedding 当成了“状态权威性判断器”。实测表明 Evo 能提供上下文语义证据，但旧版、草案、未确认等状态仍需由 DocFlow Policy 层判定。

本轮修正为：

1. 在本次进入 Evo 的候选集合内分别对 Base 与 Evo 分数做 min-max 校准。
2. 语义融合权重由开发集选择为 `0.50`。
3. 仅当查询明确包含“最新/当前”等意图时，加入 `0.65` 的时序 Policy 分数；Policy 使用序列位置和状态有效性，负向状态优先。
4. 通用字段名中的“最终”不触发时序 Policy，避免把“最终审批时限”误判为最新状态查询。
5. 在线文档 RAG、Agent Memory 和离线 Runner 复用同一个融合函数，避免评测与线上逻辑漂移。

修正后又对同一记忆流做真实服务 smoke：`旧状态/高 Base=0.95 → 等待审批/0.85 → 当前已完成/0.65`。最终顺序为 `m-current → m-pending → m-old`，融合分数分别为 `0.748762 / 0.291667 / 0.175000`，证明低 Base 的当前状态可被提升到首位。

因此当前能成立的结论是：

1. EvoEmbedding-0.8B 在 DocFlow 的真实 GPU 服务链路上可运行，延迟和显存适合本地 Shadow。
2. 在合成开发集上，时序排序、最新状态和过期记忆抑制已通过开发门禁，且正确顺序相对打乱顺序存在显著差异。
3. 当前仍不能宣称 Release 或生产收益：该集合是合成开发集，Precision@K 标签结构不兼容发布门禁，且 4B、冻结 200 条真实查询、LongMemEval、Shadow/Canary 与人工签署尚未完成。

## 可复查产物

- 原始无正文报告：[`EVO_LOCAL_08B_DEV120_RESULT.json`](EVO_LOCAL_08B_DEV120_RESULT.json)
- 开发集：`evaluation/evo_dev_120.jsonl`
- 服务健康检查：`GET http://127.0.0.1:18081/healthz`
- 当前服务令牌仅用于本机演示：`docflow-evo-local-demo`

复跑命令：

```powershell
.venv\Scripts\python.exe scripts\run_evo_rerank_eval.py `
  --dataset evaluation\evo_dev_120.jsonl `
  --url http://127.0.0.1:18081 `
  --token docflow-evo-local-demo `
  --output doc\analysis\EVO_LOCAL_08B_DEV120_RESULT.json `
  --expected-model-revision d5b6c744808696915b7dc48d1f3b5bf4430418cd `
  --document-weight 0.5 `
  --memory-weight 0.5 `
  --document-temporal-weight 0.65 `
  --memory-temporal-weight 0.65 `
  --timeout 30 `
  --repeats 5
```
