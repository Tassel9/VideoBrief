# Archive — 已归档的旧版上下文压缩模块

> 归档日期：2026-06-26
> 原因：简化上下文压缩管线，从 5 层管线 + 自适应学习 替换为 经典三层记忆模型

## 归档文件

| 原路径 | 归档路径 | 说明 |
|--------|---------|------|
| `agents/context_compactor.py` | `archive/agents_context_compactor.py` | 旧版 5 层压缩管线（L1-L4 + Headroom） |
| `core/compaction_learner.py` | `archive/core_compaction_learner.py` | 自适应压缩参数学习器 |

## 为什么替换

原 ContextCompactor 的 5 层管线过度工程化：
- L1 裁剪 + L2 微压缩 + L2.5 Headroom + L3 预算驱逐 + L4 摘要
- CompactionLearner 三阶段自适应学习
- Headroom 外部服务依赖
- 20+ 环境变量开关

新 ContextBuilder 简化为经典三层记忆模型：
- 滑动窗口（保留最近 N 轮原文）
- LLM 摘要（Token 超阈值时压缩远期消息）
- 工具结果引用化（长输出截断为引用标识）

详见 `agents/context_builder.py` 模块文档。

## 恢复方式

如需恢复旧版压缩管线：
1. 将 `agents/context_builder.py` 重命名为 `agents/context_builder_new.py`
2. 将 `archive/agents_context_compactor.py` 复制回 `agents/context_compactor.py`
3. 将 `archive/core_compaction_learner.py` 复制回 `core/compaction_learner.py`
4. 将 `agents/base.py` 中的 `context_builder` 引用改回 `context_compactor`
