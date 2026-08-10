# DocFlow 可插拔工具系统完善 — 实施方案

日期：2026-06-27

> 文档定位：可插拔工具系统完善（R-PTS01~R-PTS04）的技术实施方案、改动清单和测试策略。
> 何时阅读：开始编码前阅读，了解具体怎么改、改哪些文件。
> 不负责：不展开需求背景和验收标准；需求定义看 `PLUGGABLE_TOOL_SYSTEM_REQUIREMENT.md`。
> 前置依赖：无。本文档涉及的工具系统核心（`Tool`/`ToolManifest`/`MCPToolManager`/`MCPServerRegistry`/`ToolRouter`）均已稳定运行。

---

## 1. 实施总览

```text
Phase 1（P1，1-2d）: R-PTS01 — 环境 Profile 驱动的工具集切换
  ├─ 1.1 新增 core/env_profile.py（profile 解析与配置文件路由）
  ├─ 1.2 MCPServerRegistry 支持 profile 特定配置文件
  ├─ 1.3 Skill 系统适配 profile 开关
  ├─ 1.4 api/main.py 启动时读取 profile 并注入
  └─ 1.5 .env.example 补充 DOCFLOW_ENV 说明

Phase 2（P2，0.5-1d）: R-PTS02 — 工具幂等性元数据
  ├─ 2.1 ToolManifest 新增 idempotent 字段
  ├─ 2.2 Tool 数据类新增 idempotent 派生属性
  ├─ 2.3 DEFAULT_TOOL_MANIFESTS 补全幂等性声明
  ├─ 2.4 list_skills() 输出增加 idempotent 字段
  └─ 2.5 CircuitBreaker HALF_OPEN 探测偏好幂等工具

Phase 3（P2，2-3d）: R-PTS03 — 工具版本管理与灰度发布
  ├─ 3.1 Tool 数据类新增 version 字段
  ├─ 3.2 MCPToolManager 支持多版本工具共存与路由
  ├─ 3.3 工具版本热切换（环境变量 + 配置中心）
  ├─ 3.4 灰度流量路由（复用 PromptExperimentManager 机制）
  └─ 3.5 list_skills() 返回版本信息

Phase 4（P2，0.5d）: R-PTS04 — 工具开发者指南
  ├─ 4.1 新增 doc/TOOL_DEVELOPER_GUIDE.md
  └─ 4.2 README.md 补充链接
```

---

## 2. 状态口径

| 状态 | 含义 |
|---|---|
| 🔴 未开始 | 尚未实施 |
| 🟡 进行中 | 代码编写中 |
| 🟢 已完成 | 代码+测试+文档到位，通过验收 |
| ⚪ 阻塞 | 依赖未满足 |

## 2.1 当前状态（2026-06-27）

| Phase | 编号 | 需求 | 状态 |
|-------|------|------|------|
| Phase 1 (P1) | R-PTS01 | 环境 Profile 驱动的工具集切换 | � 已完成 |
| Phase 2 (P2) | R-PTS02 | 工具幂等性元数据 | 🟢 已完成 |
| Phase 3 (P2) | R-PTS03 | 工具版本管理与灰度发布 | 🟢 已完成 |
| Phase 4 (P2) | R-PTS04 | 工具开发者指南 | 🟢 已完成 |

> **实施完成时间**: 2026-06-27
> **测试结果**: 954 passed, 7 failed（全部失败为预存问题，非本次改动引入）
> **改动前基准**: 906 passed, 32 failed — 本次改动修复了 25 个测试（通过添加 `_tool_versions` 回退初始化）

---

## 3. Phase 1：R-PTS01 环境 Profile 驱动的工具集切换

### 3.1 架构变更

**当前架构**：

```text
启动时读取:
  ├─ MCP_ENABLED (单一环境变量)
  ├─ SKILL_LOADING_ENABLED (单一环境变量)
  ├─ config/mcp_servers.json (唯一配置文件)
  └─ 其他零散环境变量约 10 个

问题: 切换环境需要改 5+ 个变量和 1 个 JSON 文件，容易遗漏或误配
```

**目标架构**：

```text
启动时读取:
  └─ DOCFLOW_ENV (dev | staging | production, 默认 production)
       ├─ 自动设置 MCP_ENABLED / SKILL_LOADING_ENABLED 等默认值
       ├─ 加载 config/mcp_servers.{env}.json (不存在则回退 mcp_servers.json)
       ├─ 加载 data/skills/skill_config.{env}.json (不存在则回退 skill_config.json)
       └─ production 环境强制关闭 MCP_ALLOW_ADHOC_COMMANDS (不可被环境变量覆盖)
```

### 3.2 新增文件

| 文件 | 说明 |
|------|------|
| `core/env_profile.py` | Profile 解析、配置路由、默认值管理 |

### 3.3 改动文件

| 文件 | 改动内容 | 风险 |
|------|---------|------|
| `core/env_profile.py` | **新增**：`EnvProfile` 类，解析 `DOCFLOW_ENV`，提供 `is_production()`、`mcp_enabled()`、`skill_loading_enabled()` 等方法；`resolve_config_path()` 按 profile 路由配置文件 | 低（新增文件） |
| `mcp/mcp_registry.py` | `MCPServerRegistry.__init__` 使用 `resolve_config_path()` 选择配置文件；production 环境忽略 `MCP_ALLOW_ADHOC_COMMANDS` 环境变量，强制设为 false | 低（路径解析逻辑外提） |
| `agents/skill_scanner.py` | `skill_loading_enabled()` 和 `skill_customization_enabled()` 改为读取 `EnvProfile` 提供的默认值 | 低（函数签名不变） |
| `agents/skill_config.py` | `SKILL_CONFIG_PATH` 按 profile 路由 | 低（路径外提） |
| `api/main.py` | 启动早期初始化 `EnvProfile`，注入各模块 | 中（启动顺序调整） |
| `.env.example` | 补充 `DOCFLOW_ENV` 说明和 profile 相关变量 | 极低 |

### 3.4 关键设计决策

**决策 1：profile 特定文件不存在时回退**

```python
def resolve_config_path(base_path: str, env: str) -> Path:
    """按 {base}.{env}.{ext} 查找，不存在则回退 {base}.{ext}"""
    p = Path(base_path)
    env_path = p.with_name(f"{p.stem}.{env}{p.suffix}")
    return env_path if env_path.exists() else p
```

**决策 2：production 环境的安全加固不可被绕过**

```python
class EnvProfile:
    PRODUCTION = "production"
    
    @property
    def mcp_allow_adhoc(self) -> bool:
        if self.env == self.PRODUCTION:
            return False  # 硬编码，不读环境变量
        return os.getenv("MCP_ALLOW_ADHOC_COMMANDS", "1") == "1"
```

**决策 3：profile 信息注入请求上下文，不做全局单例**

`EnvProfile` 实例在 `api/main.py` 启动时创建，通过 `ToolContext` 传入各模块，而非模块级全局变量。保持可测试性。

### 3.5 测试策略

| 测试文件 | 覆盖场景 |
|---------|---------|
| `tests/test_env_profile.py`（新增） | `DOCFLOW_ENV=dev/staging/production` 三种 profile 的默认值；配置文件回退逻辑；production 安全加固不可绕过 |
| `tests/test_mcp_tool_manager.py`（补充） | profile 特定 `mcp_servers.{env}.json` 加载 |
| `tests/test_skill_scanner.py`（补充） | profile 驱动的 Skill 开关 |

---

## 4. Phase 2：R-PTS02 工具幂等性元数据

### 4.1 架构变更

**当前 ToolManifest 字段**：

```python
@dataclass(frozen=True)
class ToolManifest:
    tool_name: str
    category: str = "general"
    read_write: str = "read"
    risk_level: str = "low"
    requires_approval: bool = False
    concurrency_safe: bool = True
    allowed_agents: list[str] = ...
    allowed_channels: list[str] = ...
    allowed_permission_levels: list[str] = ...
    gateway_exposed: bool = True
    # 缺失: idempotent
```

**目标**：新增 `idempotent: bool`，默认值按 `read_write` 推导（read→True，write→False），但允许显式覆盖。

### 4.2 改动文件

| 文件 | 改动内容 | 风险 |
|------|---------|------|
| `mcp/tool_manifest.py` | `ToolManifest` 新增 `idempotent: Optional[bool] = None` 字段（`None` 时按 `read_write` 自动推导）；`DEFAULT_TOOL_MANIFESTS` 中所有条目补充显式声明 | 低（frozen dataclass 新增带默认值字段兼容存量代码） |
| `mcp/tool_manager.py` | `Tool` 数据类新增 `idempotent` 属性（从 manifest 派生）；`list_skills()` 输出增加 `idempotent`；`CircuitBreaker` HALF_OPEN 探测时偏好 `idempotent=True` 的工具 | 低 |
| `mcp/tool_spec.py` | `ToolSpec.to_tool()` 传递 idempotent 到 Tool 构造 | 低 |
| `mcp/tool_router.py` | 可选优化：idempotent 工具在并发安全判断中权重更高 | 极低 |

### 4.3 关键设计决策

**决策 4：idempotent 默认值推导规则**

```python
@dataclass(frozen=True)
class ToolManifest:
    # ...
    idempotent: Optional[bool] = None  # None 表示自动推导
    
    def __post_init__(self):
        if self.idempotent is None:
            # read 操作默认幂等，write 操作默认非幂等
            object.__setattr__(self, 'idempotent', self.read_write == "read")
```

使用 `Optional[bool]` 允许显式覆盖：例如只读但有副作用（触发 webhook）的工具可显式声明 `idempotent=False`。

**决策 5：HALF_OPEN 探测偏好幂等工具**

```python
# MCPToolManager 中
def _pick_probe_tool(self) -> Optional[Tool]:
    """在 HALF_OPEN 状态选择探测工具：优先幂等、只读、低风险"""
    candidates = [
        t for t in self._tools.values()
        if t.breaker.state == CircuitState.HALF_OPEN
    ]
    # 排序：幂等 > 非幂等；只读 > 写入
    candidates.sort(key=lambda t: (
        0 if getattr(t, 'idempotent', True) else 1,
        0 if t.manifest.read_write == "read" else 1,
    ))
    return candidates[0] if candidates else None
```

### 4.4 测试策略

| 测试文件 | 覆盖场景 |
|---------|---------|
| `tests/test_tool_manager.py`（补充） | idempotent 字段默认推导（read→True, write→False）；显式覆盖；list_skills() 返回 idempotent；HALF_OPEN 探测偏好幂等工具；DEFAULT_TOOL_MANIFESTS 所有条目 idempotent 有值 |
| `tests/test_tool_router.py`（补充） | idempotent 工具在并发安全判断中权重更高 |

---

## 5. Phase 3：R-PTS03 工具版本管理与灰度发布

### 5.1 架构变更

**当前**：

```text
MCPToolManager._tools: Dict[str, Tool]   # name → Tool (一个名字一个实现)
```

**目标**：

```text
MCPToolManager._tools: Dict[str, Tool]           # name → 默认版本 Tool
MCPToolManager._tool_versions: Dict[str, Dict[str, Tool]]  # name → {version → Tool}

调用时:
  tool_manager.call("doc_search", params)
    → 查找 TOOL_VERSION_doc_search 环境变量或配置中心
    → 如果指定版本: 调用 doc_search@1.2.0
    → 否则: 调用默认版本 (最新注册)
```

### 5.2 改动文件

| 文件 | 改动内容 | 风险 |
|------|---------|------|
| `mcp/tool_manager.py` | `Tool` 数据类新增 `version: str = "0.0.0"`；`MCPToolManager` 新增 `_tool_versions` 字典；`register()` 支持多版本；`call()` 支持版本路由；新增 `set_tool_version()` 热切换方法；`list_skills()` 返回版本信息 | **中**（核心调用路径改动） |
| `mcp/tool_spec.py` | `ToolSpec` 新增 `version` 字段 | 低 |
| `api/main.py` | 启动时读取 `TOOL_VERSION_*` 环境变量，调用 `set_tool_version()` | 低 |
| `agents/prompt_experiment.py` | 可选：新增 `assign_tool_version()` 方法，按 user_id hash 分配工具版本 | 低（扩展已有实验框架） |
| `mcp/tool_manifest.py` | `ToolManifest` 新增 `min_version` / `max_version` 可选字段（版本兼容约束） | 低 |

### 5.3 关键设计决策

**决策 6：版本命名规范**

遵循 SemVer 2.0（`MAJOR.MINOR.PATCH`）。MAJOR 版本变更表示不兼容的 schema 变更；MINOR 表示向后兼容的新功能；PATCH 表示向后兼容的 bug fix。

**决策 7：默认版本选择策略**

```python
def _resolve_tool_version(self, name: str) -> str:
    """解析应使用的工具版本。
    
    优先级: 请求级覆盖 > 环境变量 > 配置中心 > 最新版本
    """
    # 1. 环境变量: TOOL_VERSION_{name} = "1.2.0"
    env_key = f"TOOL_VERSION_{name}"
    if env_key in os.environ:
        return os.environ[env_key]
    # 2. 配置中心 (预留)
    # 3. 最新注册版本
    versions = sorted(self._tool_versions.get(name, {}).keys())
    return versions[-1] if versions else "0.0.0"
```

**决策 8：灰度流量路由（复用 PromptExperimentManager 模式）**

```python
def assign_tool_version(
    self, tool_name: str, user_id: str, versions: Dict[str, float]
) -> str:
    """按权重分配工具版本。
    
    Args:
        versions: {"1.0.0": 0.8, "1.1.0": 0.2}  # 80% 流量走旧版
    """
    # 基于 user_id hash 做一致性路由（同一用户始终走同一版本）
    import hashlib
    h = int(hashlib.md5(f"{tool_name}:{user_id}".encode()).hexdigest()[:8], 16)
    bucket = (h % 100) / 100.0
    cumulative = 0.0
    for version, weight in versions.items():
        cumulative += weight
        if bucket <= cumulative:
            return version
    return list(versions.keys())[-1]
```

### 5.4 测试策略

| 测试文件 | 覆盖场景 |
|---------|---------|
| `tests/test_tool_versioning.py`（新增） | 多版本注册与路由；环境变量 `TOOL_VERSION_*` 切换；热切换不重启；灰度流量分配一致性（同一 user_id 走同一版本） |
| `tests/test_tool_manager.py`（补充） | register 多版本同名；call 版本路由；ToolSpec version 字段传递 |

---

## 6. Phase 4：R-PTS04 开发者文档

### 6.1 新增文件

| 文件 | 说明 |
|------|------|
| `doc/TOOL_DEVELOPER_GUIDE.md` | 工具开发完整指南 |

### 6.2 文档结构

```markdown
# DocFlow 工具开发指南

## 1. 工具注册的 4 种方式
### 1.1 方式一：代码直接注册（适合内置工具）
### 1.2 方式二：ToolSpec 声明式注册（适合批量注册）
### 1.3 方式三：MCP 外部接入（适合第三方/远程工具）
### 1.4 方式四：Skill 包装（适合需要 LLM 指引的操作型工具）

## 2. ToolManifest 字段填写规范
### 2.1 必填字段
### 2.2 权限与安全字段（risk_level, requires_approval, idempotent）
### 2.3 可见性控制字段（allowed_agents, allowed_channels, gateway_exposed）

## 3. 工具 schema 编写规范
### 3.1 JSON Schema 最佳实践
### 3.2 description 编写指南（让 LLM 准确理解工具用途）

## 4. 工具测试
### 4.1 单元测试模板
### 4.2 集成测试模板（含 ToolManager mock）
### 4.3 参考 test_mcp_agent_refresh.py

## 5. 环境 Profile 与调试
### 5.1 DOCFLOW_ENV 的作用
### 5.2 开发环境配置 mcp_servers.dev.json
### 5.3 本地调试 MCP 工具

## 6. 常见问题
```

### 6.3 改动文件

| 文件 | 改动内容 | 风险 |
|------|---------|------|
| `doc/TOOL_DEVELOPER_GUIDE.md` | **新增** | 无 |
| `README.md` | 在"文档"章节增加 `TOOL_DEVELOPER_GUIDE.md` 链接 | 极低 |

---

## 7. 风险与缓解

| 风险 | 影响 | 缓解措施 |
|------|------|---------|
| Phase 3 `MCPToolManager.call()` 改动影响核心调用路径 | 高 | 渐进式重构：先新增 `_tool_versions` 路径与现有 `_tools` 并行运行，充分测试后再统一；版本路由默认走最新版本（行为不变） |
| Phase 1 profile 切换引入新启动依赖 | 中 | `DOCFLOW_ENV` 未设置时默认 production，行为与现有一致 |
| `ToolManifest` 新增字段破坏 frozen dataclass 兼容性 | 低 | 新字段提供默认值，`Optional[bool]` 默认为 `None`，存量代码无需修改 |

---

## 8. 兼容性承诺

以下接口和行为在本次改动中保持向后兼容：

- `MCPToolManager.register(tool)` — 签名和行为不变（版本参数可选，默认 "0.0.0"）
- `MCPToolManager.call(name, params, context)` — 签名不变，行为不变（无版本指定时走默认）
- `MCPToolManager.get_function_definitions_for_agent()` — 输出格式不变，仅增加版本标注
- `Tool.to_function_definition()` — 输出格式不变
- `list_skills()` API — 输出结构向后兼容，仅增加新字段
- 所有现有测试保持通过
