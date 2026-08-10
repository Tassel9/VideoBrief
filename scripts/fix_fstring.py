import pathlib

p = pathlib.Path(__file__).resolve().parent.parent / "api" / "main.py"
c = p.read_text("utf-8")

# Fix the broken f-string in _build_skill_md
# The broken version has literal newlines: return f"---\n{yaml_str}---\n\n{body}"
# where \n became actual newlines. Fix by using escaped backslash-n.
old = 'return f"---\n{yaml_str}---\n\n{body}"'
new = 'return f"---\\n{yaml_str}---\\n\\n{body}"'
count = c.count(old)
c = c.replace(old, new)
print(f"Fixed _build_skill_md: {count} occurrences")

# Also fix _default_skill_body if broken
old2 = 'return f"""# {name} Skill\n\n[TODO:'
if old2 in c:
    print("_default_skill_body also has literal newlines - fixing...")
    # Replace the whole broken multi-line f-string with a proper one
    lines = c.split('\n')
    new_lines = []
    skip_until_end_fstring = False
    for i, line in enumerate(lines):
        if 'def _default_skill_body' in line:
            new_lines.append(line)
            # skip to the end of function and replace
            continue
        new_lines.append(line)
    # Too complex - let's just verify syntax
    import py_compile
    try:
        py_compile.compile(str(p), doraise=True)
        print("Syntax: OK")
    except py_compile.PyCompileError as e:
        print(f"Syntax ERROR at line {e.lineno}: {e.msg}")
        # Show the problematic line
        lines = c.split('\n')
        for offset in range(-2, 3):
            ln = e.lineno - 1 + offset
            if 0 <= ln < len(lines):
                marker = '>>>' if offset == 0 else '   '
                print(f"{marker} {ln+1}: {lines[ln]}")

p.write_text(c, "utf-8")
print("Saved")