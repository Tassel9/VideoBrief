# Docker 启动功能缺口诊断报告

> **日期**：2026-06-11  
> **诊断方式**：静态代码分析（`docker-compose.yml` + `api/main.py` + `Dockerfile` + 各模块源码）  
> **状态**：待逐项验证 / 修复

---

## 一、总体架构

`docker-compose.yml` 定义 **6 个服务**：

| 服务 | 容器 | 端口 | 用途 |
|------|------|------|------|
| redis | `docflow-redis` | 6379 | 工作记忆 / 消息队列 |
| chromadb | `docflow-chromadb` | 8001→8000 | 向量数据库 / 情景记忆 |
| prometheus | `docflow-prometheus` | 9090 | 监控指标采集 |
| searxng | `docflow-searxng` | 8080 | 免费搜索后端 |
| docflow | `docflow-app` | 8010→8000 | 主应用 |
| nginx | `docflow-nginx` | 80 | 反向代理 |

---

## 二、主应用功能启动状态总览

以下基于 `api/main.py` 的 `lifespan` 启动逻辑，逐一核对每个功能模块的开关状态。

### ✅ 已启用的功能（环境变量已设为 1）

| # | 功能 | 环境变量 | compose 值 | 代码位置 |
|---|------|----------|-----------|----------|
| 1 | **Critic-Reviewer** 审查-修订闭环 | `CRITIC_ENABLED` | `1` | `main.py:149` |
| 2 | **LLM Supervisor** 任务分解+DAG | `SUPERVISOR_ENABLED` | `1` | `main.py:154` |
| 3 | **ExecutionRouter** 复杂度路由 | `ROUTER_ENABLED` | 默认 `1` | `main.py:159` |
| 4 | **SynthesisAgent** 并行综合 | `SYNTHESIS_ENABLED` | `1` | `main.py:173` |
| 5 | **Agent-as-Tool** Agent 互调 | `AGENT_TOOLS_ENABLED` | `1` | `main.py:178` |
| 6 | **Web 搜索**（DuckDuckGo） | `WEB_SEARCH_ENABLED` | 默认 `true` | `main.py:~310` |
| 7 | **混合检索**（BM25+向量） | `HYBRID_RETRIEVAL_ENABLED` | 默认 `true` | `main.py:~270` |

### ❌ 被显式关闭的功能

| # | 功能 | 环境变量 | 默认值 | 影响 |
|---|------|----------|--------|------|
| 1 | **ReAct 循环**（Agent 自主 Function Calling） | `REACT_LOOP_ENABLED` | `"0"` | Agent 不能自主调用检索工具，回退到旧的前置检索路径 |
| 2 | **文件工具**（写/读/编辑/列表/导出文档） | `FILE_TOOLS_ENABLED` | `"0"` | 5 个文件操作工具全部不注册 |
| 3 | **应用内 Prometheus exporter** | `PROMETHEUS_PORT` | `"0"` | 不在应用进程内暴露 metrics HTTP |

### ⚠️ 配置了但可能运行时失败的功能

| # | 功能 | 问题 | 严重度 |
|---|------|------|--------|
| 1 | **Web 搜索代理** | `WEB_SEARCH_PROXY=http://host.docker.internal:7897` — `host.docker.internal` 仅在 Docker Desktop（Windows/Mac）上解析，**Linux 宿主机无法解析** | 🟡 中 |
| 2 | **Document Worker** | 启动时包裹在 try/except 中，Redis 不可用时静默失败 | 🟡 中 |
| 3 | **混合检索 BM25** | 同样 try/except 包裹，`bm25_index` 构建失败时回退纯向量 | 🟢 低 |
| 4 | **多模态提取**（OCR/ASR/Caption） | 需要 `DASHSCOPE_API_KEY`，未配置则 `/multimodal/extract` 接口不可用 | 🟡 中 |

---

## 三、基础设施缺失

| # | 缺失项 | 详情 | 影响 |
|---|--------|------|------|
| 1 | **Grafana 可视化面板** | `docker-compose.yml` 中**完全没有 Grafana 服务定义**；`config/grafana/dashboards/` 和 `config/grafana/provisioning/` 均为空目录 | 无法可视化监控指标，只能裸看 Prometheus 表达式 |
| 2 | **Prometheus 告警规则** | `config/prometheus.yml` 中 `rule_files: ["alerts/*.yml"]`，但 `config/alerts/` 目录**为空** | 无告警规则，Prometheus 仅采集不发告警 |
| 3 | **Nginx HTTPS** | `config/nginx/ssl/` 目录存在但无证书文件 | 仅支持 HTTP 明文访问 |
| 4 | **SearXNG 配置** | `config/searxng/settings.yml` 使用默认配置，未针对中国大陆网络环境优化搜索引擎列表 | 搜索可能缓慢或失败 |

---

## 四、功能开关对照表（完整清单）

| 环境变量 | compose 值 | 默认值 | 当前有效值 | 功能 | 状态 |
|----------|-----------|--------|-----------|------|------|
| `CRITIC_ENABLED` | `1` | - | `1` | Critic-Reviewer 审查 | ✅ |
| `SUPERVISOR_ENABLED` | `1` | - | `1` | LLM Supervisor | ✅ |
| `SYNTHESIS_ENABLED` | `1` | - | `1` | SynthesisAgent | ✅ |
| `AGENT_TOOLS_ENABLED` | `1` | - | `1` | Agent-as-Tool | ✅ |
| `ROUTER_ENABLED` | 未设置 | `"1"` | `"1"` | ExecutionRouter | ✅ |
| `WEB_SEARCH_ENABLED` | 未设置 | `"true"` | `"true"` | DuckDuckGo 搜索 | ⚠️ 代理问题 |
| `HYBRID_RETRIEVAL_ENABLED` | 未设置 | `"true"` | `"true"` | BM25+向量混合检索 | ⚠️ 静默降级 |
| `REACT_LOOP_ENABLED` | 未设置 | `"0"` | `"0"` | ReAct 循环 | ❌ 关闭 |
| `FILE_TOOLS_ENABLED` | 未设置 | `"0"` | `"0"` | 文件读写工具 | ❌ 关闭 |
| `PROMETHEUS_PORT` | 未设置 | `"0"` | `"0"` | 应用内 metrics | ❌ 关闭 |
| `DASHSCOPE_API_KEY` | 未设置 | - | 空 | 多模态 OCR/ASR | ❌ 未配置 |

---

## 五、推荐修复优先级

| 优先级 | 项目 | 建议操作 |
|--------|------|----------|
| 🔴 P0 | **ReAct 循环关闭** | 代码注释写明"需要在独立环境中验证后再开启"——最核心的 Agent 自主工具调用能力缺失。需在测试环境验证后设 `REACT_LOOP_ENABLED=1` |
| 🔴 P0 | **Grafana 缺失** | 在 `docker-compose.yml` 中添加 Grafana 服务，配置 Prometheus 数据源和基础 Dashboard |
| 🟡 P1 | **Web 搜索代理不可用** | `host.docker.internal` 改为 `host-gateway` 或宿主机实际 IP；或为 Linux 添加 `extra_hosts` |
| 🟡 P1 | **Prometheus 告警规则为空** | 创建至少一条基础告警规则（如服务宕机、高延迟）到 `config/alerts/` |
| 🟡 P1 | **文件工具关闭** | 评估安全性后设 `FILE_TOOLS_ENABLED=1`，输出目录限制在 `./output/` |
| 🟢 P2 | **多模态 OCR/ASR** | 配置 `DASHSCOPE_API_KEY` |
| 🟢 P2 | **Nginx HTTPS** | 生成自签名证书或接入 Let's Encrypt |
| 🟢 P2 | **SearXNG 引擎优化** | 在 `config/searxng/settings.yml` 中添加国内可用的搜索引擎 |

---

## 六、验证方法

```bash
# 1. 查看容器启动状态
docker compose ps

# 2. 查看 docflow 主应用日志（关注 WARNING 行）
docker compose logs docflow | grep -E "WARNING|ERROR|已启用|未启用|失败"

# 3. 健康检查
curl http://localhost:8010/health
curl http://localhost:9090/-/healthy
curl http://localhost:8080/healthz
curl http://localhost/health

# 4. 检查各功能是否生效
curl http://localhost:8010/monitor          # 监控摘要
curl http://localhost:8010/metrics          # Prometheus 指标
curl http://localhost:8010/a2a/agent-cards  # Agent 能力卡片
curl http://localhost:8010/skills           # 已注册的 Skill 列表
```
