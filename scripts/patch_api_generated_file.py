"""Patch api/main.py to add _build_generated_file helper and wire into chat endpoints."""
from pathlib import Path

target = Path(__file__).resolve().parent.parent / "api" / "main.py"
content = target.read_text(encoding="utf-8")

# 1. Insert helper function after ChatRequest class, before ChatResponse
old1 = '    tenant_id:   str = "default"\n\n\nclass ChatResponse(BaseModel):'
new1 = '    tenant_id:   str = "default"\n\n\ndef _build_generated_file(traces):\n    """Build download info from export_document traces for frontend DownloadCard."""\n    from tools.export_engine import extract_generated_file\n    return extract_generated_file(traces)\n\n\nclass ChatResponse(BaseModel):'
if old1 not in content:
    print("ERROR: pattern 1 not found")
else:
    content = content.replace(old1, new1)
    print("Pattern 1 OK")

# 2. Add generated_file to /chat endpoint ChatResponse construction
old2 = "        reasoning_content=_collect_reasoning_content(\n            result,\n            react_result.traces if react_result else [],\n        ),\n    )"
new2 = "        reasoning_content=_collect_reasoning_content(\n            result,\n            react_result.traces if react_result else [],\n        ),\n        generated_file=_build_generated_file(\n            list(getattr(result, 'react_traces', None) or [])\n        ),\n    )"
if old2 not in content:
    print("ERROR: pattern 2 not found")
else:
    content = content.replace(old2, new2)
    print("Pattern 2 OK")

# 3. Add generated_file to /documents/chat response
old3 = '        "reasoning_content": _collect_reasoning_content(result, trace_list),'
new3 = '        "reasoning_content": _collect_reasoning_content(result, trace_list),\n        "generated_file": _build_generated_file(trace_list),'
if old3 not in content:
    print("ERROR: pattern 3 not found")
else:
    content = content.replace(old3, new3)
    print("Pattern 3 OK")

target.write_text(content, encoding="utf-8")
print("api/main.py patched successfully")
