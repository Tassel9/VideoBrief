"""Surgical fix for broken f-strings in api/main.py.

The patch script wrote literal newlines into f-strings that should have \n escapes.
This script fixes those specific lines.
"""
from pathlib import Path

TARGET = Path(__file__).resolve().parent.parent / "api" / "main.py"

lines = TARGET.read_text("utf-8").split("\n")

# Fix 1: _build_skill_md - lines around 1643
# The broken form is 4 lines: return f"---  \n  {yaml_str}---  \n  \n  {body}"
# The correct form is 1 line with \n escapes.
for idx, line in enumerate(lines):
    if line.strip().startswith('return f"---') and idx + 3 < len(lines):
        next1 = lines[idx + 1].strip()
        next2 = lines[idx + 2].strip()
        next3 = lines[idx + 3].strip()
        if "{yaml_str}" in next1 and "{body}" in next3:
            # Found the broken block
            lines[idx] = '    return f"---\\n{yaml_str}---\\n\\n{body}"'
            lines[idx + 1] = ""
            lines[idx + 2] = ""
            lines[idx + 3] = ""
            print(f"Fixed _build_skill_md at line {idx + 1}")
            break
else:
    print("WARNING: _build_skill_md broken pattern not found")

# Fix 2: _default_skill_body - f-string with triple quotes
# The broken form spreads the f"""...""" across multiple lines
for idx, line in enumerate(lines):
    if 'def _default_skill_body' in line:
        # Find the return statement in the next ~20 lines
        for j in range(idx + 1, min(idx + 25, len(lines))):
            if 'return f"""' in lines[j]:
                # Find closing """
                for k in range(j + 1, min(j + 20, len(lines))):
                    if lines[k].strip() == '"""':
                        # Replace from j to k with single-line version
                        replacement = '    return f"""# {name} Skill\\n\\n[TODO: 填写此 Skill 的具体操作步骤和注意事项]\\n\\n## 使用方式\\n\\n1. [TODO: 步骤 1]\\n2. [TODO: 步骤 2]\\n\\n## 注意事项\\n\\n- [TODO: 注意事项 1]\\n"""'
                        lines[j] = replacement
                        for m in range(j + 1, k + 1):
                            lines[m] = ""
                        print(f"Fixed _default_skill_body at lines {j+1}-{k+1}")
                        break
                break
        break
else:
    print("WARNING: _default_skill_body not found")

# Write back
TARGET.write_text("\n".join(lines), "utf-8")

# Verify
import py_compile
try:
    py_compile.compile(str(TARGET), doraise=True)
    print("Syntax verification: PASSED")
except py_compile.PyCompileError as e:
    print(f"Syntax verification: FAILED - {e}")