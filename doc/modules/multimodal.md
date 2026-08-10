# 多模态处理

日期：2026-07-28

本文档详解 DocFlow 的多模态处理链路，包括音频 ASR、图片 OCR/VL、视频理解（规划中）和媒体入库与 RAG。

---

## 一、多模态架构

```text
音频/图片/视频上传
  → 原始文件保存到 data/media/{media_id}/original{suffix}
  → MySQL（media_assets 审计记录）
  → ASR/OCR/VL adapter（Qwen 云端）
  → 抽取文本写入 media_extractions
  → 成功且文本非空的抽取 → ChromaDB documents collection
  → SAG 开启时发布同一 source_chunk_id 的媒体派生资源
  → RAG 检索按 modality 优先召回
```

---

## 二、媒体上传

### 2.1. POST /media/upload

```python
# 支持的媒体类型
AUDIO: .mp3, .wav, .m4a, .ogg
IMAGE: .jpg, .jpeg, .png, .webp
VIDEO: .mp4, .mov, .avi   # 视频 Worker 尚未完全实现
```

### 2.2. 存储路径

```text
data/media/{media_id}/
  ├── original.mp3           # 原始文件
  └── extractions/            # 抽取结果（文本/字幕等）
```

### 2.3. MySQL 审计

| 表 | 记录内容 |
|---|---|
| `media_assets` | media_id、file_type、file_size、modality、upload_time、tenant_id、user_id |
| `media_extractions` | extraction_id、media_id、extraction_type、text_content、model、confidence、status |

SAG 使用独立 `resource_id` 管理媒体删除/重建，同时保留 `doc_id/media_id/extraction_id`。API 返回 `sag_indexed`；required 模式下发布失败返回 503，不能把只写入 ChromaDB 误报为完整成功。

---

## 三、ASR 音频转写

### 3.1. Adapter

```python
# core/multimodal_extraction.py
async def asr_transcribe(audio_path: str) -> str:
    # 默认：阿里云百炼 Qwen ASR
    # 备选：本地 Whisper（如果配置）
```

### 3.2. 调用参数

- Provider：阿里云百炼（`DASHSCOPE_API_KEY`）
- 模型：Qwen-Audio（Paraformer）
- 支持格式：mp3、wav、m4a
- 返回：纯文本转写结果

### 3.3. 已验证能力

真实录音样例已验证：上传 → Qwen ASR → 媒体审计 → RAG 入库 → `/documents/chat` retrieval → sources 追溯（`source_type=media_extraction, modality=audio`）。

---

## 四、OCR 图片文字识别

### 4.1. Adapter

```python
async def ocr_extract(image_path: str) -> str:
    # 默认：阿里云百炼 Qwen OCR
    # 备选：本地 PaddleOCR（如果配置）
```

### 4.2. 调用参数

- Provider：阿里云百炼
- 模型：Qwen-VL-OCR
- 支持格式：jpg、png、webp

---

## 五、VL 图片理解

### 5.1. Adapter

```python
async def vl_caption(image_path: str, prompt: str = "") -> str:
    # 默认：阿里云百炼 Qwen-VL
```

### 5.2. 调用参数

- Provider：阿里云百炼
- 模型：Qwen-VL-Max
- 输出：图片描述/理解文本

---

## 六、ContentBlock 归一化

`core/multimodal_input.py` 将多模态输入统一为 `ContentBlock`：

```python
@dataclass
class ContentBlock:
    type: str        # text | image_url | input_audio | video
    text: str        # 文本内容
    source: str      # 来源标识（url / base64 / file_path）
    metadata: dict   # 额外元数据（media_id、extraction_id 等）
```

所有输入（文本、图片、音频、视频）在处理前归一化为 ContentBlock 列表。

---

## 七、媒体 RAG 入库

### 7.1. 入库条件

抽取结果满足以下条件时写入 ChromaDB：

1. `extraction_status = success`
2. `text_content` 非空
3. 非纯空白文本

### 7.2. 入库元数据

```python
chroma_metadata = {
    "source_type": "media_extraction",
    "media_id": media_id,
    "extraction_id": extraction_id,
    "modality": modality,        # audio / image / video
    "extraction_type": extraction_type,  # asr / ocr / vl_caption
    "doc_id": doc_id,            # 关联文档（如果有）
    "tenant_id": tenant_id,
    "user_id": user_id,
}
```

### 7.3. 检索优先级

音频/媒体类 query 优先召回 `modality=audio` 或 `source_type=media_extraction` 的结果，并去重重复媒体转写。

---

## 八、当前边界

| 方向 | 状态 |
|---|---|
| 音频 ASR | ✅ 已落地，Qwen 云端 |
| 图片 OCR | ✅ 已落地，Qwen 云端 |
| 图片 VL | ✅ 已落地，Qwen 云端 |
| 媒体 RAG 入库 | ✅ 已落地，source 可追溯 |
| 音频问答闭环 | ✅ 已验证 |
| 视频理解 | ❌ 未完全实现 |
| 媒体重建/管理 | ❌ 未完成 |
| 扫描/混合 PDF OCR | ✅ 工程已落地，逐页低文本检测；默认关闭等待 Release 门禁 |
| 拍照文档评测 | ✅ 已纳入 paired/public benchmark；真实 Release 尚未运行 |

---

## 九、关键环境变量

| 变量 | 默认值 | 说明 |
|---|---|---|
| `DASHSCOPE_API_KEY` | - | 阿里云百炼 API 密钥 |
| `ASR_PROVIDER` | qwen | ASR 提供商 |
| `OCR_PROVIDER` | qwen | OCR 提供商 |
| `VL_PROVIDER` | qwen | VL 提供商 |
| `MEDIA_MAX_SIZE_MB` | 100 | 媒体上传大小上限 |
| `PDF_OCR_INGEST_ENABLED` | 0 | 扫描/混合 PDF OCR 入库开关 |
| `PDF_OCR_MIN_TEXT_CHARS_PER_PAGE` | 40 | 逐页 OCR 触发阈值 |
| `PDF_OCR_DPI` | 200 | PDF 页面渲染分辨率 |

---

## 十、相关文档

| 文档 | 说明 |
|---|---|
| [MULTIMODAL_REACT_PLAN.md](../plans/MULTIMODAL_REACT_PLAN.md) | 多模态 ReAct 方案 |
| [document-pipeline.md](document-pipeline.md) | 文档处理链路 |
| [rag-retrieval.md](rag-retrieval.md) | RAG 检索体系 |
| [DOCUMENT_RAG_BENCHMARK_PLAN.md](../plans/DOCUMENT_RAG_BENCHMARK_PLAN.md) | 扫描 PDF/拍照文档评测执行 |
