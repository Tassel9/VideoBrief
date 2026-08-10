"""文件操作工具集（DG Phase 0 / R-DG01）

提供 Agent 可调用的文件 CRUD 工具：
- write_document: 创建/覆写文档
- read_document: 读取文档内容
- edit_document: 精确文本替换
- list_documents: 按模式列出文件
- export_document: 导出为 docx

所有操作默认限定在 DOCFLOW_OUTPUT_DIR（默认 ./output/）内。
"""
from __future__ import annotations

import glob
import logging
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# 默认输出目录
DEFAULT_OUTPUT_DIR = "./output"


def _is_relative_to(child: Path, parent: Path) -> bool:
    """Return True when child is contained by parent after path resolution."""
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def _resolve_path(filename: str, output_dir: Optional[str] = None) -> Path:
    """解析文件路径，确保在输出目录内。

    Args:
        filename: 文件名或相对路径
        output_dir: 输出根目录（默认从环境变量 DOCFLOW_OUTPUT_DIR 读取）

    Returns:
        解析后的绝对路径

    Raises:
        ValueError: 路径越界（试图访问输出目录外的文件）
    """
    root = output_dir or os.getenv("DOCFLOW_OUTPUT_DIR", DEFAULT_OUTPUT_DIR)
    root_path = Path(root).resolve()
    target = (root_path / filename).resolve()

    # 安全检查：禁止路径穿越
    if not _is_relative_to(target, root_path):
        raise ValueError(f"路径越界: {filename}（禁止访问输出目录外的文件）")

    return target


async def write_document(
    path: str,
    content: str,
    output_dir: Optional[str] = None,
    *,
    mode: str = "auto",
) -> Dict[str, Any]:
    """写入文档内容。

    Args:
        path: 文件路径（相对于输出目录）
        content: 文档内容
        output_dir: 输出目录（可选）
        mode: "overwrite"（覆写）、"append"（追加）、"auto"（默认，文件存在则追加，不存在则创建）

    Returns:
        {"success": bool, "path": str, "size": int, "message": str}
    """
    try:
        target = _resolve_path(path, output_dir)
        target.parent.mkdir(parents=True, exist_ok=True)

        # 智能默认：文件已存在时自动追加，防止误覆盖已有内容
        if mode == "auto":
            mode = "append" if target.exists() else "overwrite"

        if mode == "append" and target.exists():
            existing = target.read_text(encoding="utf-8")
            content = existing + "\n\n" + content

        target.write_text(content, encoding="utf-8")
        size = target.stat().st_size
        logger.info(f"文档已写入: {target} ({size} bytes, mode={mode})")
        return {
            "success": True,
            "path": str(target),
            "size": size,
            "message": f"文档已保存: {path}",
        }
    except ValueError as e:
        return {"success": False, "path": path, "size": 0, "message": str(e)}
    except Exception as e:
        logger.error(f"写入文档失败: {e}")
        return {"success": False, "path": path, "size": 0, "message": f"写入失败: {e}"}


async def read_document(
    path: str,
    max_lines: Optional[int] = None,
    limit: Optional[int] = None,  # deprecated alias, use max_lines instead
    output_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """读取文档内容。

    Args:
        path: 文件路径（相对于输出目录）
        max_lines: 最多读取行数（推荐，替代旧名 limit）
        limit: 最多读取行数（已废弃，建议使用 max_lines）
        output_dir: 输出目录（可选）

    Returns:
        {"success": bool, "path": str, "content": str, "lines": int, "truncated": bool}
    """
    try:
        target = _resolve_path(path, output_dir)
        if not target.exists():
            return {"success": False, "path": str(target), "content": "", "lines": 0, "truncated": False, "message": f"文件不存在: {path}"}

        # 大文件保护：>100KB 自动截断
        max_bytes = int(os.getenv("DOCFLOW_MAX_READ_BYTES", "102400"))
        file_size = target.stat().st_size
        if file_size > max_bytes:
            content = target.read_text(encoding="utf-8")[:max_bytes]
            truncated = True
        else:
            content = target.read_text(encoding="utf-8")
            truncated = False

        effective_limit = max_lines if max_lines is not None else limit
        lines = content.split("\n")
        if effective_limit and effective_limit > 0:
            lines = lines[:effective_limit]
            content = "\n".join(lines)
            truncated = True if len(lines) >= effective_limit else truncated

        return {
            "success": True,
            "path": str(target),
            "content": content,
            "lines": len(lines),
            "truncated": truncated,
        }
    except ValueError as e:
        return {"success": False, "path": path, "content": "", "lines": 0, "truncated": False, "message": str(e)}
    except Exception as e:
        logger.error(f"读取文档失败: {e}")
        return {"success": False, "path": path, "content": "", "lines": 0, "truncated": False, "message": f"读取失败: {e}"}


async def edit_document(
    path: str,
    old_text: str,
    new_text: str,
    output_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """精确文本替换（单次替换，用于局部修订）。

    Args:
        path: 文件路径
        old_text: 要替换的原文本
        new_text: 替换后的文本
        output_dir: 输出目录

    Returns:
        {"success": bool, "path": str, "replaced": bool, "message": str}
    """
    try:
        target = _resolve_path(path, output_dir)
        if not target.exists():
            return {"success": False, "path": str(target), "replaced": False, "message": f"文件不存在: {path}"}

        content = target.read_text(encoding="utf-8")
        if old_text not in content:
            return {"success": True, "path": str(target), "replaced": False, "message": "未找到匹配文本，未做修改"}

        new_content = content.replace(old_text, new_text, 1)
        target.write_text(new_content, encoding="utf-8")
        return {"success": True, "path": str(target), "replaced": True, "message": "文档已修订"}
    except ValueError as e:
        return {"success": False, "path": path, "replaced": False, "message": str(e)}
    except Exception as e:
        logger.error(f"编辑文档失败: {e}")
        return {"success": False, "path": path, "replaced": False, "message": f"编辑失败: {e}"}


async def list_documents(
    pattern: str = "*",
    doc_type: Optional[str] = None,
    output_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """列出输出目录中的文档。

    Args:
        pattern: glob 匹配模式（如 "*.md"）
        doc_type: 文档类型过滤（如 "md", "docx", "txt"）
        output_dir: 输出目录

    Returns:
        {"success": bool, "files": [{"name": str, "path": str, "size": int, "modified": str}]}
    """
    try:
        root = output_dir or os.getenv("DOCFLOW_OUTPUT_DIR", DEFAULT_OUTPUT_DIR)
        root_path = Path(root).resolve()

        if not root_path.exists():
            return {"success": True, "files": [], "message": "输出目录为空"}

        files = []
        for f in sorted(root_path.rglob(pattern)):
            if not f.is_file():
                continue
            if doc_type and f.suffix.lstrip(".") != doc_type.lstrip("."):
                continue
            stat = f.stat()
            files.append({
                "name": f.name,
                "path": str(f.relative_to(root_path)),
                "size": stat.st_size,
                "modified": str(stat.st_mtime),
            })

        return {"success": True, "files": files, "count": len(files)}
    except Exception as e:
        logger.error(f"列出文档失败: {e}")
        return {"success": False, "files": [], "message": f"列出失败: {e}"}


async def export_document(
    path: str,
    fmt: str = "docx",
    output_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """导出文档为指定格式（v1 仅支持 docx）。

    Args:
        path: 源文件路径（.md 或 .txt）
        fmt: 目标格式（docx|pdf|html|md|txt，默认 docx）
        output_dir: 输出目录

    Returns:
        {"success": bool, "path": str, "format": str, "size": int, "mime_type": str, "message": str}
    """
    from tools.export_engine import get_export_engine, SUPPORTED_FORMATS

    fmt = str(fmt or "docx").lower()
    if fmt not in SUPPORTED_FORMATS:
        available = ", ".join(SUPPORTED_FORMATS)
        return {"success": False, "path": path, "format": fmt,
                "message": f"不支持的格式: {fmt}。可用: {available}"}

    try:
        target = _resolve_path(path, output_dir)
        if not target.exists():
            return {"success": False, "path": str(target), "format": fmt,
                    "message": f"源文件不存在: {path}"}

        content = target.read_text(encoding="utf-8")
        engine = get_export_engine()
        output_path = target.with_suffix(f".{fmt}")
        result = engine.export(
            content=content, fmt=fmt, title=target.stem, output_path=output_path,
        )
        result["message"] = f"已导出: {Path(result['path']).name}"
        result["source_path"] = str(target)
        result["source_size"] = target.stat().st_size
        return result
    except ValueError as e:
        return {"success": False, "path": path, "format": fmt, "message": str(e)}
    except Exception as e:
        logger.error(f"导出文档失败: {e}")
        return {"success": False, "path": path, "format": fmt, "message": f"导出失败: {e}"}
