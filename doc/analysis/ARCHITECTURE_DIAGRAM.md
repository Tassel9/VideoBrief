# DocFlow 完整架构图

> 生成日期：2026-06-12（2026-07-28 同步 AgentHarness 与 MySQL/SAG 边界）
> 基于：PROJECT_ANALYSIS.md + 源码探索

## 架构总览 (Mermaid)

```mermaid
graph TB
    subgraph "🖥️ 用户 & 客户端层"
        WEB["🌐 Web 工作台<br/>React 19 + Vite + Tailwind CSS v4<br/>localhost:5173"]
        SWAGGER["📋 Swagger UI<br/>/docs"]
        FEISHU["💬 飞书集成<br/>WebSocket 长连接"]
        API_CLIENT["🔌 外部 API 调用"]
    end

    subgraph "🚪 网关层 (gateway/)"
        CHANNEL_GW["📡 ChannelGateway<br/>多渠道统一接入<br/>鉴权 · 限流 · 路由"]
        FEISHU_WS["🪶 FeishuWSClient<br/>飞书消息收发<br/>事件推送"]
    end

    subgraph "⚡ API 层 (api/main.py · FastAPI)"
        LIFESPAN["🔁 Lifespan 管理<br/>全局组件初始化 & 优雅关闭"]
        ROUTES["📋 REST API 路由<br/>----<br/>/chat · /chat/stream<br/>/documents/chat · /documents/upload<br/>/search · /knowledge/*<br/>/multimodal/* · /media/*<br/>/react/plan · /react/execute<br/>/a2a/agent-cards<br/>/human-gates/* · /agent-runs/*<br/>/skills · /tools<br/>/models · /models/reload<br/>/agent-tasks/* · /schedules/*<br/>/monitor · /metrics · /eval/run<br/>/feishu/health · /admin/*"]
    end

    subgraph "🧠 Agent 编排层 (agents/)"
        ORCH["🎯 AgentHarness<br/>────────────────<br/>run_id + CapabilitySnapshot<br/>Middleware · Router · HITL · Trace<br/>Direct/ReAct/Plan/EvidenceBoard"]
        EXEC_ROUTER["🔀 ExecutionRouter (R-MA04)<br/>两级复杂度评估 →<br/>direct / boundedReAct / planSolve"]
        PIPELINE["⛓️ AgentPipeline (R-MA03)<br/>2-5步顺序流水线<br/>上下文压缩 + 提前终止"]
        SUPERVISOR["👔 SupervisorAgent (R-MA02)<br/>LLM 任务分解 + DAG 执行<br/>拓扑排序 · 环检测 · 并行/取消"]
        SYNTHESIS["🧩 SynthesisAgent (R-MA09)<br/>并行结果 LLM 综合<br/>矛盾检测 · 降级拼接"]
        CRITIC["🔍 CriticAgent (R-MA01)<br/>5 维度回答质量审查<br/>熔断保护 · 修订闭环"]
        
        subgraph "Agent 角色池"
            GENERAL["🤖 GeneralAgent<br/>通用文档问答"]
            TECHNICAL["⚙️ TechnicalAgent<br/>API/架构分析"]
            REVIEW["✅ ReviewAgent<br/>文档审校 · 风险识别"]
        end
        
        TASK_SYS["📋 TaskSystem<br/>持久任务 · 可恢复 · 可追踪"]
        BG_RUNNER["🔄 BackgroundRunner<br/>异步执行 · 超时控制"]
        SCHEDULER["⏰ Scheduler<br/>定时触发 · 事件调度"]
        WS_MGR["📁 WorkspaceManager<br/>Agent 隔离工作区"]
        COST_TRACKER["💰 CostTracker (R-MA08)<br/>Token 成本 · 日预算告警"]
        PROMPT_REG["📝 PromptRegistry<br/>YAML 版本化 Prompt 模板"]
        AGENT_TOOL["🔧 AgentTool (R-MA05)<br/>Agent 包装为 MCP Tool<br/>调用深度 ≤2"]
        AGENT_CARD["🪪 AgentCard (R-MA06)<br/>能力卡片标准化<br/>3套预置卡片"]
    end

    subgraph "⚙️ 核心服务层 (core/)"
        AUTO_ROUTER["🧭 AutoRouter<br/>策略加权模型路由<br/>成本/延迟/质量自动平衡"]
        MODEL_REG["🗄️ ModelRegistry<br/>多模型注册表<br/>环境变量 · 热加载 · 熔断"]
        LLM_CLIENT["💬 LLMClient<br/>流式输出 · Function Calling<br/>多 Provider 支持"]
        LLM_PROVIDER["🔌 LLMProvider<br/>DeepSeek → GLM → Qwen<br/>多 Provider 故障切换"]
        INTENT["🎯 IntentRecognizer<br/>用户意图识别与分类"]
        CHUNK_UTILS["✂️ ChunkUtils<br/>统一分块策略<br/>chunk_size=600 overlap=60"]
        EMBED_FACTORY["🧮 EmbeddingFactory<br/>中文 Embedding<br/>bge-large-zh-v1.5 等4种"]
        HEALTH["💚 HealthChecker<br/>6 组件健康检查<br/>ChromaDB/Redis/LLM/Worker/Qwen/Media"]
    end

    subgraph "🔧 MCP 工具 & 技能层 (mcp/ · skills/)"
        TOOL_MGR["🔨 MCPToolManager<br/>注册 · 校验 · 缓存 · 熔断 · Fallback"]
        HYBRID["🔀 HybridRetriever<br/>BM25 + 向量 RRF 融合<br/>3 种检索模式"]
        BM25["📊 BM25Index<br/>Okapi BM25 + jieba 分词<br/>JSON 持久化"]
        REWRITE["🔄 Query Rewrite<br/>查询改写 + 重排序"]
        TRIM["✂️ Context Trimmer<br/>Token 预算控制 · 去重 · 截断"]
        SAFE_RESULT["🛡️ SafeToolResult<br/>双层溢出保护<br/>scratchpad 落盘 + JSON 截断"]
        
        subgraph "内置 Skills"
            DOC_SEARCH["🔍 doc_search"]
            DOC_SUMMARIZE["📝 doc_summarize"]
            DOC_KEYWORDS["🏷️ doc_keywords"]
            DOC_PROOFREAD["✅ doc_proofread"]
            KNOWLEDGE["📚 knowledge_search"]
            MEMORY_SEARCH["🧠 agent_memory_search"]
        end
    end

    subgraph "🗄️ 存储 & 持久化层 (storage/ · memory/)"
        MYSQL[("🟢 MySQL 8.4<br/>────<br/>documents · tasks · chunks<br/>tool_traces · media_assets<br/>HITL · EvidenceBoard · SAG scope")]
        CHROMA[("🔵 ChromaDB<br/>────<br/>documents (chunks)<br/>knowledge_base<br/>agent_memory")]
        ES[("🟡 Elasticsearch<br/>SAG vector/entity/event")]
        REDIS[("🔴 Redis<br/>────<br/>短期缓存 · 会话<br/>docflow:jobs 队列<br/>⚠️ 优雅降级")]
        MEMORY["🧠 AgentMemoryStore (P1.2/MSP)<br/>四级可信度 · visibility_scope<br/>策略召回 · 去重 · TTL"]
        MEDIA_STORE["🖼️ MediaStore<br/>data/media/{id}/<br/>原始文件 + 抽取结果"]
        DEAD_LETTER["📮 Dead Letter Queue<br/>死信队列 · 重放"]
    end

    subgraph "👷 后台工作层 (workers/)"
        DOC_WORKER["📄 DocumentWorker<br/>解析 → 切片 → 索引<br/>摘要/关键词生成<br/>⚠️ Redis 不可用时自动禁用"]
        MEDIA_WORKER["🎬 MediaWorker<br/>ASR · OCR · Caption<br/>多模态抽取"]
    end

    subgraph "🌐 外部 AI 服务"
        DEEPSEEK["🟣 DeepSeek API<br/>主 LLM"]
        QWEN["🟠 Qwen 多模态<br/>ASR · OCR · VL"]
        GLM["🔵 GLM API<br/>备用 LLM"]
    end

    subgraph "📊 监控 & 评测层 (monitor/ · evaluation/)"
        MONITOR["📈 Monitor<br/>性能指标 · 告警"]
        EVAL["🧪 Evaluation<br/>检索基线评测<br/>Recall@K · MRR · NDCG<br/>100 条固定 Case"]
        METRICS["📊 /metrics<br/>Prometheus 指标导出"]
    end

    subgraph "🐳 部署 & 配置 (config/ · docker/)"
        DOCKER["🐳 Docker Compose<br/>FastAPI + Redis + ChromaDB<br/>环境变量统一管理"]
        CONFIGS["⚙️ config/<br/>prompts/*.yaml<br/>Prometheus · Grafana"]
    end

    %% ──────────── 数据流连线 ────────────
    WEB --> CHANNEL_GW
    SWAGGER --> CHANNEL_GW
    FEISHU --> FEISHU_WS
    FEISHU_WS --> CHANNEL_GW
    API_CLIENT --> CHANNEL_GW
    
    CHANNEL_GW --> ROUTES
    ROUTES --> LIFESPAN
    
    LIFESPAN --> ORCH
    ORCH --> EXEC_ROUTER
    ORCH --> PIPELINE
    ORCH --> SUPERVISOR
    ORCH --> SYNTHESIS
    ORCH --> CRITIC
    
    EXEC_ROUTER --> GENERAL
    EXEC_ROUTER --> TECHNICAL
    EXEC_ROUTER --> REVIEW
    
    GENERAL --> TOOL_MGR
    TECHNICAL --> TOOL_MGR
    REVIEW --> TOOL_MGR
    
    ORCH --> COST_TRACKER
    ORCH --> PROMPT_REG
    ORCH --> AGENT_TOOL
    ORCH --> AGENT_CARD
    
    ORCH --> TASK_SYS
    TASK_SYS --> BG_RUNNER
    ORCH --> SCHEDULER
    ORCH --> WS_MGR
    
    ORCH --> AUTO_ROUTER
    AUTO_ROUTER --> MODEL_REG
    MODEL_REG --> LLM_CLIENT
    LLM_CLIENT --> LLM_PROVIDER
    
    ORCH --> INTENT
    ORCH --> HEALTH
    
    TOOL_MGR --> HYBRID
    HYBRID --> BM25
    TOOL_MGR --> REWRITE
    TOOL_MGR --> TRIM
    TOOL_MGR --> SAFE_RESULT
    
    TOOL_MGR --> DOC_SEARCH
    TOOL_MGR --> DOC_SUMMARIZE
    TOOL_MGR --> DOC_KEYWORDS
    TOOL_MGR --> DOC_PROOFREAD
    TOOL_MGR --> KNOWLEDGE
    TOOL_MGR --> MEMORY_SEARCH
    
    DOC_SEARCH --> CHROMA
    KNOWLEDGE --> CHROMA
    MEMORY_SEARCH --> MEMORY
    HYBRID --> CHROMA
    HYBRID --> BM25
    
    TOOL_MGR --> MYSQL
    
    ORCH --> DOC_WORKER
    ORCH --> MEDIA_WORKER
    DOC_WORKER --> CHROMA
    DOC_WORKER --> MYSQL
    DOC_WORKER -.-> ES
    MEDIA_WORKER --> MEDIA_STORE
    MEDIA_WORKER --> CHROMA
    
    LLM_PROVIDER --> DEEPSEEK
    LLM_PROVIDER --> QWEN
    LLM_PROVIDER --> GLM
    
    MEMORY --> CHROMA
    MEMORY --> MYSQL
    
    ORCH --> MONITOR
    MONITOR --> METRICS
    ORCH --> EVAL
    
    ORCH --> DEAD_LETTER
    CHUNK_UTILS --> DOC_WORKER
    EMBED_FACTORY --> CHROMA
    HEALTH --> CHROMA
    HEALTH --> REDIS
    HEALTH --> LLM_CLIENT
    HEALTH --> DOC_WORKER
    HEALTH --> QWEN
    HEALTH --> MEDIA_WORKER

    %% 样式
    classDef client fill:#e1f5fe,stroke:#0288d1,stroke-width:2px
    classDef gateway fill:#fff3e0,stroke:#f57c00,stroke-width:2px
    classDef api fill:#fce4ec,stroke:#c62828,stroke-width:2px
    classDef agent fill:#f3e5f5,stroke:#7b1fa2,stroke-width:2px
    classDef core fill:#e8f5e9,stroke:#2e7d32,stroke-width:2px
    classDef mcp fill:#fff8e1,stroke:#f9a825,stroke-width:2px
    classDef storage fill:#e3f2fd,stroke:#1565c0,stroke-width:2px
    classDef worker fill:#efebe9,stroke:#4e342e,stroke-width:2px
    classDef external fill:#eceff1,stroke:#546e7a,stroke-width:2px
    classDef monitor fill:#fbe9e7,stroke:#d84315,stroke-width:2px
    classDef deploy fill:#e0f2f1,stroke:#00695c,stroke-width:2px

    class WEB,SWAGGER,FEISHU,API_CLIENT client
    class CHANNEL_GW,FEISHU_WS gateway
    class LIFESPAN,ROUTES api
    class ORCH,EXEC_ROUTER,PIPELINE,SUPERVISOR,SYNTHESIS,CRITIC,GENERAL,TECHNICAL,REVIEW,TASK_SYS,BG_RUNNER,SCHEDULER,WS_MGR,COST_TRACKER,PROMPT_REG,AGENT_TOOL,AGENT_CARD agent
    class AUTO_ROUTER,MODEL_REG,LLM_CLIENT,LLM_PROVIDER,INTENT,CHUNK_UTILS,EMBED_FACTORY,HEALTH core
    class TOOL_MGR,HYBRID,BM25,REWRITE,TRIM,SAFE_RESULT,DOC_SEARCH,DOC_SUMMARIZE,DOC_KEYWORDS,DOC_PROOFREAD,KNOWLEDGE,MEMORY_SEARCH mcp
    class MYSQL,CHROMA,ES,REDIS,MEMORY,MEDIA_STORE,DEAD_LETTER storage
    class DOC_WORKER,MEDIA_WORKER worker
    class DEEPSEEK,QWEN,GLM external
    class MONITOR,EVAL,METRICS monitor
    class DOCKER,CONFIGS deploy
```

---

## 架构分层说明

| 层级 | 组件 | 核心职责 |
|------|------|----------|
| **🖥️ 客户端** | React 工作台 / Swagger / 飞书 / API | 多渠道用户接入 |
| **🚪 网关** | `ChannelGateway` + `FeishuWSClient` | 统一鉴权、限流、消息路由 |
| **⚡ API** | FastAPI 50+ 路由 | RESTful 接口，SSE 流式响应 |
| **🧠 Agent 编排** | `Orchestrator` + 8 个子系统 | 意图路由 → 策略选择 → 审查 → 综合，完整多智能体协作 |
| **⚙️ 核心服务** | `AutoRouter` / `LLMClient` / `EmbeddingFactory` | 模型路由、LLM 调用、中文 Embedding、健康检查 |
| **🔧 MCP 工具** | `ToolManager` + 混合检索 + 溢出保护 | BM25+向量 RRF 融合检索、查询改写、Token 预算控制 |
| **🗄️ 存储** | MySQL + ChromaDB + Redis + Elasticsearch/SAG | 权威关系状态、权威证据向量、任务队列与可重建派生索引 |
| **👷 后台** | DocumentWorker + MediaWorker | 异步文档解析、切片、索引、多模态抽取 |
| **📊 监控** | Monitor + Eval + Prometheus | 性能指标、检索评测（100 条 Case）、指标导出 |

---

## 关键数据流

### 1. 对话流
```
用户 → 网关 → API → Orchestrator → ExecutionRouter → Agent → MCP Tool → ChromaDB → LLM → 回答
```

### 2. 文档处理流
```
上传 → MySQL 记录 → Redis 队列 → DocumentWorker → 切片(ChunkUtils) → ChromaDB 权威索引 → 可选 SAG 派生索引
```

### 3. 多模态流
```
媒体上传 → MediaStore → MediaWorker → Qwen ASR/OCR → 抽取文本 → ChromaDB 索引
```

### 4. 多智能体协作流
```
Supervisor 分解 → DAG 并行执行 → SynthesisAgent 综合 → CriticAgent 审查 → 修订闭环
```

---

## 已落地能力清单

| 能力 | 状态 |
|------|------|
| 文档上传 (.txt/.md/.json/.pdf/.docx/.pptx) | ✅ |
| 异步文档处理 (Redis Stream Worker) | ✅ 含优雅降级 |
| 向量索引 (ChromaDB) | ✅ |
| 文档 Skills (search/summarize/keywords/proofread) | ✅ |
| ReAct 工具执行 + 并发分批 | ✅ |
| Agent Memory RAG (四级可信度 + 去重 + TTL) | ✅ |
| 多模态归一化 (ASR/OCR/Caption) | ✅ 阿里云百炼 Qwen |
| 混合检索 (BM25 + 向量 RRF 融合) | ✅ |
| 中文 Embedding (bge-large-zh-v1.5) | ✅ |
| 查询改写 + 重排序 | ✅ |
| 工具结果溢出保护 (双层) | ✅ |
| RAG 上下文压缩 (Token 预算) | ✅ |
| 向量距离阈值过滤 | ✅ |
| 检索基线评测 (100 条 Case) | ✅ |
| Web 工作台 (React 19 + Vite + Tailwind) | ✅ |
| SSE 流式响应 | ✅ |
| 多智能体协作 (Critic/Supervisor/Synthesis/Agent-as-Tool) | ✅ |
| 自动模型路由 (AutoRouter) | ✅ |
| 健康检查 (6 组件) | ✅ |
| 权限/审批系统 | ✅ |
| 持久任务系统 + 后台执行 + 调度 | ✅ |
| 死信队列 + 重放 | ✅ |
| Prometheus 指标导出 | ✅ |
| Docker Compose 部署 | ✅ |
| 飞书集成 (WebSocket + Webhook) | ✅ |
| 单元测试 (395+ PASS) | ✅ |
