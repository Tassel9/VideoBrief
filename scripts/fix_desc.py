"""Fix create_skill tool description."""
import pathlib, re

p = pathlib.Path(__file__).resolve().parent.parent / "api" / "main.py"
c = p.read_text("utf-8")

old_desc = 'description="创建自定义 Skill。写入 data/skills/{name}/SKILL.md 并刷新 registry。创建后 Skill 会出现在侧边栏。"'
new_desc = 'description="创建自定义 Skill（操作指引），不是文档！用户要求创建 Skill/技能时用此工具。禁止用 write_document/export_document 代替。"'

if old_desc in c:
    c = c.replace(old_desc, new_desc)
    p.write_text(c, "utf-8")
    print("OK: description replaced (exact match)")
elif new_desc in c:
    print("OK: new description already present")
else:
    # Fallback: regex replacement
    pattern = r'description="创建自定义 Skill[^"]*"'
    if re.search(pattern, c):
        c = re.sub(pattern, new_desc, c, count=1)
        p.write_text(c, "utf-8")
        print("OK: description replaced (regex)")
    else:
        print("ERROR: cannot find description to replace")
        # Show what's there
        for line in c.split("\n"):
            if "create_skill" in line.lower() and "description" in line.lower():
                print(f"  Found: {line.strip()}")
                break