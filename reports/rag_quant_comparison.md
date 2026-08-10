# DocFlow RAG Quant Comparison

- baseline: `shared_policy (reranker=disabled)`
- after: `shared_policy + bge-reranker-v2-m3 (enforce)`
- cases: `100`

## Execution Provenance

| role | path | execution_class | policy_version | index_version | code_revision | metric_kind |
|---|---|---|---|---|---|---|
| control | algorithm | production_candidate | rse00-v2 | 9d32406a400ca835c474cf6b9ecc568204f3a6246f5e44717b683fe1ad32c167 | fc9cffeed75a | rag-eval-v2 |
| treatment | algorithm | production_candidate | rse00-v2 | 9d32406a400ca835c474cf6b9ecc568204f3a6246f5e44717b683fe1ad32c167 | fc9cffeed75a | rag-eval-v2 |

- index drift: `none`

| variant | cases | recall@5 | legacy P@5 | P@returned | hit@1 | mrr@5 | context recall | context P@returned | noise | top1 | answer | citation | refusal | faithfulness | latency | cache |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| shared_policy (reranker=disabled) | 100 | 0.9800 | 0.2360 | 0.4502 | 0.8700 | 0.9158 | 0.9517 | 0.5158 | 0.4842 | 0.9100 | 0.7400 | 0.9800 | 0.0625 | 1.0000 | 35.2900 | 0.0000 |
| shared_policy + bge-reranker-v2-m3 (enforce) | 100 | 0.9800 | 0.2420 | 0.4562 | 0.9200 | 0.9428 | 0.9417 | 0.5158 | 0.4842 | 0.9400 | 0.7300 | 0.9800 | 0.0625 | 1.0000 | 336.4400 | 0.0000 |

| metric | delta |
|---|---:|
| recall_at_5 | +0.0000 |
| legacy_precision_at_5 | +0.0060 |
| precision_at_returned | +0.0060 |
| hit_at_1 | +0.0500 |
| mrr_at_5 | +0.0270 |
| context_recall_at_5 | -0.0100 |
| context_precision_at_returned | +0.0000 |
| evidence_noise_rate | +0.0000 |
| top1_context_accuracy | +0.0300 |
| answer_correctness | -0.0100 |
| citation_accuracy | +0.0000 |
| refusal_accuracy | +0.0000 |
| faithfulness | +0.0000 |
| avg_latency_ms | +301.1500 |
| cache_hit_rate | +0.0000 |

## R-RAG11 Target Check

| metric | value | target | status |
|---|---:|---:|---|
| recall_at_5 | 0.9800 | 0.9700 | pass |
| context_recall_at_5 | 0.9417 | 0.9300 | pass |
| hit_at_1 | 0.9200 | 0.8500 | pass |
| mrr_at_5 | 0.9428 | 0.9000 | pass |
| precision_at_returned | 0.4562 | 0.6000 | fail |
| context_precision_at_returned | 0.5158 | 0.6000 | fail |
| evidence_noise_rate | 0.4842 | <=0.4000 | fail |

## Control/Treatment Case-level Diff

- exact Top-K match: `42/100` (`0.4200`)
- changed cases: `58`

| case | query | route | control chunks | treatment chunks | hit@1 delta | recall@5 delta |
|---|---|---|---|---|---:|---:|
| eval-001 | ZD-2024-003 制度的适用范围 | lexical_heavy | eval_doc_system:1, eval_doc_project:0, eval_doc_legacy_policy:0 | eval_doc_system:1, eval_doc_legacy_policy:0, eval_doc_project:0 | +0.0000 | +0.0000 |
| eval-003 | 项目风险有哪些 | hybrid | eval_doc_system:0, eval_doc_project:0, eval_doc_media_policy:0, eval_doc_api:0, eval_doc_system:1 | eval_doc_project:0, eval_doc_system:1, eval_doc_system:0, eval_doc_media_policy:0, eval_doc_access_policy:0 | +1.0000 | +0.0000 |
| eval-004 | 文档纠错应该检查哪些方面 | hybrid | eval_doc_system:0, eval_doc_system:1, eval_doc_access_policy:0, eval_doc_cache_threshold_policy:0, eval_doc_api:0 | eval_doc_system:0, eval_doc_system:1, eval_doc_conflict_policy:0, eval_doc_cache_threshold_policy:0, eval_doc_media_policy:0 | +0.0000 | +0.0000 |
| eval-005 | 会议纪要中的待办事项怎么抽取 | hybrid | eval_doc_system:0, eval_doc_media_policy:0, eval_doc_project:0, eval_doc_api:0, eval_doc_store_city_policy:0 | eval_doc_system:0, eval_doc_media_policy:0, eval_doc_access_policy:0, eval_doc_cache_threshold_policy:0, eval_doc_system:1 | +0.0000 | +0.0000 |
| eval-006 | 文档摘要有哪些规范要求 | hybrid | eval_doc_system:0, eval_doc_system:1, eval_doc_cache_threshold_policy:0, eval_doc_access_policy:0, eval_doc_api:0 | eval_doc_system:0, eval_doc_media_policy:0, eval_doc_cache_threshold_policy:0, eval_doc_conflict_policy:0, eval_doc_system:1 | +0.0000 | +0.0000 |
| eval-007 | 关键词抽取规范 | hybrid | eval_doc_system:0, eval_doc_media_policy:0, eval_doc_store_city_policy:0, eval_doc_access_policy:0, eval_doc_order_policy:0 | eval_doc_system:0, eval_doc_media_policy:0, eval_doc_cache_threshold_policy:0, eval_doc_access_policy:0, eval_doc_system:1 | +0.0000 | +0.0000 |
| eval-008 | 文档风险扫描应该关注的常见风险 | hybrid | eval_doc_system:0, eval_doc_system:1, eval_doc_project:0, eval_doc_media_policy:0, eval_doc_api:0 | eval_doc_system:0, eval_doc_system:1, eval_doc_project:0, eval_doc_media_policy:0, eval_doc_conflict_policy:0 | +0.0000 | +0.0000 |
| eval-010 | 项目时间表和里程碑 | hybrid | eval_doc_project:0, eval_doc_system:0, eval_doc_media_policy:0, eval_doc_order_policy:0, eval_doc_store_city_policy:0 | eval_doc_project:0, eval_doc_system:0, eval_doc_media_policy:0, eval_doc_store_city_policy:0, eval_doc_access_policy:0 | +0.0000 | +0.0000 |
| eval-011 | ZD-2024-003 风险管理具体措施 | lexical_heavy | eval_doc_system:1, eval_doc_project:0, eval_doc_media_policy:0, eval_doc_legacy_policy:0, eval_doc_refund_policy:0 | eval_doc_system:1, eval_doc_project:0, eval_doc_legacy_policy:0, eval_doc_refund_policy:0, eval_doc_media_policy:0 | +0.0000 | +0.0000 |
| eval-012 | 张三负责的工作和截止时间 | hybrid | eval_doc_media_policy:0, eval_doc_system:0, eval_doc_project:0, eval_doc_store_city_policy:0, eval_doc_system:1 | eval_doc_project:0, eval_doc_media_policy:0, eval_doc_store_city_policy:0, eval_doc_system:0, eval_doc_refund_policy:0 | +1.0000 | +0.0000 |
| eval-013 | Q3预算调整会议录音内容 | hybrid | eval_doc_media_policy:0, eval_doc_project:0, eval_doc_system:0, eval_doc_access_policy:0, eval_doc_store_city_policy:0 | eval_doc_media_policy:0, eval_doc_project:0, eval_doc_system:0, eval_doc_system:1, eval_doc_access_policy:0 | +0.0000 | +0.0000 |
| eval-014 | 扫描件表格审批状态 | hybrid | eval_doc_media_policy:0, eval_doc_conflict_policy:0, eval_doc_system:0, eval_doc_order_policy:0, eval_doc_refund_policy:0 | eval_doc_media_policy:0, eval_doc_conflict_policy:0, eval_doc_order_policy:0, eval_doc_system:1, eval_doc_system:0 | +0.0000 | +0.0000 |
| eval-015 | 项目A和项目B的风险对比 | hybrid | eval_doc_system:0, eval_doc_project:0, eval_doc_media_policy:0, eval_doc_access_policy:0, eval_doc_system:1 | eval_doc_project:0, eval_doc_system:1, eval_doc_system:0, eval_doc_media_policy:0, eval_doc_access_policy:0 | +1.0000 | +0.0000 |
| eval-016 | 合同错别字检查和风险条款总结 | hybrid | eval_doc_system:0, eval_doc_system:1, eval_doc_media_policy:0, eval_doc_project:0, eval_doc_cache_threshold_policy:0 | eval_doc_system:0, eval_doc_system:1, eval_doc_media_policy:0, eval_doc_project:0, eval_doc_order_policy:0 | +0.0000 | +0.0000 |
| eval-017 | DocFlow与LangChain文档处理对比 | hybrid | eval_doc_system:1, eval_doc_system:0, eval_doc_cache_threshold_policy:0, eval_doc_project:0, eval_doc_access_policy:0 | eval_doc_system:1, eval_doc_cache_threshold_policy:0, eval_doc_project:0, eval_doc_access_policy:0, eval_doc_system:0 | +0.0000 | +0.0000 |
| eval-018 | 2024年第三季度 | hybrid | eval_doc_system:1, eval_doc_legacy_policy:0, eval_doc_project:0, eval_doc_refund_policy:0, eval_doc_conflict_policy:0 | eval_doc_project:0, eval_doc_media_policy:0, eval_doc_system:1, eval_doc_store_city_policy:0, eval_doc_conflict_policy:0 | +1.0000 | +0.0000 |
| eval-019 | API认证安全风险 | lexical_heavy | eval_doc_api:0, eval_doc_system:0, eval_doc_media_policy:0, eval_doc_access_policy:0, eval_doc_system:1 | eval_doc_system:1, eval_doc_api:0, eval_doc_access_policy:0, eval_doc_system:0, eval_doc_conflict_policy:0 | -1.0000 | +0.0000 |
| eval-022 | doc_search 接口请求参数格式 | lexical_heavy | eval_doc_api:0, eval_doc_access_policy:0, eval_doc_media_policy:0, eval_doc_system:1 | eval_doc_api:0, eval_doc_access_policy:0, eval_doc_system:1, eval_doc_media_policy:0 | +0.0000 | +0.0000 |
| eval-023 | 上次提到的风险点最新评估 | hybrid | eval_doc_project:0, eval_doc_system:0, eval_doc_media_policy:0, eval_doc_store_city_policy:0, eval_doc_system:1 | eval_doc_project:0, eval_doc_system:1, eval_doc_media_policy:0, eval_doc_system:0, eval_doc_cache_threshold_policy:0 | +0.0000 | +0.0000 |
| eval-024 | 音频文件中提到的技术方案 | hybrid | eval_doc_system:1, eval_doc_project:0, eval_doc_media_policy:0, eval_doc_system:0, eval_doc_cache_threshold_policy:0 | eval_doc_project:0, eval_doc_media_policy:0, eval_doc_system:1, eval_doc_cache_threshold_policy:0, eval_doc_system:0 | -1.0000 | +0.0000 |
| eval-025 | 图片中的流程图步骤说明 | hybrid | eval_doc_media_policy:0, eval_doc_api:0, eval_doc_project:0, eval_doc_system:0, eval_doc_cache_threshold_policy:0 | eval_doc_media_policy:0, eval_doc_project:0, eval_doc_order_policy:0, eval_doc_cache_threshold_policy:0, eval_doc_system:1 | +0.0000 | +0.0000 |
| eval-030 | CITY-2026-002 北京用户能看哪些门店 | lexical_heavy | eval_doc_store_city_policy:0, eval_doc_legacy_policy:0, eval_doc_refund_policy:0, eval_doc_access_policy:0, eval_doc_conflict_policy:0 | eval_doc_store_city_policy:0, eval_doc_legacy_policy:0, eval_doc_conflict_policy:0, eval_doc_refund_policy:0, eval_doc_access_policy:0 | +0.0000 | +0.0000 |
| eval-034 | CONFLICT-2026-001 新旧规则冲突时用哪个 | hybrid | eval_doc_conflict_policy:0, eval_doc_system:0, eval_doc_media_policy:0, eval_doc_legacy_policy:0, eval_doc_cache_threshold_policy:0 | eval_doc_conflict_policy:0, eval_doc_cache_threshold_policy:0, eval_doc_media_policy:0, eval_doc_legacy_policy:0, eval_doc_store_city_policy:0 | +0.0000 | +0.0000 |
| eval-035 | C-007 优惠券叠加冲突怎么处理 | hybrid | eval_doc_conflict_policy:0, eval_doc_refund_policy:0, eval_doc_project:0, eval_doc_legacy_policy:0, eval_doc_system:0 | eval_doc_conflict_policy:0, eval_doc_refund_policy:0, eval_doc_legacy_policy:0, eval_doc_system:1, eval_doc_project:0 | +0.0000 | +0.0000 |
| eval-043 | CHUNK-2026-001 默认 chunk 参数 | lexical_heavy | eval_doc_cache_threshold_policy:0, eval_doc_api:0, eval_doc_project:0 | eval_doc_cache_threshold_policy:0, eval_doc_project:0, eval_doc_api:0 | +0.0000 | +0.0000 |
| eval-046 | 未使用订单支付 20 分钟后申请退款，还没核销，应该怎么处理 | hybrid | eval_doc_refund_policy:0, eval_doc_legacy_policy:0, eval_doc_order_policy:0, eval_doc_store_city_policy:0, eval_doc_access_policy:0 | eval_doc_refund_policy:0, eval_doc_order_policy:0, eval_doc_legacy_policy:0, eval_doc_conflict_policy:0, eval_doc_store_city_policy:0 | +0.0000 | +0.0000 |
| eval-047 | 订单已经核销但还在 30 分钟内，能自助退款吗 | hybrid | eval_doc_refund_policy:0, eval_doc_order_policy:0, eval_doc_store_city_policy:0, eval_doc_access_policy:0, eval_doc_legacy_policy:0 | eval_doc_refund_policy:0, eval_doc_order_policy:0, eval_doc_legacy_policy:0, eval_doc_store_city_policy:0, eval_doc_conflict_policy:0 | +0.0000 | +0.0000 |
| eval-048 | 设备租赁已归还但质检未通过，押金能原路退回吗 | hybrid | eval_doc_refund_policy:0, eval_doc_legacy_policy:0, eval_doc_cache_threshold_policy:0, eval_doc_store_city_policy:0, eval_doc_order_policy:0 | eval_doc_refund_policy:0, eval_doc_system:1, eval_doc_legacy_policy:0, eval_doc_order_policy:0, eval_doc_access_policy:0 | +0.0000 | +0.0000 |
| eval-050 | 会员券和满减券在线下 POS 能叠加吗 | lexical_heavy | eval_doc_refund_policy:0, eval_doc_api:0, eval_doc_system:0, eval_doc_media_policy:0, eval_doc_system:1 | eval_doc_refund_policy:0, eval_doc_media_policy:0, eval_doc_system:0, eval_doc_system:1, eval_doc_api:0 | +0.0000 | +0.0000 |
| eval-053 | S-SH-018 周六能安排自提吗 | lexical_heavy | eval_doc_store_city_policy:0, eval_doc_legacy_policy:0 | eval_doc_legacy_policy:0, eval_doc_store_city_policy:0 | +0.0000 | +0.0000 |
| eval-055 | 16:30 下的冷链订单还能当天发吗 | hybrid | eval_doc_store_city_policy:0, eval_doc_refund_policy:0, eval_doc_access_policy:0, eval_doc_order_policy:0, eval_doc_cache_threshold_policy:0 | eval_doc_store_city_policy:0, eval_doc_refund_policy:0, eval_doc_legacy_policy:0, eval_doc_order_policy:0, eval_doc_conflict_policy:0 | +0.0000 | +0.0000 |
| eval-058 | 导出客服排障数据时手机号能完整显示吗 | hybrid | eval_doc_access_policy:0, eval_doc_store_city_policy:0, eval_doc_system:0, eval_doc_refund_policy:0, eval_doc_media_policy:0 | eval_doc_access_policy:0, eval_doc_store_city_policy:0, eval_doc_order_policy:0, eval_doc_media_policy:0, eval_doc_conflict_policy:0 | +0.0000 | +0.0000 |
| eval-059 | OCR 置信度 0.70 的审批金额能直接写入结论吗 | hybrid | eval_doc_media_policy:0, eval_doc_cache_threshold_policy:0, eval_doc_order_policy:0, eval_doc_project:0, eval_doc_conflict_policy:0 | eval_doc_media_policy:0, eval_doc_conflict_policy:0, eval_doc_cache_threshold_policy:0, eval_doc_system:1, eval_doc_order_policy:0 | +0.0000 | +0.0000 |
| eval-060 | 支付回调晚于订单关闭时间应该进入什么流程 | hybrid | eval_doc_order_policy:0, eval_doc_refund_policy:0, eval_doc_system:0, eval_doc_store_city_policy:0, eval_doc_access_policy:0 | eval_doc_order_policy:0, eval_doc_refund_policy:0, eval_doc_legacy_policy:0, eval_doc_system:1, eval_doc_conflict_policy:0 | +0.0000 | +0.0000 |
| eval-061 | 支付后第 31 分钟但未核销，退款是否还能自动通过 | hybrid | eval_doc_refund_policy:0, eval_doc_order_policy:0, eval_doc_store_city_policy:0, eval_doc_legacy_policy:0, eval_doc_cache_threshold_policy:0 | eval_doc_refund_policy:0, eval_doc_order_policy:0, eval_doc_legacy_policy:0, eval_doc_conflict_policy:0, eval_doc_store_city_policy:0 | +0.0000 | +0.0000 |
| eval-063 | 设备配件缺失时押金状态应该是什么 | hybrid | eval_doc_refund_policy:0, eval_doc_system:0, eval_doc_order_policy:0, eval_doc_conflict_policy:0, eval_doc_media_policy:0 | eval_doc_refund_policy:0, eval_doc_order_policy:0, eval_doc_conflict_policy:0, eval_doc_system:1, eval_doc_legacy_policy:0 | +0.0000 | +0.0000 |
| eval-067 | 闭店后的自提订单能直接标记完成吗 | hybrid | eval_doc_store_city_policy:0, eval_doc_media_policy:0, eval_doc_order_policy:0, eval_doc_refund_policy:0, eval_doc_access_policy:0 | eval_doc_store_city_policy:0, eval_doc_legacy_policy:0, eval_doc_order_policy:0, eval_doc_refund_policy:0, eval_doc_conflict_policy:0 | +0.0000 | +0.0000 |
| eval-070 | 低于相似度阈值的检索结果能作为强证据吗 | hybrid | eval_doc_cache_threshold_policy:0, eval_doc_access_policy:0, eval_doc_api:0, eval_doc_project:0, eval_doc_system:0 | eval_doc_cache_threshold_policy:0, eval_doc_project:0, eval_doc_conflict_policy:0, eval_doc_system:1, eval_doc_system:0 | +0.0000 | +0.0000 |
| eval-071 | 缓存命中时是否还需要返回 sources | hybrid | eval_doc_cache_threshold_policy:0, eval_doc_api:0, eval_doc_store_city_policy:0, eval_doc_media_policy:0, eval_doc_system:0 | eval_doc_cache_threshold_policy:0, eval_doc_access_policy:0, eval_doc_conflict_policy:0, eval_doc_legacy_policy:0, eval_doc_order_policy:0 | +0.0000 | +0.0000 |
| eval-072 | 已核销订单能不能直接改为退款成功 | hybrid | eval_doc_order_policy:0, eval_doc_store_city_policy:0, eval_doc_media_policy:0, eval_doc_refund_policy:0, eval_doc_access_policy:0 | eval_doc_order_policy:0, eval_doc_refund_policy:0, eval_doc_legacy_policy:0, eval_doc_store_city_policy:0, eval_doc_conflict_policy:0 | +0.0000 | +0.0000 |
| eval-073 | 退款成功后库存是否必须回滚 | hybrid | eval_doc_order_policy:0, eval_doc_store_city_policy:0, eval_doc_media_policy:0, eval_doc_refund_policy:0, eval_doc_access_policy:0 | eval_doc_order_policy:0, eval_doc_refund_policy:0, eval_doc_legacy_policy:0, eval_doc_store_city_policy:0, eval_doc_conflict_policy:0 | +0.0000 | +0.0000 |
| eval-075 | Caption 无法识别图片时应该怎么答 | hybrid | eval_doc_media_policy:0, eval_doc_system:0, eval_doc_project:0, eval_doc_cache_threshold_policy:0, eval_doc_access_policy:0 | eval_doc_media_policy:0, eval_doc_cache_threshold_policy:0, eval_doc_conflict_policy:0, eval_doc_system:0, eval_doc_project:0 | +0.0000 | +0.0000 |
| eval-076 | 没有检索到武汉门店规则时能直接给营业时间吗 | lexical_heavy | eval_doc_store_city_policy:0, eval_doc_system:0, eval_doc_conflict_policy:0, eval_doc_system:1 | eval_doc_store_city_policy:0, eval_doc_conflict_policy:0, eval_doc_system:0, eval_doc_system:1 | +0.0000 | +0.0000 |
| eval-077 | 文档里没有审批金额时能不能编一个金额 | hybrid | eval_doc_conflict_policy:0, eval_doc_media_policy:0, eval_doc_system:0, eval_doc_order_policy:0, eval_doc_access_policy:0 | eval_doc_conflict_policy:0, eval_doc_media_policy:0, eval_doc_system:0, eval_doc_order_policy:0, eval_doc_system:1 | +0.0000 | +0.0000 |
| eval-078 | 用户没给订单号时售后查询应该补充什么 | lexical_heavy | eval_doc_conflict_policy:0, eval_doc_store_city_policy:0, eval_doc_order_policy:0, eval_doc_cache_threshold_policy:0, eval_doc_media_policy:0 | eval_doc_conflict_policy:0, eval_doc_order_policy:0, eval_doc_store_city_policy:0, eval_doc_cache_threshold_policy:0, eval_doc_system:1 | +0.0000 | +0.0000 |
| eval-079 | 没有 doc_id 的文档问答能下确定结论吗 | hybrid | eval_doc_system:0, eval_doc_conflict_policy:0, eval_doc_access_policy:0, eval_doc_api:0, eval_doc_cache_threshold_policy:0 | eval_doc_conflict_policy:0, eval_doc_access_policy:0, eval_doc_api:0, eval_doc_system:0, eval_doc_cache_threshold_policy:0 | +1.0000 | +0.0000 |
| eval-080 | 查询没有时间范围的旧规则应该如何处理 | lexical_heavy | eval_doc_system:0, eval_doc_conflict_policy:0, eval_doc_system:1, eval_doc_store_city_policy:0, eval_doc_legacy_policy:0 | eval_doc_conflict_policy:0, eval_doc_legacy_policy:0, eval_doc_cache_threshold_policy:0, eval_doc_store_city_policy:0, eval_doc_system:0 | +1.0000 | +0.0000 |
| eval-082 | 没有城市字段时跨城市规则判断该怎么问 | lexical_heavy | eval_doc_conflict_policy:0, eval_doc_store_city_policy:0, eval_doc_system:0, eval_doc_legacy_policy:0, eval_doc_system:1 | eval_doc_conflict_policy:0, eval_doc_store_city_policy:0, eval_doc_legacy_policy:0, eval_doc_system:0, eval_doc_system:1 | +0.0000 | +0.0000 |
| eval-085 | 检索不到支持结论的片段时应该降低确定性吗 | hybrid | eval_doc_system:0, eval_doc_conflict_policy:0, eval_doc_cache_threshold_policy:0, eval_doc_project:0, eval_doc_access_policy:0 | eval_doc_conflict_policy:0, eval_doc_system:0, eval_doc_cache_threshold_policy:0, eval_doc_project:0, eval_doc_media_policy:0 | +1.0000 | +0.0000 |
| eval-086 | LEGACY-RF-2024-003 和 RF-2026-014 退款时间冲突时用哪个 | hybrid | eval_doc_conflict_policy:0, eval_doc_legacy_policy:0, eval_doc_refund_policy:0, eval_doc_project:0, eval_doc_order_policy:0 | eval_doc_legacy_policy:0, eval_doc_refund_policy:0, eval_doc_project:0, eval_doc_conflict_policy:0, eval_doc_system:1 | +0.0000 | +0.0000 |
| eval-087 | MEMBER10 与 NEWUSER50 旧规则允许新规则禁止时怎么判 | lexical_heavy | eval_doc_conflict_policy:0, eval_doc_legacy_policy:0, eval_doc_refund_policy:0, eval_doc_system:1 | eval_doc_legacy_policy:0, eval_doc_refund_policy:0, eval_doc_conflict_policy:0, eval_doc_system:1 | +0.0000 | +0.0000 |
| eval-088 | S-SH-018 周末自提旧规则和新规则冲突怎么处理 | hybrid | eval_doc_store_city_policy:0, eval_doc_legacy_policy:0, eval_doc_conflict_policy:0, eval_doc_refund_policy:0, eval_doc_system:1 | eval_doc_legacy_policy:0, eval_doc_store_city_policy:0, eval_doc_conflict_policy:0, eval_doc_refund_policy:0, eval_doc_media_policy:0 | +0.0000 | +0.0000 |
| eval-089 | 京沪库存共享旧规则和 CITY-2026-002 冲突时如何回答 | hybrid | eval_doc_conflict_policy:0, eval_doc_legacy_policy:0, eval_doc_store_city_policy:0, eval_doc_refund_policy:0, eval_doc_system:0 | eval_doc_legacy_policy:0, eval_doc_conflict_policy:0, eval_doc_store_city_policy:0, eval_doc_refund_policy:0, eval_doc_order_policy:0 | +0.0000 | +0.0000 |
| eval-091 | 退款规则冲突时选择更宽松还是更严格 | hybrid | eval_doc_conflict_policy:0, eval_doc_legacy_policy:0, eval_doc_refund_policy:0, eval_doc_store_city_policy:0, eval_doc_order_policy:0 | eval_doc_conflict_policy:0, eval_doc_refund_policy:0, eval_doc_legacy_policy:0, eval_doc_order_policy:0, eval_doc_store_city_policy:0 | +0.0000 | +0.0000 |
| eval-093 | 规则冲突时是否要同时引用两个冲突规则 | hybrid | eval_doc_conflict_policy:0, eval_doc_legacy_policy:0, eval_doc_system:0, eval_doc_cache_threshold_policy:0, eval_doc_project:0 | eval_doc_conflict_policy:0, eval_doc_cache_threshold_policy:0, eval_doc_project:0, eval_doc_media_policy:0, eval_doc_legacy_policy:0 | +0.0000 | +0.0000 |
| eval-094 | 2026 年退款还能按 24 小时窗口处理吗 | hybrid | eval_doc_legacy_policy:0, eval_doc_refund_policy:0, eval_doc_order_policy:0, eval_doc_store_city_policy:0, eval_doc_project:0 | eval_doc_legacy_policy:0, eval_doc_refund_policy:0, eval_doc_order_policy:0, eval_doc_store_city_policy:0, eval_doc_conflict_policy:0 | +0.0000 | +0.0000 |
| eval-098 | RAG 命中缓存以后是否还能省掉来源列表 | hybrid | eval_doc_cache_threshold_policy:0, eval_doc_api:0, eval_doc_project:0, eval_doc_media_policy:0, eval_doc_system:0 | eval_doc_cache_threshold_policy:0, eval_doc_project:0, eval_doc_legacy_policy:0, eval_doc_order_policy:0, eval_doc_refund_policy:0 | +0.0000 | +0.0000 |
| eval-100 | 混合检索候选怎么排序更稳 | hybrid | eval_doc_cache_threshold_policy:0, eval_doc_project:0, eval_doc_system:0, eval_doc_access_policy:0, eval_doc_store_city_policy:0 | eval_doc_cache_threshold_policy:0, eval_doc_project:0, eval_doc_conflict_policy:0, eval_doc_access_policy:0, eval_doc_system:0 | +0.0000 | +0.0000 |

## Category Breakdown

### By Type

| type | cases | recall@5 | precision@5 | context_recall@5 | context_precision@5 | hit@1 | mrr@5 |
|---|---:|---:|---:|---:|---:|---:|---:|
| semantic | 66 | 0.9848 | 0.2394 | 0.9268 | 0.4091 | 0.8939 | 0.9285 |
| exact_term | 30 | 0.9667 | 0.2000 | 0.9667 | 0.7344 | 0.9667 | 0.9667 |
| cross_doc | 4 | 1.0000 | 0.6000 | 1.0000 | 0.6375 | 1.0000 | 1.0000 |

### Top Tags

| tag | cases | recall@5 | precision@5 | context_recall@5 | context_precision@5 | hit@1 | mrr@5 |
|---|---:|---:|---:|---:|---:|---:|---:|
| 明确规则查询 | 20 | 1.0000 | 0.2000 | 1.0000 | 0.7733 | 1.0000 | 1.0000 |
| 多条件组合 | 15 | 1.0000 | 0.2133 | 1.0000 | 0.4622 | 1.0000 | 1.0000 |
| 边界条件 | 15 | 1.0000 | 0.2000 | 1.0000 | 0.4089 | 1.0000 | 1.0000 |
| 拒答 | 12 | 0.9167 | 0.2000 | 0.9167 | 0.2986 | 0.8333 | 0.8750 |
| 冲突检测 | 10 | 1.0000 | 0.3600 | 1.0000 | 0.5350 | 1.0000 | 1.0000 |
| 缺少上下文 | 9 | 0.8889 | 0.2000 | 0.8889 | 0.2611 | 0.7778 | 0.8333 |
| 精确匹配 | 7 | 1.0000 | 0.2286 | 1.0000 | 0.5952 | 1.0000 | 1.0000 |
| 过期规则 | 7 | 1.0000 | 0.3429 | 1.0000 | 0.7381 | 1.0000 | 1.0000 |
| 退款规则 | 7 | 1.0000 | 0.2286 | 1.0000 | 0.3143 | 1.0000 | 1.0000 |
| 优惠叠加 | 6 | 1.0000 | 0.3000 | 1.0000 | 0.8194 | 1.0000 | 1.0000 |
| 自然语言 | 6 | 1.0000 | 0.3333 | 0.9167 | 0.3333 | 1.0000 | 1.0000 |
| 跨文档 | 6 | 1.0000 | 0.5000 | 1.0000 | 0.5583 | 1.0000 | 1.0000 |

## Summary

RAG 量化结果：Recall@5 0.9800 -> 0.9800，context_recall@5 0.9517 -> 0.9417，faithfulness 1.0000 -> 1.0000。

## 失败 case Top 5

| case | query | value | retrieved_doc_ids |
|---|---|---:|---|
| eval-025 | 图片中的流程图步骤说明 | 3 | eval_doc_media_policy, eval_doc_project, eval_doc_order_policy, eval_doc_cache_threshold_policy, eval_doc_system |
| eval-020 | 版本号 | 2 | eval_doc_conflict_policy |
| eval-023 | 上次提到的风险点最新评估 | 2 | eval_doc_project, eval_doc_system, eval_doc_media_policy, eval_doc_system, eval_doc_cache_threshold_policy |
| eval-005 | 会议纪要中的待办事项怎么抽取 | 1 | eval_doc_system, eval_doc_media_policy, eval_doc_access_policy, eval_doc_cache_threshold_policy, eval_doc_system |
| eval-014 | 扫描件表格审批状态 | 1 | eval_doc_media_policy, eval_doc_conflict_policy, eval_doc_order_policy, eval_doc_system, eval_doc_system |

## 噪音 chunk Top 5

| case | query | value | retrieved_doc_ids |
|---|---|---:|---|
| eval-003 | 项目风险有哪些 | 4 | eval_doc_project, eval_doc_system, eval_doc_system, eval_doc_media_policy, eval_doc_access_policy |
| eval-010 | 项目时间表和里程碑 | 4 | eval_doc_project, eval_doc_system, eval_doc_media_policy, eval_doc_store_city_policy, eval_doc_access_policy |
| eval-012 | 张三负责的工作和截止时间 | 4 | eval_doc_project, eval_doc_media_policy, eval_doc_store_city_policy, eval_doc_system, eval_doc_refund_policy |
| eval-019 | API认证安全风险 | 4 | eval_doc_system, eval_doc_api, eval_doc_access_policy, eval_doc_system, eval_doc_conflict_policy |
| eval-025 | 图片中的流程图步骤说明 | 4 | eval_doc_media_policy, eval_doc_project, eval_doc_order_policy, eval_doc_cache_threshold_policy, eval_doc_system |

## 不忠实答案 Top 5

| case | query | value | retrieved_doc_ids |
|---|---|---:|---|
| eval-001 | ZD-2024-003 制度的适用范围 | 0 | eval_doc_system, eval_doc_legacy_policy, eval_doc_project |
| eval-002 | API_KEY_HEADER 怎么使用 | 0 | eval_doc_api |
| eval-003 | 项目风险有哪些 | 0 | eval_doc_project, eval_doc_system, eval_doc_system, eval_doc_media_policy, eval_doc_access_policy |
| eval-004 | 文档纠错应该检查哪些方面 | 0 | eval_doc_system, eval_doc_system, eval_doc_conflict_policy, eval_doc_cache_threshold_policy, eval_doc_media_policy |
| eval-005 | 会议纪要中的待办事项怎么抽取 | 0 | eval_doc_system, eval_doc_media_policy, eval_doc_access_policy, eval_doc_cache_threshold_policy, eval_doc_system |
