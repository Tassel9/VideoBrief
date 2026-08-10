# Bugfix Plans

本目录专门存放 Bug 修复计划。

约定：

- `bugfix_records/` 记录问题现象、复现步骤、根因证据、修复结果和验证记录。
- `doc/bugfix/` 记录可执行修复计划、阶段拆分、文件清单、测试清单和验收标准。
- 每份计划必须区分“当前代码事实”和“目标修复状态”，不能把待实现能力写成已实现能力。
- 一个 P0/P1 Bug 优先对应一份独立计划，文件名使用大写英文主题加日期，例如 `DOCUMENT_CONTEXT_SESSION_ISOLATION_PLAN_2026-06-15.md`。
- 计划应列出受影响文件、迁移策略、缓存/权限/测试影响，以及修复完成后的文档回写清单。
- 当修复完成后，在对应计划中更新执行状态，并回写 `bugfix_records/BUGFIX_LOG.md` 和具体 bug 记录。

## 当前计划

| 日期 | 计划 | 状态 | 对应记录 |
|---|---|---|---|
| 2026-06-15 | `DOCUMENT_CONTEXT_SESSION_ISOLATION_PLAN_2026-06-15.md` | 已完成，已验证 | `bugfix_records/BUGFIX_DOCUMENT_CONTEXT_AND_SESSION_ISOLATION_2026-06-15.md` |
