# DocFlow 记忆隔离加固与 GDPR 合规 — 实施计划

版本：v0.2
日期：2026-06-26
状态：✅ 已实施（5 个 Phase 全部完成；86 个相关测试通过）

> 2026-07-28 存储更新：关系 Store 已迁移 MySQL 8.4；旧 SQLite 路径/备份指令不得用于当前生产。
对应需求：`doc/requirements/MEMORY_ISOLATION_GDPR_REQUIREMENT.md`

> 实施结果（2026-06-26）：Phase 1-5 已落地。`MEMORY_STRICT_ISOLATION=1`（默认），`user_id` 在 `AgentMemoryStore.search()` 中为必填；GDPR `delete_by_user_id()` / `delete_by_tenant_id()` / `restore_by_user_id()` 已实现；`_build_where()` 始终包含 `user_id` 过滤；`MemoryScopePolicy.allow()` 中 user_id/tenant_id 检查已下沉到存储层；`RequestContext` 已新增于 `core/security.py`；`DeclarativeMemoryStore` 版本历史已实现（Redis 不可用时静默降级）。`tests/test_memory_isolation.py` 新增 20 个测试用例。

> 本计划将记忆隔离缺口拆分为 5 个可独立提交的 Phase。实施原则：**先补硬过滤和删除能力（Phase 1-2），再优化架构（Phase 3-4），最后补测试（Phase 5）**。Phase 1 和 Phase 2 为 P0，必须优先完成。

---

## 总览

```text
Phase 1  存储层 user_id 强制硬过滤（P0）
  1.1  AgentMemoryStore.search() user_id 必填化
  1.2  _build_where() 始终包含 user_id 条件
  1.3  DocumentKnowledgeBase._scope_where() 强制 user_id
  1.4  新增 MEMORY_STRICT_ISOLATION 环境变量（默认开启）

Phase 2  GDPR 批量删除 API（P0）
  2.1  AgentMemoryStore.delete_by_user_id() / delete_by_tenant_id()
  2.2  DeclarativeMemoryStore.delete_all_for_user()
  2.3  MemoryManager.delete_all_for_user() 统一入口
  2.4  软删除 + 审计日志

Phase 3  MemoryScopePolicy 解耦（P1）
  3.1  user_id/tenant_id 基础过滤下沉到存储层
  3.2  visibility_scope 跨会话策略保留灰度控制
  3.3  环境变量语义重新定义

Phase 4  工程优化（P2）
  4.1  RequestContext 统一传递
  4.2  DeclarativeMemory 版本历史

Phase 5  安全绕过测试（P1）
  5.1  跨用户/跨租户检索测试
  5.2  API 身份伪造测试
  5.3  doc_id 绕过 tenant 过滤测试
```

推荐提交顺序：Phase 1 → Phase 2 → Phase 3 → Phase 5 → Phase 4。
Phase 1 和 Phase 2 可合并提交（都属于安全硬加固）。

---

## 改动用文件清单

| 文件 | Phase | 改动类型 |
|------|-------|---------|
| `memory/agent_memory.py` | 1, 2 | 修改 `search()` 签名 + `_build_where()` 强制过滤 + 新增 `delete_by_user_id/tenant_id()` |
| `memory/declarative_memory.py` | 2, 4 | 新增 `delete_all_for_user()` + 版本历史 |
| `memory/conversation_memory.py` | 2, 4 | 新增 `delete_all_for_user()` + 接入 `RequestContext` |
| `memory/scope_policy.py` | 3 | 基础过滤逻辑下沉，保留跨会话策略 |
| `mcp/document_knowledge_base.py` | 1 | `_scope_where()` 强制 user_id |
| `core/security.py` | 4 | 新增 `RequestContext` dataclass |
| `api/main.py` | 4 | `_get_memory_context()` 改用 `RequestContext` |
| `tests/test_memory_isolation.py` | 5 | **新增** 安全绕过测试 |
| `tests/test_memory_gdpr.py` | 5 | **新增** GDPR 删除测试 |
| `tests/test_agent_memory.py` | 1, 3 | 更新测试适配新签名 |
| `.env.example` | 1, 3 | 新增环境变量文档 |

---

## Phase 1：存储层 user_id 强制硬过滤（P0）

目标：`user_id` 从可选参数变为必填，存储层始终执行隔离，不依赖上层传递。

### 1.1 `AgentMemoryStore.search()` user_id 必填化

**文件**：`memory/agent_memory.py`

改动：

```python
# 旧签名
def search(self, *, query, top_k=5, user_id=None, tenant_id=None, ...)

# 新签名 — user_id 必填（默认值仅保留向后兼容的 sentinel）
def search(self, *, query, top_k=5,
           user_id: str = _REQUIRED,  # sentinel，不传则抛异常
           tenant_id: str = "default",
           conv_id=None, doc_id=None, ...)
```

实现细节：
- 使用 sentinel 对象 `_REQUIRED = object()` 检测调用方是否传参（sentinel 非 str，仅用于默认值占位）
- 如果 `user_id is _REQUIRED` 且 `MEMORY_STRICT_ISOLATION=1`，抛出 `ValueError("user_id is required for memory search")`
- 如果显式传 `user_id=""` 或 `user_id=None`，视为"只匹配 user_id 为空的 legacy 记录"（不抛异常，由 `_build_where` 添加 `{"user_id": ""}` 精确匹配）
- `AgentMemoryStore.search_by_policy()` 同样适用（已通过 `MemoryScopeRequest.user_id` 强制）

### 1.2 `_build_where()` 始终包含 user_id

**文件**：`memory/agent_memory.py`

改动逻辑：
- 无论如何，`user_id` 条件始终拼入 `filters`
- 如果传入的是空字符串，添加 `{"user_id": ""}` 精确匹配 legacy 空记录
- 这确保即使调用方传了空值，也不会返回全量数据

```python
@classmethod
def _build_where(cls, *, user_id="", tenant_id="default", ...):
    filters = []
    # user_id 始终添加（包括空字符串）
    filters.append({"user_id": cls._clean(user_id)})
    if cls._clean(tenant_id):
        filters.append({"tenant_id": cls._clean(tenant_id)})
    # ... 其他可选字段
    return {"$and": filters}
```

### 1.3 `DocumentKnowledgeBase._scope_where()` 强制 user_id

**文件**：`mcp/document_knowledge_base.py`

改动：与 1.2 一致，`_scope_where()` 不再允许 `user_id=None` 时返回 `None`（即无过滤）。

```python
@staticmethod
def _scope_where(*, doc_id=None, user_id="", tenant_id="default", conv_id=""):
    if doc_id:
        # 显式 doc_id 时仍必须叠加 user_id + tenant_id
        filters = [{"doc_id": doc_id}]
        if user_id:
            filters.append({"user_id": user_id})
        if tenant_id:
            filters.append({"tenant_id": tenant_id})
        return {"$and": filters}
    # 无 doc_id 时至少需要 user_id
    if not user_id:
        raise ValueError("user_id is required for document search scope")
    # ... 原有逻辑
```

### 1.4 新增 `MEMORY_STRICT_ISOLATION` 环境变量

**文件**：`.env.example`、`memory/agent_memory.py`

```bash
# .env.example 新增
# 强制存储层隔离（默认开启）。关闭后恢复旧行为（仅开发/测试用）。
MEMORY_STRICT_ISOLATION=1
```

实现：在 `search()` 入口处检查：
- `MEMORY_STRICT_ISOLATION=1`（默认）：user_id 必填，缺则抛异常
- `MEMORY_STRICT_ISOLATION=0`：恢复旧 Optional 行为（向后兼容）

验收：
- [ ] 不传 `user_id` + `MEMORY_STRICT_ISOLATION=1` → `ValueError`
- [ ] 传 `user_id="u1"` → 仅返回 u1 的记录
- [ ] `MEMORY_STRICT_ISOLATION=0` → 旧行为不受影响
- [ ] 现有测试套件全部通过

---

## Phase 2：GDPR 批量删除 API（P0）

目标：提供按 user_id / tenant_id 批量删除记忆的能力，支持软删除 + 审计。

### 2.1 `AgentMemoryStore.delete_by_user_id()` / `delete_by_tenant_id()`

**文件**：`memory/agent_memory.py`

新增方法：

```python
def delete_by_user_id(self, user_id: str, *,
                      hard: bool = False,
                      audit_user: str = "") -> Dict[str, int]:
    """按 user_id 删除所有记忆。

    Args:
        user_id: 要删除的用户 ID
        hard: True=物理删除，False=软删除（标记 is_deleted=true）
        audit_user: 执行删除操作的管理员 ID

    Returns:
        {'marked': N, 'deleted': N}
    """
    if hard:
        # ChromaDB 物理删除
        self._collection.delete(where={"user_id": user_id})
        return {'deleted': -1}  # ChromaDB delete 不返回 count
    else:
        # 软删除：更新 metadata
        results = self._collection.get(where={"user_id": user_id})
        ids = results.get("ids", [])
        if ids:
            now = datetime.now().isoformat()
            self._collection.update(
                ids=ids,
                metadatas=[{
                    "is_deleted": "true",
                    "deleted_at": now,
                    "deleted_by": audit_user,
                }] * len(ids),
            )
        return {'marked': len(ids), 'deleted': 0}

def delete_by_tenant_id(self, tenant_id: str, *,
                        hard: bool = False,
                        audit_user: str = "") -> Dict[str, int]:
    """按 tenant_id 删除所有记忆。与 delete_by_user_id 逻辑一致。"""
    ...
```

注意点：
- 软删除标记 `is_deleted=true` 的记录在 `search()` 中自动过滤（已有 `is_deprecated` 过滤逻辑，扩展 `is_deleted` 过滤）
- ChromaDB 的 `collection.delete(where=...)` 不返回删除计数，返回 `{'deleted': -1}` 表示数量未知
- 同时新增 `restore_by_user_id()` 用于软删除恢复（30 天窗口内）

### 2.2 `DeclarativeMemoryStore.delete_all_for_user()`

**文件**：`memory/declarative_memory.py`

新增方法：

```python
async def delete_all_for_user(self, user_id: str) -> Dict[str, int]:
    """删除用户的所有陈述性记忆（偏好 + 事实）。

    Returns:
        {'prefs_deleted': N, 'facts_deleted': N}
    """
    prefs_count = 0
    facts_count = 0

    # 删除偏好: dm:user:{user_id}:pref:*
    pattern = self._pref_pattern(user_id)
    prefs_count = await self._delete_by_pattern(pattern)

    # 删除事实: dm:user:{user_id}:fact:*
    pattern = self._fact_pattern_user(user_id)
    facts_count = await self._delete_by_pattern(pattern)

    return {'prefs_deleted': prefs_count, 'facts_deleted': facts_count}

async def _delete_by_pattern(self, pattern: str) -> int:
    """按 Redis key pattern 扫描并删除。"""
    count = 0
    if self._redis_available:
        cursor = 0
        while True:
            cursor, keys = await self._run_async(
                self._redis.scan, cursor, match=pattern, count=50
            )
            for k in keys:
                await self._run_async(self._redis.delete, k)
                count += 1
            if cursor == 0:
                break
    else:
        # 内存模式：遍历删除
        for k in list(self._redis._data.keys()):
            if k.startswith(pattern.replace("*", "")):
                self._redis.delete(k)
                count += 1
    return count
```

### 2.3 `MemoryManager.delete_all_for_user()` 统一入口

**文件**：`memory/conversation_memory.py`

新增方法：

```python
async def delete_all_for_user(self, user_id: str, *,
                               hard: bool = False,
                               audit_user: str = "") -> Dict[str, Any]:
    """协调删除用户的所有记忆（短期 + 长期 + 陈述性）。

    删除范围：
      - Redis 短期记忆 (stm:{user_id}:*)
      - SQLite session_log (按 user_id)
      - ChromaDB episodic (user_profile + episodic)
      - AgentMemoryStore (agent_memory)
      - DeclarativeMemoryStore (偏好 + 事实)
    """
    result = {}
    # 1. Redis 短期记忆
    # 2. SQLite session_log
    # 3. ChromaDB episodic / user_profile
    # 4. AgentMemoryStore
    # 5. DeclarativeMemoryStore
    # 6. 审计日志
    return result
```

### 2.4 审计日志

- 使用 `logging.Logger("audit.gdpr")` 专用 logger
- 格式：`GDPR_DELETE user_id=xxx tenant_id=xxx audit_user=xxx scope=all hard=false result={...}`
- 可通过环境变量 `GDPR_AUDIT_LOG_PATH` 指定独立日志文件

验收：
- [ ] `delete_by_user_id("u1")` 后该用户所有记忆不可检索
- [ ] 软删除 30 天内可恢复
- [ ] 硬删除不可逆
- [ ] 审计日志完整记录
- [ ] 其他用户数据不受影响

---

## Phase 3：MemoryScopePolicy 基础隔离解耦（P1）

目标：将 user_id/tenant_id 硬过滤从灰度策略中分离，基础隔离始终生效。

### 3.1 职责重新划分

| 层 | 职责 | 控制开关 |
|---|---|---|
| **存储层**（`_build_where` / `_scope_where`） | user_id / tenant_id 硬过滤 | `MEMORY_STRICT_ISOLATION`（默认开启） |
| **策略层**（`MemoryScopePolicy`） | visibility_scope 跨会话复用控制 | `MEMORY_SCOPE_POLICY_ENABLED`（默认关闭） |

### 3.2 代码改动

**文件**：`memory/scope_policy.py`

`MemoryScopePolicy.allow()` 中移除 user_id / tenant_id 检查（已下沉到存储层），仅保留 visibility_scope 相关逻辑：

```python
def allow(self, metadata, req):
    # user_id / tenant_id 检查已由 _build_where() 保证，此处不再重复
    scope = self.scope(metadata)
    source_conv = self.source_conv_id(metadata)  # 从 metadata 提取来源会话
    source_doc = self.source_doc_id(metadata)    # 从 metadata 提取来源文档
    if scope == "request":
        return False
    if scope == "conversation":
        return source_conv == req.conv_id or bool(req.explicit_history)
    if scope == "document":
        return (
            env_flag("MEMORY_DOCUMENT_SCOPE_INJECT_ENABLED", default=True)
            and bool(req.doc_id)
            and req.allows_doc(source_doc)
        )
    if scope == "user":
        return env_flag("MEMORY_USER_SCOPE_INJECT_ENABLED", default=True)
    # ... project / global_template 同理
```

### 3.3 环境变量语义

| 变量 | 默认值 | 语义 |
|------|--------|------|
| `MEMORY_STRICT_ISOLATION` | `1` | 存储层强制 user_id/tenant_id 过滤 |
| `MEMORY_SCOPE_POLICY_ENABLED` | `0` | 跨会话 visibility_scope 复用策略 |

验收：
- [ ] `MEMORY_STRICT_ISOLATION=1` + `MEMORY_SCOPE_POLICY_ENABLED=0`：仅基础隔离，不跨会话复用
- [ ] `MEMORY_STRICT_ISOLATION=1` + `MEMORY_SCOPE_POLICY_ENABLED=1`：基础隔离 + document/user 跨会话复用
- [ ] `MEMORY_STRICT_ISOLATION=0`：完全向后兼容旧行为

---

## Phase 4：工程优化（P2）

### 4.1 RequestContext 统一传递

**文件**：`core/security.py`（新增）、`memory/conversation_memory.py`、`api/main.py`

```python
# core/security.py 新增
from dataclasses import dataclass, field
from typing import Optional, List

@dataclass(frozen=True)
class RequestContext:
    """跨层传递的请求上下文，统一承载身份和权限信息。"""
    user_id: str
    tenant_id: str = "default"
    conv_id: str = ""
    doc_id: Optional[str] = None
    allowed_doc_ids: Optional[List[str]] = None
    permission_level: str = "default"

    @classmethod
    def from_principal(cls, principal: Principal, *,
                       conv_id: str = "",
                       doc_id: Optional[str] = None,
                       allowed_doc_ids: Optional[List[str]] = None) -> "RequestContext":
        return cls(
            user_id=principal.user_id,
            tenant_id=principal.tenant_id,
            conv_id=conv_id,
            doc_id=doc_id,
            allowed_doc_ids=allowed_doc_ids,
            permission_level=principal.permission_level,
        )
```

`MemoryManager.get_context()` 新增重载：
```python
async def get_context(self, ctx: RequestContext, query: str = "") -> MemoryContext:
    ...
```

旧签名保留为 deprecated wrapper：
```python
async def get_context(self, user_id=None, conv_id=None, ..., ctx=None):
    if ctx is not None:
        # 新路径
        ...
    else:
        # deprecated 路径
        ...
```

### 4.2 DeclarativeMemory 版本历史

**文件**：`memory/declarative_memory.py`

> ⚠️ 实现注意：`DeclarativeMemoryStore._redis` 在 Redis 不可用时降级为 `_InMemoryHashStore`，后者仅支持 Hash 操作（`hset/hget/hgetall/hdel`），不支持 List 操作（`lpush/ltrim/lrange`）。版本历史需在 `_InMemoryHashStore` 中新增 `_list_store: Dict[str, List[str]]` 字段及对应的 `lpush`/`ltrim`/`lrange` 方法，或仅在 `self._redis_available=True` 时启用版本历史（Redis 不可用时静默跳过，不阻塞主流程）。

`set_pref()` 改动：
```python
async def set_pref(self, user_id, field, value):
    key = self._pref_key(user_id, field)
    # 1. 写入新值（沿用现有逻辑：Redis Hash hset）
    if self._redis_available:
        await self._run_async(
            lambda: (
                self._redis.hset(key, "value", self._safe(value)),
                self._redis.expire(key, self._ttl),
            )[1]
        )
    else:
        self._redis.hset(key, "value", self._safe(value))
        self._redis.expire(key, self._ttl)
    # 2. 追加版本历史（仅 Redis 可用时；不可用时静默跳过）
    if self._redis_available:
        history_key = f"{key}:history"
        entry = json.dumps({"value": self._safe(value), "updated_at": datetime.now().isoformat()})
        await self._run_async(self._redis.lpush, history_key, entry)
        await self._run_async(self._redis.ltrim, history_key, 0, 9)
```

新增 `get_pref_history()`：
```python
async def get_pref_history(self, user_id, field) -> List[Dict[str, str]]:
    """获取用户偏好的变更历史（最近 10 条）。Redis 不可用时返回空列表。"""
    if not self._redis_available:
        return []  # _InMemoryHashStore 不支持 list 操作，静默降级
    history_key = f"{self._pref_key(user_id, field)}:history"
    raw = await self._run_async(self._redis.lrange, history_key, 0, -1)
    return [json.loads(entry) for entry in (raw or [])]
```

验收：
- [ ] `get_context(ctx=RequestContext(...))` 与旧参数方式行为一致
- [ ] 偏好变更历史可追溯

---

## Phase 5：安全绕过测试（P1）

**新文件**：`tests/test_memory_isolation.py`、`tests/test_memory_gdpr.py`

### 5.1 跨用户检索测试

```python
class TestMemoryIsolation:
    async def test_search_rejects_missing_user_id(self):
        """不传 user_id 时抛出异常。"""
        store = AgentMemoryStore()
        with pytest.raises(ValueError, match="user_id is required"):
            store.search(query="test")

    async def test_search_cross_user_isolation(self):
        """用户 A 无法检索用户 B 的记忆。"""
        store = AgentMemoryStore()
        store.add_record(user_id="user_a", content="A 的秘密")
        store.add_record(user_id="user_b", content="B 的秘密")
        results = store.search(query="秘密", user_id="user_a")
        assert all(r["user_id"] == "user_a" for r in results)
        assert len([r for r in results if "B" in r["content"]]) == 0

    async def test_search_cross_tenant_isolation(self):
        """租户 A 无法检索租户 B 的记忆。"""
        ...

    async def test_doc_id_cannot_bypass_tenant_filter(self):
        """显式 doc_id 不能绕过 tenant 过滤。"""
        ...
```

### 5.2 API 身份伪造测试

```python
class TestAPISecurity:
    async def test_agent_memory_search_forged_user_id(self):
        """agent_memory_search 工具伪造 user_id 被 Principal 覆盖。"""
        ...

    async def test_api_agent_memory_endpoint_principal_override(self):
        """POST /agent-memory/search 传入其他用户的 user_id 被服务器覆盖。"""
        ...
```

### 5.3 绕过路径测试

```python
class TestBypassPrevention:
    async def test_doc_id_bypass_tenant(self):
        """通过 doc_id 访问其他租户的文档 → 拒绝。"""
        ...

    async def test_hybrid_search_bypass_user(self):
        """混合检索绕过用户过滤 → 拒绝。"""
        ...

    async def test_redis_key_cross_tenant(self):
        """Redis key 不含租户维度 → 不会跨租户读取。"""
        ...
```

### GDPR 删除测试

```python
class TestGDPRDeletion:
    async def test_delete_by_user_id_clears_all_memories(self):
        """删除用户后所有记忆不可检索。"""
        ...

    async def test_soft_delete_restore(self):
        """软删除后 30 天内可恢复。"""
        ...

    async def test_hard_delete_irreversible(self):
        """硬删除不可逆。"""
        ...
```

验收：
- [ ] 所有新增测试用例通过
- [ ] 测试覆盖 3 个存储层（ChromaDB / Redis / SQLite）
- [ ] 测试覆盖 API 层身份覆盖

---

## 风险与约束

| 风险 | 缓解措施 |
|------|---------|
| `search()` 签名变更破坏现有调用 | Phase 1 通过 `MEMORY_STRICT_ISOLATION` 开关灰度；sentinel 仅在开启时生效 |
| ChromaDB `delete(where=...)` 不返回计数 | 审计日志中标注 `count=-1`，并通过 `get(where=...)` 预估 |
| Redis SCAN 大批量 key 删除性能 | 单次 SCAN 50 key，游标分页；软删除模式下先标记后异步清理 |
| legacy 空 user_id 数据 | `_build_where()` 传入空字符串时精确匹配 `user_id=""`，不返回全量 |
| 与 `HIGH_CONCURRENCY_TENANT_ISOLATION_PLAN.md` Phase 5 重叠 | 本计划的 Phase 5（安全测试）可为高并发计划的 Phase 5 提供基础；两计划不冲突 |

---

## 与现有计划的关系

| 现有计划 | 如何协同 |
|---------|---------|
| `HIGH_CONCURRENCY_TENANT_ISOLATION_PLAN.md` | 本计划聚焦 Memory 层，是该计划 R-CTI-06 的具体细化；Phase 5 安全测试可直接复用到高并发计划 |
| `MEMORY_SCOPE_POLICY_PLAN.md` | 本计划 Phase 3 解耦基础过滤与跨会话策略，不影响已完成的 scope policy 功能 |
| `MEMORY_SIMPLIFICATION_PLAN.md` | 不影响三策略简化架构 |
