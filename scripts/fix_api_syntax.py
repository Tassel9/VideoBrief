"""Fix broken f-strings in api/main.py caused by patch script."""
p = __import__('pathlib').Path(__file__).resolve().parent.parent / "api" / "main.py"
c = p.read_text("utf-8")

# Fix 1: _build_skill_md - broken f-string with literal newlines
old = 'return f"---\n{yaml_str}---\n\n{body}"'
new = 'return f"---\\n{yaml_str}---\\n\\n{body}"'
if old in c:
    c = c.replace(old, new)
    print("Fixed _build_skill_md")
else:
    print("_build_skill_md: pattern not found, checking...")
    # Check if it's already correct
    if 'return f"---\\n{yaml_str}---\\n\\n{body}"' in c:
        print("  Already correct")
    else:
        print("  WARNING: unexpected content around line 1643")

# Fix 2: _default_skill_body - broken f-string with literal newlines
# The f-string uses triple quotes inside, so the pattern is complex
# Let's find and fix it by line number
lines = c.split('\n')
for i, line in enumerate(lines):
    if '_default_skill_body' in line and 'def ' in line:
        # Find the return statement
        for j in range(i, min(i+30, len(lines))):
            if 'return f"""' in lines[j]:
                start = j
                # Find end of f-string
                for k in range(j+1, min(j+20, len(lines))):
                    if '"""' in lines[k]:
                        end = k
                        break
                # Replace newlines with \n in the whole block
                block = '\n'.join(lines[start:end+1])
                # The content already has literal newlines; we need to keep them
                # Actually the issue is the f-string spans multiple lines
                # Let's just rewrite the whole function
                replacement = '''def _default_skill_body(name: str) -> str:
    """生成 SKILL.md body 模板（对标 Codex init_skill.py）。"""
    return f"""# {name} Skill\\n\\n[TODO: 填写此 Skill 的具体操作步骤和注意事项]\\n\\n## 使用方式\\n\\n1. [TODO: 步骤 1]\\n2. [TODO: 步骤 2]\\n\\n## 注意事项\\n\\n- [TODO: 注意事项 1]\\n"""'''
                lines[start:end+1] = [replacement]
                print(f"Fixed _default_skill_body at lines {start+1}-{end+1}")
                break
        break

c = '\n'.join(lines)
p.write_text(c, "utf-8")

# Verify syntax
import py_compile
try:
    py_compile.compile(str(p), doraise=True)
    print("Syntax verification: OK")
except py_compile.PyCompileError as e:
    print(f"Syntax ERROR: {e}")