# Merge old MOEA Copilot Chat session index into HiWA_RL workspace.
# REQUIRES: VS Code fully closed (no Code.exe processes).

$ErrorActionPreference = 'Stop'

$oldDb = "$env:APPDATA\Code\User\workspaceStorage\fe4053c80d9e8e787bfe89c2ed110ac2\state.vscdb"
$newDb = "$env:APPDATA\Code\User\workspaceStorage\ea8879274f195ca5643cbee3df3c9bb5\state.vscdb"
$oldChat = "$env:APPDATA\Code\User\workspaceStorage\fe4053c80d9e8e787bfe89c2ed110ac2\chatSessions"
$newChat = "$env:APPDATA\Code\User\workspaceStorage\ea8879274f195ca5643cbee3df3c9bb5\chatSessions"

# Safety: refuse to run while VS Code is alive.
if (Get-Process Code -ErrorAction SilentlyContinue) {
    Write-Error "VS Code is still running. Close ALL VS Code windows first, then re-run this script."
}

# 1) Backup
$ts = Get-Date -Format 'yyyyMMdd_HHmmss'
Copy-Item $newDb "$newDb.bak_$ts"
Write-Host "[OK] Backed up state.vscdb -> $newDb.bak_$ts"

# 2) Make sure jsonl files are present in new chatSessions (idempotent).
if (-not (Test-Path $newChat)) { New-Item -ItemType Directory -Path $newChat | Out-Null }
$copied = 0
Get-ChildItem $oldChat -Filter *.jsonl | ForEach-Object {
    $dst = Join-Path $newChat $_.Name
    if (-not (Test-Path $dst)) { Copy-Item $_.FullName $dst; $copied++ }
}
Write-Host "[OK] jsonl synced (newly copied: $copied)"

# 3) Use Python (anaconda) to merge SQLite ItemTable JSON safely (UTF-8).
$py = @"
import json, sqlite3, sys, shutil
old_db = r'''$oldDb'''
new_db = r'''$newDb'''

def get_index(db):
    con = sqlite3.connect(db)
    cur = con.cursor()
    cur.execute("SELECT value FROM ItemTable WHERE key='chat.ChatSessionStore.index'")
    row = cur.fetchone()
    con.close()
    if not row:
        return {'version': 1, 'entries': {}}
    return json.loads(row[0])

old_idx = get_index(old_db)
new_idx = get_index(new_db)

old_entries = old_idx.get('entries', {})
new_entries = new_idx.get('entries', {})

added = 0
for sid, meta in old_entries.items():
    if sid not in new_entries:
        new_entries[sid] = meta
        added += 1

merged = {'version': new_idx.get('version', 1), 'entries': new_entries}
payload = json.dumps(merged, ensure_ascii=False, separators=(',', ':'))

con = sqlite3.connect(new_db)
cur = con.cursor()
cur.execute("INSERT OR REPLACE INTO ItemTable(key,value) VALUES('chat.ChatSessionStore.index', ?)", (payload,))
con.commit()
con.close()
print(f'[OK] Merged. Added {added} sessions. Total now: {len(new_entries)}')
"@

$tmp = Join-Path $env:TEMP "merge_chat_idx_$ts.py"
Set-Content -Path $tmp -Value $py -Encoding UTF8
& python $tmp
Remove-Item $tmp -Force

Write-Host ""
Write-Host "[DONE] Now reopen VS Code. The Chat history list should show all old MOEA sessions."
