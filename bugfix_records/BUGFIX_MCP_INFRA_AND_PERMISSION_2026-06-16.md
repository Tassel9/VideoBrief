# 2026-06-16 - MCP 基础设施配置补全 + 连接审批权限修复

### 基本信息

| 字段 | 内容 |
|---|---|
| 状态 | 已验证，已关闭 |
| 优先级 | P0 |
| 严重程度 | 阻塞 |
| 负责人 | 本地开发 |
| 关联 Issue | — |
| 关联 PR | 待定 |
| 影响版本 | main (2026-06-16 之前) |
| 修复版本 | main (2026-06-16) |
| 关联文档 | BUGFIX_LOG.md |

---

### 子问题 A：MCP Toolbox for Databases (PostgreSQL) 环境变量缺失

#### 问题现象

```
连接失败: MCP server test failed: MCP server stdout closed;
stderr: ERROR "unable to parse prebuilt tool configuration for 'postgres':
error parsing environment variables: environment variable not found: POSTGRES_PASSWORD"
→ 修复后又报: POSTGRESDATABASE → 最终确认需要 POSTGRES_DATABASE
```

#### 根因分析

1. `mcp_servers.json` 中 `toolbox-postgres` 的 `env: []` 为空，未向子进程传递 PG 连接变量
2. Docker 容器未包含 PostgreSQL 服务
3. 变量名使用了 `POSTGRES_DB`，但 MCP Toolbox 源码（`googleapis/mcp-toolbox`）实际读取 `POSTGRES_DATABASE`
4. 容器内 `POSTGRES_HOST` 写的是 `localhost`，实际应使用 Docker 网络服务名 `postgres`

#### 修复方案

| 文件 | 修改 |
|---|---|
| `.env` | 新增 `POSTGRES_HOST/PORT/USER/PASSWORD/DATABASE/DB` 六个变量 |
| `config/mcp_servers.json` | `toolbox-postgres` 的 `env` 补上 5 个 PG 变量名 |
| `docker-compose.yml` | 新增 `postgres` 服务 + docflow 容器内覆盖 `POSTGRES_HOST=postgres` + `POSTGRES_PORT=5432` + `POSTGRES_DATABASE` |

#### 验证

- `docker exec docflow-postgres pg_isready` → accepting connections
- `docker exec docflow-app sh -c 'echo $POSTGRES_DATABASE'` → `docflow`
- DocFlow health → healthy
- MCP Toolbox PostgreSQL prebuilt tools → 连接成功（29 tools）

---

### 子问题 B：Filesystem MCP 占位符路径不存在

#### 问题现象

```
Error accessing directory /path/to/allowed/files: Error:
ENOENT: no such file or directory, stat '/path/to/allowed/files'
```

#### 根因

`mcp_servers.json` 中 `filesystem` 服务器的 args 为 `/path/to/allowed/files`，是示例占位符路径，容器内不存在。

#### 修复

`mcp_servers.json` → 改为 `/app/data`（容器内实际存在且挂载了多个子目录）

#### 验证

- `docker exec docflow-app ls /app/data` → 正常列出 bm25/chroma/docflow/media/uploads 等目录

---

### 子问题 C：SQLite MCP 占位符路径 + uvx 命令缺失

#### 问题现象

```
stdio command not found: uvx
```

然后：
```
sqlite MCP 使用 test.db 占位符路径
```

#### 根因

1. `mcp_servers.json` 中 `sqlite` 服务器的 `command: "uvx"` 在容器内未安装
2. args 中的 `test.db` 是示例占位符

#### 修复

| 文件 | 修改 |
|---|---|
| `mcp_servers.json` | `test.db` → `/app/data/docflow/docflow.sqlite3` |
| `Dockerfile` | `pip install uv`（在 dependencies 阶段） |
| 容器热修复 | `docker exec -u root pip install uv --break-system-packages` |

#### 验证

- `docker exec docflow-app uvx --version` → `uvx 0.11.21`
- DB 路径容器内存在 → `ls /app/data/docflow/docflow.sqlite3` 正常

---

### 子问题 D：bilibili-search 连接审批拦截

#### 问题现象

Agent 回复：
```
B站搜索服务（bilibili-search）当前需要审批授权才能连接，我无法绕过此限制
```

#### 根因分析

1. `bilibili-search` 的 `trusted: false` → Agent 需要按信任级别走审批
2. **核心根因**：`connect_mcp` 工具在 `mcp/tool_manifest.py` 中的 DEFAULT_TOOL_MANIFESTS 配置了：
   - `requires_approval: True` — 每次调用都需要审批
   - `allowed_permission_levels: ["admin"]` — 仅管理员可调用
   - `risk_level: "high"` — 高风险标记
   
   当 Agent 尝试连接 bilibili 时，必须先调用 `connect_mcp` 工具，但该工具仅限管理员且需要审批，Agent（default 用户）直接被拒绝。

3. 日志证据：
```
mcp.approval.requested tool=connect_mcp approval_id=appr_38b4a67a8b854756
```

#### 修复方案

| 文件 | 修改 |
|---|---|
| `config/mcp_servers.json` | `bilibili-search` → `trusted: true` |
| `mcp/tool_manifest.py` | `connect_mcp` 的 `requires_approval: False`，`allowed_permission_levels: ["default", "admin"]`，`risk_level: medium`，`read_write: read`，`allowed_agents` 加入 `review` |

#### 验证

- 容器重启后日志无 `mcp.approval.requested tool=connect_mcp` 告警
- `mcp.connect.succeeded server=bilibili-search scope=_startup_:_global_ tools=3`
- Agent 可直接调用 `search_videos` 无需审批

---

### 影响范围

- DocFlow 全部 5 个 MCP 服务器配置完整性
- Docker Compose 服务编排（新增 PostgreSQL）
- Docker 镜像构建（新增 uv/uvx）
- MCP 工具连接审批管线

### 后续事项

- [x] 所有 MCP 服务器可正常连接
- [x] Dockerfile 已更新，下次 `docker compose build` 持久化 uvx
- [ ] 在生产部署前确认 PostgreSQL 密码安全性
- [ ] 考虑将 `mcp_servers.json` 中的 `tool_policy` 与 `mcp/tool_manifest.py` 中的 `DEFAULT_TOOL_MANIFESTS` 权限逻辑统一
