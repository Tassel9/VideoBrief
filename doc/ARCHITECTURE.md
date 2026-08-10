# DocFlow 系统架构

> 日期：2026-07-28
> 本文档提供 DocFlow 的架构全景图、功能模块速览、模块间数据流和代码目录组织。

---

## 一、系统分层总览

DocFlow 是一个**智能文档处理 AI Agent 平台**，采用分层架构：

```mermaid
graph TB
    subgraph 接入层["🌐 接入层"]
        API["FastAPI :8000<br/>REST + WebSocket + SSE"]
        GW["Gateway<br/>多入口路由"]
        FE["React/Vite 前端<br/>文档工作台"]
    end

    subgraph 编排层["🧠 编排层"]
        ORCH["AgentHarness<br/>Run + CapabilitySnapshot<br/>生命周期与策略统一入口"]
        ROUTER["ExecutionRouter<br/>两级复杂度评估<br/>direct / boundedReAct / planSolve"]
        PIPE["AgentPipeline<br/>2-5步顺序流水线"]
    end

    subgraph Agent层["🤖 Agent 层"]
        GA["GeneralAgent<br/>文档问答/通用对话"]
        TA["TechnicalAgent<br/>技术文档分析"]
        RA["ReviewAgent<br/>文档审校/规则检查"]
        CRITIC["CriticAgent<br/>5维质量审查"]
        SUPV["SupervisorAgent<br/>任务分解 + DAG"]
        SYNTH["SynthesisAgent<br/>结果综合"]
    end

    subgraph 工具层["🔧 工具层"]
        TM["MCPToolManager<br/>注册/缓存/熔断/白名单"]
        DOCTOOLS["文档工具<br/>doc_search / doc_summarize<br/>doc_keywords / doc_proofread<br/>read_document / write_document"]
        SKILLS["Skill 系统<br/>skills/ + data/skills/<br/>L1目录 + L2按需加载"]
        AGENTTOOL["Agent-as-Tool<br/>深度≤2"]
    end

    subgraph 核心层["⚙️ 核心层"]
        LLM["LLMClient<br/>统一模型调用<br/>租户参数注入"]
        MEM["Memory<br/>ChromaDB长期 + Redis短期"]
        RAG["RAG 检索<br/>Control: ChromaDB + BM25/RRF<br/>Candidate: SAG scoped search"]
        COMPACT["ContextCompactor<br/>4层压缩管线<br/>L1→L2→L2.5→L3→L4"]
        TENANT["TenantRuntime<br/>多租户参数注入"]
        MULTIMODAL["多模态处理<br/>ASR / OCR / VL<br/>媒体RAG入库"]
        DOMAIN_RISK["领域风险安全<br/>DomainRiskClassifier<br/>OutputControlStrategy<br/>DegradationPipeline"]
    end

    subgraph 数据层["💾 数据层"]
        CHROMA[("ChromaDB<br/>向量索引")]
        REDIS[("Redis<br/>缓存/队列/会话")]
        MYSQL[("MySQL 8.4<br/>业务状态 + SAG scope/graph")]
        ES[("Elasticsearch<br/>SAG vector/entity/event")]
    end

    subgraph 后台层["👷 后台层"]
        WORKER["DocumentWorker<br/>Redis Stream 消费<br/>解析→切片→向量化→摘要"]
    end

    FE --> API
    GW --> API
    API --> ORCH
    ORCH --> ROUTER
    ORCH --> PIPE
    ROUTER --> GA & TA & RA
    PIPE --> GA & TA & RA & CRITIC
    ORCH --> SUPV & SYNTH & CRITIC
    GA & TA & RA & CRITIC & SUPV --> TM
    TM --> DOCTOOLS & SKILLS & AGENTTOOL
    GA & TA & RA & CRITIC --> LLM
    LLM --> TENANT
    ORCH --> MEM & RAG & COMPACT & MULTIMODAL
    MEM --> CHROMA & REDIS
    RAG --> CHROMA & ES
    MULTIMODAL --> CHROMA
    TM --> CHROMA & REDIS
    API --> MYSQL
    API -.->|Redis Stream| WORKER
    WORKER --> CHROMA & MYSQL & ES & LLM
```

---

## 1.1 EvidenceBoard 多 Agent 动态协作路径

复杂文档任务新增框架无关的 `COLLABORATIVE` 路径。它不使用 LangGraph/AutoGen/CrewAI，也不把全局任务建模为 DAG；`EvidenceBoard` 关系状态是权威事实源，类型化事件只负责通知与投递。

```mermaid
flowchart TD
    U[User Request] --> R[ExecutionRouter]
    R -->|COLLABORATIVE| C[CoordinatorAgent]
    C -->|RunGoal + ProgressLedger| B[(EvidenceBoard / MySQL)]
    C -->|动态创建| W[Ready WorkItem]
    W -->|capability + permission + CAS claim| S[Specialist Agent]
    S -->|ArtifactRevision + EvidenceRef| A[Artifact Publisher]
    A -->|review_requested delivery| V[ReviewerAdapter]
    V -->|ReviewDecision| B
    B -->|accepted specialist artifacts| C
    C -->|按当前结果创建| SW[Synthesis WorkItem]
    SW --> S
    V -->|accepted synthesis revision| F[Deterministic Finalizer]
    F -->|explicit adoption + Run succeeded| B
    V -->|rework / abstain / escalate| H[Requeue or HITL Gate]
    H --> B
```

关键边界：

- `CoordinatorAgent` 只拥有目标、进度、动态任务创建和最终采纳权；不会预先生成固定执行图。
- Specialist 通过 Registry 筛选后主动 claim WorkItem；CAS、`lease_epoch` 和 heartbeat 阻止双 Owner 与过期提交。
- 正式结果必须发布为不可变 `ArtifactRevision`；物理加密存储、review state 与 adoption state 分层。
- Reviewer disabled、超时、异常和无效输出均映射为 `abstain/escalate`，强制审查不 fail-open。
- Event Log 与 per-consumer delivery 分离；重复投递、dead-letter 和 replay 不改变 Board 的权威性。
- HITL 复用 durable Run/Checkpoint/Gate，人工 Artifact 决定物化为不可变 ReviewDecision，再恢复原 Run。
- `disabled/shadow/canary/enforce` 控制发布；开发环境默认 Shadow，生产默认 disabled。Shadow 不 claim、不调用工具、不创建真实 Artifact/Gate，也不影响用户结果。
- legacy Supervisor/DAG 仅作为外部副作用与 Human Gate 发生前的兼容 fallback；发生或无法确认副作用后只能恢复原 Run 或转人工。

## 1.2 候选态知识自更新闭环

知识自更新当前是与在线 Document RAG 分离的 `candidate_only` 治理链路。它读取 Git diff 与确定性结果证据，生成版本化候选知识；只有通过规范校验的候选才能显式进入 STAGED Wiki，随后由成对评测决定保留或回滚。STAGED 内容不参与在线 Agent 召回，也不存在自动 ACTIVE 发布。

```mermaid
flowchart LR
    D[Git diff + outcome evidence] --> E[ExperienceEvent ledger]
    E --> O[Outcome Resolver]
    O --> C[Versioned Candidate]
    C --> W[Wiki Checker]
    W -->|pass + explicit stage| S[(STAGED Wiki revision)]
    W -->|fail/conflict| Q[Quarantined or rejected]
    S --> P[Document-only vs Document+Wiki paired eval]
    P -->|gate pass| K[Keep staged]
    P -->|regression/leakage| R[Rollback revision]
```

关系事件、Candidate、校验报告、Wiki revision 与 Eval run 统一写入 MySQL 8.4；SQLite 只用于显式临时单元测试/demo。Wiki 保留 Claim 与 `source_refs`，使用独立 tenant-scoped 检索，避免把派生 Wiki 当作源文档证据或与 SAG/Chroma 索引混写。实现入口见 `knowledge_evolution/`、`api/knowledge_evolution_routes.py` 与 `scripts/run_knowledge_evolution_demo.py`。

主要实现：`agents/coordination/`、`agents/coordinator_agent.py`、`api/coordination_routes.py`、`frontend/src/components/EvidenceBoardPanel.tsx`、`config/coordination/`。运行与回滚见 `EVIDENCE_BOARD_OPERATIONS_RUNBOOK.md`。

---

## 二、请求主链路（文档问答场景）

```mermaid
sequenceDiagram
    participant User as 👤 用户
    participant API as 🌐 FastAPI
    participant Orch as 🧠 Orchestrator
    participant Router as 🔀 ExecutionRouter
    participant Agent as 🤖 Agent
    participant LLM as ⚙️ LLMClient
    participant TM as 🔧 MCPToolManager
    participant RAG as 📚 DocumentSkillService
    participant SAG as 🕸️ SAG sidecar
    participant Chroma as 🗄️ ChromaDB

    User->>API: POST /chat {"message":"文档第3章讲了什么？"}
    API->>Orch: run_with_router(req)
    Orch->>Router: assess(req)
    Router-->>Orch: Strategy.BOUNDED_REACT, AgentType.GENERAL
    Orch->>Agent: run(req)

    loop ReAct 循环
        Agent->>Agent: _manage_message_window()
        Agent->>Agent: _build_system_prompt()
        Agent->>LLM: messages.create(model, tools)
        LLM-->>Agent: tool_calls: [doc_search]
        Agent->>TM: call("doc_search", {query, doc_id, top_k})
        TM->>RAG: handler(params, context)
        alt SAG_RAG_MODE=disabled
            RAG->>Chroma: 向量检索 + BM25/RRF control
            Chroma-->>RAG: authoritative results
        else shadow/enforce
            RAG->>SAG: query + server-derived tenant/user/conversation scope
            SAG-->>RAG: source_chunk_id + score
            RAG->>Chroma: hydrate_sag_results(source_chunk_id)
            Chroma-->>RAG: authoritative chunk text
        end
        RAG->>RAG: DocFlow threshold/rerank/budget/refusal
        RAG-->>TM: ranked evidence + citations
        TM-->>Agent: ToolResult
    end

    Agent-->>Orch: AgentResponse (answer + sources)
    Orch-->>API: response + trace
    API-->>User: {answer, sources, tool_trace}
```

---

## 三、文档异步处理链路

```mermaid
sequenceDiagram
    participant User as 👤 用户
    participant API as 🌐 API
    participant Redis as 📮 Redis Stream
    participant Worker as 👷 DocumentWorker
    participant Chroma as 🗄️ ChromaDB
    participant LLM as ⚙️ LLMClient
    participant MySQL as 📋 MySQL
    participant SAG as 🕸️ SAG

    User->>API: POST /documents/upload (file)
    API->>API: 保存文件到 data/uploads/
    API->>MySQL: INSERT document_tasks (status=pending)
    API->>Redis: XADD docflow:jobs {doc_id, action=ingest}
    API-->>User: {doc_id, status:"pending"}

    Worker->>Redis: XREAD docflow:jobs
    Worker->>MySQL: UPDATE status=processing
    Worker->>Worker: 解析文档 (PDF/DOCX/PPTX/TXT/MD)
    Worker->>Worker: 文本切片 (chunk_size + overlap)
    Worker->>Chroma: 批量向量化写入 + metadata
    Worker->>SAG: 发布相同 source_chunk_id 的派生索引
    Worker->>LLM: 生成摘要 + 抽取关键词
    Worker->>MySQL: UPDATE status=completed, summary, keywords
```

---

## 四、上下文压缩管线

```mermaid
flowchart LR
    MSG[("消息历史<br/>messages[]")]

    MSG --> L3{L3: 工具结果<br/>预算超限?}
    L3 -->|是| PERSIST[("持久化到<br/>data/tool_results/")]
    L3 -->|否| L1{L1: 消息数<br/>> snip_max?}
    PERSIST --> L1
    L1 -->|是| SNIP["裁剪中间 span<br/>保留头尾 + 占位符"]
    L1 -->|否| L2{L2: 旧工具<br/>结果 ≥ 3?}
    SNIP --> L2
    L2 -->|是| MICRO["替换为占位符<br/>保留最近 3 个"]
    L2 -->|否| L25{L2.5: Token<br/>> 阈值?}
    MICRO --> L25
    L25 -->|是| HEADROOM["Headroom 去冗余<br/>或轻量文本压缩"]
    L25 -->|否| L4{L4: 消息 > 12<br/>且 Token > 阈值?}
    HEADROOM --> L4
    L4 -->|是| SUMMARY["LLM 摘要<br/>中间 span"]
    L4 -->|否| DONE[("→ 调用 LLM")]
    SUMMARY --> DONE

    style PERSIST fill:#FF9800,color:#fff
    style SNIP fill:#2196F3,color:#fff
    style MICRO fill:#4CAF50,color:#fff
    style HEADROOM fill:#9C27B0,color:#fff
    style SUMMARY fill:#F44336,color:#fff
```

---

## 五、功能模块速览

### 🤖 Agent 层（`agents/`）

| 模块 | 核心文件 | 职责 |
|------|---------|------|
| **Agent Harness** | `agents/harness/runtime.py` | 唯一 Run 入口、能力快照、路由/策略、HITL 恢复、inspect/cancel |
| **Agent 框架** | `agents/base.py` | ReAct 循环、LLM 调用、Middleware 生命周期、窗口管理 |
| **GeneralAgent** | `agents/general_agent.py` | 通用文档问答 |
| **TechnicalAgent** | `agents/technical_agent.py` | 技术文档分析 |
| **ReviewAgent** | `agents/review_agent.py` | 文档审校/规则检查 |
| **CriticAgent** | `agents/critic_agent.py` | 5 维度回答质量审查 + 修订闭环（最多 3 轮） |
| **SupervisorAgent** | `agents/supervisor_agent.py` | LLM 任务分解 + DAG 拓扑执行 |
| **SynthesisAgent** | `agents/synthesis_agent.py` | 并行/DAG 结果 LLM 综合 |
| **ExecutionRouter** | `agents/execution_router.py` | 两级复杂度评估 → 策略选择 |
| **AgentPipeline** | `agents/pipeline.py` | 2-5 步顺序流水线 + 上下文压缩 + Critic |
| **Middleware** | `agents/harness/middleware.py` | Run/Context/Model/Tool/Checkpoint/Interrupt/Resume/Finalize 类型化事件；安全事件 fail-closed |
| **能力快照** | `agents/harness/capabilities.py` | model/prompt/skill/tool/policy/code/memory 安全指纹 |
| **上下文构建** | `agents/context_builder.py` | 窗口压缩器（消息窗口滑动） |
| **记忆管理-运行时** | `memory/conversation_memory.py` | 多级记忆读写、上下文注入（唯一入口） |
| **记忆管理-压缩** | `memory/compaction_pipeline.py` | 统一压缩管线（Level A/B/C） |
| **记忆管理-淘汰** | `memory/eviction_policy.py` | 分区淘汰策略（TTL + LRU + 重要性保护） |
| **Agent 协作记忆** | `memory/agent_memory.py` | ChromaDB 语义记忆 + 语义去重 + Reflection |
| **陈述性记忆** | `memory/declarative_memory.py` | 确定性 KV 精确匹配（零召回误差） |
| **记忆作用域** | `memory/scope_policy.py` | 可见性策略控制 |
| **Durable HITL** | `agents/hitl/` | Gate/Grant/checkpoint/ledger、原 Run 恢复与副作用幂等 |
| **子代理** | `agents/subagent.py` | Subagent profile + 工具白名单隔离 |
| **任务系统** | `agents/task_system.py` | MySQL 持久任务调度（worker lease/heartbeat/8状态） |
| **PromptRegistry** | `agents/prompt_registry.py` | YAML 版本化 prompt + changelog + git_sha 绑定 |
| **AgentCard** | `agents/agent_card.py` | Agent 能力卡片标准化 |
| **Workspace** | `agents/workspace_manager.py` | 文件工作区管理 + 路径校验 |

### ⚙️ 核心层（`core/`）

| 模块 | 核心文件 | 职责 |
|------|---------|------|
| **LLM 客户端** | `core/llm_client.py` | 统一 LLM 调用入口 + 租户参数注入 + Prompt Cache |
| **租户运行时** | `core/tenant_runtime.py` | 多租户参数注入（temperature/max_tokens）+ 环境开关 |
| **关系数据边界** | `core/relational_db.py` | 生产 MySQL 连接/事务/有限方言兼容；SQLite 仅测试 |
| **Prompt Cache** | `core/prompt_cache.py` | Anthropic/OpenAI 缓存指标观测 |
| **意图识别** | `core/intent_recognizer.py` | 用户意图分类（GENERAL/TECHNICAL/REVIEW/ESCALATION） |
| **Embedding** | `core/embedding_factory.py` | 中文 Embedding 模型加载（bge-large-zh 等） |
| **多模态提取** | `core/multimodal_extraction.py` | 音频 ASR + 图片 OCR/VL |
| **多模态输入** | `core/multimodal_input.py` | ContentBlock 归一化 |

| **Agent Memory** | `core/agent_memory_store.py` | ChromaDB 长期记忆存储 |
| **Memory 策略** | `core/memory_scope_policy.py` | 作用域策略控制 |
| **模型注册** | `core/model_registry.py` | 多模型配置管理 |
| **自动路由** | `core/auto_router.py` | 模型自动选择 |

### 🔧 工具与检索层（`mcp/` + `tools/`）

| 模块 | 核心文件 | 职责 |
|------|---------|------|
| **MCP 工具管理** | `mcp/tool_manager.py` | 工具注册/缓存/熔断/Agent 白名单 |
| **ToolManifest** | `mcp/tool_manifest.py` | 工具元数据声明（risk_level/requires_approval/allowed_agents） |
| **ToolSpec** | `mcp/tool_spec.py` | 工具定义与 handler 注册 |
| **ToolRouter** | `mcp/tool_router.py` | 工具列表超阈值时语义过滤 |
| **混合检索** | `mcp/hybrid_retriever.py` | ChromaDB 向量 + BM25 + RRF 融合 |
| **BM25 索引** | `mcp/bm25_index.py` | jieba 分词 + BM25 关键词检索 |
| **文档技能** | `mcp/document_skills.py` | doc_search/doc_summarize/doc_keywords/doc_proofread |
| **SAG 客户端** | `mcp/sag_retrieval.py` | disabled/shadow/enforce、scope 指纹、Bearer、二次越权检查 |
| **SAG 权威回填** | `mcp/document_knowledge_base.py` | 按 source_chunk_id 回填 ChromaDB 原文证据 |
| **文档工具** | `tools/file_tools.py` | 文档读写（read/write/edit/export） |
| **导出引擎** | `tools/export_engine.py` | DOCX run 级格式导出 |
| **Skill 扫描** | `agents/skill_scanner.py` | SKILL.md 扫描 + L1 目录注入 |
| **Skill 上下文** | `agents/skill_context.py` | Skill 自动激活/卸载 |
| **MCP 客户端** | `mcp/mcp_client.py` | 外部 MCP 服务器连接 |
| **MCP 注册** | `mcp/mcp_registry.py` | MCP 服务器配置管理 |
| **联网搜索** | `mcp/web_search.py` | DuckDuckGo 联网搜索 |

### 🌐 接入与部署层

| 模块 | 核心文件 | 职责 |
|------|---------|------|
| **API 入口** | `api/main.py` | FastAPI 路由 + 工具注册 + 中间件 |
| **文档 Worker** | `workers/document_worker.py` | Redis Stream 消费：解析→切片→向量化→摘要 |
| **Gateway** | `gateway/` | 多入口路由 |
| **前端** | `frontend/` | React/Vite SPA 文档工作台 |
| **会话 Memory** | `memory/conversation_memory.py` | Redis 短期会话上下文 |
| **SAG sidecar** | `services/sag_retrieval/` | MySQL + Elasticsearch scoped vector/multi 检索 |
| **部署** | `Dockerfile` + `docker-compose.yml` | 多阶段构建；MySQL 必需，SAG/Elasticsearch 为 profile |
| **监控** | `monitor/` + `config/prometheus.yml` | Prometheus 指标 + 健康检查 + 告警 |

---

## 六、代码目录组织

```
DocFlow/
├── api/                    # 🌐 FastAPI 入口 + 路由注册
│   └── main.py             #    所有 HTTP/WS 端点 + 中间件
├── agents/                 # 🤖 Agent 框架
│   ├── base.py             #    BaseAgent — ReAct 主循环（所有 Agent 基类）
│   ├── harness/            #    AgentHarness — 唯一 Runtime、Middleware、能力快照、退役扫描
│   │   ├── runtime.py
│   │   ├── contracts.py
│   │   ├── capabilities.py
│   │   └── middleware.py
│   ├── execution_router.py #    ExecutionRouter — 策略路由
│   ├── pipeline.py         #    AgentPipeline — 顺序流水线
│   ├── general_agent.py    #    GeneralAgent — 通用文档问答
│   ├── technical_agent.py  #    TechnicalAgent — 技术文档分析
│   ├── review_agent.py     #    ReviewAgent — 文档审校
│   ├── critic_agent.py     #    CriticAgent — 质量审查
│   ├── supervisor_agent.py #    SupervisorAgent — 任务分解
│   ├── synthesis_agent.py  #    SynthesisAgent — 结果综合
│   ├── context_builder.py #    上下文构建器（简化版，替代旧 context_compactor）
│   ├── memory_manager.py  #    短期→长期记忆转换管理器
│   ├── context_compactor.py#    [已归档] 旧版 5 层压缩管线（见 archive/）
│   ├── subagent.py         #    子代理 profile
│   ├── task_system.py      #    MySQL 任务调度
│   ├── hitl/               #    Durable Gate/Grant/checkpoint/ledger
│   ├── prompt_registry.py  #    Prompt 版本管理
│   ├── agent_card.py       #    Agent 能力卡片
│   └── types.py            #    AgentType/Strategy 枚举
├── core/                   # ⚙️ 核心基础设施
│   ├── llm_client.py       #    LLM 统一调用入口
│   ├── tenant_runtime.py   #    多租户参数注入
│   ├── embedding_factory.py#    Embedding 模型加载
│   ├── multimodal_extraction.py # 多模态 ASR/OCR/VL
│   ├── multimodal_input.py #    ContentBlock 归一化
│   ├── prompt_cache.py     #    Prompt Cache 观测
│   ├── compaction_learner.py#   [已归档] 压缩参数自适应（见 archive/）
│   ├── lightweight_text_compressor.py # 纯文本压缩（Headroom 回退）
│   ├── context_optimizer.py#    Headroom 文本优化
│   ├── tool_result_store.py#    工具结果持久化
│   ├── compressed_origin_store.py # 压缩原文存储
│   ├── agent_memory_store.py #  ChromaDB Agent Memory
│   ├── memory_scope_policy.py # 作用域策略
│   ├── intent_recognizer.py#    意图识别
│   └── model_registry.py  #    模型注册
├── mcp/                    # 🔧 MCP 工具框架
│   ├── tool_manager.py     #    工具注册/缓存/熔断/白名单
│   ├── tool_manifest.py    #    工具元数据声明
│   ├── tool_spec.py        #    工具定义注册
│   ├── hybrid_retriever.py #    混合检索（向量+BM25+RRF）
│   ├── bm25_index.py       #    BM25 关键词索引
│   ├── document_skills.py  #    文档技能（search/summarize/keywords/proofread）
│   └── web_search.py       #    联网搜索
├── tools/                  # 🛠️ 工具实现
│   ├── file_tools.py       #    文档读写工具
│   └── export_engine.py    #    DOCX 导出引擎
├── workers/                # 👷 后台 Worker
│   └── document_worker.py  #    Redis Stream 文档处理
├── memory/                 # 💾 会话 Memory
│   └── conversation_memory.py  # Redis 短期会话
├── gateway/                # 🌐 多入口网关
├── frontend/               # 🖥️ React/Vite SPA
├── skills/                 # 📋 Skill 定义（SKILL.md）
├── config/                 # ⚙️ 配置
│   ├── prompts/            #    YAML prompt 模板
│   ├── prometheus.yml      #    Prometheus 配置
│   └── alerts/             #    告警规则
├── data/                   # 📊 运行时数据
│   ├── uploads/            #    上传文件
│   ├── media/              #    媒体文件
│   ├── tool_results/       #    持久化工具结果
│   └── chroma/             #    ChromaDB 向量索引
├── doc/                    # 📖 文档
│   ├── modules/            #    模块详解（10 个专题）
│   ├── plans/              #    实施计划
│   ├── requirements/       #    需求规格
│   ├── analysis/           #    架构分析
│   └── trackers/           #    进度追踪
├── tests/                  # 🧪 测试
├── docker-compose.yml      # 🐳 服务编排
├── Dockerfile              # 🐳 多阶段构建
└── requirements.txt        # 📦 Python 依赖
```

> **组织原则**：每个目录是一个领域边界。跨领域通信通过明确定义的接口完成：
> `AgentHarness.run()/resume()` → Agent Run | `MCPToolManager.call()` → 工具调用 | `LLMClient.create()` → 模型调用 | `HybridRetriever.query()` → 文档检索

---

## 七、模块间依赖关系

```mermaid
graph TD
    API[api/main.py] --> ORCH[agents/harness/runtime.py]
    ORCH --> BASE[agents/base.py]
    BASE --> LLM[core/llm_client.py]
    BASE --> TM[mcp/tool_manager.py]
    BASE --> CTXBUILD[agents/context_builder.py]
    ORCH --> ROUTER[agents/execution_router.py]
    ORCH --> PIPE[agents/pipeline.py]
    ORCH --> SUPV[agents/supervisor_agent.py]
    ORCH --> CRITIC[agents/critic_agent.py]
    ORCH --> SYNTH[agents/synthesis_agent.py]
    SUPV --> SYNTH
    PIPE --> CRITIC
    TM --> MANIFEST[mcp/tool_manifest.py]
    TM --> APPROVAL[agents/hitl/]
    TM --> SKILL[agents/skill_scanner.py]
    CTXBUILD --> LLM
    LLM --> TENANT[core/tenant_runtime.py]
    LLM --> CACHE[core/prompt_cache.py]
    ORCH --> INTENT[core/intent_recognizer.py]
    API --> WORKER[workers/document_worker.py]
    WORKER --> CHROMA[(ChromaDB)]
    WORKER --> REDIS[(Redis)]
    API --> MEMORY[memory/conversation_memory.py]
    MEMORY --> REDIS

    style API fill:#607D8B,color:#fff
    style ORCH fill:#FF9800,color:#fff
    style BASE fill:#4CAF50,color:#fff
    style TM fill:#2196F3,color:#fff
    style LLM fill:#9C27B0,color:#fff
```

---

## 八、相关文档

| 文档 | 说明 |
|------|------|
| [modules/agent-framework.md](modules/agent-framework.md) | Agent Harness 与 BaseAgent 详解（Run、ReAct、Middleware） |
| [AGENT_HARNESS_OPERATIONS_RUNBOOK.md](AGENT_HARNESS_OPERATIONS_RUNBOOK.md) | Harness 验证、发布、namespace 与回滚运维 |
| [modules/multi-agent.md](modules/multi-agent.md) | 多智能体协作（Critic、Supervisor、Synthesis、Pipeline） |
| [modules/tool-framework.md](modules/tool-framework.md) | MCP 工具框架（注册、缓存、熔断、Skill） |
| [modules/document-pipeline.md](modules/document-pipeline.md) | 文档处理全链路（上传、解析、索引、RAG） |
| [modules/llm-client.md](modules/llm-client.md) | LLM 调用客户端（统一入口、租户注入、缓存） |
| [modules/context-compaction.md](modules/context-compaction.md) | 上下文压缩管线（4层） |
| [modules/memory.md](modules/memory.md) | Memory 体系（Redis短期 + ChromaDB长期） |
| [modules/rag-retrieval.md](modules/rag-retrieval.md) | RAG 检索（混合检索、BM25、RRF、Embedding） |
| [modules/multimodal.md](modules/multimodal.md) | 多模态处理（ASR、OCR、VL、媒体RAG） |
| [modules/deployment.md](modules/deployment.md) | 部署与运维（Docker、监控、告警） |
| [PROJECT_ANALYSIS.md](PROJECT_ANALYSIS.md) | 项目分析报告（当前架构、能力、边界） |
| [IMPLEMENTATION_TRACKER.md](IMPLEMENTATION_TRACKER.md) | 当前进度总表 |
