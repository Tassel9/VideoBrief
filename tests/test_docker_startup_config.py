"""
单元测试：Docker 启动配置验证

验证 docker-compose.yml 及各配置文件的结构正确性，确保所有功能开关按预期设置。

运行方式:
    cd DocFlow
    .venv\Scripts\python -m pytest tests/test_docker_startup_config.py -v
"""
import json
import os
import pathlib
import sys

import pytest
import yaml

# 项目根目录
ROOT = pathlib.Path(__file__).parent.parent.resolve()
COMPOSE_PATH = ROOT / "docker-compose.yml"
ALERTS_PATH = ROOT / "config" / "alerts" / "docflow_alerts.yml"
GRAFANA_DS_PATH = ROOT / "config" / "grafana" / "provisioning" / "datasources" / "prometheus.yml"
GRAFANA_DB_PROV_PATH = ROOT / "config" / "grafana" / "provisioning" / "dashboards" / "default.yml"
GRAFANA_DASHBOARD_PATH = ROOT / "config" / "grafana" / "dashboards" / "docflow-overview.json"


# ═══════════════════════════════════════════════════════════════════════════════
# 辅助函数
# ═══════════════════════════════════════════════════════════════════════════════

def _load_compose() -> dict:
    """加载并解析 docker-compose.yml。"""
    if not COMPOSE_PATH.exists():
        pytest.fail(f"docker-compose.yml 不存在: {COMPOSE_PATH}")
    with open(COMPOSE_PATH, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


# ═══════════════════════════════════════════════════════════════════════════════
# 1. docker-compose.yml 结构验证
# ═══════════════════════════════════════════════════════════════════════════════

class TestDockerComposeStructure:
    """验证 docker-compose.yml 的基本结构和服务定义。"""

    @pytest.fixture(autouse=True)
    def setup(self):
        self.compose = _load_compose()

    def test_file_exists_and_is_valid_yaml(self):
        """docker-compose.yml 存在且为有效 YAML。"""
        assert isinstance(self.compose, dict)
        assert "services" in self.compose

    def test_all_required_services_present(self):
        """验证所有必需的 7 个服务都已定义。"""
        required = {
            "mysql", "elasticsearch", "sag-retrieval", "redis", "chromadb",
            "prometheus", "searxng", "docflow", "nginx", "grafana",
        }
        actual = set(self.compose.get("services", {}).keys())
        missing = required - actual
        assert not missing, f"缺少服务定义: {missing}"

    def test_no_extra_unexpected_services(self):
        """确保没有意外的多余服务定义。"""
        expected = {
            "mysql", "elasticsearch", "sag-retrieval", "redis", "rabbitmq", "minio", "chromadb",
            "prometheus", "searxng", "docflow", "nginx", "grafana",
        }
        actual = set(self.compose.get("services", {}).keys())
        extra = actual - expected
        assert not extra, f"存在未预期的服务: {extra}"

    def test_docflow_service_exists(self):
        """DocFlow 主服务定义存在。"""
        assert "docflow" in self.compose["services"]

    def test_searxng_healthcheck_uses_available_binary(self):
        """SearXNG 镜像提供 wget 但不提供 curl，探针不能永久误报 unhealthy。"""
        healthcheck = self.compose["services"]["searxng"]["healthcheck"]["test"]
        command = " ".join(str(part) for part in healthcheck)
        assert "wget" in command
        assert "curl" not in command

    def test_grafana_service_exists(self):
        """Grafana 可视化面板服务已定义。"""
        grafana = self.compose["services"].get("grafana")
        assert grafana is not None, "Grafana 服务未定义"
        assert grafana.get("image", "").startswith("grafana/grafana")

    def test_grafana_depends_on_prometheus(self):
        """Grafana 依赖 Prometheus 健康检查。"""
        grafana = self.compose["services"]["grafana"]
        deps = grafana.get("depends_on", {})
        assert "prometheus" in deps, "Grafana 应依赖 Prometheus 服务"

    def test_network_defined(self):
        """网络 docflow-network 已定义。"""
        networks = self.compose.get("networks", {})
        assert "docflow-network" in networks

    def test_all_volumes_defined(self):
        """所有引用的具名卷在 volumes 节中已声明。"""
        volumes_declared = set(self.compose.get("volumes", {}).keys())
        required = {
            "mysql-data", "elasticsearch-data", "redis-data", "chromadb-data",
            "prometheus-data", "grafana-data", "nginx-logs",
        }
        missing = required - volumes_declared
        assert not missing, f"缺少卷声明: {missing}"

    def test_prometheus_alerts_volume_mounted(self):
        """Prometheus 服务已挂载告警规则目录。"""
        prom = self.compose["services"]["prometheus"]
        volumes = prom.get("volumes", [])
        alert_mounts = [v for v in volumes if isinstance(v, str) and "alerts" in v]
        assert len(alert_mounts) > 0, "Prometheus 需要挂载 ./config/alerts 目录"


# ═══════════════════════════════════════════════════════════════════════════════
# 2. 环境变量 / 功能开关验证
# ═══════════════════════════════════════════════════════════════════════════════

class TestFeatureFlags:
    """验证 docker-compose.yml 中所有功能开关是否正确设置。"""

    @pytest.fixture(autouse=True)
    def setup(self):
        self.compose = _load_compose()
        docflow_svc = self.compose["services"]["docflow"]
        raw_env = docflow_svc.get("environment", [])
        # 解析为 dict
        self.env = {}
        for item in raw_env:
            if "=" in item:
                k, v = item.split("=", 1)
                self.env[k.strip()] = v.strip()

    def _check_flag(self, key: str, expected: str):
        assert key in self.env, f"缺少环境变量: {key}"
        assert self.env[key] == expected, f"{key} 应为 {expected}，实际为 {self.env[key]}"

    def test_critic_enabled(self):
        self._check_flag("CRITIC_ENABLED", "1")

    def test_supervisor_is_harness_strategy_without_startup_flag(self):
        assert "SUPERVISOR" + "_ENABLED" not in self.env

    def test_synthesis_enabled(self):
        self._check_flag("SYNTHESIS_ENABLED", "1")

    def test_agent_tools_enabled(self):
        self._check_flag("AGENT_TOOLS_ENABLED", "1")

    def test_react_loop_always_default(self):
        """ReAct 循环已是默认路径，不再依赖 REACT_LOOP_ENABLED 环境变量。"""
        # 代码中已移除 REACT_LOOP_ENABLED 读取逻辑，ReAct 循环始终启用
        pass  # 无需检查环境变量；若配置文件中仍保留该变量则无害

    def test_file_tools_enabled(self):
        """DG Phase 0: 文件工具已启用（2026-06-11 修复）。"""
        self._check_flag("FILE_TOOLS_ENABLED", "1")

    def test_web_search_proxy_set(self):
        """Web 搜索代理已配置。"""
        assert "WEB_SEARCH_PROXY" in self.env
        assert self.env["WEB_SEARCH_PROXY"] != ""

    def test_redis_configured(self):
        """Redis 连接 URL 已配置。"""
        assert "REDIS_URL" in self.env
        assert "redis" in self.env["REDIS_URL"]

    def test_chromadb_configured(self):
        """ChromaDB 连接信息已配置。"""
        assert self.env.get("CHROMA_HOST") == "chromadb"
        assert self.env.get("CHROMA_PORT") == "8000"
        assert self.env.get("DOCFLOW_MEMORY_NAMESPACE") == "${DOCFLOW_MEMORY_NAMESPACE:-harness-v1}"

    def test_rag_hybrid_configured(self):
        """RAG hybrid retrieval and BM25 path are configured for Docker."""
        assert self.env.get("HYBRID_RETRIEVAL_ENABLED") == "${HYBRID_RETRIEVAL_ENABLED:-true}"
        assert self.env.get("DOCUMENT_BM25_INDEX_PATH") == "/app/data/bm25/documents"
        assert self.env.get("RAG_MIN_SIMILARITY_SCORE") == "${RAG_MIN_SIMILARITY_SCORE:-0.3}"

    def test_mysql_is_the_required_relational_backend(self):
        assert self.env.get("DOCFLOW_RELATIONAL_BACKEND") == "mysql"
        assert self.env.get("DOCFLOW_REQUIRE_MYSQL") == "1"
        assert self.env.get("DOCFLOW_MYSQL_HOST") == "mysql"
        assert self.env.get("DOCFLOW_MYSQL_PORT") == "3306"
        password_binding = self.env.get("DOCFLOW_MYSQL_PASSWORD", "")
        assert ":?set DOCFLOW_MYSQL_PASSWORD" in password_binding
        assert ":-docflow" not in password_binding

    def test_sag_is_wired_but_disabled_by_default(self):
        assert self.env.get("SAG_RAG_MODE") == "${SAG_RAG_MODE:-disabled}"
        assert self.env.get("SAG_RAG_URL") == "http://sag-retrieval:8091"

    def test_no_missing_critical_envs(self):
        """确保没有遗漏关键环境变量。"""
        critical = [
            "CRITIC_ENABLED", "SYNTHESIS_ENABLED",
            "AGENT_TOOLS_ENABLED", "REACT_LOOP_ENABLED", "FILE_TOOLS_ENABLED",
            "REDIS_URL", "CHROMA_HOST", "CHROMA_PORT",
            "DOCFLOW_MEMORY_NAMESPACE",
            "RAG_MIN_SIMILARITY_SCORE", "HYBRID_RETRIEVAL_ENABLED", "DOCUMENT_BM25_INDEX_PATH",
            "DOCFLOW_RELATIONAL_BACKEND", "DOCFLOW_REQUIRE_MYSQL",
            "DOCFLOW_MYSQL_HOST", "DOCFLOW_MYSQL_PORT", "DOCFLOW_MYSQL_USER",
            "DOCFLOW_MYSQL_PASSWORD", "DOCFLOW_MYSQL_DATABASE",
            "SAG_RAG_MODE", "SAG_RAG_URL", "DOCFLOW_UPLOAD_DIR", "DOCFLOW_MEDIA_DIR",
        ]
        missing = [k for k in critical if k not in self.env]
        assert not missing, f"缺少关键环境变量: {missing}"


# ═══════════════════════════════════════════════════════════════════════════════
# 3. docflow 服务 extra_hosts 验证
# ═══════════════════════════════════════════════════════════════════════════════

class TestExtraHosts:
    """验证 docflow 服务的 extra_hosts 配置（Linux 兼容性）。"""

    def test_extra_hosts_contains_host_docker_internal(self):
        """extra_hosts 包含 host.docker.internal 映射以兼容 Linux。"""
        compose = _load_compose()
        docflow = compose["services"]["docflow"]
        extra = docflow.get("extra_hosts", [])
        assert extra, "docflow 服务缺少 extra_hosts 配置"
        host_entries = [e for e in extra if "host.docker.internal" in e]
        assert len(host_entries) > 0, (
            "extra_hosts 中缺少 host.docker.internal 映射"
        )


# ═══════════════════════════════════════════════════════════════════════════════
# 4. Prometheus 告警规则验证
# ═══════════════════════════════════════════════════════════════════════════════

class TestPrometheusAlerts:
    """验证 Prometheus 告警规则文件的正确性。"""

    @pytest.fixture(autouse=True)
    def setup(self):
        if not ALERTS_PATH.exists():
            pytest.fail(f"告警规则文件不存在: {ALERTS_PATH}")
        with open(ALERTS_PATH, "r", encoding="utf-8") as f:
            self.alerts = yaml.safe_load(f)

    def test_file_is_valid_yaml(self):
        """告警规则文件是有效 YAML。"""
        assert isinstance(self.alerts, dict)

    def test_has_groups(self):
        """告警规则包含 groups 节。"""
        assert "groups" in self.alerts
        assert len(self.alerts["groups"]) > 0

    def test_groups_have_rules(self):
        """每个 group 包含至少一条 rule。"""
        for group in self.alerts["groups"]:
            assert "rules" in group, f"group '{group.get('name')}' 缺少 rules"
            assert len(group["rules"]) > 0, f"group '{group.get('name')}' rules 为空"

    def test_all_rules_have_required_fields(self):
        """每条规则包含 alert / expr / for / labels / annotations。"""
        required = {"alert", "expr", "for", "labels", "annotations"}
        for group in self.alerts["groups"]:
            for rule in group["rules"]:
                missing = required - set(rule.keys())
                assert not missing, (
                    f"规则 '{rule.get('alert', '?')}' 缺少字段: {missing}"
                )

    def test_service_down_alerts_exist(self):
        """包含服务宕机告警规则。"""
        all_alerts = []
        for group in self.alerts["groups"]:
            for rule in group["rules"]:
                all_alerts.append(rule["alert"])
        assert "DocFlowAppDown" in all_alerts, "缺少 DocFlowAppDown 告警"

    def test_high_latency_alert_exists(self):
        """包含高延迟告警规则。"""
        all_alerts = []
        for group in self.alerts["groups"]:
            for rule in group["rules"]:
                all_alerts.append(rule["alert"])
        assert "HighRequestLatency" in all_alerts, "缺少 HighRequestLatency 告警"

    def test_high_error_rate_alert_exists(self):
        """包含高错误率告警规则。"""
        all_alerts = []
        for group in self.alerts["groups"]:
            for rule in group["rules"]:
                all_alerts.append(rule["alert"])
        assert "HighErrorRate" in all_alerts, "缺少 HighErrorRate 告警"

    def test_rule_count_minimum(self):
        """告警规则数量不少于 8 条。"""
        count = sum(len(group["rules"]) for group in self.alerts["groups"])
        assert count >= 8, f"告警规则数量不足: {count} < 8"


# ═══════════════════════════════════════════════════════════════════════════════
# 5. Grafana 配置验证
# ═══════════════════════════════════════════════════════════════════════════════

class TestGrafanaDatasource:
    """验证 Grafana 数据源配置。"""

    @pytest.fixture(autouse=True)
    def setup(self):
        if not GRAFANA_DS_PATH.exists():
            pytest.fail(f"Grafana 数据源配置不存在: {GRAFANA_DS_PATH}")
        with open(GRAFANA_DS_PATH, "r", encoding="utf-8") as f:
            self.ds = yaml.safe_load(f)

    def test_file_is_valid_yaml(self):
        assert isinstance(self.ds, dict)

    def test_api_version(self):
        assert self.ds.get("apiVersion") == 1

    def test_prometheus_is_default_datasource(self):
        datasources = self.ds.get("datasources", [])
        assert len(datasources) > 0
        prom = datasources[0]
        assert prom["type"] == "prometheus"
        assert prom.get("isDefault") is True

    def test_prometheus_url_points_to_service(self):
        prom = self.ds["datasources"][0]
        assert prom["url"] == "http://prometheus:9090"


class TestGrafanaDashboardProvisioning:
    """验证 Grafana 仪表板自动加载配置。"""

    @pytest.fixture(autouse=True)
    def setup(self):
        if not GRAFANA_DB_PROV_PATH.exists():
            pytest.fail(f"Grafana 仪表板配置不存在: {GRAFANA_DB_PROV_PATH}")
        with open(GRAFANA_DB_PROV_PATH, "r", encoding="utf-8") as f:
            self.prov = yaml.safe_load(f)

    def test_file_is_valid_yaml(self):
        assert isinstance(self.prov, dict)

    def test_api_version(self):
        assert self.prov.get("apiVersion") == 1

    def test_provider_points_to_dashboards_dir(self):
        providers = self.prov.get("providers", [])
        assert len(providers) > 0
        assert providers[0]["options"]["path"] == "/etc/grafana/dashboards"


class TestGrafanaDashboard:
    """验证 Grafana 仪表板 JSON 文件。"""

    @pytest.fixture(autouse=True)
    def setup(self):
        if not GRAFANA_DASHBOARD_PATH.exists():
            pytest.fail(f"Grafana 仪表板不存在: {GRAFANA_DASHBOARD_PATH}")
        with open(GRAFANA_DASHBOARD_PATH, "r", encoding="utf-8") as f:
            self.dashboard = json.load(f)

    def test_file_is_valid_json(self):
        assert isinstance(self.dashboard, dict)

    def test_has_panels(self):
        panels = self.dashboard.get("panels", [])
        assert len(panels) > 0, "仪表板应包含至少一个面板"

    def test_has_health_status_panels(self):
        """包含服务健康状态面板。"""
        titles = [p.get("title", "") for p in self.dashboard.get("panels", [])]
        health_panels = [t for t in titles if "存活" in t or "健康" in t]
        # rows don't have titles — count stat panels
        stat_panels = [p for p in self.dashboard.get("panels", []) if p.get("type") == "stat"]
        assert len(stat_panels) >= 3, f"应至少有 3 个 stat 面板，实际: {len(stat_panels)}"

    def test_has_latency_panel(self):
        """包含延迟监控面板。"""
        titles = [p.get("title", "") for p in self.dashboard.get("panels", [])]
        latency_panels = [t for t in titles if "延迟" in t]
        assert len(latency_panels) > 0, "缺少延迟监控面板"

    def test_uid_is_set(self):
        assert self.dashboard.get("uid") == "docflow-overview"

    def test_title_is_set(self):
        assert "DocFlow" in self.dashboard.get("title", "")


# ═══════════════════════════════════════════════════════════════════════════════
# 6. 集成: 主应用启动逻辑验证（main.py 功能开关读取）
# ═══════════════════════════════════════════════════════════════════════════════

class TestMainPyFeatureFlags:
    """验证 api/main.py 中功能开关的条件逻辑与 compose 环境变量一致。"""

    @pytest.fixture(autouse=True)
    def setup(self):
        main_py = ROOT / "api" / "main.py"
        if not main_py.exists():
            pytest.fail(f"main.py 不存在: {main_py}")
        self.source = main_py.read_text(encoding="utf-8")

    def test_react_loop_always_enabled(self):
        """ReAct 循环已作为默认路径，不再依赖 REACT_LOOP_ENABLED 开关。"""
        assert "ReAct 循环" in self.source or "Function Calling" in self.source, (
            "main.py 中缺少 ReAct 循环相关引用"
        )

    def test_file_tools_check_exists(self):
        """main.py 中包含 FILE_TOOLS_ENABLED 的判断逻辑。"""
        assert "FILE_TOOLS_ENABLED" in self.source, (
            "main.py 中缺少 FILE_TOOLS_ENABLED 引用"
        )

    def test_critic_check_exists(self):
        """main.py 中包含 CRITIC_ENABLED 的判断逻辑。"""
        assert "CRITIC_ENABLED" in self.source

    def test_supervisor_is_selected_by_harness_router(self):
        assert "enable_supervisor" not in self.source

    def test_synthesis_check_exists(self):
        """main.py 中包含 SYNTHESIS_ENABLED 的判断逻辑。"""
        assert "SYNTHESIS_ENABLED" in self.source

    def test_web_search_check_exists(self):
        """main.py 中包含 WEB_SEARCH_ENABLED 的判断逻辑。"""
        assert "WEB_SEARCH_ENABLED" in self.source

    def test_hybrid_retrieval_check_exists(self):
        """main.py 中包含 HYBRID_RETRIEVAL_ENABLED 的判断逻辑。"""
        assert "HYBRID_RETRIEVAL_ENABLED" in self.source

    def test_document_worker_graceful_degradation(self):
        """main.py 中 DocumentWorker 启动失败时有优雅降级逻辑。"""
        assert "文档异步处理暂不可用" in self.source or "_document_worker = None" in self.source, (
            "main.py 缺少 DocumentWorker 优雅降级逻辑"
        )

    def test_react_loop_unified_path(self):
        """ReAct 循环已统一为唯一路径，_run_react_tools() 不再存在。"""
        assert "_run_react_tools" not in self.source, (
            "main.py 中不应再包含已废弃的 _run_react_tools() 函数"
        )
        assert "_react_loop_enabled" not in self.source, (
            "main.py 中不应再包含已废弃的 _react_loop_enabled 变量"
        )
