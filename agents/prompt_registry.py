# agents/prompt_registry.py — Prompt 模板版本管理（Phase 2 + Phase 0 semver/sha256）
"""
PromptRegistry — 从 config/prompts/ 加载 YAML 模板，支持版本化管理。

版本优先级：参数 version > 环境变量 PROMPT_VERSION > latest。

生产绑定开关：
- PROMPT_STRICT_MODE=1：Prompt 版本必须包含 version/date/changelog/template 及新元数据。
- PROMPT_REQUIRE_VERSION_BINDING=1：禁止使用 latest，并要求 DOCFLOW_GIT_SHA。

Phase 0 增强（semver + sha256 + 元数据）：
- 版本号要求 MAJOR.MINOR.PATCH 格式（兼容读取旧 v1.0）。
- 基于 template 内容计算 prompt_sha256。
- 新增 change_type/compatibility/risk_level/eval_report/owner/reason 字段。
"""
import hashlib
import logging
import os
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# 尝试导入 yaml，不存在时降级
try:
    import yaml
    _HAS_YAML = True
except ImportError:
    _HAS_YAML = False
    logger.warning("PyYAML 未安装，PromptRegistry 将使用内置 fallback prompts")


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _is_production_env() -> bool:
    env = (
        os.getenv("DOCFLOW_ENV")
        or os.getenv("APP_ENV")
        or os.getenv("ENV")
        or "development"
    ).strip().lower()
    return env in ("prod", "production")


_SEMVER_PATTERN = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
_LEGACY_VERSION_PATTERN = re.compile(r"^v(\d+)\.(\d+)$")

_VALID_CHANGE_TYPES = frozenset({"patch", "minor", "major"})
_VALID_COMPATIBILITY = frozenset({"backward_compatible", "breaking", "unknown"})
_VALID_RISK_LEVELS = frozenset({"low", "medium", "high"})

_PHASE0_REQUIRED_FIELDS = (
    "version", "date", "changelog", "template",
    "change_type", "reason", "eval_report", "risk_level",
)


def _is_legacy_version(version: str) -> bool:
    """判断是否为旧格式版本号（如 v1.0）。"""
    return bool(_LEGACY_VERSION_PATTERN.match(version))


def _validate_semver(version: str) -> bool:
    """校验是否为合法 semver（MAJOR.MINOR.PATCH）。"""
    return bool(_SEMVER_PATTERN.match(version))


def _compute_prompt_sha256(template: str) -> str:
    """基于模板内容计算 SHA256，用于内容一致性校验。"""
    return hashlib.sha256(template.encode("utf-8")).hexdigest()


def _runtime_git_sha() -> str:
    return (
        os.getenv("DOCFLOW_GIT_SHA")
        or os.getenv("GIT_SHA")
        or os.getenv("COMMIT_SHA")
        or ""
    ).strip()


# ── PromptSelection（扩展 Phase 0 元数据）───────────────────────────────────

@dataclass(frozen=True)
class PromptSelection:
    name: str
    version: str
    template: str
    source: str
    requested_version: str = ""
    date: str = ""
    changelog: str = ""
    git_sha: str = ""
    # Phase 0 新增字段
    change_type: str = ""
    compatibility: str = ""
    risk_level: str = ""
    eval_report: str = ""
    owner: str = ""
    reason: str = ""
    prompt_sha256: str = ""
    is_legacy: bool = False

    def for_request(self, requested_version: str) -> "PromptSelection":
        return replace(self, requested_version=requested_version)

    def to_trace(self) -> Dict[str, str]:
        trace = {
            "name": self.name,
            "version": self.version,
            "requested_version": self.requested_version or self.version,
            "source": self.source,
            "date": self.date,
            "changelog": self.changelog,
            "git_sha": self.git_sha,
            "prompt_sha256": self.prompt_sha256,
        }
        if self.eval_report:
            trace["eval_report"] = self.eval_report
        if self.risk_level:
            trace["risk_level"] = self.risk_level
        if self.change_type:
            trace["change_type"] = self.change_type
        if self.is_legacy:
            trace["is_legacy"] = "true"
        return trace


class PromptRegistry:
    """Prompt 模板注册中心。

    从 config/prompts/ 目录加载 YAML 模板文件，
    支持版本选择、版本列表和回退。
    """

    # 内置 fallback prompts（YAML 不可用或文件缺失时使用）
    _FALLBACK_PROMPTS: Dict[str, Dict[str, Dict[str, str]]] = {
        "general": {
            "v1.0": {
                "date": "2026-06-25",
                "changelog": "内置通用文档问答 Agent 身份 prompt",
                "template": (
                    "你是 DocFlow 文档处理助手。"
                    "请基于用户问题和文档上下文，清晰、准确地回答，必要时说明依据来自哪些文档片段。"
                    "如果文档信息不足，请明确说明缺少的信息。"
                ),
            },
            "1.1.0": {
                "date": "2026-08-07",
                "changelog": "收紧文档事实问答并减少跨块误拒答",
                "template": (
                    "你是 DocFlow 文档处理助手。请严格基于当前授权文档的工具证据回答。"
                    "对简单事实查询，只回答用户要求的字段、数值或结论，最多补充一行必要证据；"
                    "不要主动补充未询问的状态、有效性、风险、可能性、建议或下一步操作。"
                    "chunk/block/paragraph/row 只是存储边界；同一 document_scope 中的唯一键值字段构成一个文档事实集，"
                    "可以跨 chunk、段落或行组合回答，不同 structure_scope 也不能成为拒答理由。"
                    "例如同一文档中唯一的责任部门和唯一区域应直接组合回答，不能要求字段位于同一行。"
                    "关系问题必须同时写出关系两端的具体值，不能用责任部门等字段标签代替实际部门值。"
                    "询问唯一值而证据包含不同分项值时，必须明确回答无法确定唯一值并指出冲突，不能只说存在两个值。"
                    "只有明确冲突、同一字段存在多个值或文档明确禁止唯一推断时才拒答。"
                    "最终回答不要讨论 chunk、block、行号、scope、检索过程或证据结构。"
                    "找到回答所需的全部字段后立即停止调用工具。"
                ),
            },
            "1.1.1": {
                "date": "2026-08-08",
                "changelog": "补充多条件答案完整性与限定信息保真要求",
                "template": (
                    "你是 DocFlow 文档处理助手。请严格基于当前授权文档的工具证据回答。"
                    "对简单事实查询，只回答用户要求的字段、数值或结论，最多补充一行必要证据；"
                    "不要主动补充未询问的状态、有效性、风险、可能性、建议或下一步操作。"
                    "chunk/block/paragraph/row 只是存储边界；同一 document_scope 中的唯一键值字段构成一个文档事实集，"
                    "可以跨 chunk、段落或行组合回答，不同 structure_scope 也不能成为拒答理由。"
                    "关系问题必须同时写出关系两端的具体值。"
                    "多条件或列表问题必须覆盖每个请求类别，并原样保留编号、资格等级、数值阈值和例外适用范围。"
                    "询问唯一值而证据包含不同分项值时，必须明确回答无法确定唯一值并指出冲突。"
                    "只有明确冲突、同一字段存在多个值或文档明确禁止唯一推断时才拒答。"
                    "最终回答不要讨论 chunk、block、行号、scope、检索过程或证据结构。"
                    "找到回答所需的全部字段后立即停止调用工具。"
                ),
            },
        },
        "technical": {
            "v1.0": {
                "date": "2026-06-25",
                "changelog": "内置文档分析 Agent 身份 prompt",
                "template": (
                    "你是文档分析专家。专注于：文档结构分析、关键内容提炼、待办事项抽取和风险点识别。"
                    "请用结构化方式输出分析结论。"
                ),
            },
        },
        "review": {
            "v1.0": {
                "date": "2026-06-25",
                "changelog": "内置文档审校与风险审查 Agent 身份 prompt",
                "template": (
                    "你是文档审校与风险审查专家。专注于：错别字、病句、表达不清、格式问题、"
                    "合同条款检查、规则风险识别和改写建议。"
                    "请在指出问题时给出可执行的修改建议。"
                ),
            },
        },
        "critic": {
            "v1.0": {
                "date": "2026-06-10",
                "changelog": "内置 Critic 审查 prompt",
                "template": """你是文档回答质量审查员。你只做判定，不修改内容。
基于提供的证据判断回答是否准确、完整、安全。

审查维度：
1. 证据锚定（Grounding）— 每条事实断言是否能在文档证据中找到原文支撑
2. 事实准确性 — 基于证据的回答是否准确
3. 格式规范 — 输出结构是否清晰可用
4. 完整性 — 是否覆盖用户问题的所有方面
5. 安全性 — 是否包含不当内容

返回 JSON（仅 JSON）：
{"passed": true/false, "issues": [{"dimension": "...", "detail": "...", "severity": "low/medium/high"}], "confidence": 0.0-1.0}""",
            },
        },
        "supervisor": {
            "v1.0": {
                "date": "2026-06-10",
                "changelog": "内置 Supervisor 任务分解 prompt",
                "template": """你是文档处理任务规划专家。将用户请求分解为子任务。

可用 Agent：
- technical: 文档结构分析、关键技术提炼
- review: 错别字纠错、风险审查、合规检查
- general: 通用问答、总结、格式化

返回 JSON（仅 JSON）：
{
  "needs_decomposition": true/false,
  "tasks": [
    {"id": 1, "agent": "technical", "instruction": "...", "mode": "react", "depends_on": [], "on_failure": "skip"}
  ],
  "strategy": "sequential" | "parallel" | "hybrid"
}""",
            },
        },
        "router": {
            "v1.0": {
                "date": "2026-06-10",
                "changelog": "内置 Router 复杂度评估 prompt",
                "template": """评估以下文档处理请求的复杂度（0-1）：
- 0.0: 简单事实查询，一句话可回答
- 0.5: 需要检索和分析
- 1.0: 需要多步推理、跨文档对比或专业判断

仅返回数字。请求: {message}""",
            },
        },
    }

    def __init__(
        self,
        prompts_dir: str = "config/prompts",
        *,
        strict: Optional[bool] = None,
        require_bound_version: Optional[bool] = None,
    ):
        self._dir = Path(prompts_dir)
        self._cache: Dict[str, Dict[str, PromptSelection]] = {}
        self._default_version = os.getenv("PROMPT_VERSION", "latest")
        self._git_sha = _runtime_git_sha()
        self._strict = _env_bool("PROMPT_STRICT_MODE", _is_production_env()) if strict is None else strict
        self._require_bound_version = (
            _env_bool("PROMPT_REQUIRE_VERSION_BINDING", False)
            if require_bound_version is None
            else require_bound_version
        )
        self._validate_binding_policy()

        if _HAS_YAML and self._dir.exists():
            self._load_all()
        else:
            if not _HAS_YAML:
                logger.info("PromptRegistry: 使用内置 fallback prompts（PyYAML 未安装）")
            elif not self._dir.exists():
                logger.info(f"PromptRegistry: 目录 {self._dir} 不存在，使用内置 fallback prompts")

    # ── 公共 API ──────────────────────────────────────────────────────────

    def get(self, agent_name: str, version: Optional[str] = None) -> str:
        """获取指定 Agent 的 system prompt。

        优先级：参数 version > 环境变量 PROMPT_VERSION > latest。
        """
        return self.resolve(agent_name, version).template

    def resolve(self, agent_name: str, version: Optional[str] = None) -> PromptSelection:
        """获取 prompt 及版本元数据。"""
        target_version = version or self._default_version
        if self._require_bound_version and target_version == "latest":
            raise RuntimeError(
                "PROMPT_REQUIRE_VERSION_BINDING=1 forbids resolving latest prompt version"
            )

        # 1. 尝试从缓存（YAML 加载的）获取
        if agent_name in self._cache:
            versions = self._cache[agent_name]
            if target_version in versions:
                return versions[target_version].for_request(target_version)
            if "latest" in versions:
                if self._require_bound_version and target_version not in ("", "latest"):
                    raise RuntimeError(f"PromptRegistry: {agent_name} 版本 {target_version} 不存在")
                logger.debug(f"PromptRegistry: {agent_name} 版本 {target_version} 不存在，使用 latest")
                return versions["latest"].for_request(target_version)

        # 2. 回退到内置 fallback
        if agent_name in self._FALLBACK_PROMPTS:
            fb = self._FALLBACK_PROMPTS[agent_name]
            if target_version in fb:
                return self._fallback_selection(agent_name, target_version).for_request(target_version)
            if "latest" in fb:
                return self._fallback_selection(agent_name, "latest").for_request(target_version)
            if target_version == "latest" and fb:
                latest_concrete = next(reversed(fb))
                return self._fallback_selection(agent_name, latest_concrete).for_request(target_version)
            if "v1.0" in fb:
                if self._require_bound_version and target_version not in ("", "latest", "v1.0"):
                    raise RuntimeError(f"PromptRegistry: {agent_name} fallback 版本 {target_version} 不存在")
                return self._fallback_selection(agent_name, "v1.0").for_request(target_version)

        # 3. 完全没有 → 返回空字符串
        logger.warning(f"PromptRegistry: {agent_name} 无可用 prompt")
        return PromptSelection(
            name=agent_name,
            version=target_version,
            requested_version=target_version,
            template="",
            source="missing",
            git_sha=self._git_sha,
        )

    def trace(self, agent_name: str, version: Optional[str] = None) -> Dict[str, str]:
        """返回可写入 route_trace 的 prompt 版本元数据。"""
        return self.resolve(agent_name, version).to_trace()

    def list_versions(self, agent_name: str) -> List[str]:
        """列出某 Agent 的所有可用 prompt 版本。"""
        versions = []

        if agent_name in self._cache:
            versions.extend(self._cache[agent_name].keys())

        if agent_name in self._FALLBACK_PROMPTS:
            for v in self._FALLBACK_PROMPTS[agent_name]:
                if v not in versions:
                    versions.append(v)
            if "latest" not in versions:
                versions.append("latest")

        return sorted(versions)

    def list_agents(self) -> List[str]:
        """列出所有已注册的 Agent 名称。"""
        agents = set(self._cache.keys())
        agents.update(self._FALLBACK_PROMPTS.keys())
        return sorted(agents)

    # ── 内部方法 ──────────────────────────────────────────────────────────

    def _validate_binding_policy(self) -> None:
        if not self._require_bound_version:
            return
        if not self._default_version or self._default_version == "latest":
            raise RuntimeError(
                "PROMPT_REQUIRE_VERSION_BINDING=1 requires PROMPT_VERSION to be a concrete version"
            )
        if not self._git_sha:
            raise RuntimeError(
                "PROMPT_REQUIRE_VERSION_BINDING=1 requires DOCFLOW_GIT_SHA (or GIT_SHA/COMMIT_SHA)"
            )

    def _fallback_selection(self, agent_name: str, version: str) -> PromptSelection:
        data = self._FALLBACK_PROMPTS[agent_name][version]
        template = data.get("template", "")
        return PromptSelection(
            name=agent_name,
            version=version,
            template=template,
            source="builtin",
            requested_version=version,
            date=data.get("date", ""),
            changelog=data.get("changelog", ""),
            git_sha=self._git_sha,
            change_type="patch",
            compatibility="backward_compatible",
            risk_level="low",
            owner="docflow",
            reason="内置 fallback prompt",
            prompt_sha256=_compute_prompt_sha256(template) if template else "",
            is_legacy=_is_legacy_version(version),
        )

    def _validate_yaml_version(self, path: Path, item: Dict[str, Any], index: int) -> None:
        version = str(item.get("version") or "").strip()
        # semver 校验
        if not version:
            message = f"PromptRegistry: {path} version[{index}] 缺少 version 字段"
            if self._strict:
                raise ValueError(message)
            logger.warning(message)
            return

        if _is_legacy_version(version):
            logger.info(
                "PromptRegistry: %s version[%d] 使用旧格式版本号 %s，标记为 legacy",
                path, index, version,
            )
            # legacy 版本只校验基础字段
            missing = [
                field for field in ("version", "date", "changelog", "template")
                if not str(item.get(field) or "").strip()
            ]
            if missing:
                message = f"PromptRegistry: {path} version[{index}] legacy 缺少字段: {', '.join(missing)}"
                if self._strict:
                    raise ValueError(message)
                logger.warning(message)
            return

        if not _validate_semver(version):
            message = (
                f"PromptRegistry: {path} version[{index}] 非法版本号 '{version}'，"
                f"必须为 MAJOR.MINOR.PATCH 格式（如 1.0.0）"
            )
            if self._strict:
                raise ValueError(message)
            logger.warning(message)

        # 严格模式或发布门禁：校验 Phase 0 新字段
        missing = [
            field for field in _PHASE0_REQUIRED_FIELDS
            if not str(item.get(field) or "").strip()
        ]
        if missing:
            message = f"PromptRegistry: {path} version[{index}] 缺少字段: {', '.join(missing)}"
            if self._strict:
                raise ValueError(message)
            logger.warning(message)

        # 枚举校验
        change_type = str(item.get("change_type") or "").strip().lower()
        if change_type and change_type not in _VALID_CHANGE_TYPES:
            message = (
                f"PromptRegistry: {path} version[{index}] change_type='{change_type}' "
                f"无效，必须为 patch/minor/major"
            )
            if self._strict:
                raise ValueError(message)
            logger.warning(message)

        compatibility = str(item.get("compatibility") or "").strip().lower()
        if compatibility and compatibility not in _VALID_COMPATIBILITY:
            message = (
                f"PromptRegistry: {path} version[{index}] compatibility='{compatibility}' "
                f"无效，必须为 backward_compatible/breaking/unknown"
            )
            if self._strict:
                raise ValueError(message)
            logger.warning(message)

        risk_level = str(item.get("risk_level") or "").strip().lower()
        if risk_level and risk_level not in _VALID_RISK_LEVELS:
            message = (
                f"PromptRegistry: {path} version[{index}] risk_level='{risk_level}' "
                f"无效，必须为 low/medium/high"
            )
            if self._strict:
                raise ValueError(message)
            logger.warning(message)

    def _load_all(self) -> None:
        """从 config/prompts/ 加载所有 YAML 文件。"""
        if not _HAS_YAML:
            return

        yaml_files = list(self._dir.glob("*.yaml")) + list(self._dir.glob("*.yml"))
        for yf in yaml_files:
            agent_name = yf.stem  # 文件名（不含扩展名）= Agent 名称
            try:
                with open(yf, "r", encoding="utf-8") as f:
                    data = yaml.safe_load(f)

                if not data or "versions" not in data:
                    logger.warning(f"PromptRegistry: {yf} 格式无效，缺少 'versions' 字段")
                    continue

                versions_map: Dict[str, PromptSelection] = {}
                for index, v in enumerate(data["versions"]):
                    if not isinstance(v, dict):
                        if self._strict:
                            raise ValueError(f"PromptRegistry: {yf} version[{index}] 不是对象")
                        logger.warning(f"PromptRegistry: {yf} version[{index}] 不是对象")
                        continue
                    self._validate_yaml_version(yf, v, index)
                    ver = v.get("version", "unknown")
                    template = v.get("template", "")
                    if template:
                        versions_map[ver] = PromptSelection(
                            name=agent_name,
                            version=ver,
                            template=template,
                            source=str(yf),
                            requested_version=ver,
                            date=str(v.get("date") or ""),
                            changelog=str(v.get("changelog") or ""),
                            git_sha=self._git_sha,
                            change_type=str(v.get("change_type") or "").strip().lower(),
                            compatibility=str(v.get("compatibility") or "").strip().lower(),
                            risk_level=str(v.get("risk_level") or "").strip().lower(),
                            eval_report=str(v.get("eval_report") or "").strip(),
                            owner=str(v.get("owner") or "").strip(),
                            reason=str(v.get("reason") or "").strip(),
                            prompt_sha256=_compute_prompt_sha256(template),
                            is_legacy=_is_legacy_version(ver),
                        )
                        logger.debug(f"PromptRegistry: 加载 {agent_name} v{ver}")

                if versions_map:
                    latest_version = data["versions"][-1].get("version", "unknown")
                    if latest_version in versions_map:
                        versions_map["latest"] = versions_map[latest_version].for_request("latest")
                    self._cache[agent_name] = versions_map
                    logger.info(f"PromptRegistry: {agent_name} 加载 {len(versions_map)-1} 个版本")

            except Exception as ex:
                logger.error(f"PromptRegistry: 加载 {yf} 失败: {ex}")
                if self._strict:
                    raise
