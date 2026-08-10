# 知识自更新闭环实施与验证结果

日期：2026-07-28

状态：离线/候选态 MVP 已完成；在线知识注入未启用

## 1. 结论

DocFlow 已形成可运行的“Git diff 知识提取 → Wiki Checker 规范校验 → STAGED Wiki → Document-only / Document+Wiki 成对评测 → 保留或回滚”闭环。

该闭环面向日常实习项目演示，不以生产上线为验收条件。它证明候选知识不会因 Agent 自报成功直接生效，并能够用冻结 case 验证新增 Wiki 是否带来检索收益。

## 2. 实现证据

- 关系型 Event/Candidate/Validation/Wiki/Eval Store 支持 Docker MySQL 和 hermetic SQLite 单测；
- Event 具备 `idempotency_key` 唯一约束以及 trace/run/task/source/evidence 回链；
- Candidate 具备规范化身份、内容 hash、revision 和状态；
- Validation Report 绑定 Candidate revision/hash/policy；
- Wiki Revision 保存 Claim 和 Git diff/source refs，tenant 作用域检索；
- 成对评测保存 dataset hash、两臂指标、逐 case 结果、决策和回滚原因；服务层对 `rollback` 判定自动停用对应 Wiki revision；
- FastAPI 提供写入、查询、显式 staging 和 Wiki 检索端点；
- `/admin/runtime-capabilities` 区分实现状态、有效 mode、依赖和在线注入状态。

## 3. 验证结果

```text
知识闭环专项：11 passed
受影响基础设施回归：114 passed
配置与运行能力专项：74 passed
后端全量：1847 passed, 1 skipped, 9 subtests passed
示例闭环：candidate_count=1, staged_wiki=1, decision=keep_staged
```

示例是固定小型演示集，只证明链路和评测决策可复现，不应描述为真实业务质量提升或生产收益。

Docker/MySQL 最终验证：主镜像重建后 `docflow-app` 为 healthy；容器内以 `--backend configured` 执行得到 `backend=mysql / decision=keep_staged / applied_action=keep_staged / candidate_count=1 / staged_wiki=1 / scope_leakage=0`。运行能力快照为 `candidate_only/enabled`，依赖全部启用，`auto_promotion_enabled=false`、`online_injection_enabled=false`。回滚使用 expected-revision 检查，页面已出现新版本时 fail-closed，避免误回滚。

Docker 首轮使用自定义 tenant 时，固定 demo 语料未跟随 CLI tenant，门禁检测到 `scope_leakage=1` 并自动 rollback。Runner 已改为以 CLI tenant 作为语料权威 tenant，并新增跨租户强制回滚单测；上述最终 MySQL 结果为修复后复测。

## 4. 安全与边界

- `AGENT_EVOLUTION_MODE=candidate_only` 默认不自动创建 Active 知识；
- `AGENT_EVOLUTION_AUTO_PROMOTION_ENABLED=0`；
- `HITL_KNOWLEDGE_PROMOTION_ENABLED=0`；
- Wiki 检索保持独立，不注入线上 Document RAG；
- `SAG_RAG_MODE` 的生产门禁状态不因本功能改变；
- 生产 Shadow、Canary、独立 LLM Judge、长期稳定性和实体派生数据 GC 不属于本次实习项目 MVP。

本机主 Compose 固定使用 production OIDC。此次本地容器重建使用 fail-closed 的 `.invalid` OIDC 占位地址恢复健康，不会接受真实 token；若需要从浏览器调用认证 API，仍须配置真实 `DOCFLOW_OIDC_ISSUER/AUDIENCE/JWKS_URL`。该项不影响容器内 CLI/MySQL 演示，但不能描述为真实登录链路已验证。
