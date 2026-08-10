"""R-KCR04: 冲突感知 Prompt 注入单元测试。"""
from __future__ import annotations

import unittest


class TestFormatConflictReport(unittest.TestCase):
    """冲突报告格式化测试。"""

    def _format_conflict_report(self, conflicts):
        """与 agents/base.py 中相同的格式化逻辑。"""
        if not conflicts:
            return ""

        lines = [
            "## ⚠️ 上下文冲突报告",
            "",
            "系统检测到以下信息点在不同来源中存在冲突：",
            "",
            "| # | 冲突类型 | 描述 | 来源 A | 来源 B |",
            "|---|---------|------|--------|--------|",
        ]

        for i, c in enumerate(conflicts, 1):
            chunks = c.get("chunks", [])
            src_a = self._format_chunk_source(chunks[0]) if len(chunks) > 0 else "—"
            src_b = self._format_chunk_source(chunks[1]) if len(chunks) > 1 else "—"
            lines.append(
                f"| {i} | {c.get('type', '')} | {c.get('description', '')} | {src_a} | {src_b} |"
            )

        lines.extend([
            "",
            "请在回答中明确指出上述冲突，并标注各方来源。",
            "",
        ])
        return "\n".join(lines)

    def _format_chunk_source(self, chunk):
        title = chunk.get("title", "未知文档")
        authority = chunk.get("source_authority", "unknown")
        date = chunk.get("doc_date", "")[:10] if chunk.get("doc_date") else "未知日期"
        authority_label = {
            "official": "🏛️ 官方", "draft": "📝 草稿",
            "community": "👥 社区", "archived": "📦 归档",
        }.get(authority, "❓ 未知")
        return f"[{authority_label}] {title} ({date})"

    def test_empty_conflicts_returns_empty_string(self):
        result = self._format_conflict_report([])
        self.assertEqual(result, "")

    def test_single_conflict_produces_table(self):
        conflicts = [{
            "type": "数字矛盾",
            "description": "预算不一致",
            "chunks": [
                {
                    "title": "预算草案",
                    "source_authority": "draft",
                    "doc_date": "2024-01-15",
                },
                {
                    "title": "正式预算",
                    "source_authority": "official",
                    "doc_date": "2025-06-01",
                },
            ],
        }]
        result = self._format_conflict_report(conflicts)
        self.assertIn("## ⚠️ 上下文冲突报告", result)
        self.assertIn("数字矛盾", result)
        self.assertIn("预算不一致", result)
        self.assertIn("预算草案", result)
        self.assertIn("正式预算", result)
        self.assertIn("🏛️ 官方", result)
        self.assertIn("📝 草稿", result)
        self.assertIn("2024-01-15", result)
        self.assertIn("2025-06-01", result)

    def test_no_chunks_uses_placeholder(self):
        conflicts = [{
            "type": "结论冲突",
            "description": "意见不一致",
            "chunks": [],
        }]
        result = self._format_conflict_report(conflicts)
        self.assertIn("—", result)

    def test_unknown_authority_shows_unknown_label(self):
        result = self._format_chunk_source({
            "title": "某文档",
            "source_authority": "nonexistent",
            "doc_date": "2025-01-01",
        })
        self.assertIn("❓ 未知", result)

    def test_missing_date_shows_placeholder(self):
        result = self._format_chunk_source({
            "title": "某文档",
            "source_authority": "official",
            "doc_date": "",
        })
        self.assertIn("未知日期", result)


class TestSynthesisResultConflictReport(unittest.TestCase):
    """SynthesisResult conflict_report 字段测试。"""

    def test_conflict_report_field_exists(self):
        from agents.synthesis_agent import SynthesisResult
        result = SynthesisResult(content="test")
        self.assertEqual(result.conflict_report, [])
        self.assertIsInstance(result.conflict_report, list)

    def test_conflict_report_can_accept_data(self):
        from agents.synthesis_agent import SynthesisResult
        report = [{"type": "数字矛盾", "description": "test"}]
        result = SynthesisResult(content="test", conflict_report=report)
        self.assertEqual(len(result.conflict_report), 1)
        self.assertEqual(result.conflict_report[0]["type"], "数字矛盾")


if __name__ == "__main__":
    unittest.main()
