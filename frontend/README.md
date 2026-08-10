# DocFlow Web 工作台

这是 DocFlow 的 React/Vite 单文档工作台 MVP，用于替代纯 Swagger 演示。

## 当前能力

- 上传 `.txt` / `.md` / `.json` / `.pdf` / `.docx` / `.pptx` 文档并轮询处理任务。
- 选择一个当前 `doc_id` 作为上下文。
- 上传图片、音频或视频并绑定当前文档。
- 调用 `/documents/chat` 进行文档问答。
- **多模型切换**：从 API 动态加载模型列表，支持自动模式（Auto）与手动指定模型，选择持久化到 localStorage。
- 在右侧证据面板展示真实 `sources` 和 `tool_traces`。

## 边界

- 当前支持 PDF、Word DOCX 和 PowerPoint PPTX 的基础文本抽取。
- 扫描版 PDF OCR、旧版 `.doc` / `.ppt` 和复杂版式还原尚未接入。
- 视频 worker 尚未启用，后端会返回稳定的 `unavailable` extraction。
- 工作台第一版是单文档上下文，不是完整文档库、多工作区或桌面应用。
- 证据面板只展示工具、参数摘要、状态、observation 和来源，不展示模型 thought。

## 本地运行

```bash
npm install
npm run dev
```

前后端分离运行时，在 `frontend/.env` 中设置：

```env
VITE_DOCFLOW_API_BASE_URL=http://localhost:8000
```

构建检查：

```bash
npm run build
```

## 测试

```bash
# 运行全部测试
npm test

# 监视模式（开发时）
npm run test:watch
```

测试覆盖：
- **ModelSelector 组件**（19 条）：渲染、面板展开/收起、模型选择、自动模式开关、空列表、特殊标签、速度标签
- **API 参数映射**（5 条）：`modelType` → `auto_mode`/`model` 映射正确性
- **localStorage 持久化**（6 条）：模型选择存储、恢复、连续切换
- **响应结构**（2 条）：`ModelsResponse` 类型校验
