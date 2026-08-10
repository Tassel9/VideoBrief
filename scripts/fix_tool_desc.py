import pathlib
p = pathlib.Path(__file__).resolve().parent.parent / "api" / "main.py"
c = p.read_text("utf-8")
old = '创建自定义 Skill。写入 data/skills/{name}/SKILL.md 并刷新 registry。创建后 Skill 会出现在侧边栏。'
new = '创建自定义 Skill（操作指引），不是文档！用户要求创建 Skill/技能时用此工具。禁止用 write_document/export_document 代替。'
if old in c:
    c = c.replace(old, new)
    p.write_text(c, "utf-8")
    # verify
    c2 = p.read_text("utf-8")
    if new in c2:
        print("OK: tool description updated and verified")
    else:
        print("ERROR: verification failed")
else:
    print("NOT FOUND - checking partial match...")
    if '创建自定义 Skill' in c:
        print("Found partial match, trying regex...")
        import re
        c = re.sub(r'创建自定义 Skill[^"]*', new, c)
        p.write_text(c, "utf-8")
        print("Regex replacement done")
