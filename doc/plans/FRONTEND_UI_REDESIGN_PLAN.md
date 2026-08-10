# DocFlow 前端 UI 改进 — 实施方案

日期：2026-06-10（2026-06-10 更新：全部实施完成，含6轮迭代）

> 文档定位：前端界面改良的技术实施方案、组件拆分、改动清单和测试策略。
> 何时阅读：查阅技术方案细节、改动文件和实施步骤时阅读。
> 不负责：不展开需求背景和验收标准；需求定义看 `FRONTEND_UI_REDESIGN_REQUIREMENT.md`。
> **实施状态**：✅ Phase 1-4 + 迭代优化全部完成，前端 TypeScript 编译通过，后端 395 测试 PASS。
>
> **新增组件**：DepthSelector, ModelSelector, PermissionSelector, ConfigPanel (含 PromptItem CRUD), ConversationList
> **删除内容**：EvidencePanel, SourceBlock, TraceBlock, TraceStatus, FieldGrid, EmptyPanelText, StatusBadge, statusClass, 侧边栏当前文档区块, Metrics 链接
> **提交记录**：0fc6cf2 → fd46ddd → 7ebfc06 → e2eb385 → 6f9adea → 80c80ea → 0c4be5e（7 commits）

---

## 1. 实施总览

```
Phase 1（P0）: R-FE02 移除证据面板 + R-FE01 回答深度弹出式切换
Phase 2（P0）: R-FE04 权限和模型类型切换 + API 对接
Phase 3（P0）: R-FE03 左侧边栏重新设计（对话历史 + 配置面板）
Phase 4（P1）: R-FE05 整体视觉一致性优化 + 收尾打磨
```

### 1.1 状态口径

| 状态 | 含义 |
|---|---|
| 🔴 未开始 | 尚未实施 |
| 🟡 进行中 | 代码编写中 |
| 🟢 已完成 | 代码+测试+文档到位，通过验收 |
| ⚪ 阻塞 | 依赖未满足 |
| ⏸️ 暂缓 | 主动推迟 |

---

## 2. 组件拆分方案

### 2.1 现状

当前所有 UI 逻辑集中在 `frontend/src/App.tsx`（~1000 行），包含：
- 布局结构（三栏 grid）
- 左侧边栏（文档列表、上传列表、Skills、监控）
- 中间主区（消息列表、输入框、发送逻辑）
- 右侧证据面板（EvidencePanel、SourceBlock、TraceBlock）
- 多个小工具组件（PanelTitle、EmptyWorkspace、UploadRow、AttachmentPill 等）

### 2.2 目标组件树

```
App.tsx                         # 顶层布局 + 状态管理
├── components/
│   ├── ErrorBoundary.tsx       # 已有，保持不变
│   ├── Layout.tsx              # 新增：两栏布局容器
│   ├── sidebar/
│   │   ├── Sidebar.tsx         # 新增：左侧边栏容器（上/下分区）
│   │   ├── ConfigPanel.tsx     # 新增：上半部分 — Prompt/Skill/MCP 配置
│   │   ├── PromptTemplates.tsx # 新增：Prompt 模板列表
│   │   ├── SkillPanel.tsx      # 新增：Skill 管理面板
│   │   ├── McpPanel.tsx        # 新增：MCP 连接器面板
│   │   └── ConversationList.tsx# 新增：下半部分 — 对话历史列表
│   ├── chat/
│   │   ├── ChatArea.tsx        # 新增：消息列表 + 空状态
│   │   ├── MessageBubble.tsx   # 新增：单条消息气泡（用户/AI）
│   │   ├── SendingIndicator.tsx# 新增：发送中加载动画
│   │   └── Composer.tsx        # 新增：输入区域（文本+工具栏）
│   ├── controls/
│   │   ├── DepthSelector.tsx   # 新增：回答深度弹出式选择器
│   │   ├── ModelSelector.tsx   # 新增：模型类型切换
│   │   ├── PermissionSelector.tsx # 新增：权限级别切换
│   │   └── UploadMenu.tsx      # 重构：上传菜单（从 App.tsx 抽出）
│   └── shared/
│       ├── PanelTitle.tsx      # 重构：从 App.tsx 抽出
│       ├── StatusBadge.tsx     # 重构：状态标签
│       ├── StatusDot.tsx       # 重构：状态圆点
│       ├── FieldGrid.tsx       # 重构：键值对网格
│       ├── UploadRow.tsx       # 重构：上传记录行
│       ├── AttachmentPill.tsx  # 重构：附件标签
│       └── UploadFileIcon.tsx  # 重构：文件类型图标
```

### 2.3 文件改动清单

| 文件 | 操作 | 说明 |
|---|---|---|
| `frontend/src/App.tsx` | 大幅精简 | 仅保留顶层状态管理和布局组合 |
| `frontend/src/components/Layout.tsx` | 新增 | 两栏布局容器 |
| `frontend/src/components/sidebar/Sidebar.tsx` | 新增 | 左侧边栏容器 |
| `frontend/src/components/sidebar/ConfigPanel.tsx` | 新增 | Prompt/Skill/MCP 配置面板 |
| `frontend/src/components/sidebar/PromptTemplates.tsx` | 新增 | Prompt 模板管理 |
| `frontend/src/components/sidebar/SkillPanel.tsx` | 新增 | Skill 管理 |
| `frontend/src/components/sidebar/McpPanel.tsx` | 新增 | MCP 连接器管理 |
| `frontend/src/components/sidebar/ConversationList.tsx` | 新增 | 对话历史列表 |
| `frontend/src/components/chat/ChatArea.tsx` | 新增 | 消息展示区域 |
| `frontend/src/components/chat/MessageBubble.tsx` | 新增 | 消息气泡组件 |
| `frontend/src/components/chat/SendingIndicator.tsx` | 新增 | 发送中指示器 |
| `frontend/src/components/chat/Composer.tsx` | 新增 | 输入框 + 工具栏 |
| `frontend/src/components/controls/DepthSelector.tsx` | 新增 | 深度选择器 |
| `frontend/src/components/controls/ModelSelector.tsx` | 新增 | 模型选择器 |
| `frontend/src/components/controls/PermissionSelector.tsx` | 新增 | 权限选择器 |
| `frontend/src/components/controls/UploadMenu.tsx` | 新增 | 上传菜单 |
| `frontend/src/components/shared/PanelTitle.tsx` | 重构 | 面板标题 |
| `frontend/src/components/shared/StatusBadge.tsx` | 重构 | 状态标签 |
| `frontend/src/components/shared/StatusDot.tsx` | 重构 | 状态圆点 |
| `frontend/src/components/shared/FieldGrid.tsx` | 重构 | 键值对网格 |
| `frontend/src/components/shared/UploadRow.tsx` | 重构 | 上传记录行 |
| `frontend/src/components/shared/AttachmentPill.tsx` | 重构 | 附件标签 |
| `frontend/src/components/shared/UploadFileIcon.tsx` | 重构 | 文件类型图标 |
| `frontend/src/api/docflow.ts` | 修改 | 新增对话历史 API、权限/模型参数 |
| `frontend/src/App.css` | 修改 | 清理 EvidencePanel 相关样式 |
| `frontend/src/index.css` | 微调 | 确保全局样式适配两栏布局 |

---

## 3. Phase 1（P0）：移除证据面板 + 深度选择器

### 3.1 R-FE02：移除证据面板

**技术方案**：

```
删除内容：
1. App.tsx 中 <EvidencePanel> 组件引用和渲染
2. EvidencePanel 函数组件定义（~70 行）
3. SourceBlock 函数组件定义（~20 行）
4. TraceBlock 函数组件定义（~30 行）
5. TraceStatus 函数组件定义
6. FieldGrid 函数组件（保留，移到 shared/）

布局变化：
- grid-cols-[280px_minmax(0,1fr)_380px] → grid-cols-[280px_minmax(0,1fr)]
- 主内容区自然扩展 380px
```

**改动步骤**：
1. 将 `FieldGrid` 组件移到 `frontend/src/components/shared/FieldGrid.tsx`
2. 删除 `EvidencePanel`、`SourceBlock`、`TraceBlock` 相关代码
3. 修改 `App.tsx` 中 grid 布局类名
4. 清理 `activeEvidenceCount` 相关逻辑

### 3.2 R-FE01：回答深度弹出式切换

**技术方案**：

创建 `DepthSelector` 组件：

```tsx
// components/controls/DepthSelector.tsx
// 触发器：紧凑按钮，显示当前深度标签 + 下拉箭头
// 弹出层：Popover 展示三个选项（简短/标准/详细）
// 行为：点击选项 → 更新 answerMode → 关闭弹出层
// 键盘：↑↓ 导航 + Enter 确认 + Escape 关闭
```

**组件接口**：
```ts
interface DepthSelectorProps {
  value: 'brief' | 'standard' | 'detailed'
  onChange: (mode: 'brief' | 'standard' | 'detailed') => void
  disabled?: boolean
}
```

**交互细节**：
- 默认状态：`[📊 标准 ▾]` 紧凑按钮
- 点击展开：弹出层显示三个选项，每个带标签和简短描述
- 当前选中项：高亮背景 + ✓ 图标
- 点击选项或点击外部：关闭弹出层
- `disabled` 时按钮灰显，不可点击

**深度选项定义**：
```ts
const DEPTH_OPTIONS = [
  { value: 'brief', label: '简短', description: '简洁回答，约 200 字' },
  { value: 'standard', label: '标准', description: '均衡回答，约 500 字' },
  { value: 'detailed', label: '详细', description: '深度回答，约 1000 字' },
] as const
```

---

## 4. Phase 2（P0）：权限和模型类型切换

### 4.1 R-FE04：权限切换 + 模型类型切换

**技术方案**：

在 `Composer` 组件的底部工具栏中增加两个切换控件。

```
┌─────────────────────────────────────────────────┐
│  [📊 标准 ▾]  [🔒 默认权限 ▾]  [🤖 Craft ▾]  │  [+]  [→] │
└─────────────────────────────────────────────────┘
```

#### ModelSelector 组件

```tsx
// components/controls/ModelSelector.tsx
interface ModelSelectorProps {
  value: 'craft' | 'auto'
  onChange: (mode: 'craft' | 'auto') => void
  disabled?: boolean
}

const MODEL_OPTIONS = [
  { value: 'craft', label: 'Craft', description: '深度推理，更高质量' },
  { value: 'auto', label: 'Auto', description: '自动选择最优策略' },
] as const
```

#### PermissionSelector 组件

```tsx
// components/controls/PermissionSelector.tsx
interface PermissionSelectorProps {
  value: PermissionLevel
  onChange: (level: PermissionLevel) => void
  disabled?: boolean
}

type PermissionLevel = 'default' | 'admin' | 'readonly'

const PERMISSION_OPTIONS = [
  { value: 'default', label: '默认权限', description: '标准 Agent 操作范围' },
  { value: 'admin', label: '管理员', description: '允许所有操作' },
  { value: 'readonly', label: '只读', description: '仅允许读取操作' },
] as const
```

#### API 对接

在 `chatWithDocument` 请求体中增加两个字段：

```ts
// api/docflow.ts — ChatRequest 接口扩展
interface ChatRequest {
  question: string
  doc_id?: string
  media_ids?: string[]
  conversation_id?: string
  answer_mode: 'brief' | 'standard' | 'detailed'
  model_type: 'craft' | 'auto'       // 新增
  permission_level: PermissionLevel   // 新增
}
```

---

## 5. Phase 3（P0）：左侧边栏重新设计

### 5.1 R-FE03：配置面板 + 对话历史

**技术方案**：

```
Sidebar（280px，flex-col）
├── 品牌区（固定顶部）
│   └── DocFlow Logo + 名称
├── 新建任务按钮（固定）
├── 配置区（上半，可滚动，可折叠）
│   ├── ConfigPanel
│   │   ├── [可折叠] Prompt 模板
│   │   │   └── PromptTemplates — 预设 + 自定义模板列表
│   │   ├── [可折叠] Skill
│   │   │   └── SkillPanel — Skill 开关列表
│   │   └── [可折叠] MCP 连接器
│   │       └── McpPanel — 连接状态 + 管理入口
└── 对话历史区（下半，flex-1，可滚动）
    └── ConversationList
        └── 对话项列表（时间倒序）
```

#### ConfigPanel 组件细节

三个折叠面板，默认全部展开，点击标题折叠/展开。

```
┌─ Prompt 模板 ────────────────────── ▾ ┐
│  📄 文档总结                          │
│  📄 风险审查                          │
│  📄 会议纪要                          │
│  📄 + 自定义模板                      │
└──────────────────────────────────────┘
┌─ Skill ─────────────────────────── ▾ ┐
│  ☑ 文档总结              [开关]      │
│  ☑ 风险审查              [开关]      │
│  ☐ 关键词抽取            [开关]      │
└──────────────────────────────────────┘
┌─ MCP 连接器 ────────────────────── ▾ ┐
│  🟢 文件系统                          │
│  🔴 数据库                            │
│  ⚪ 未配置                            │
└──────────────────────────────────────┘
```

#### ConversationList 组件细节

```
┌─ 对话历史 ──────────────────────── [+] ┐
│  📝 接口文档风险审查      10:30       │  ← 当前活跃，高亮
│  📝 会议纪要整理          昨天        │
│  📝 专利文档纠错          6月8日      │
│  📝 多模态分析测试        6月7日      │
└──────────────────────────────────────┘
```

**对话数据模型**：
```ts
interface Conversation {
  id: string
  title: string           // 对话标题（取第一轮用户消息摘要）
  createdAt: string       // ISO 日期
  updatedAt: string       // ISO 日期
  messageCount: number    // 消息数量
  modelType: string       // 使用的模型类型
}
```

**数据持久化方案（Phase 3 采用前端优先）**：
- 对话列表数据存储在 `localStorage` 中
- 对话消息数据同步存储（或后续接入后端 API）
- 后续可平滑迁移到后端 API

---

## 6. Phase 4（P1）：视觉一致性优化

### 6.1 R-FE05：整体视觉打磨

| 检查项 | 说明 |
|---|---|
| Tailwind CSS 一致性 | 所有新组件使用 Tailwind 类名，不引入 CSS Module 或 styled-components |
| Lucide Icons | 所有图标来自 `lucide-react`，不使用 emoji 作为图标 |
| 颜色体系 | zinc 灰阶 + 品牌色保持一致 |
| 圆角一致性 | 按钮 `rounded-md`，卡片 `rounded-md`，输入框 `rounded-2xl` |
| 间距体系 | 使用 Tailwind spacing scale（p-2/3/4/5） |
| 过渡动画 | hover/active/focus 状态均有 `transition` |
| 暗色模式 | 使用 Tailwind `dark:` 前缀（当前可能未启用以 `prefers-color-scheme`） |
| 响应式 | 小屏 `lg:` 断点以下保持可用 |

---

## 7. 状态管理方案

### 7.1 状态集中位置

Phase 1-4 的改动保持状态集中在 `App.tsx` 顶层，通过 props 向下传递。不引入全局状态管理库（Redux / Zustand），原因：
- 当前组件树深度不超过 3 层
- 状态依赖关系简单
- 避免过度工程化

### 7.2 新增状态

```ts
// App.tsx 新增 state
const [modelType, setModelType] = useState<'craft' | 'auto'>('auto')
const [permissionLevel, setPermissionLevel] = useState<PermissionLevel>('default')
const [conversations, setConversations] = useState<Conversation[]>([])
const [currentConversationId, setCurrentConversationId] = useState<string | undefined>()

// 对话历史本地持久化
useEffect(() => {
  // 从 localStorage 加载对话列表
}, [])
useEffect(() => {
  // 对话列表变更时写入 localStorage
}, [conversations])
```

---

## 8. 测试策略

### 8.1 手动验收测试

| 测试场景 | 验证点 |
|---|---|
| 证据面板移除 | 确认右侧无 380px 面板，主内容区充满剩余宽度 |
| 深度选择器 | 点击展开/关闭/选择/键盘操作 |
| 模型选择器 | 切换 Craft/Auto，确认请求携带正确参数 |
| 权限选择器 | 切换权限级别，确认请求携带正确参数 |
| 对话历史 | 新建对话 → 发送消息 → 列表中出现新对话 → 可切换 → 可删除 |
| 配置面板 | Prompt/Skill/MCP 面板可折叠展开 |
| 响应式 | 缩小窗口宽度，确认布局不错乱 |

### 8.2 回归检查

- [ ] 文档上传功能正常
- [ ] 媒体上传功能正常
- [ ] 拖拽上传功能正常
- [ ] 消息发送和流式响应正常
- [ ] Markdown 渲染正常
- [ ] 错误处理（网络断开、API 报错等）正常
- [ ] 通知消息（notice）正常显示
- [ ] Metrics 链接正常

---

## 9. 风险与依赖

| 风险 | 等级 | 缓解措施 |
|---|---|---|
| App.tsx 拆分为多文件后 import 路径错误 | 低 | 逐文件迁移，每步验证 `npm run build` |
| 对话历史 API 后端正开发中 | 中 | Phase 3 先用 localStorage，预留 API 接口 |
| 权限切换后端未就绪 | 低 | 前端参数已发送，后端忽略时不影响已有功能 |
| 组件拆分后状态传递复杂 | 低 | 严格控制 props 传递，不引入 context |

---

## 10. 执行顺序

```
Day 1: Phase 1 — 证据面板移除 + 深度选择器
       ├── 将 FieldGrid 抽到 shared/
       ├── 删除 EvidencePanel 及相关代码
       ├── 创建 DepthSelector 组件
       ├── 修改 Composer 集成 DepthSelector
       └── 验证：npm run build + 手动测试

Day 2: Phase 2 — 权限 + 模型切换
       ├── 创建 ModelSelector / PermissionSelector
       ├── 修改 Composer 工具栏集成两个选择器
       ├── 修改 API 层增加 model_type / permission_level 参数
       └── 验证：npm run build + 手动测试

Day 3-4: Phase 3 — 左侧边栏重新设计
       ├── 创建 Sidebar / ConfigPanel / ConversationList
       ├── 抽离子组件（PromptTemplates / SkillPanel / McpPanel）
       ├── 实现对话历史 localStorage 持久化
       ├── 重构 App.tsx 状态管理
       └── 验证：npm run build + 手动测试

Day 5: Phase 4 — 视觉打磨
       ├── 检查所有组件 Tailwind 一致性
       ├── 检查图标统一性
       ├── 响应式测试
       └── 验收文档更新
```
