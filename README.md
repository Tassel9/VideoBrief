<div align="center">
  <h2>VideoBrief 长视频理解平台</h2>

  <p>
    <a href="https://github.com/Tassel9/VideoBrief/stargazers"><img src="https://img.shields.io/github/stars/Tassel9/VideoBrief?style=flat-square" alt="GitHub Stars"></a>
    <img src="https://img.shields.io/badge/Java-21-E76F00?style=flat-square" alt="Java 21">
    <img src="https://img.shields.io/badge/Spring%20Boot-3.5.9-6DB33F?style=flat-square" alt="Spring Boot 3.5.9">
    <img src="https://img.shields.io/badge/Vue-3-42B883?style=flat-square" alt="Vue 3">
    <img src="https://img.shields.io/badge/LLM-DeepSeek-4D6BFE?style=flat-square" alt="DeepSeek">
    <img src="https://img.shields.io/badge/RocketMQ-5.3.4-D77310?style=flat-square" alt="RocketMQ 5.3.4">
    <img src="https://img.shields.io/badge/Redis-7.4-DC382D?style=flat-square" alt="Redis 7.4">
    <a href="./LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue?style=flat-square" alt="MIT License"></a>
  </p>

  <p>面向课程、讲座与会议录像的 <strong>视频理解 Agent</strong>。</p>
  <p>上传视频并说明分析目标，Agent 从讲解和画面中提取证据，生成带时间戳的结构化报告。点击时间戳回看原片，也可以围绕同一段内容继续追问。</p>
  <p><sub>大文件支持断点续传，长任务在后台执行。按需检索视频片段，复用已完成的分析步骤，减少重复的模型调用。</sub></p>
</div>

## 项目预览

**从视频库选择分析素材**

![VideoBrief 视频库与分析任务](docs/images/videobrief-library.png)

登录后可以上传自己的视频，也可以直接打开课程、摄影或播客示例。这里选择《二叉树遍历与递归实现》，查看不同遍历顺序和显式栈的用法。

**对照时间戳核查报告**

![VideoBrief 二叉树遍历课程报告与时间戳证据](docs/images/videobrief-report.png)

点击 `02:05` 查看前序遍历的访问顺序，点击 `08:42` 查看为什么先压入右子节点。上传的视频可以跳转到原片，内置示例会切换到对应课件。

## 核心能力

### 🧭 受控的 Plan-Act-Verify 工作流

> Agent 按用户目标生成报告，逐条核验结论，缺少依据时回到相关时间段补证。

- **Plan · 任务拆解** — Planner 将目标拆成最多 5 项任务。用户可指定通用、学习、审查或创作模式，也可由系统自动选择。
- **Act · 生成报告** — Executor 依据检索到的片段撰写结论，附上时间戳、证据来源和引文。学习模式还会整理大纲、易错点与自测题。
- **Verify · 核验与补证** — Critic 检查目标覆盖情况，程序核对时间戳、结论与引文的绑定关系，以及引文能否在对应片段的语音转写（ASR）或画面文字（OCR）中找到。缺证时优先补查指定时间附近的片段，遗漏任务时修订计划。
- **执行预算** — 默认最多执行 2 轮，时长上限为 120 秒，按估算用量设置 5 万 Token 的预算。达到轮次上限后，结构完整但仍有待核验内容的报告会保留警告。

### 🔍 长视频 Context 与分层混合检索

> 将语音转写、画面文字和时间戳对齐，构建长视频 **Context**。通过查询意图解析与分层混合检索，按需加载视频片段作为证据。

- **查询意图解析** — 将问题拆成语义查询、文本关键词与画面关键词。例如查找“老师怎样用栈代替递归”，可同时匹配口头讲解和课件中的 `push`、`pop`。
- **分层混合检索** — 超过 5 分钟的视频按 5 分钟分块，融合向量相似度、文本关键词与 OCR 关键词选出 Top-3 知识块，再对其中的原始片段重新排序。
- **按需加载** — 在 24,000 字符的预算内优先选取相关片段，再按时间顺序交给 Agent。补证时合并新旧片段并去重。

在自建测试集（**300 条**）上取得 **Precision 85%、Recall 91%、Faithfulness 88%**。

### 📦 大文件分片上传与断点续传

- **断点续传** — 浏览器按 5 MiB 分片，最多并发上传 3 片。MinIO 保存分片，Redis 记录已完成的片号。中断后重新选择原文件，沿用有效的上传会话补传缺片。
- **非阻塞锁与合并幂等** — 用 Redisson `tryLock()` 锁定当前 `uploadId`，未获得锁的并发请求立即返回 409。合并成功后保留 24 小时完成记录，同一 `uploadId` 在此期间重试可取回原 `mediaId`。

[分片上传实测](docs/benchmarks/chunk-upload/README.md)覆盖页面刷新、断网与分片传输中断，**67/67 个文件续传成功**，完整下载后的 SHA-256 均与原文件一致。若合并回执丢失后浏览器新建了上传会话，可能产生重复的媒体记录。

### 📨 RocketMQ 长任务调度与消费幂等

- **异步受理与定时补偿重投** — 先将任务写入 MySQL，再向 RocketMQ 投递消息，接口返回 `202 Accepted`。投递失败时，定时任务扫描到期的 `PENDING` 记录，按退避间隔补投。
- **状态机与 CAS 乐观锁** — 消费者通过一条 SQL 同时核对任务 ID、状态和执行版本，将可领取的任务转为 `RUNNING` 并递增版本。只有更新成功的消费者才启动分析，避免重复消息触发并发模型调用。
- **断点恢复** — 保存视频上下文、知识块、计划、报告草稿与校验结果。进程重启后从最近已提交的检查点继续，写入时再次核对执行版本，防止旧任务覆盖新结果。

在[重复投递模拟](docs/benchmarks/agentic-rag/offline_queue.jsonl)中，24 个任务首次发送全部失败，补投后每个任务收到 5 次投递。共 120 次投递触发 **24 次模拟分析**，24 个任务全部完成。

工作台通过 SSE 展示任务进度。当前采用单个后端进程、多消费线程，默认同时处理 4 个任务。详见[任务状态与恢复机制](docs/analysis-task-reliability.md)。

### ⚖️ RPM / TPM 双维度优先级限流

- **交互问答优先** — 在 60 秒滑动窗口内同时检查请求次数（RPM）和 Token 用量（TPM）。负载较低时共享配额，接近上限时为在线问答保留容量。
- **平滑等待与延迟重排** — 开启 `AI_PRIORITY_PACED=true` 后，新视频首次请求在繁忙时让行一次，正在分析的任务遇到短时限流先等待。配额仍不足时释放消费线程，待额度恢复后重新调度。

在 20 分钟的混合负载模拟中，240 个视频任务与 176 次在线问答共享 60 RPM、120,000 TPM 的配额。相比短时限流即重新排队（`DEFER`），平滑等待与新任务首次让行（`YIELD_START_ONCE`）将视频分析中途重新排队的次数从 **640 次降至 346 次，减少约 46%**。两组均完成 176 次在线问答。详见[调度模拟记录](docs/benchmarks/model-quota/quota-video-pacing.csv)中 `scale=1.0`、`burstOffsetMs=25000` 的对照组。

## 系统流程

```mermaid
sequenceDiagram
    autonumber
    participant Web as 视频工作台
    participant API as Spring Boot
    participant MQ as RocketMQ
    participant Worker as 分析消费者
    participant Agent as 视频 Agent
    participant Context as 长视频 Context

    Web->>API: 分片上传、合并并提交分析目标
    API->>API: 在 MySQL 创建任务
    API->>MQ: 投递任务
    API-->>Web: 202 Accepted
    opt 投递失败
        API->>MQ: 定时补投到期任务
    end
    MQ->>Worker: 投递消息
    Worker->>Worker: CAS 领取任务，读取检查点
    opt 尚无视频上下文
        Worker->>Worker: 并行提取 ASR 和 OCR，按时间对齐
    end
    Worker->>Agent: 提交目标和视频上下文
    Agent->>Context: 解析查询意图，分层检索片段
    Context-->>Agent: 返回带时间戳的原文
    Agent->>Agent: 制订计划、生成报告、核验证据
    opt 证据不足且预算允许
        Agent->>Context: 按校验反馈和时间范围补查
        Context-->>Agent: 返回补充证据
        Agent->>Agent: 修订报告并复核
    end
    Agent-->>Worker: 返回结构化报告与校验结果
    Worker->>Worker: 校验执行版本并保存结果
    Worker->>API: 发布完成事件
    API-->>Web: SSE 通知任务完成
```

## 技术栈

| 层次 | 技术 | 用途 |
| :--- | :--- | :--- |
| 工作台 | Vue 3、Vite、SSE | 分片上传、进度订阅、报告展示与视频定位 |
| 后端 | Java 21、Spring Boot 3.5.9、MyBatis-Plus、Flyway | 任务编排、接口与数据库迁移 |
| 视频解析 | FFmpeg、TeleSpeechASR、Tesseract | 音频切分、语音转写、关键帧抽取与文字识别 |
| Agent 与检索 | AgentScope Java、DeepSeek、BGE-M3、Qdrant | 任务规划、证据检索、报告生成与校验 |
| 任务与存储 | RocketMQ、MySQL、Redis、Redisson、MinIO | 消息调度、任务持久化、上传进度、合并锁与对象存储 |

## 本地运行

### 1. 体验内置 Demo

准备 Node.js 22.12+，在 PowerShell 中执行以下命令。

```powershell
git clone https://github.com/Tassel9/VideoBrief.git
Set-Location VideoBrief
npm --prefix client ci
npm --prefix client run dev
```

打开 [Demo 工作台](http://localhost:5173/?demo)，查看《二叉树遍历与递归实现》的示例报告。Demo 使用内置课件和预设报告，追问按关键词匹配示例片段，无需后端或模型密钥。保持前端运行，另开终端进入仓库根目录，继续配置真实视频分析。

### 2. 配置视频分析服务

准备 JDK 21、Docker Compose v2、FFmpeg（含 `ffprobe`）和 Tesseract（含 `chi_sim`、`eng` 语言包）。确保 `ffmpeg`、`ffprobe` 和 `tesseract` 均可在终端直接调用。

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

参照[配置模板](.env.example)编辑仓库根目录的 `.env`，密钥保留在本地。

| 配置项 | 设置 |
| :--- | :--- |
| `SILICONFLOW_API_KEY` | 填入硅基流动 API Key，供对话模型、语音转写与向量服务调用 |
| `DB_PASSWORD`、`MYSQL_ROOT_PASSWORD`、`REDIS_PASSWORD`、`MINIO_SECRET_KEY`、`QDRANT_API_KEY` | 替换示例密码和密钥。首次建库时保持 `DB_USERNAME` 与 `MYSQL_APP_USER` 一致 |
| `ANALYSIS_MAX_VIDEO_SECONDS` | 新视频解析时长上限默认 600 秒，分析更长视频时按需调整 |
| `AI_PRIORITY_RPM`、`AI_PRIORITY_TPM`、`AI_PRIORITY_PACED` | 可选，默认分别为 `60`、`120000`、`false`。按模型服务配额设置 |

### 3. 启动中间件与后端

Docker Compose 读取根目录的 `.env`。将同一份配置加载到当前 PowerShell 进程后，再通过 Maven Wrapper 启动 Spring Boot。

```powershell
docker compose --env-file .env up -d --wait
Get-Content .env | ForEach-Object {
    if ($_ -match '^([A-Z0-9_]+)=(.*)$') {
        [Environment]::SetEnvironmentVariable($Matches[1], $Matches[2].Trim("'", '"'), 'Process')
    }
}
Set-Location server
.\mvnw.cmd spring-boot:run
```

<details>
<summary>使用 Bash 启动中间件与后端</summary>

```bash
./scripts/dev-up.sh
set -a
source .env
set +a
cd server
./mvnw spring-boot:run
```

</details>

### 4. 验证服务与运行测试

后端启动后，在另一个 PowerShell 终端从仓库根目录检查服务状态。

```powershell
(Invoke-RestMethod http://127.0.0.1:9090/health).data
```

返回 `UP` 后，打开 [视频工作台](http://localhost:5173/)，注册并登录。上传一段带语音或课件文字的视频，输入“整理本节课的核心结论，并为每条结论标注原文与时间戳”，提交分析后点击报告中的时间戳回看对应片段。

以下命令可验证前端构建、证据校验、执行预算、任务版本与配额调度。

```powershell
npm --prefix client test
npm --prefix client run build
Set-Location server
.\mvnw.cmd "-Dtest=EvidenceVerificationServiceTest,AgentExecutionBudgetTest,AnalysisExecutionVersionTest,AnalysisTaskRecoveryTest,ModelPriorityLimiterTest,PacedQuotaBoundaryTest" test
```

## 目录结构

```text
VideoBrief
├── client/src/           # Vue 工作台、分片上传、任务事件与报告展示
├── server/src/
│   ├── main/java/        # API、视频解析、Agent、检索与异步调度
│   ├── main/resources/   # 应用配置与数据库迁移
│   └── test/             # 单元测试、故障恢复与负载模拟
├── docs/                 # 界面截图、评测数据与任务可靠性说明
├── scripts/              # 本地启动与评测脚本
├── rocketmq/             # Broker 配置
├── docker-compose.yml    # MySQL、Redis、MinIO、Qdrant 与 RocketMQ
└── .env.example          # 本地配置模板
```

## License

本项目基于 [MIT License](LICENSE) 开源。
