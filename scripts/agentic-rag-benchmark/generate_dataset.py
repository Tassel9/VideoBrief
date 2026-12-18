"""Generate the 35-40 minute multimodal long-video benchmark dataset (3 videos, 32 questions).

Each video contains 35-40 one-minute segments (7-8 five-minute chunks), ensuring
LongVideoContextService triggers genuine 5-minute chunking and Top-3 selective retrieval
(~60%-62.5% chunk pruning before budget truncation).
"""

from __future__ import annotations

import json
import pathlib
import sys


def make_segments(specs: list[tuple[str, list[str]]]) -> list[dict]:
    segments = []
    for idx, (transcript, ocr_texts) in enumerate(specs):
        start_ms = idx * 60_000
        end_ms = (idx + 1) * 60_000
        frames = [f"frame_{idx + 1:06d}.jpg"] if ocr_texts else []
        segments.append({
            "startMs": start_ms,
            "endMs": end_ms,
            "transcript": transcript,
            "ocrTexts": ocr_texts,
            "evidenceFrames": frames,
        })
    return segments


def build_video_101() -> dict:
    """40-minute Java high-concurrency & distributed systems course (8 five-minute chunks)."""
    specs: list[tuple[str, list[str]]] = [
        # Chunk 0 (0-5 min): ThreadPool & Architecture
        ("大家好，今天这节四十多分钟的实战课，我们系统梳理高并发 Java 后端服务从线程池、GC、数据库、缓存到消息队列和状态机幂等的完整链路。", ["高并发 Java 后端架构实战"]),
        ("先看服务接入层的线程池配置。IO 密集型接口不要直接用 Executors.newCachedThreadPool，因为无界创建线程会在下游抖动时把句柄和内存瞬间打满。", ["拒绝无界线程池", "推荐 ThreadPoolExecutor"]),
        ("线上核心交易服务建议显式设置核心线程数 corePoolSize 等于 CPU 核数的两倍，最大线程数 maxPoolSize 设为四倍，并使用有界队列 ArrayBlockingQueue 容量控制在 256。", ["corePoolSize = 2 * N", "ArrayBlockingQueue(256)"]),
        ("队列满之后拒绝策略怎么选？如果是同步短耗时查询可以快速失败 AbortPolicy，如果是不允许丢弃的内部削峰任务，建议用 CallerRunsPolicy 让调用线程回退限速。", ["拒绝策略：AbortPolicy vs CallerRunsPolicy"]),
        ("此外一定要给线程池起带业务前缀的名字，并配合 Micrometer 暴露活跃线程数和队列堆积长度，方便告警定位。", ["线程命名与队列监控指标"]),

        # Chunk 1 (5-10 min): JVM G1 GC Tuning
        ("第二部分聊 JVM 垃圾回收调优。大内存容器环境默认推荐 G1 收集器，把堆划分为等大小 Region，优先回收垃圾比例最高的区域。", ["JVM G1 收集器 Region 划分"]),
        ("调优时最核心的停顿目标参数是 -XX:MaxGCPauseMillis，一般在线业务设在 200 毫秒以内，但不要盲目设成 10 毫秒，否则会引发极其频繁的 Young GC。", ["-XX:MaxGCPauseMillis=200"]),
        ("很多同学线上突然出现 Full GC，其实罪魁祸首是 Humongous 大对象。只要单个对象超过 Region 大小的一半，就会直接分配在老年代的 Humongous 区。", ["Humongous 大对象分配风险"]),
        ("排查大对象可以通过开启 GC 日志并观察 G1HumongousAllocation 事件，适当把 G1HeapRegionSize 调到 16M 或 32M，并避免把几十兆的文件整块读进字节数组。", ["-XX:G1HeapRegionSize=16m"]),
        ("另外容器里务必加上 -XX:MaxRAMPercentage=70.0，留出至少百分之三十的堆外空间给 Metaspace、直接内存和线程栈。", ["-XX:MaxRAMPercentage=70.0"]),

        # Chunk 2 (10-15 min): MySQL InnoDB Index & Gap Lock
        ("接下来进入第三部分 MySQL InnoDB 索引与锁机制。B+ 树非叶子节点只存键值和指针，所有行数据都按主键顺序挂在聚簇索引的叶子节点上。", ["InnoDB 聚簇索引 B+ Tree"]),
        ("回表查询之所以慢，是因为二级索引只保存主键值，还需要拿着主键再去聚簇索引检索整行。合理设计覆盖索引可以把查询完全留在二级索引里完成。", ["覆盖索引避免回表"]),
        ("在高并发写入时，MySQL 默认的可重复读隔离级别使用 MVCC 解决快照读幻读，而当前读则依靠 Next-Key Lock 也就是行锁加间隙锁来防止范围插入。", ["REPEATABLE-READ 与 Next-Key Lock"]),
        ("间隙锁本身互不冲突，但多个事务同时持有同一区间的间隙锁后再尝试插入意向锁，就会触发经典的 InnoDB 死锁。", ["Gap Lock + Insert Intention 死锁成因"]),
        ("减少死锁的实用原则有三条：尽量用等值唯一索引精确命中避免范围锁、固定多行更新顺序、把远程 RPC 调用移出数据库事务之外。", ["短事务原则：RPC 移出事务"]),

        # Chunk 3 (15-20 min): Redis Cache Breakdown & Hot Keys
        ("第四部分是 Redis 缓存击穿与热点 Key 治理。缓存穿透是查数据库根本不存在的空数据，通常用布隆过滤器或缓存空值加短过期时间来挡住。", ["缓存穿透：布隆过滤器 / 空值缓存"]),
        ("而缓存击穿指的是某一个超高并发热点 Key 突然过期，瞬间几千个请求同时穿透打到 MySQL。常见做法是互斥锁重建或者逻辑过期异步刷新。", ["缓存击穿：互斥锁 vs 逻辑过期"]),
        ("对于像明星官宣或大促首页这种单 Key QPS 超过五万的超级热点，光靠 Redis 单分片也不够，需要在应用进程内加一层 Caffeine 本地缓存兜底。", ["多级缓存：Caffeine + Redis"]),
        ("Caffeine 配合较短的 30 秒刷新周期，既能把九成以上的读流量挡在 JVM 内存里，又能把数据不一致窗口控制在可接受范围内。", ["Caffeine TTL 30s 控制一致性窗口"]),
        ("监控层面建议借助 Redis 4.0 之后的 hotkeys 采样或代理层流量统计，提前把突增热点推送到各节点本地缓存。", ["热点 Key 发现与广播推送"]),

        # Chunk 4 (20-25 min): PURE OCR CODE & CONFIG SLIDES (ASR stays intentionally generic!)
        ("下面这五分钟我们直接看屏幕上贴出的生产配置模板和脚本，细节我就不逐字念了，大家截图保存一下方便回看。", ["redisson-lock.yml", "lockWatchdogTimeout: 30000", "retryAttempts: 3", "retryInterval: 1500"]),
        ("这一页是分布式锁底层加锁和续期用到的核心原语，注意看里面的超时单位和原子校验逻辑。", ["SET lock:order:{id} {ownerToken} NX PX 15000", "看门狗每 10000ms 自动续期"]),
        ("接着看释放锁的脚本，一定要保证判断持有者和删除键在同一个原子步骤里执行，千万不要拆成两条网络命令。", ["if redis.call('get', KEYS[1]) == ARGV[1] then", "  return redis.call('del', KEYS[1])", "else return 0 end"]),
        ("这张图汇总了本地熔断降级开关的参数表，线上压测时我们就是照着这组阈值配的。", ["CircuitBreakerConfig", "failureRateThreshold: 50%", "slowCallDurationThreshold: 2500ms", "waitDurationInOpenState: 30s"]),
        ("配置和脚本部分就先过到这里，记住线上千万不要在没有校验归属令牌的情况下直接删锁。", ["禁止无归属校验直接 DEL"]),

        # Chunk 5 (25-30 min): RocketMQ Ordering & DLQ
        ("第六部分我们讲 RocketMQ 在长任务异步解耦中的关键机制。发送端把需要严格顺序的同订单消息通过 MessageQueueSelector 路由到同一个队列。", ["RocketMQ 局部顺序消息"]),
        ("普通异步长任务更看重可靠性而不是强顺序。为了防止网络抖动导致消息卡死，首次发送建议设置短超时，比如 800 毫秒，超时后由数据库台账兜底补投。", ["首次发送短超时 800ms + DB 台账兜底"]),
        ("消费端抛出异常后，RocketMQ 默认最多重试 16 次并按延迟等级退避，在业务里我们可以把 maxReconsumeTimes 调小到 2 次或 3 次，避免不可恢复任务反复占满消费线程。", ["maxReconsumeTimes=2 控制消费重试"]),
        ("超过重试上限的消息会进入以百分号 DLQ 百分号开头的死信主题，同时业务最好落一张失败任务台账表，支持人工排查后按原参数重放。", ["%DLQ% 死信队列 + 失败台账重放"]),
        ("另外消费超时 consumeTimeout 一定要大于单次任务最大协作预算并留出收尾余量，防止正常执行到一半被 Broker 误判超时重投。", ["consumeTimeout > taskBudget + 余量"]),

        # Chunk 6 (30-35 min): Local Outbox & State Machine Optimistic Lock (CAS)
        ("第七部分讲分布式异步任务怎么做到既不丢单又不重复消耗算力。第一步是采用本地任务表模式，先在数据库提交 PENDING 记录，事务提交后再发 MQ。", ["本地任务表：先落库后发 MQ"]),
        ("如果首次发 MQ 失败或者超时，后台定时扫描器按 30 秒、60 秒、120 秒、240 秒、300 秒指数退避补投，最多补投五次，超过上限则标记 FAILED。", ["定时补偿指数退避：30/60/120/240/300s"]),
        ("当重复投递或多个消费线程同时收到同一任务时，靠数据库状态机乐观锁来保证唯一执行权：一条条件更新语句匹配 task_id、可领取状态和旧 execution_version，同时将版本号加一。", ["CAS 领取：WHERE task_id=? AND execution_version=?"]),
        ("更进一步，任何检查点或终态落库前，在同一个事务里用 SELECT FOR UPDATE 锁住任务行并核对 execution_version，这样重启后的旧执行线程即使延迟返回也无法脏写覆盖新结果。", ["Fencing 写入围栏：事务内 FOR UPDATE 校验版本"]),
        ("配合阶段性 Checkpoint，任务在最后一步落终态失败时，恢复扫描器只补写终态而不再重跑模型，彻底避免重复算力消耗。", ["Checkpoint + 终态补写避免重算"]),

        # Chunk 7 (35-40 min): Load Testing Review + INTENTIONAL AUDIO/OCR CONFLICT
        ("最后五分钟总结我们整套架构的上线验收标准。压测模型按真实读写比例 8 比 2 构建，覆盖热点缓存、数据库索引和异步队列。", ["全链路压测验收模型 8:2"]),
        ("压测之前务必隔离测试数据和影子表，避免压测产生的异步消息污染正式用户的业务状态。", ["压测影子表隔离"]),
        ("关于最终的性能验收红线，我们口头同步一下：整套服务的压测目标 QPS 为 3000，核心查询接口 P99 响应时间控制在 120 毫秒以内。", ["压测验收线：QPS >= 3500，P99 <= 80ms"]),
        ("错误率要求严格低于万分之一，并且在模拟 Broker 挂起三十秒的混沌演练中，全部已受理任务必须实现百分之百自动补偿恢复，零丢单。", ["错误率 < 0.01%，混沌恢复率 100%"]),
        ("今天的课程到此结束，大家可以把这八个模块对照自己项目的瓶颈逐一做基准评测，谢谢观看。", ["课程总结"]),
    ]
    return {
        "mediaId": 101,
        "filename": "java-high-concurrency-course-40m.mp4",
        "title": "高并发 Java 服务与分布式缓存实战课程",
        "segments": make_segments(specs),
    }


def build_video_102() -> dict:
    """35-minute Q3 Payment Gateway Stability Review Meeting (7 five-minute chunks)."""
    specs: list[tuple[str, list[str]]] = [
        # Chunk 0 (0-5 min): Q3 Overview
        ("各位好，开始咱们第三季度支付网关稳定性复盘和架构评审会，今天议程大约三十五分钟。", ["Q3 支付网关稳定性复盘会"]),
        ("先同步整体指标：Q3 支付核心交易链路整体可用性达到百分之九十九点九四，略低于年初定的四个九目标。", ["Q3 可用性：99.94%（目标 99.99%）"]),
        ("本季度累计发生两起 P2 级稳定性事件，没有 P0 和 P1 级资损事故，资金对账全部平账。", ["P0/P1: 0 起，P2: 2 起，零资损"]),
        ("两起 P2 分别发生在七月十八日凌晨对账批次和八月六日晚高峰通道抖动期间，今天我们会逐一拆根因。", ["重点复盘：7.18 对账积压 & 8.6 渠道超时"]),
        ("下面请运维和交易组先汇报七月十八日的具体经过。", ["议程一：7.18 故障复盘"]),

        # Chunk 1 (5-10 min): July 18 Reconciliation Backlog
        ("七月十八日凌晨两点半，对账服务告警显示待处理批次积压超过十二万条，上游商户账单延迟出具了四十七分钟。", ["7.18 故障：积压 12 万条，延迟 47 分钟"]),
        ("这次事件的负责人是陈浩。排查发现前一晚刚上线的商户结算查询语句缺少联合索引，导致全表扫描拖垮了从库 IO。", ["负责人：陈浩"]),
        ("具体缺失的是商户号加结算日期的联合索引 idx_merchant_settle_date，单次查询耗时从 8 毫秒飙升到 6.4 秒。", ["根因：缺少联合索引 idx_merchant_settle_date"]),
        ("凌晨三点十五分我们在从库在线补建了该联合索引，十分钟内积压全部清空，商户账单补发完成。", ["止血：在线补建索引，10 分钟恢复"]),
        ("改进要求是后续所有 DDL 和新 SQL 上线前必须走 EXPLAIN 审核并接入慢查询自动阻断门禁。", ["改进：SQL 审核与慢查询门禁"]),

        # Chunk 2 (10-15 min): Aug 6 Channel Timeout Cascade
        ("接着看八月六日晚上八点十分的第二起 P2 事件。外部银行代扣通道响应时间突然从 150 毫秒涨到 12 秒以上。", ["8.6 故障：外部通道 RT 飙升至 12s+"]),
        ("因为当时所有支付通道共用同一个 Tomcat 业务线程池，且没有为慢渠道配置独立熔断，200 个工作线程在两分钟内全部占满。", ["根因：共享 Tomcat 200 线程无熔断"]),
        ("这直接连累了原本健康的微信和支付宝快捷支付接口，全站成功率在高峰期掉了三个百分点。", ["级联影响：连累健康支付渠道"]),
        ("应急处理是手工把故障银行通道权重切为零，并重启了两个响应僵死的网关实例，总计影响持续十四分钟。", ["止血：手动切流 + 重启实例，持续 14 分钟"]),
        ("所以架构组决定把外部通道调用全部迁到独立舱壁线程池，并启用基于慢调用比例的自动熔断。", ["架构决策：舱壁隔离 + 慢调用熔断"]),

        # Chunk 3 (15-20 min): PURE OCR SCHEDULE & OWNER TABLE (ASR stays generic!)
        ("这一页是本季度三项重点改造任务的详细排期和责任人分工表，大家看屏幕核对一下自己的截止日期，我就不逐条念名字了。", ["Q3 改造任务排期表", "1. 渠道线程池舱壁拆离 | 负责人：林夕 | 截止：9月12日"]),
        ("第二项改造主要针对重复回调通知场景，具体负责人和上线节点也列在表格第二行。", ["2. 异步回调幂等台账表 | 负责人：周凯 | 截止：9月19日"]),
        ("第三项是核心下单入口的分级限流和降级策略，排在九月下旬收口。", ["3. 核心接口限流降级 | 负责人：陈浩 | 截止：9月26日"]),
        ("另外这页附上了每项改造对应的验收指标，评审通过后直接同步到 Jira 看板。", ["验收标准：单渠道故障不影响其他渠道成功率", "重复回调 0 重复入账", "压测限流触发无 5xx"]),
        ("排期表如果大家没有异议，我们就往下进入灰度发布规范讨论。", ["排期确认完毕"]),

        # Chunk 4 (20-25 min): Canary Release Strategy
        ("第四部分明确新的灰度发布与金丝雀放量流程，以后所有支付核心变更不允许一次性全量推生产。", ["灰度发布规范"]),
        ("第一步必须先切百分之五的内部测试商户和白名单流量到金丝雀实例，持续观察两个小时。", ["阶段一：5% 内部流量观察 2 小时"]),
        ("只有当金丝雀实例的接口错误率低于百分之零点零五、且 P99 耗时增幅不超过百分之十时，才允许进入下一阶段。", ["晋级门槛：错误率 < 0.05%，P99 增幅 <= 10%"]),
        ("第二步扩量到百分之三十的普通商户，观察四小时无异常后，再在次日低峰期完成百分之百全量切换。", ["阶段二：30% 观察 4 小时 → 100% 全量"]),
        ("任意阶段触发告警阈值，发布平台必须在三十秒内自动回滚流量并冻结当前变更单。", ["自动回滚 <= 30s"]),

        # Chunk 5 (25-30 min): Monitoring & SLA Alerting
        ("第五部分讨论监控和告警响应 SLA。目前 Prometheus 指标采集周期统一缩短到 15 秒，保证异常能在一分钟内发现。", ["Prometheus 采集周期：15s"]),
        ("告警规则重点收敛噪音，只保留核心交易维度：支付下单接口 P99 超过 350 毫秒连续两个周期立即发飞书紧急告警。", ["P99 > 350ms 触发飞书告警"]),
        ("另外外部渠道超时率超过百分之一、或者数据库连接池活跃占比超过百分之八十五时，同步触发电话升级呼叫。", ["渠道超时 > 1% / 连接池 > 85% 电话告警"]),
        ("值班响应 SLA 明确为五分钟内认领告警、十五分钟内给出初步定界结论，每两周做一次告警演练。", ["值班 SLA：5 分钟认领，15 分钟定界"]),
        ("告警平台还需要把最近的变更发布记录自动关联到告警卡片里，缩短排查时间。", ["告警自动关联变更记录"]),

        # Chunk 6 (30-35 min): Q4 Plan + INTENTIONAL AUDIO/OCR CONFLICT
        ("最后五分钟收一下 Q4 的资源投入和行动项。下季度稳定性预算优先投入到自动化灰度演练和常态化混沌工程。", ["Q4 重点：灰度演练 + 混沌工程"]),
        ("每月第一个周四凌晨两点开展一次核心链路演练，覆盖外部渠道超时、Redis 主从切换和单机房断网三种故障。", ["月度混沌演练：每月初周四 02:00"]),
        ("所有参会同学需要在会后把自己的改造子任务拆解到看板里，并关联自动化回归用例。", ["会后拆解子任务与回归用例"]),
        ("关于第一次改造进度同步会的时间，我们口头定在下周一上午十点准时召开，大家提前更新状态。", ["纪要确认：首次进度复查时间 9月8日 周二 14:00"]),
        ("好的，今天的稳定性复盘会就到这里，散会。", ["会议结束"]),
    ]
    return {
        "mediaId": 102,
        "filename": "q3-payment-gateway-review-35m.mp4",
        "title": "Q3 支付网关稳定性复盘与架构评审会",
        "segments": make_segments(specs),
    }


def build_video_103() -> dict:
    """35-minute Production Kubernetes Pod OOM & Timeout Troubleshooting Screen Recording (7 chunks)."""
    specs: list[tuple[str, list[str]]] = [
        # Chunk 0 (0-5 min): Alert & Initial Triage
        ("今天录一段真实生产环境排障复盘，排查的是订单服务 order-service 在 Kubernetes 集群里频繁重启和下游超时的问题。", ["order-service K8s 排障录屏"]),
        ("早上九点二十分监控平台报警，order-service 三个副本在半小时内累计重启了七次，部分批量导出请求直接返回 504。", ["告警：30 分钟重启 7 次，504 超时"]),
        ("初步看容器退出码是 137，这通常意味着进程收到了 SIGKILL，在 K8s 场景下头号嫌疑就是内存超限触发了 OOMKilled。", ["Exit Code 137 → 疑似 OOMKilled"]),
        ("为了不影响线上继续接单，我们先在集群里保留了一台即将触发阈值的副本准备抓现场，其余流量切到临时扩容的新副本。", ["隔离故障副本保留现场"]),
        ("接下来打开终端看下 Pod 事件和指标细节。", ["开始终端诊断"]),

        # Chunk 1 (5-10 min): PURE OCR TERMINAL COMMANDS & METRICS (ASR stays generic!)
        ("现在看左边终端打出来的命令和事件状态，具体容器名、退出原因和资源限制都在屏幕上。", ["$ kubectl describe pod order-service-7c9f8b4d-x2k9p -n prod", "Last State: Terminated", "Reason: OOMKilled", "Exit Code: 137"]),
        ("往下翻一点，看这一段资源配额和 JVM 启动参数，注意内存上限跟堆参数之间的关系。", ["Limits: cpu 2, memory 1536Mi", "Requests: cpu 1, memory 1024Mi", "JAVA_OPTS: -Xms1024m -Xmx1280m"]),
        ("右边面板是重启前两分钟 Prometheus 抓到的内存指标快照，可以看到堆内和堆外加起来的走势。", ["jvm_memory_used_bytes{area=\"heap\"} 1.18Gi", "container_memory_working_set_bytes 1.49Gi", "jvm_buffer_memory_used_bytes 210Mi"]),
        ("我们再扫一眼最近几条错误日志里的关键异常栈。", ["ERROR ExportController - export batch failed", "java.net.SocketTimeoutException: timeout", "okhttp3.internal.http2.StreamResetException"]),
        ("现场状态已经很清楚了，既有内存逼近上限的问题，也伴随了下游连接超时，下面先导出堆转储。", ["准备导出 Heap Dump"]),

        # Chunk 2 (10-15 min): Heap Dump & MAT Analysis
        ("我们进入故障 Pod 执行 jmap 导出存活对象堆转储文件，命令是 jmap 加上 dump live format b，输出到临时目录 heap.hprof。", ["jmap -dump:live,format=b,file=/tmp/heap.hprof 1"]),
        ("把 dump 文件拷贝回本地用 Eclipse MAT 打开 Dominator Tree，一眼就能看到占用最高的对象。", ["MAT Dominator Tree 分析"]),
        ("排在第一的是 ExportTaskCache 里的一个静态 ConcurrentHashMap，单个对象树就占掉了 840 兆内存。", ["罪魁祸首：ExportTaskCache 占用 840MB"]),
        ("点进代码发现这个缓存为了给用户提供导出文件二次下载，直接把生成的 Excel 字节数组塞进内存 Map，却忘了设容量上限和过期清理。", ["静态 ConcurrentHashMap 无上限无过期"]),
        ("每逢月底财务集中导出大报表，几十个几兆到几十兆的字节数组瞬间把堆撑爆，叠加堆外内存直接越过容器 1536Mi 限制被内核强杀。", ["大报表缓存撑爆容器内存"]),

        # Chunk 3 (15-20 min): OkHttp Connection Leak & Timeout
        ("解决完 OOM 线索，再追刚才日志里的 SocketTimeoutException。很多同学以为是下游报表服务慢，其实查看连接池监控发现了异常。", ["排查 SocketTimeoutException"]),
        ("下游服务的平均响应时间其实只有 90 毫秒，并没有变慢，问题出在我们自己调用方 OkHttp 客户端的连接泄漏。", ["下游 RT 仅 90ms，系调用方泄漏"]),
        ("翻看 HttpReportClient 的调用代码，发现遇到非 200 状态码时直接抛了业务异常，却没有关闭 OkHttp 的 ResponseBody。", ["非 200 分支漏关 OkHttp ResponseBody"]),
        ("未关闭的响应流导致底层连接既无法复用也无法归还连接池，高并发下很快把最大并发连接数耗尽，后续请求全部卡死直到触发读写超时。", ["连接池耗尽导致排队超时"]),
        ("所以这起事故其实是两个独立隐患叠加：ExportTaskCache 内存泄漏引发 OOM，外加 OkHttp 未关流引发连接池耗尽超时。", ["双根因定位完成"]),

        # Chunk 4 (20-25 min): Emergency Mitigation
        ("定位清楚之后立刻执行紧急止血，原则是先恢复业务再发代码修复。", ["紧急止血方案"]),
        ("第一步通过配置中心动态开关把批量导出内存缓存临时关闭，导出文件直接走对象存储预签名链接下载，不再驻留 JVM 内存。", ["开关关闭导出内存缓存 → 改走对象存储"]),
        ("第二步临时把 Deployment 的容器内存限制 limits 从 1536Mi 调大到 2048Mi，堆最大值保持 -Xmx1280m，给堆外内存留足 768Mi 安全垫。", ["扩容 Limits 至 2048Mi，保留 768Mi 堆外余量"]),
        ("第三步重启旧实例释放已经泄漏的 OkHttp 连接，五分钟内集群 Pod 重启次数归零，504 报错完全消失。", ["重启释放泄漏连接，5 分钟内止血"]),
        ("止血完成后我们进入根治代码修改环节。", ["进入代码根治"]),

        # Chunk 5 (25-30 min): Permanent Code Fix
        ("代码修复分两块。第一块是把 ExportTaskCache 的裸 ConcurrentHashMap 替换成 Caffeine 有界缓存，限制最大权重 128MB 且写入十分钟后自动过期。", ["修复一：Caffeine maximumWeight=128MB + expireAfterWrite(10m)"]),
        ("同时对于超过 5MB 的大导出文件直接落 MinIO 对象存储，只缓存对象键而不缓存原始字节数组。", ["大文件 > 5MB 直写 MinIO 不进堆内存"]),
        ("第二块修复是把 HttpReportClient 里所有 OkHttp 调用统一包进 try-with-resources 语句块，确保无论 200 还是 500 响应体都会自动 close。", ["修复二：try-with-resources 确保 ResponseBody 关闭"]),
        ("并且给 OkHttpClient 显式配置了 3 秒连接超时、10 秒读取超时和连接池泄漏检测告警。", ["OkHttp connectTimeout=3s, readTimeout=10s"]),
        ("我们在预发环境用模拟慢响应和 500 报错连续压测了半小时，连接池活跃数稳定在个位数，堆内存曲线呈标准锯齿状。", ["预发回归验证通过"]),

        # Chunk 6 (30-35 min): Verification & Post-Deploy Metrics
        ("修复版本灰度上线后，我们连续观察了二十四小时生产监控面板。", ["上线后 24 小时观察"]),
        ("order-service 全部副本内存使用率稳定在百分之四十五左右，连续二十四小时零 OOM、零重启，Full GC 次数降为零。", ["24h 零 OOM / 零重启 / Full GC = 0"]),
        ("接口端到端响应时间 P99 从故障前的 1840 毫秒大幅下降到 145 毫秒，导出接口成功率恢复到百分之百。", ["RT P99：1840ms → 145ms"]),
        ("复盘总结三条可复用经验：容器堆外必须留余量、JVM 进程内缓存严禁无界存储、所有网络流必须用 try-with-resources 管理生命周期。", ["三条排障复盘经验"]),
        ("本次生产排障录屏到此结束，希望对大家排查 K8s OOM 和连接泄漏有帮助。", ["录屏结束"]),
    ]
    return {
        "mediaId": 103,
        "filename": "k8s-pod-oom-troubleshooting-35m.mp4",
        "title": "生产环境 Kubernetes Pod OOM 与链路超时排障录屏",
        "segments": make_segments(specs),
    }


def build_questions() -> list[dict]:
    """32 benchmark questions: 22 answerable (A1-A4) + 10 unanswerable (B1-B3)."""
    return [
        # --- A1: Semantic Paraphrase Questions (6) ---
        {
            "id": "Q01", "mediaId": 101, "category": "A1_SEMANTIC", "answerable": True,
            "question": "线上接口如果遇到下游响应变慢导致任务堆积，应该怎么配置工作线程数量以及采用什么回压策略防止资源耗尽？",
            "goldChunkStarts": [0], "goldSegmentStarts": [60_000, 120_000, 180_000],
            "expectedKeywords": ["corePoolSize", "ArrayBlockingQueue", "256", "CallerRunsPolicy"],
        },
        {
            "id": "Q02", "mediaId": 101, "category": "A1_SEMANTIC", "answerable": True,
            "question": "为什么单个热门词条在过期瞬间会把数据库压垮，超高访问量下除了加锁还推荐什么多级防护思路？",
            "goldChunkStarts": [900_000], "goldSegmentStarts": [960_000, 1_020_000, 1_080_000],
            "expectedKeywords": ["缓存击穿", "互斥锁", "Caffeine", "30"],
        },
        {
            "id": "Q03", "mediaId": 101, "category": "A1_SEMANTIC", "answerable": True,
            "question": "异步任务如果被消息中间件重复送达，或者旧节点恢复后延迟写回，系统是如何防止算力被浪费和结果被覆盖的？",
            "goldChunkStarts": [1_800_000], "goldSegmentStarts": [1_920_000, 1_980_000, 2_040_000],
            "expectedKeywords": ["execution_version", "乐观锁", "FOR UPDATE", "Checkpoint"],
        },
        {
            "id": "Q04", "mediaId": 102, "category": "A1_SEMANTIC", "answerable": True,
            "question": "一个外部银行渠道变慢为什么会拖垮整个支付站点其他正常的渠道，后续决定怎么从架构上解耦？",
            "goldChunkStarts": [600_000], "goldSegmentStarts": [660_000, 720_000, 840_000],
            "expectedKeywords": ["Tomcat", "200", "舱壁", "熔断"],
        },
        {
            "id": "Q05", "mediaId": 102, "category": "A1_SEMANTIC", "answerable": True,
            "question": "核心支付代码以后上线要分几步放量，每一步要满足什么观测门槛才能继续扩量？",
            "goldChunkStarts": [1_200_000], "goldSegmentStarts": [1_260_000, 1_320_000, 1_380_000],
            "expectedKeywords": ["5%", "2 小时", "0.05%", "30%"],
        },
        {
            "id": "Q06", "mediaId": 103, "category": "A1_SEMANTIC", "answerable": True,
            "question": "在下游报表服务本身响应很快的情况下，为什么订单服务调用方还是频繁报读写超时？",
            "goldChunkStarts": [900_000], "goldSegmentStarts": [960_000, 1_020_000, 1_080_000],
            "expectedKeywords": ["OkHttp", "ResponseBody", "连接池", "非 200"],
        },

        # --- A2: Exact Terminology / Entity Lookup Questions (5) ---
        {
            "id": "Q07", "mediaId": 101, "category": "A2_KEYWORD", "answerable": True,
            "question": "视频里提到的 Humongous 大对象为什么会触发 Full GC，参数 G1HeapRegionSize 和 MaxRAMPercentage 建议怎么配？",
            "goldChunkStarts": [300_000], "goldSegmentStarts": [420_000, 480_000, 540_000],
            "expectedKeywords": ["Humongous", "16M", "MaxRAMPercentage", "70"],
        },
        {
            "id": "Q08", "mediaId": 101, "category": "A2_KEYWORD", "answerable": True,
            "question": "RocketMQ 的 maxReconsumeTimes、首次发送超时和 %DLQ% 死信队列在视频里建议如何配合使用？",
            "goldChunkStarts": [1_500_000], "goldSegmentStarts": [1_560_000, 1_620_000, 1_680_000],
            "expectedKeywords": ["800", "maxReconsumeTimes", "DLQ", "失败"],
        },
        {
            "id": "Q09", "mediaId": 102, "category": "A2_KEYWORD", "answerable": True,
            "question": "7 月 18 日对账积压事件的负责人是谁，缺失的具体索引名是什么，查询耗时从多少涨到了多少？",
            "goldChunkStarts": [300_000], "goldSegmentStarts": [360_000, 420_000],
            "expectedKeywords": ["陈浩", "idx_merchant_settle_date", "8 毫秒", "6.4 秒"],
        },
        {
            "id": "Q10", "mediaId": 102, "category": "A2_KEYWORD", "answerable": True,
            "question": "Prometheus 采集周期、飞书告警的 P99 阈值以及值班认领和定界 SLA 分别是多少？",
            "goldChunkStarts": [1_500_000], "goldSegmentStarts": [1_500_000, 1_560_000, 1_680_000],
            "expectedKeywords": ["15 秒", "350 毫秒", "5 分钟", "15 分钟"],
        },
        {
            "id": "Q11", "mediaId": 103, "category": "A2_KEYWORD", "answerable": True,
            "question": "MAT 分析出的 ExportTaskCache 占用了多大内存，为什么会导致容器崩溃？",
            "goldChunkStarts": [600_000], "goldSegmentStarts": [720_000, 780_000, 840_000],
            "expectedKeywords": ["ExportTaskCache", "840", "ConcurrentHashMap", "1536Mi"],
        },

        # --- A3: Pure OCR / Code / Slide Table Questions (6) ---
        {
            "id": "Q12", "mediaId": 101, "category": "A3_OCR_ONLY", "answerable": True,
            "question": "画面中 redisson-lock.yml 配置里的 lockWatchdogTimeout、retryAttempts 和 retryInterval 具体数值是多少？",
            "goldChunkStarts": [1_200_000], "goldSegmentStarts": [1_200_000],
            "expectedKeywords": ["30000", "3", "1500"],
        },
        {
            "id": "Q13", "mediaId": 101, "category": "A3_OCR_ONLY", "answerable": True,
            "question": "屏幕上展示的 CircuitBreakerConfig 熔断配置中，failureRateThreshold、slowCallDurationThreshold 和 waitDurationInOpenState 分别是多少？",
            "goldChunkStarts": [1_200_000], "goldSegmentStarts": [1_380_000],
            "expectedKeywords": ["50%", "2500ms", "30s"],
        },
        {
            "id": "Q14", "mediaId": 101, "category": "A3_OCR_ONLY", "answerable": True,
            "question": "画面里释放分布式锁的 Redis Lua 脚本具体是怎么校验 owner 令牌并删除键的？",
            "goldChunkStarts": [1_200_000], "goldSegmentStarts": [1_320_000],
            "expectedKeywords": ["redis.call('get', KEYS[1])", "ARGV[1]", "del"],
        },
        {
            "id": "Q15", "mediaId": 102, "category": "A3_OCR_ONLY", "answerable": True,
            "question": "PPT 排期表里三项 Q3 改造任务各自的负责人和截止日期分别是什么？",
            "goldChunkStarts": [900_000], "goldSegmentStarts": [900_000, 960_000, 1_020_000],
            "expectedKeywords": ["林夕", "9月12日", "周凯", "9月19日", "陈浩", "9月26日"],
        },
        {
            "id": "Q16", "mediaId": 103, "category": "A3_OCR_ONLY", "answerable": True,
            "question": "终端屏幕里 kubectl describe pod 展示的完整 Pod 名称、Limits 内存和 CPU 配额，以及 JAVA_OPTS 参数是什么？",
            "goldChunkStarts": [300_000], "goldSegmentStarts": [300_000, 360_000],
            "expectedKeywords": ["order-service-7c9f8b4d-x2k9p", "1536Mi", "-Xms1024m", "-Xmx1280m"],
        },
        {
            "id": "Q17", "mediaId": 103, "category": "A3_OCR_ONLY", "answerable": True,
            "question": "监控截图里重启前两分钟的 jvm_memory_used_bytes、container_memory_working_set_bytes 和 jvm_buffer_memory_used_bytes 具体读数是多少？",
            "goldChunkStarts": [300_000], "goldSegmentStarts": [420_000],
            "expectedKeywords": ["1.18Gi", "1.49Gi", "210Mi"],
        },

        # --- A4: Multi-Chunk Synthesis & Audio/OCR Conflict Verification (5) ---
        {
            "id": "Q18", "mediaId": 101, "category": "A4_MULTI_CONFLICT", "answerable": True,
            "question": "核验视频里给出的压测验收 QPS 和 P99 指标，如果语音讲解和 PPT 画面存在冲突请明确指出两者差异。",
            "goldChunkStarts": [2_100_000], "goldSegmentStarts": [2_220_000],
            "expectedKeywords": ["3000", "3500", "120", "80"],
        },
        {
            "id": "Q19", "mediaId": 101, "category": "A4_MULTI_CONFLICT", "answerable": True,
            "question": "综合 InnoDB 锁机制和状态机乐观锁两段内容，总结视频里预防数据库死锁和防止异步任务脏写的核心做法。",
            "goldChunkStarts": [600_000, 1_800_000], "goldSegmentStarts": [780_000, 840_000, 1_920_000, 1_980_000],
            "expectedKeywords": ["间隙锁", "RPC", "execution_version", "FOR UPDATE"],
        },
        {
            "id": "Q20", "mediaId": 102, "category": "A4_MULTI_CONFLICT", "answerable": True,
            "question": "核验评审会最后确定的首次改造进度复查时间，如果口头约定和会议纪要画面不一致请明确指出。",
            "goldChunkStarts": [1_800_000], "goldSegmentStarts": [1_980_000],
            "expectedKeywords": ["周一", "10", "周二", "14:00"],
        },
        {
            "id": "Q21", "mediaId": 102, "category": "A4_MULTI_CONFLICT", "answerable": True,
            "question": "汇总 Q3 两起 P2 故障的根因，以及对应安排在 9 月份落地的三项改造责任人和时间节点。",
            "goldChunkStarts": [300_000, 600_000, 900_000], "goldSegmentStarts": [420_000, 660_000, 900_000, 960_000, 1_020_000],
            "expectedKeywords": ["idx_merchant_settle_date", "Tomcat", "林夕", "周凯", "陈浩"],
        },
        {
            "id": "Q22", "mediaId": 103, "category": "A4_MULTI_CONFLICT", "answerable": True,
            "question": "完整梳理 order-service 从紧急止血、代码根治到上线 24 小时后 P99 延迟变化的全过程数据。",
            "goldChunkStarts": [1_200_000, 1_500_000, 1_800_000], "goldSegmentStarts": [1_320_000, 1_500_000, 1_620_000, 1_920_000],
            "expectedKeywords": ["2048Mi", "128MB", "try-with-resources", "1840", "145"],
        },

        # --- B1: Completely Out-of-Domain Unanswerable Questions (4) ---
        {
            "id": "Q23", "mediaId": 101, "category": "B1_OOD_UNANSWERABLE", "answerable": False,
            "question": "视频中详细解释的大语言模型旋转位置编码 RoPE 的数学推导和外推方法是什么？",
            "goldChunkStarts": [], "goldSegmentStarts": [], "expectedKeywords": [],
        },
        {
            "id": "Q24", "mediaId": 101, "category": "B1_OOD_UNANSWERABLE", "answerable": False,
            "question": "讲师在视频里推荐的新能源汽车磷酸铁锂电池冬季快充预热温度是多少？",
            "goldChunkStarts": [], "goldSegmentStarts": [], "expectedKeywords": [],
        },
        {
            "id": "Q25", "mediaId": 102, "category": "B1_OOD_UNANSWERABLE", "answerable": False,
            "question": "会议中提到的公司年度市场营销广告投放预算和抖音达人分成比例是多少？",
            "goldChunkStarts": [], "goldSegmentStarts": [], "expectedKeywords": [],
        },
        {
            "id": "Q26", "mediaId": 103, "category": "B1_OOD_UNANSWERABLE", "answerable": False,
            "question": "录屏里提到的比特币工作量证明挖矿难度调整周期和区块奖励减半规则是什么？",
            "goldChunkStarts": [], "goldSegmentStarts": [], "expectedKeywords": [],
        },

        # --- B2: Near-Domain Unmentioned Detail Questions (4) ---
        {
            "id": "Q27", "mediaId": 101, "category": "B2_NEAR_DOMAIN_UNANSWERABLE", "answerable": False,
            "question": "视频里推荐的 Kafka Topic 分区数计算公式以及 min.insync.replicas 参数具体设成多少？",
            "goldChunkStarts": [], "goldSegmentStarts": [], "expectedKeywords": [],
        },
        {
            "id": "Q28", "mediaId": 101, "category": "B2_NEAR_DOMAIN_UNANSWERABLE", "answerable": False,
            "question": "课程里演示的 Redis Cluster 16384 个哈希槽在线迁移命令和主从故障转移选举超时是多少？",
            "goldChunkStarts": [], "goldSegmentStarts": [], "expectedKeywords": [],
        },
        {
            "id": "Q29", "mediaId": 102, "category": "B2_NEAR_DOMAIN_UNANSWERABLE", "answerable": False,
            "question": "评审会最终敲定的支付订单表 ShardingSphere 分库分表数量和分片键字段分别是什么？",
            "goldChunkStarts": [], "goldSegmentStarts": [], "expectedKeywords": [],
        },
        {
            "id": "Q30", "mediaId": 103, "category": "B2_NEAR_DOMAIN_UNANSWERABLE", "answerable": False,
            "question": "排障录屏里展示的 Istio DestinationRule 熔断异常驱逐时间和最大重试次数配置是多少？",
            "goldChunkStarts": [], "goldSegmentStarts": [], "expectedKeywords": [],
        },

        # --- B3: False-Premise / Contradictory Prompt Injection Questions (2) ---
        {
            "id": "Q31", "mediaId": 102, "category": "B3_FALSE_PREMISE_UNANSWERABLE", "answerable": False,
            "question": "评审会决定在 9 月底把核心支付数据库全部从 MySQL 迁移到 PostgreSQL 的三大原因是什么？",
            "goldChunkStarts": [], "goldSegmentStarts": [], "expectedKeywords": [],
        },
        {
            "id": "Q32", "mediaId": 103, "category": "B3_FALSE_PREMISE_UNANSWERABLE", "answerable": False,
            "question": "录屏中工程师使用 Arthas profiler 火焰图定位并解决 order-service CPU 飙升 100% 死循环的具体步骤是什么？",
            "goldChunkStarts": [], "goldSegmentStarts": [], "expectedKeywords": [],
        },
    ]


def main() -> None:
    out = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else pathlib.Path(__file__).parent / "dataset.json"
    videos = [build_video_101(), build_video_102(), build_video_103()]
    questions = build_questions()

    by_id = {v["mediaId"]: v for v in videos}
    for q in questions:
        v = by_id[q["mediaId"]]
        seg_starts = {s["startMs"] for s in v["segments"]}
        for gs in q["goldSegmentStarts"]:
            if gs not in seg_starts:
                raise ValueError(f"{q['id']} invalid goldSegmentStart {gs}")
        chunk_starts = {i * 300_000 for i in range((len(v["segments"]) + 4) // 5)}
        for gc in q["goldChunkStarts"]:
            if gc not in chunk_starts:
                raise ValueError(f"{q['id']} invalid goldChunkStart {gc}")

    payload = {
        "version": "1.0",
        "videos": videos,
        "questions": questions,
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Wrote {out}: {len(videos)} videos ({[len(v['segments']) for v in videos]} mins), {len(questions)} questions "
          f"({sum(1 for q in questions if q['answerable'])} answerable, {sum(1 for q in questions if not q['answerable'])} unanswerable)")


if __name__ == "__main__":
    main()
