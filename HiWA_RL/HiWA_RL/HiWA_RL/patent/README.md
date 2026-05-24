# 中国发明专利材料包

本目录面向代理人和课题组内部评审，目标是提高“低空动态风扰环境下无人机事件触发式风感知分层强化学习路径规划方法及系统”的发明专利申请质量。

> 保密提示：申请日前不要公开本文档、代码、实验数据、答辩材料或论文稿。

## 材料索引

| 文件 | 用途 |
|---|---|
| [00_fast_filing_package.md](00_fast_filing_package.md) | 中国发明专利快速递交总包，锁定递交路线、时间表和首版材料边界 |
| [01_technical_disclosure.md](01_technical_disclosure.md) | 技术交底书主体，包含技术问题、方案、流程、实施例和效果 |
| [02_claims_draft.md](02_claims_draft.md) | 给代理人的权利要求建议稿，不作为最终法律文本 |
| [03_prior_art_comparison.md](03_prior_art_comparison.md) | 现有技术对比和差异化定位 |
| [04_experiment_plan.md](04_experiment_plan.md) | 补强实验设计，用于增强创造性和实用性支撑 |
| [05_submission_checklist.md](05_submission_checklist.md) | 快速递交检查清单、材料清单和保密检查 |
| [06_agent_transmittal.md](06_agent_transmittal.md) | 给专利代理人的沟通函和技术抓手 |
| [07_version_freeze_record.md](07_version_freeze_record.md) | D0 材料冻结、公开状态和申请后动作记录 |
| [check_pre_submission.py](check_pre_submission.py) | 递交前一致性检查脚本 |
| [summarize_patent_results.py](summarize_patent_results.py) | 从现有 CSV 复算专利交底中的关键实验数字 |

快速递交前建议先复算实验摘要，再跑一致性检查：

```powershell
py patent\summarize_patent_results.py
py patent\check_pre_submission.py
```

脚本会输出到 `patent/generated/`，包括可直接粘贴进交底书的 Markdown 表格、CSV 指标表和递交前检查报告。

## 快速递交路线

- 首申路线：中国发明专利优先。
- 递交策略：不等待补强实验完成，先用现有交底书、权利要求建议、现有技术对比和可复算实验摘要锁定申请日。
- 公开控制：申请号取得前暂停论文投稿、代码公开、答辩公开材料、海报和线上报告。
- 代理人要求：独立权利要求必须体现“机体系风分量 + 事件触发重规划 + 分层闭环执行 + 无人机轨迹输出”。
- 法规来源：CNIPA《中华人民共和国专利法（2020年修正）》`https://www.cnipa.gov.cn/art/2020/11/23/art_97_155167.html`。

## 当前主案边界

- 写入主案：分层 RL、事件触发重规划、机体系风感知状态、下层风扰执行与避障、风场时间一致性评估。
- 不写入主案：废弃的 MOEA/NSGA-II/MOPSO 线、泛泛的“所有强化学习路径规划”、泛泛的“所有分层导航”。
- 主张方式：方法 + 系统 + 电子设备 + 存储介质。
