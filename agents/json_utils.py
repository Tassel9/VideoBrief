# agents/json_utils.py — LLM JSON 输出容错解析
"""
_safe_parse_json() — 从 LLM 输出中容错提取 JSON 的通用工具函数。
CriticAgent 和 SupervisorAgent 共用。

按优先级尝试以下策略：
1. 直接 json.loads(raw)
2. 提取 ```json ... ``` 代码块内容
3. 提取 ``` ... ``` 代码块中的 JSON 对象
4. 提取首个 { ... } 块（正则，跨行）
5. 修复常见格式问题（尾部逗号、单引号→双引号）后重试
6. 全部失败 → 抛出异常，调用方降级
"""
import json
import logging
import re

logger = logging.getLogger(__name__)


def _safe_parse_json(raw: str) -> dict:
    """从 LLM 输出中容错提取 JSON。"""
    strategies = [
        ("直接解析", lambda s: json.loads(s)),
        ("提取 ```json 代码块", lambda s: json.loads(
            re.search(r'```json\s*([\s\S]*?)```', s).group(1) if re.search(r'```json\s*([\s\S]*?)```', s) else ""
        )),
        ("提取 ``` 代码块中的 JSON", lambda s: json.loads(
            re.search(r'```\s*(\{[\s\S]*?\})\s*```', s).group(1) if re.search(r'```\s*(\{[\s\S]*?\})\s*```', s) else ""
        )),
        ("提取首个 JSON 对象", lambda s: json.loads(
            re.search(r'\{[\s\S]*\}', s).group(0) if re.search(r'\{[\s\S]*\}', s) else ""
        )),
        ("修复尾部逗号后解析", lambda s: json.loads(
            re.sub(r',\s*([}\]])', r'\1', s)
        )),
        ("替换单引号 key 为双引号", lambda s: json.loads(
            re.sub(r"'([^']*)':", r'"\1":', s)
        )),
        ("替换单引号 value 为双引号", lambda s: json.loads(
            s.replace("'", '"')
        )),
    ]
    for name, fn in strategies:
        try:
            result = fn(raw.strip())
            if isinstance(result, dict):
                logger.debug(f"JSON 解析成功（策略: {name}）")
                return result
        except Exception:
            continue
    raise ValueError(f"所有 JSON 解析策略均失败，原始输出前 200 字符: {raw[:200]}")
