"""
亮点：端到端意图识别

三路融合策略：
  1. LLM 语义理解（权重 70%）—— 主力，理解复杂语义和上下文
  2. Embedding 向量相似度（权重 20%）—— 快速匹配常见表达
  3. 关键词模式匹配（权重 10%）—— 零延迟兜底

三路结果通过加权投票合并，置信度低于阈值时降级为 OTHER。
LLM 和 Embedding 并行调用，不串行等待。
"""
import asyncio
import hashlib
import json
import logging
import os
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional

from core.llm_client import AsyncLLMClient

logger = logging.getLogger(__name__)


class IntentCategory(Enum):
    QUERY      = "query"       # 查询信息/文档问答
    COMPLAINT  = "complaint"   # 反馈风险或不满
    REQUEST    = "request"     # 请求执行文档处理任务
    GREETING   = "greeting"    # 问候
    ESCALATION = "escalation"  # 要求升级/转人工
    TECHNICAL  = "technical"   # 技术文档/接口说明问题
    REVIEW     = "review"      # 文档审校、规则风险、合同条款检查
    PERMISSION = "permission"  # 权限、角色、账号字段说明
    FEEDBACK   = "feedback"    # 正面反馈
    OTHER      = "other"


class UrgencyLevel(Enum):
    LOW      = 1
    MEDIUM   = 2
    HIGH     = 3
    CRITICAL = 4


@dataclass
class ClarificationNeed:
    """是否需要追问用户补充信息（R-RF06）。"""
    needed: bool = False
    reason: str = ""
    questions: List[str] = field(default_factory=list)
    missing_slots: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "needed": self.needed,
            "reason": self.reason,
            "questions": self.questions,
            "missing_slots": self.missing_slots,
        }


@dataclass
class IntentResult:
    intent:     IntentCategory
    confidence: float
    urgency:    UrgencyLevel
    entities:   Dict[str, List[str]]   # 从消息中提取的实体
    reasoning:  str
    latency_ms: float
    intent_scores: Dict[str, float] = field(default_factory=dict)  # R-RF01: 各路原始得分
    clarification: ClarificationNeed = field(default_factory=ClarificationNeed)  # R-RF06: 追问建议


# ── Few-shot 模板（同时用于 LLM 示例和 Embedding 匹配）────────────────────────
_TEMPLATES: Dict[IntentCategory, List[str]] = {
    IntentCategory.QUERY:      ["这份文档主要讲了什么？", "制度适用于哪些人？", "接口文档里 500 错误怎么处理？"],
    IntentCategory.COMPLAINT:  ["文档里没有验收标准，风险很大", "这份说明太模糊了", "一直没有明确负责人"],
    IntentCategory.REQUEST:    ["帮我总结这份文档", "请提取关键词", "帮我检查错别字和语病"],
    IntentCategory.GREETING:   ["你好", "嗨，有人吗", "早上好"],
    IntentCategory.ESCALATION: ["请转人工复核", "需要负责人确认", "交给管理员审核"],
    IntentCategory.TECHNICAL:  ["接口说明里出现500错误", "API 字段定义不一致", "部署文档缺少配置步骤"],
    IntentCategory.REVIEW:     ["发票规则文档怎么写？", "费用报销制度有哪些约束？", "合同金额条款需要检查"],
    IntentCategory.PERMISSION: ["用户权限说明在哪里？", "账号角色定义不清楚", "更新用户信息字段说明"],
    IntentCategory.FEEDBACK:   ["这份摘要很清楚", "修改建议很有帮助", "关键词提取得不错"],
}

# 紧急关键词
_URGENCY_KEYWORDS = {
    UrgencyLevel.CRITICAL: ["紧急", "emergency", "urgent", "asap", "立刻"],
    UrgencyLevel.HIGH:     ["今天", "马上", "尽快", "hurry", "now"],
    UrgencyLevel.MEDIUM:   ["这周", "soon", "快点"],
}


def _cosine(a: List[float], b: List[float]) -> float:
    """纯 Python 余弦相似度，不依赖 numpy。"""
    dot = sum(x * y for x, y in zip(a, b))
    na  = sum(x * x for x in a) ** 0.5
    nb  = sum(x * x for x in b) ** 0.5
    return dot / (na * nb) if na and nb else 0.0


class IntentRecognizer:
    """
    端到端意图识别器。

    初始化时不加载任何本地模型，所有 AI 能力通过 DeepSeek/OpenAI-compatible API 调用。
    模板 Embedding 在首次请求时懒加载并缓存，后续复用。
    """

    def __init__(
        self,
        api_key: str,
        base_url: Optional[str] = None,
        model: str = "deepseek-v4-flash",
        confidence_threshold: float = 0.5,
    ):
        kwargs: Dict[str, Any] = {"api_key": api_key}
        if base_url:
            kwargs["base_url"] = base_url
        self.client    = AsyncLLMClient(**kwargs)
        self.model     = model
        self.threshold = confidence_threshold
        # 第三方兼容 API（如 DeepSeek）通常不支持 Embedding，禁用该策略。
        # DeepSeek/OpenAI-compatible chat providers may not expose embeddings.
        # Use local character n-gram vectors as a stable lightweight fallback.
        self._embedding_enabled = not bool(base_url)

        self._tpl_embeddings: Dict[IntentCategory, List[List[float]]] = {}
        self._cache: Dict[str, IntentResult] = {}
        self.cache_hits   = 0
        self.cache_misses = 0

    # ── 公开接口 ──────────────────────────────────────────────────────────────

    async def recognize(
        self,
        message: str,
        history: Optional[List[Dict[str, str]]] = None,
    ) -> IntentResult:
        """
        识别用户意图。

        history 格式：[{"role": "user"/"assistant", "content": "..."}]
        """
        key = self._cache_key(message)
        if key in self._cache:
            self.cache_hits += 1
            return self._cache[key]
        self.cache_misses += 1

        t0 = time.monotonic()

        # LLM 和 Embedding 并行（Embedding 不可用时跳过）
        llm_task = asyncio.create_task(self._llm_recognize(message, history))
        emb_task = asyncio.create_task(self._embedding_recognize(message)) if self._embedding_enabled else None
        pat      = self._pattern_recognize(message)

        if emb_task:
            llm, emb = await asyncio.gather(llm_task, emb_task)
        else:
            llm = await llm_task
            emb = {"intent": IntentCategory.OTHER, "confidence": 0.0}

        intent, conflict, scores = self._vote(llm, emb, pat)
        entities = await self._extract_entities(message)
        urgency  = self._urgency(message, intent)

        # R-RF06: 追问评估（纯规则，零额外 LLM 调用）
        clarification = self._assess_clarification(
            message=message,
            intent=intent,
            confidence=llm["confidence"],
            entities=entities,
            conflict=conflict,
            intent_scores=scores,
        )

        result = IntentResult(
            intent=intent,
            confidence=llm["confidence"],
            urgency=urgency,
            entities=entities,
            reasoning=llm.get("reasoning", ""),
            latency_ms=(time.monotonic() - t0) * 1000,
            intent_scores=scores,  # R-RF01: 各路原始得分
            clarification=clarification,  # R-RF06: 追问建议
        )

        # LRU 缓存
        if len(self._cache) >= 1000:
            for k in list(self._cache)[:500]:
                del self._cache[k]
        self._cache[key] = result
        return result

    def learn(self, message: str, correct: IntentCategory) -> None:
        """在线学习：将纠正样本加入模板，清除对应 Embedding 缓存。"""
        tpls = _TEMPLATES.setdefault(correct, [])
        if message not in tpls:
            tpls.append(message)
            self._tpl_embeddings.pop(correct, None)  # 下次重新计算
            logger.info(f"学习新样本 → {correct.value}: {message[:40]}")

    # ── 三路识别策略 ──────────────────────────────────────────────────────────

    async def _llm_recognize(
        self,
        message: str,
        history: Optional[List[Dict[str, str]]],
    ) -> Dict[str, Any]:
        """策略 1：LLM 语义理解（Few-shot + 上下文）。"""
        message = self._clean_text(message)
        # 构建 Few-shot 示例
        examples = "\n".join(
            f'  消息: "{t}" → 意图: {cat.value}'
            for cat, tpls in _TEMPLATES.items()
            for t in tpls[:1]  # 每类取 1 条，控制 prompt 长度
        )
        # 最近 3 轮对话上下文
        ctx = ""
        if history:
            ctx = "\n最近对话:\n" + "\n".join(
                f"  {self._clean_text(m.get('role', 'user'))}: {self._clean_text(m.get('content', ''))}"
                for m in history[-3:]
            )

        prompt = f"""你是文档处理任务意图分析专家。根据示例判断用户意图，返回 JSON。

示例:
{examples}

{ctx}
用户消息: "{message}"

返回格式（仅 JSON，不要其他文字）:
{{"intent": "<意图值>", "confidence": <0-1>, "reasoning": "<一句话说明>"}}

可选意图: {", ".join(c.value for c in IntentCategory)}"""
        prompt = self._clean_text(prompt)

        try:
            resp = await self.client.messages.create(
                model=self.model,
                max_tokens=256,
                temperature=0.1,
                messages=[{"role": "user", "content": prompt}],
            )
            raw = resp.content[0].text
            s, e = raw.find("{"), raw.rfind("}") + 1
            data = json.loads(raw[s:e])
            try:
                data["intent"] = IntentCategory(data["intent"])
            except ValueError:
                data["intent"] = IntentCategory.OTHER
            return data
        except Exception as ex:
            logger.warning(f"LLM 识别失败: {ex}")
            return {"intent": IntentCategory.OTHER, "confidence": 0.0, "reasoning": "LLM 失败", "failed": True}

    async def _embedding_recognize(self, message: str) -> Dict[str, Any]:
        """策略 2：Embedding 向量相似度匹配。"""
        try:
            await self._load_template_embeddings()
            msg_vec = await self._embed_text(message)

            best_cat, best_score = IntentCategory.OTHER, 0.0
            for cat, vecs in self._tpl_embeddings.items():
                score = max(_cosine(msg_vec, v) for v in vecs)
                if score > best_score:
                    best_score, best_cat = score, cat

            return {"intent": best_cat, "confidence": best_score}
        except Exception as ex:
            logger.warning(f"Embedding 识别失败: {ex}")
            return {"intent": IntentCategory.OTHER, "confidence": 0.0}

    def _pattern_recognize(self, message: str) -> Dict[str, Any]:
        """策略 3：关键词模式匹配（同步，零延迟兜底）。"""
        msg = message.lower()
        patterns = {
            IntentCategory.ESCALATION: ["人工复核", "负责人确认", "管理员审核", "转人工", "supervisor"],
            IntentCategory.COMPLAINT:  ["不清楚", "缺少", "风险", "模糊", "不一致"],
            IntentCategory.QUERY:      ["?", "？", "怎么", "什么", "哪里", "说明"],
            IntentCategory.REQUEST:    ["帮我", "需要", "please", "help", "总结", "提取", "检查", "纠错"],
            IntentCategory.GREETING:   ["你好", "嗨", "hello", "hi"],
            IntentCategory.REVIEW:     ["费用", "报销", "发票", "合同金额"],
            IntentCategory.TECHNICAL:  ["接口", "api", "字段", "error", "部署", "配置"],
            IntentCategory.PERMISSION: ["权限", "角色", "账户", "账号", "用户信息"],
        }
        best_cat, best_score = IntentCategory.OTHER, 0.0
        for cat, kws in patterns.items():
            hits = sum(1 for kw in kws if kw in msg)
            if hits:
                score = hits / len(kws)
                if score > best_score:
                    best_score, best_cat = score, cat
        return {"intent": best_cat, "confidence": best_score}

    # ── 投票合并 ──────────────────────────────────────────────────────────────

    @staticmethod
    def _intent_weights(embedding_enabled: bool) -> list:
        """R-RF01: 从环境变量读取意图识别权重。格式: "LLM:0.7,EMB:0.2,PAT:0.1"

        未设置时使用默认权重。
        """
        raw = os.getenv("INTENT_WEIGHTS", "")
        if raw:
            parts = {}
            for item in raw.split(","):
                k, v = item.strip().split(":")
                parts[k.upper()] = float(v)
            if embedding_enabled:
                return [
                    ("llm", parts.get("LLM", 0.7)),
                    ("emb", parts.get("EMB", 0.2)),
                    ("pat", parts.get("PAT", 0.1)),
                ]
            else:
                return [
                    ("llm", parts.get("LLM", 0.85)),
                    ("pat", parts.get("PAT", 0.15)),
                ]
        # 默认权重
        if embedding_enabled:
            return [("llm", 0.7), ("emb", 0.2), ("pat", 0.1)]
        return [("llm", 0.85), ("pat", 0.15)]

    def _vote(self, llm: Dict, emb: Dict, pat: Dict) -> tuple:
        """R-RF01: 加权投票。返回 (intent, conflict_detected, scores_dict)。

        scores_dict 格式: {"technical": 0.72, "review": 0.15, ...}
        """
        # LLM 失败时降级
        if llm.get("failed"):
            if emb.get("intent") != IntentCategory.OTHER and emb.get("confidence", 0.0) > 0:
                return emb["intent"], False, {}
            if pat.get("intent") != IntentCategory.OTHER and pat.get("confidence", 0.0) > 0:
                return pat["intent"], False, {}
            return IntentCategory.OTHER, False, {}

        # 冲突检测：LLM 和 Pattern 给出不同意图且各自高置信度
        llm_intent = llm.get("intent", IntentCategory.OTHER)
        pat_intent = pat.get("intent", IntentCategory.OTHER)
        llm_conf = llm.get("confidence", 0.0)
        pat_conf = pat.get("confidence", 0.0)

        conflict = (
            llm_intent != IntentCategory.OTHER
            and pat_intent != IntentCategory.OTHER
            and llm_intent != pat_intent
            and llm_conf > 0.6
            and pat_conf > 0.6
        )

        # 权重计算（R-RF01: 支持环境变量 INTENT_WEIGHTS 动态配置）
        weight_pairs = self._intent_weights(self._embedding_enabled)
        weights = []
        for name, w in weight_pairs:
            if name == "llm":
                weights.append((llm, w))
            elif name == "emb":
                weights.append((emb, w))
            elif name == "pat":
                weights.append((pat, w))

        scores: Dict[IntentCategory, float] = {}
        for result, w in weights:
            cat = result.get("intent", IntentCategory.OTHER)
            conf = result.get("confidence", 0.0)
            scores[cat] = scores.get(cat, 0.0) + w * conf

        best = max(scores, key=scores.get)
        scores_serializable = {k.value: v for k, v in scores.items()}

        # 冲突时保留 LLM 判断但标记冲突
        if conflict:
            return llm_intent, True, scores_serializable

        best_intent = best if scores[best] >= self.threshold else IntentCategory.OTHER
        return best_intent, False, scores_serializable

    # ── 实体提取 ──────────────────────────────────────────────────────────────

    async def _extract_entities(self, message: str) -> Dict[str, List[str]]:
        """用 LLM 从消息中提取结构化实体。"""
        message = self._clean_text(message)
        prompt = f"""从文档处理请求中提取实体，返回 JSON（字段值为列表，没有则为空列表）:
消息: "{message}"
格式: {{"document":[],"topic":[],"date":[],"person":[],"system":[],"risk":[]}}"""
        prompt = self._clean_text(prompt)
        try:
            resp = await self.client.messages.create(
                model=self.model, max_tokens=256, temperature=0.0,
                messages=[{"role": "user", "content": prompt}],
            )
            raw = resp.content[0].text
            s, e = raw.find("{"), raw.rfind("}") + 1
            return json.loads(raw[s:e])
        except Exception:
            return {"document": [], "topic": [], "date": [], "person": [], "system": [], "risk": []}

    # ── 辅助 ──────────────────────────────────────────────────────────────────

    async def _load_template_embeddings(self) -> None:
        """懒加载所有模板的 Embedding（只在首次调用时执行）。"""
        missing = [cat for cat in _TEMPLATES if cat not in self._tpl_embeddings]
        if not missing:
            return

        all_texts = [t for cat in missing for t in _TEMPLATES[cat]]
        vecs = [await self._embed_text(text) for text in all_texts]
        idx = 0
        for cat in missing:
            n = len(_TEMPLATES[cat])
            self._tpl_embeddings[cat] = vecs[idx: idx + n]
            idx += n

    async def _embed_text(self, text: str) -> List[float]:
        """
        生成文本向量。

        如果未来接入的官方/兼容客户端提供 embeddings.create，会优先使用远端向量；
        当前模型服务没有该资源时，退化为字符 n-gram 哈希向量。这样不会因为
        Embedding 服务缺失导致三路融合中断。
        """
        embeddings = getattr(self.client, "embeddings", None)
        if embeddings is not None:
            try:
                resp = await embeddings.create(model="voyage-3-lite", input=[text])
                return list(resp.data[0].embedding)
            except Exception as ex:
                logger.warning(f"远端 Embedding 失败，使用本地向量兜底: {ex}")

        return self._local_embedding(text)

    @staticmethod
    def _local_embedding(text: str, dims: int = 256) -> List[float]:
        """稳定的字符 n-gram 哈希向量，用于无远端 Embedding 时的语义近似匹配。"""
        normalized = text.lower().strip()
        vec = [0.0] * dims
        tokens = set()
        for n in (1, 2, 3):
            if len(normalized) >= n:
                tokens.update(normalized[i:i + n] for i in range(len(normalized) - n + 1))
        if not tokens:
            tokens.add(normalized)

        for token in tokens:
            digest = hashlib.md5(token.encode("utf-8")).digest()
            idx = int.from_bytes(digest[:4], "big") % dims
            sign = 1.0 if digest[4] % 2 == 0 else -1.0
            vec[idx] += sign
        return vec

    def _urgency(self, message: str, intent: IntentCategory) -> UrgencyLevel:
        msg = message.lower()
        for level, kws in _URGENCY_KEYWORDS.items():
            if any(kw in msg for kw in kws):
                return level
        if intent == IntentCategory.ESCALATION:
            return UrgencyLevel.HIGH
        if intent == IntentCategory.COMPLAINT:
            return UrgencyLevel.MEDIUM
        return UrgencyLevel.LOW

    # ── R-RF06: 追问评估 ──────────────────────────────────────────────────

    # 各类意图期望的关键实体槽位（缺失时可触发追问）
    _INTENT_EXPECTED_SLOTS: Dict[IntentCategory, List[str]] = {
        IntentCategory.QUERY:      ["document", "topic"],
        IntentCategory.COMPLAINT:  ["document", "topic", "risk"],
        IntentCategory.REQUEST:    ["document"],
        IntentCategory.REVIEW:     ["document"],
        IntentCategory.TECHNICAL:  ["system"],
        IntentCategory.PERMISSION: ["system"],
        # 以下意图通常自包含，不期望特定槽位
        IntentCategory.GREETING:   [],
        IntentCategory.ESCALATION: [],
        IntentCategory.FEEDBACK:   [],
        IntentCategory.OTHER:      [],
    }

    # 追问模板：每种意图缺槽位时的预设问题
    _CLARIFICATION_TEMPLATES: Dict[IntentCategory, Dict[str, str]] = {
        IntentCategory.QUERY: {
            "document": "您想查询哪个文档或哪类制度的内容？",
            "topic": "您想了解关于什么主题的信息？",
        },
        IntentCategory.COMPLAINT: {
            "document": "您反馈的问题涉及哪个文档？",
            "topic": "您反馈的问题主要关于什么方面？",
            "risk": "您担心的风险具体是什么类型（合规/安全/质量等）？",
        },
        IntentCategory.REQUEST: {
            "document": "您希望对哪个文档执行操作？请提供文档名称或编号。",
        },
        IntentCategory.REVIEW: {
            "document": "您需要审校哪个文档？请提供文档名称或编号。",
        },
        IntentCategory.TECHNICAL: {
            "system": "您遇到的技术问题涉及哪个系统或模块？",
        },
        IntentCategory.PERMISSION: {
            "system": "您想查询哪个系统的权限说明？",
        },
    }

    def _assess_clarification(
        self,
        message: str,
        intent: IntentCategory,
        confidence: float,
        entities: Dict[str, List[str]],
        conflict: bool = False,
        intent_scores: Optional[Dict[str, float]] = None,
    ) -> ClarificationNeed:
        """评估是否需要追问用户补充信息。

        判定逻辑（纯规则，零额外 LLM 调用）：
        1. 置信度过低（< 0.4）→ 必须追问
        2. 意图为 OTHER 且置信度 < 0.5 → 追问意图澄清
        3. 多路投票冲突 → 可能追问
        4. 消息过短且非问候语 → 可能追问
        5. 检测到的意图缺少关键实体槽位 → 追问缺失信息

        Returns:
            ClarificationNeed — needed=False 表示信息充分，无需追问
        """
        reasons: List[str] = []
        questions: List[str] = []
        missing_slots: List[str] = []

        msg = message.strip()

        # ── 规则 1: 置信度过低 ─────────────────────────────────────────
        clarification_threshold = float(os.getenv("INTENT_CLARIFY_CONFIDENCE_THRESHOLD", "0.4"))
        if confidence < clarification_threshold:
            reasons.append(f"意图置信度过低 ({confidence:.2f} < {clarification_threshold})")
            if intent == IntentCategory.OTHER:
                questions.append("抱歉，我没有完全理解您的问题。能否再详细描述一下您需要什么帮助？")
            else:
                questions.append(
                    f"我理解您可能想进行{self._intent_display_name(intent)}，"
                    f"但不太确定。能否再详细描述一下您的需求？"
                )
            return ClarificationNeed(
                needed=True,
                reason="; ".join(reasons),
                questions=questions,
                missing_slots=missing_slots,
            )

        # ── 规则 2: OTHER 意图 + 中等置信度 ─────────────────────────────
        if intent == IntentCategory.OTHER and confidence < 0.55:
            reasons.append(f"无法明确分类意图 (OTHER, confidence={confidence:.2f})")
            questions.append("请问您是想查询文档信息、提交审校请求，还是有其他需求？")
            return ClarificationNeed(
                needed=True,
                reason="; ".join(reasons),
                questions=questions,
                missing_slots=missing_slots,
            )

        # ── 规则 3: 多路投票冲突 ───────────────────────────────────────
        if conflict:
            reasons.append("意图识别多路投票存在分歧")
            if intent_scores:
                sorted_scores = sorted(intent_scores.items(), key=lambda x: x[1], reverse=True)
                if len(sorted_scores) >= 2:
                    top2 = [s[0] for s in sorted_scores[:2]]
                    questions.append(
                        f"您的问题可能属于{'或'.join(top2)}类型，能再具体说明一下吗？"
                    )
            if not questions:
                questions.append("能再具体说明一下您的需求吗？")

        # ── 规则 4: 消息过短且非问候 ────────────────────────────────────
        if len(msg) < 10 and intent != IntentCategory.GREETING:
            if not reasons:
                reasons.append("查询过于简短，信息不足")
            if not questions:
                questions.append("您的问题比较简短，能提供更多细节吗？")

        # ── 规则 5: 关键实体槽位缺失 ────────────────────────────────────
        expected_slots = self._INTENT_EXPECTED_SLOTS.get(intent, [])
        for slot in expected_slots:
            if not entities.get(slot):
                missing_slots.append(slot)
                templates = self._CLARIFICATION_TEMPLATES.get(intent, {})
                question = templates.get(slot)
                if question and question not in questions:
                    questions.append(question)

        if missing_slots and not reasons:
            reasons.append(f"缺少关键信息: {', '.join(missing_slots)}")

        if reasons or questions:
            return ClarificationNeed(
                needed=True,
                reason="; ".join(reasons) if reasons else "关键信息不足",
                questions=questions,
                missing_slots=missing_slots,
            )

        return ClarificationNeed()

    @staticmethod
    def _intent_display_name(intent: IntentCategory) -> str:
        """意图类别的人类可读名称。"""
        _NAMES = {
            IntentCategory.QUERY:      "文档查询",
            IntentCategory.COMPLAINT:  "问题反馈",
            IntentCategory.REQUEST:    "文档处理",
            IntentCategory.GREETING:   "问候",
            IntentCategory.ESCALATION: "人工复核",
            IntentCategory.TECHNICAL:  "技术问题",
            IntentCategory.REVIEW:     "文档审校",
            IntentCategory.PERMISSION: "权限查询",
            IntentCategory.FEEDBACK:   "反馈",
            IntentCategory.OTHER:      "其他",
        }
        return _NAMES.get(intent, intent.value)

    # ── 缓存 ──────────────────────────────────────────────────────────────

    def _cache_key(self, message: str) -> str:
        return self._clean_text(message)[:200]

    @staticmethod
    def _clean_text(value: Any) -> str:
        """移除 Unicode 代理字符，避免 HTTP 客户端编码 prompt 时崩溃。"""
        if value is None:
            return ""
        if not isinstance(value, str):
            value = str(value)
        return value.encode("utf-8", errors="ignore").decode("utf-8")

    @property
    def cache_stats(self) -> Dict[str, Any]:
        total = self.cache_hits + self.cache_misses
        return {
            "size": len(self._cache),
            "hits": self.cache_hits,
            "misses": self.cache_misses,
            "hit_rate": self.cache_hits / total if total else 0.0,
        }
