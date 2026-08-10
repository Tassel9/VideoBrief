# Agent Harness 工程验证报告

日期：2026-07-28
结论：核心工程验证通过；生产发布 Gate 仍为未完成

## 1. 验证对象

- 唯一 `agents/harness/runtime.py`；
- CapabilitySnapshot 与类型化 Middleware；
- ToolManager + durable HITL/checkpoint/ledger 接入；
- `harness-v1` Redis/ChromaDB namespace 与白名单 MigrationManifest；
- EvalRegistry、ImpactAnalyzer、隔离 Runner、Eval Integrity 与 GateDecision；
- 旧 Runtime/Hook/审批 API/配置退役；
- 本地 Docker 镜像与运行容器代码同步。

## 2. 自动化结果

| 验证 | 命令/范围 | 结果 |
|---|---|---|
| 后端全量 | `python -m pytest -q` | `1829 passed, 1 skipped, 9 subtests passed`，68.79s |
| Harness 焦点 | Runtime/Memory/Eval/Retirement/HITL/Tool error | `32 passed` |
| Python 编译 | `python -m compileall -q agents evaluation memory api scripts` | passed |
| 退役扫描 | `python scripts/verify_harness_retirement.py` | passed |
| 变更计划 | runtime + memory namespace 显式 ChangeSet | 正确选择 `harness_contract` 与 `memory_isolation` |
| 前端测试 | Vitest | `45 passed` |
| 前端静态检查 | ESLint | passed |
| 前端生产构建 | TypeScript + Vite | passed |
| Compose 静态解析 | production / development / evaluation | passed |

## 3. Docker 结果

完整 production 冷构建已执行，但现有依赖解析产生约 10GB 的 Torch/CUDA 层，随后 ONNX S3 下载在 BuildKit 网络中只有约 30KB/s；在合理验证窗口内未完成，因此该次冷构建被主动停止，不能登记为通过。

为完成用户要求的本地 Docker 代码同步，新增 `Dockerfile.sync`，复用本机此前完整构建的 `docflow-docflow:latest` 依赖/模型缓存，先清空基础镜像的 `/app`，再复制当前仓库并执行 Retirement Verifier。该路径验证结果：

- 同步镜像：`docflow-docflow:harness-sync-final`，并已标记为本地 `docflow-docflow:latest`；
- 最终镜像以本地 `docflow-docflow:latest` tag 交付；运行时 digest 使用 `docker inspect docflow-app --format '{{.Image}}'` 核对，避免报告自身进入镜像后造成自引用漂移；
- 镜像内 Retirement Verifier：passed；
- 镜像内 `AgentHarness` import、旧 Runtime 文件不存在、Redis/Chroma namespace 构造：passed；
- 本地 Compose 管理的 `docflow-app` 已切换到同一 digest，复用现有 MySQL/Redis/Chroma 和持久卷；
- 容器状态：running / healthy，`GET /health` 返回 `healthy`；
- 本地缺少真实 OIDC issuer/audience/JWKS，本次仅用命令级 validation-only OIDC 值通过生产启动门禁；未验证登录或受保护 API，不可作为生产认证证据；
- 容器内 OpenAPI 投影共 76 条 path，旧 `/permissions/*`、`/approvals/*` 为零，`/human-gates/*` 与 `/agent-runs/*` 存在；
- 旧环境变量启动门禁实测有效：带旧 DAG 变量的 `.env` 容器被 fail-fast 拒绝；随后仅将本机 `.env` 的该非敏感键迁移为 `AGENT_HARNESS_DAG_EXECUTION_MODE=isolated`，标准 `docker compose up --no-build docflow` 启动并达到 healthy。密钥值未输出或写入受版本控制文件。

`Dockerfile.sync` 只证明当前代码与本地容器同步，不重新解析依赖，不能替代 CI/Release 完整 production 冷构建和供应链验证。

## 4. 存储隔离结果

- ChromaDB 管理 API 可见 `5` 个 `harness-v1__*` collection，证明新 Runtime 已创建并使用版本化 collection；
- 管理 API 同时仍可见 `5` 个无版本历史 collection；运行时代码只通过 `memory.namespace` 构造新名称，不会正常读取旧 collection，但物理历史数据尚未删除；
- 未擅自清理历史 collection。发布前需先生成/审批 MigrationManifest、备份、重建派生索引并执行负向读取验证，再决定隔离或删除；
- 本轮没有执行真实历史 Redis/Checkpoint/Trace 数据迁移，也不宣称旧物理 namespace 已清零。

## 5. 未关闭的 Release Gate

1. 隔离 base/candidate 制品的正式成对 Eval 报告与阈值冻结；
2. Impact Analyzer 对 frozen diff 的选择召回率/过度执行率；
3. 真实流量 Shadow、Canary、P95、Token/成本和人工签字；
4. crash/resume 与高风险副作用 ledger 的发布级故障演练；
5. 上一签名镜像 + 匹配数据库/Artifact/keyring/namespace 备份的回滚演练；
6. 旧 Chroma/Redis/Checkpoint/Trace 物理 namespace 的审批处置；
7. CI/Release 环境中的完整 production 冷构建。

因此当前可表述为“Agent Harness 核心工程完成并通过回归与本地容器验证”，不能表述为“生产自动验证闭环已完成”或“已通过 Shadow/Canary”。
