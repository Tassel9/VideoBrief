"""
单元测试：SessionLog 短期记忆 SQLite 持久化（Phase D）
"""
import os
import tempfile
import pytest
import asyncio


@pytest.fixture
def temp_db():
    """创建临时 SQLite 数据库文件。"""
    fd, path = tempfile.mkstemp(suffix=".sqlite3")
    os.close(fd)
    yield path
    try:
        os.unlink(path)
    except OSError:
        pass


class TestSessionLog:
    """SessionLog 基本 CRUD 测试。"""

    def test_insert_and_retrieve(self, temp_db):
        """写入消息 → 按 user/conv 查询 → 断言一致。"""
        from memory.session_log import SessionLog

        log = SessionLog(db_path=temp_db)
        asyncio.run(log.insert_message("u1", "c1", "user", "hello", 0))
        asyncio.run(log.insert_message("u1", "c1", "assistant", "hi", 1))

        rows = asyncio.run(log.get_messages("u1", "c1"))
        assert len(rows) == 2
        assert rows[0]["content"] == "hello"
        assert rows[1]["content"] == "hi"

    def test_message_index_ordering(self, temp_db):
        """多条消息按 message_index 升序返回。"""
        from memory.session_log import SessionLog

        log = SessionLog(db_path=temp_db)
        asyncio.run(log.insert_message("u1", "c1", "user", "third", 2))
        asyncio.run(log.insert_message("u1", "c1", "user", "first", 0))
        asyncio.run(log.insert_message("u1", "c1", "user", "second", 1))

        rows = asyncio.run(log.get_messages("u1", "c1"))
        assert [r["content"] for r in rows] == ["first", "second", "third"]

    def test_unique_constraint(self, temp_db):
        """相同 (user_id, conv_id, message_index) 幂等写入。"""
        from memory.session_log import SessionLog

        log = SessionLog(db_path=temp_db)
        asyncio.run(log.insert_message("u1", "c1", "user", "original", 0))
        asyncio.run(log.insert_message("u1", "c1", "user", "duplicate", 0))

        rows = asyncio.run(log.get_messages("u1", "c1"))
        assert len(rows) == 1
        assert rows[0]["content"] == "original"

    def test_get_message_range(self, temp_db):
        """按区间查询，边界测试。"""
        from memory.session_log import SessionLog

        log = SessionLog(db_path=temp_db)
        for i in range(10):
            asyncio.run(log.insert_message("u1", "c1", "user", f"msg{i}", i))

        rows = asyncio.run(log.get_message_range("u1", "c1", 3, 6))
        assert len(rows) == 4
        assert [r["content"] for r in rows] == ["msg3", "msg4", "msg5", "msg6"]

    def test_get_message_count(self, temp_db):
        """获取会话消息总数。"""
        from memory.session_log import SessionLog

        log = SessionLog(db_path=temp_db)
        for i in range(5):
            asyncio.run(log.insert_message("u1", "c1", "user", f"msg{i}", i))

        count = asyncio.run(log.get_message_count("u1", "c1"))
        assert count == 5

    def test_mark_archived(self, temp_db):
        """标记已归档。"""
        from memory.session_log import SessionLog

        log = SessionLog(db_path=temp_db)
        asyncio.run(log.insert_message("u1", "c1", "user", "hello", 0))
        asyncio.run(log.mark_archived("u1", "c1", 0))

        rows = asyncio.run(log.get_messages("u1", "c1"))
        assert rows[0]["archived_status"] == "ARCHIVED"

    def test_user_isolation(self, temp_db):
        """不同 user_id 的消息不混淆。"""
        from memory.session_log import SessionLog

        log = SessionLog(db_path=temp_db)
        asyncio.run(log.insert_message("u1", "c1", "user", "u1-msg", 0))
        asyncio.run(log.insert_message("u2", "c1", "user", "u2-msg", 0))

        rows_u1 = asyncio.run(log.get_messages("u1", "c1"))
        rows_u2 = asyncio.run(log.get_messages("u2", "c1"))
        assert len(rows_u1) == 1 and rows_u1[0]["content"] == "u1-msg"
        assert len(rows_u2) == 1 and rows_u2[0]["content"] == "u2-msg"
