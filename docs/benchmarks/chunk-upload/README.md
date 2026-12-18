# DOVideo-AI 分片上传与断点续传评测

2026-12-09，使用本机 Chromium、项目实际前端上传函数与 HTTP API、Redis、Redisson、MinIO 和 MySQL 8.0。单文件实传上限为 **2,050 MiB（2,149,580,800 字节，约 2 GiB）**。浏览器对每个文件并发上传最多三个 5 MiB 分片。

**分片传输中断的 67 个独立文件全部续传成功（67/67，100%）。** 每个文件均只补传缺片、完整下载校验一致，且 MySQL 和 MinIO 各保留一份最终结果。合并回执丢失是另一种故障，6/6 次浏览器重试都重新上传并生成了第二条媒体记录。

| 故障场景 | 样本 | 实际结果 |
|---|---:|---|
| 已有分片确认，刷新页面后重选 | 30 | 30/30 仅补缺片并通过完整性校验 |
| Chromium 断网，恢复网络后重选 | 30 | 30/30 仅补缺片并通过完整性校验 |
| 5 MiB 分片的请求体仅发送 1 MiB 就断开连接 | 6 | 6/6 半片未记为完成，随后成功续传 |
| 上限文件在第 205/410 片确认后刷新 | 1 | 1/1 成功，已确认的 1,025 MiB 没有重传 |
| 同一 uploadId，8 路并发合并 | 单实例 6 轮，双实例 6 轮 | 每轮 1 个 HTTP 200、7 个 HTTP 409。每轮生成 1 条媒体记录和 1 个最终对象，成功后重试返回原 mediaId |
| 服务端合并成功，客户端未收到成功回执，再刷新重选 | 6 | 每次两份文件均可下载且校验一致。6/6 次产生两个不同的 mediaId 和两个最终对象 |

常规 60 次续传累计复用了 280 个完整分片，相当于少重传 1,400 MiB。同一 uploadId 的合并重试由 Redis 完成映射返回既有媒体。浏览器丢失合并回执后，生产前端先查询上传进度。此时服务端已清理进度元数据，6 次查询均返回 400，前端据此新建 uploadId 并重传全部 6 片。对旧 uploadId 直接重试合并，6 次均返回原 mediaId。依据这一结果，简历里的幂等承诺可限定为“同一 uploadId 的合并重试”。

## 容量边界

上传一个可解码的 MP4，在 410 片中的前 205 片被服务端确认后刷新页面，重新选择同一磁盘文件。浏览器沿用原 uploadId，查询已传片号后发送剩余 205 片，省去 1,025 MiB 的重传。通过播放接口获得预签名地址，完整下载对象，实际字节数与 SHA-256 都和源文件一致。最终数据库保留一条媒体记录。

| 边界测试 | 实测结果 |
|---|---|
| 恰好 2,050 MiB | 前端放行，410 片经 HTTP 实际上传、合并和回读成功 |
| 文件比上限大 1 字节 | 前端文件大小校验拒绝 |
| 申请 411 片 | 后端初始化返回 HTTP 400 |
| 上传 5 MiB＋1 字节的单片 | 后端返回 HTTP 400 |

## 成功判定与样本

每次独立创建文件和上传会话。测试视频由 FFmpeg 生成，在 MP4 的 `free` box 内写入确定性伪随机数据，生成完整磁盘文件。同一文件不同偏移的字节不同，可以检查错序、缺片和重复拼接。恢复时实际刷新浏览器并重新选择原文件，保留该浏览器的 localStorage。服务端负责记录已上传的分片，文件内容不保存在 localStorage。

分片传输中断的成功判定同时要求：

- 刷新后读取到原 uploadId，进度接口返回的片号与 Redis 集合及断点一致。
- 恢复阶段只发送缺少的分片，已确认的片号没有被重传。
- 合并后通过播放接口完整下载，字节数、SHA-256 与源文件一致，数据库保存的 MD5 与源文件一致。
- 对原 uploadId 再次调用合并返回同一 mediaId，MySQL 只保存一条媒体记录，MinIO 保存一个对应的最终对象。

常规断点样本为 60 个约 35.75 或 50.75 MiB 的 MP4，均包含不足 5 MiB 的尾片。选取确认第 1 片、约半数分片、只剩最后 1 片三个断点。每个位置做 10 次刷新和 10 次断网。测试在浏览器发请求前控制分片顺序，保证断点可复现。断网组通过 Chromium 离线模式实际观察到分片请求的 `net::ERR_INTERNET_DISCONNECTED`，随后恢复网络并重载。另测 6 个分片请求体传到一半前断开的样本，在真实 HTTP 连接上发送 5 MiB 分片的前 1 MiB 后关闭连接，检查进度，再由浏览器补传完整分片。2,050 MiB 上限文件独立计 1 次。

合并并发测试中，每轮 8 个 HTTP 客户端经屏障同时提交同一 uploadId。单实例执行 6 轮，双实例另执行 6 轮，双实例每轮向两个 JVM 各发 4 个请求，共用同一 Redis、MinIO 和 MySQL。合并回执丢失另测 6 次，测试层在服务端真实返回成功后抑制回执，让前端执行失败恢复路径，然后重载、重选原文件。这些样本用于检查客户端和服务端重试是否得到相同媒体记录。

## 证据和复跑

[逐次结果](trials.csv) · [原始进度、调用及下载校验](trials.jsonl) · [MySQL、Redis、MinIO 对账](storage.json) · [各组汇总](summary.json) · [大小边界](boundary.json)

测试在上传会话有效期内进行。代码在成功上传分片后将进度有效期续至 24 小时，合并成功映射也设置 24 小时有效期。结果适用于这些人为控制的故障条件。实际调用的是 Vue 页面同一份 `uploadVideoInChunks`，由浏览器文件选择器传入文件。测试覆盖上传至存储及回读，视频分析链路独立于此测试。

回放工具位于 [scripts/upload-benchmark](../../../scripts/upload-benchmark)。依赖为 Java 21、Maven、项目的 Vite 依赖、Docker 和 Python 的 playwright、requests、redis、boto3、imageio-ffmpeg 模块，Chromium 由 Playwright 提供。使用仓库根目录作为工作目录，准备一个新的运行目录；下面以 `server/target/upload-replay` 为例。每次运行使用专用的本地数据库、缓存和对象存储。

```powershell
mvn -f server/pom.xml -s server/.mvn/central-settings.xml -DskipTests package
docker compose -p dvupload1209 -f scripts/upload-benchmark/compose.yaml up -d
```

在两个终端分别运行下列启动命令，使用指向 JDK 21 的 JAVA_HOME，并等待 18891、18893 的 `/health` 及 18892 的前端可访问。

```powershell
python scripts/upload-benchmark/services.py server/target/upload-replay
python scripts/upload-benchmark/services.py server/target/upload-replay --peer-only
```

在第三个终端运行回放与对账。

```powershell
python scripts/upload-benchmark/evaluate.py server/target/upload-replay/sample capacity resume partial lost_ack race race_dual
python scripts/upload-benchmark/report.py server/target/upload-replay/report server/target/upload-replay/sample/trials.jsonl --audit-live
```

复跑结束，在运行目录创建 `stop.flag` 可停掉两组服务。写报告前逐文件对账，MinIO 的临时分片在正常完成后均应被清理。正式回放前的联调修正了本地 Vite 启动顺序，以及校验程序请求 MinIO 预签名地址时多带应用认证头的问题。正式数据使用独立文件和会话重新采集。

