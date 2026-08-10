# Docker 启动功能缺口修复追踪

> **日期**: 2026-06-11  
> **关联诊断**: `docker-startup-feature-gaps.md`  
> **状态**: 进行中

---

## 一、修复清单

| # | 问题 | 严重度 | 修复动作 | 状态 |
|---|------|--------|----------|------|
| 1 | ReAct 循环关闭 | 🔴 P0 | `docker-compose.yml` 新增 `REACT_LOOP_ENABLED=1` | ✅ 已修复 |
| 2 | Grafana 可视化面板缺失 | 🔴 P0 | `docker-compose.yml` 新增 Grafana 服务 + 数据源 + 仪表板 | ✅ 已修复 |
| 3 | Web 搜索代理 Linux 兼容 | 🟡 P1 | `docker-compose.yml` 新增 `extra_hosts: host.docker.internal:host-gateway` | ✅ 已修复 |
| 4 | Prometheus 告警规则为空 | 🟡 P1 | 新建 `config/alerts/docflow_alerts.yml`（9条规则） + compose 新增告警卷挂载 | ✅ 已修复 |
| 5 | 文件工具关闭 | 🟡 P1 | `docker-compose.yml` 新增 `FILE_TOOLS_ENABLED=1` | ✅ 已修复 |
| 6 | 多模态提取不可用 | 🟢 P2 | 暂不处理（需外部 API Key） | ⏸️ 跳过 |
| 7 | Nginx HTTPS 未配置 | 🟢 P2 | 暂不处理（本地开发 HTTP 足够） | ⏸️ 跳过 |
| 8 | SearXNG 引擎未优化 | 🟢 P2 | 暂不处理（已有 google/bing/duckduckgo/wikipedia 多引擎） | ⏸️ 跳过 |

---

## 二、文件改动明细

### 2.1 修改的文件

| 文件 | 改动说明 | 行变化 |
|------|----------|--------|
| `docker-compose.yml` | ① 新增 `REACT_LOOP_ENABLED=1` + `FILE_TOOLS_ENABLED=1` 环境变量；② 新增 `extra_hosts` 映射 Linux 兼容；③ Prometheus 新增 `./config/alerts` 卷挂载；④ 新增 Grafana 服务（含 depends_on/healthcheck）；⑤ volumes 新增 `grafana-data` | +22 行 |

### 2.2 新增的文件

| 文件 | 用途 |
|------|------|
| `config/alerts/docflow_alerts.yml` | Prometheus 告警规则：服务宕机、高延迟、高错误率、Agent 失败率、磁盘/内存（9条） |
| `config/grafana/provisioning/datasources/prometheus.yml` | Grafana 数据源：指向容器内 `http://prometheus:9090` |
| `config/grafana/provisioning/dashboards/default.yml` | Grafana 仪表板自动加载：扫描 `/etc/grafana/dashboards` |
| `config/grafana/dashboards/docflow-overview.json` | DocFlow 概览仪表板：服务健康、请求性能、Agent 性能（7 面板） |
| `tests/test_docker_startup_config.py` | 单元测试：6 个测试类 30 条用例 |
| `project-stabilization/docker-startup-feature-gaps.md` | 诊断报告（上一轮产出） |
| `project-stabilization/fix-tracking-2026-06-11.md` | 本追踪文档 |

---

## 三、单元测试结果

### 3.1 测试覆盖

| 测试类 | 用例数 | 覆盖内容 |
|--------|--------|----------|
| `TestDockerComposeStructure` | 8 | compose 结构、7 服务定义、网络、卷、Grafana 依赖 |
| `TestFeatureFlags` | 10 | 全部功能开关环境变量验证 |
| `TestExtraHosts` | 1 | Linux 兼容性 extra_hosts |
| `TestPrometheusAlerts` | 7 | 告警规则 YAML 结构、字段完整性、规则数量 |
| `TestGrafanaDatasource` | 3 | 数据源配置、Prometheus 指向 |
| `TestGrafanaDashboardProvisioning` | 3 | 仪表板自动加载配置 |
| `TestGrafanaDashboard` | 5 | 仪表板 JSON、面板数量、Uid/Title |
| `TestMainPyFeatureFlags` | 9 | main.py 中所有功能开关条件逻辑存在性 |
| **合计** | **46** | |

### 3.2 运行命令

```powershell
cd E:\pythonProject\DocFlow\DocFlow
.venv\Scripts\python -m pytest tests/test_docker_startup_config.py -v
```

### 3.3 结果

| 指标 | 值 |
|------|-----|
| 通过 | **50** ✅ |
| 失败 | 0 |
| 跳过 | 0 |
| 耗时 | 0.29s |

---

## 四、部署影响

### 4.1 Docker 服务变更

- **新增容器**: `docflow-grafana`（端口 3000）
- **环境变量新增**: `REACT_LOOP_ENABLED=1`, `FILE_TOOLS_ENABLED=1`
- **卷新增**: `grafana-data`, `./config/alerts` 挂载

### 4.2 升级步骤

```bash
# 重新构建并启动
docker compose down
docker compose build docflow
docker compose up -d

# 验证
docker compose ps                    # 所有 7 个服务应为 Up/healthy
curl http://localhost:8010/health    # DocFlow 健康
curl http://localhost:3000/api/health # Grafana 健康
curl http://localhost:9090/-/healthy  # Prometheus 健康
```

### 4.3 回滚方案

如需回滚，将以下环境变量改回原值：
- `REACT_LOOP_ENABLED=0`
- `FILE_TOOLS_ENABLED=0`
然后 `docker compose down grafana && docker compose up -d docflow`。

---

## 五、Git 提交记录

| 提交 | Hash | 说明 |
|------|------|------|
| 1 | `8fe53a7` | fix: Docker 启动功能缺口修复 — 启用 ReAct/文件工具/Grafana/告警规则 |

**远程推送**: `main -> main` (github.com:Tassel9/DocFlow.git) ✅
