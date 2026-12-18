"""Run browser resume, capacity, lost acknowledgement and concurrent merge checks."""
import argparse
import concurrent.futures
import hashlib
import http.client
import json
import re
import struct
import subprocess
import threading
import time
import uuid
from pathlib import Path

import imageio_ffmpeg
import redis
import requests
from playwright.sync_api import sync_playwright

API = "http://127.0.0.1:18891"
WEB = "http://127.0.0.1:18892"
PART = 5 * 1024**2
CAP = PART * 410
HERE = Path(__file__).resolve().parent
CACHE = redis.Redis(host="127.0.0.1", port=19832, password="upload-bench-local", decode_responses=True)


def require(condition, detail):
    if not condition:
        raise AssertionError(detail)


def fixture(path, size, base):
    # ISO BMFF free box with deterministic, different bytes at each file offset.
    pad = size - len(base)
    digest = hashlib.sha256()
    md5 = hashlib.md5()
    with path.open("wb") as out:
        def put(data):
            out.write(data)
            digest.update(data)
            md5.update(data)
        put(base + struct.pack(">I4s", pad, b"free"))
        remaining = pad - 8
        while remaining:
            n = min(remaining, 1024 * 1024)
            put(hashlib.shake_256(f"{path.name}/{remaining}".encode()).digest(n))
            remaining -= n
    return digest.hexdigest(), md5.hexdigest()


def api(session, method, path, **kwargs):
    reply = session.request(method, API + path, timeout=300, **kwargs)
    reply.raise_for_status()
    payload = reply.json()
    require(payload["code"] == 0, (path, payload["code"]))
    return payload["data"]


def snapshot_ids(filename):
    require(re.fullmatch(r"[a-z0-9_-]+\.mp4", filename), filename)
    sql = "SELECT id,content_hash FROM media_files WHERE filename='" + filename + "' ORDER BY id"
    result = subprocess.check_output(["docker", "exec", "-e", "MYSQL_PWD=upload-bench-local",
                                      "dvupload1209-mysql-1", "mysql", "-uroot", "-N", "-B",
                                      "media_db", "-e", sql], text=True)
    return {int(fields[0]): fields[1] for line in result.splitlines() if (fields := line.split())}


def downloaded(session, media):
    url = api(session, "GET", "/media/playback", params={"id": media})
    require(url.startswith("http://127.0.0.1:19833/upload-bench/"), "unexpected playback location")
    h, size = hashlib.sha256(), 0
    # The browser follows a presigned MinIO URL without the API's bearer header.
    with requests.Session() as storage:
        storage.trust_env = False
        with storage.get(url, stream=True, timeout=300) as response:
            require(response.status_code == 200, f"MinIO playback HTTP {response.status_code}")
            for block in response.iter_content(chunk_size=2**20):
                h.update(block)
                size += len(block)
    return {"media_id": media, "bytes": size, "sha256": h.hexdigest()}


def prep_page(page, file, token, mode, cut):
    page.evaluate("""token => {
      localStorage.setItem('authToken', token);
      const picker = document.createElement('input');
      picker.id = 'bench-file'; picker.type = 'file'; document.body.appendChild(picker);
    }""", token)
    page.locator("#bench-file").set_input_files(str(file))
    page.add_script_tag(content=(HERE / "browser.js").read_text(encoding="utf-8"))
    page.evaluate("opts => window.startUploadBench(opts)", {"mode": mode, "cut": cut})


def state(page, condition):
    page.wait_for_function("() => window.benchState && (" + condition + " || window.benchState.finished)",
                           timeout=360_000, polling=30)
    return page.evaluate("window.benchState")


def competing_merges(token, upload, dual):
    barrier = threading.Barrier(8)
    def send(index):
        base = "http://127.0.0.1:18893" if dual and index % 2 else API
        with requests.Session() as s:
            s.trust_env = False
            barrier.wait(timeout=15)
            t = time.perf_counter()
            r = s.post(base + "/media/complete-upload", headers={"Authorization": "Bearer " + token},
                       params={"uploadId": upload}, timeout=180)
            payload = r.json()
            return {"port": int(base.rsplit(":", 1)[1]), "status": r.status_code,
                    "ms": round(1000 * (time.perf_counter() - t), 2),
                    "media_id": (payload["data"] or {}).get("id")}
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        return list(pool.map(send, range(8)))


def interrupt_partial_request(path, upload, index, total, token):
    boundary = uuid.uuid4().hex
    fields = {"uploadId": upload, "chunkIndex": str(index), "totalChunks": str(total)}
    form = "".join(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'
                   for k, v in fields.items())
    header = (form + f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="part"\r\n'
              'Content-Type: application/octet-stream\r\n\r\n').encode()
    tail = f"\r\n--{boundary}--\r\n".encode()
    with path.open("rb") as file:
        file.seek(index * PART)
        prefix = file.read(1024**2)
    conn = http.client.HTTPConnection("127.0.0.1", 18891, timeout=10)
    try:
        conn.putrequest("POST", "/media/upload-chunk")
        conn.putheader("Authorization", "Bearer " + token)
        conn.putheader("Content-Type", "multipart/form-data; boundary=" + boundary)
        conn.putheader("Content-Length", str(len(header) + PART + len(tail)))
        conn.endheaders()
        conn.send(header + prefix)
    finally:
        conn.close()
    return len(prefix)


def case(browser, session, token, path, mode, cut, row):
    ctx = browser.new_context()
    try:
        page = ctx.new_page()
        page.goto(WEB)
        failures = []
        page.on("requestfailed", lambda r: failures.append(r.failure) if r.url.endswith("upload-chunk") else None)
        browser_mode = {"partial": "reload", "race_dual": "race"}.get(mode, mode)
        prep_page(page, path, token, browser_mode, cut)
        if mode in ("reload", "offline", "partial"):
            initial = state(page, f"window.benchState.confirmed === {cut}")
            require(initial["confirmed"] == cut and len(initial["initialized"]) == 1, initial)
            orig = initial["initialized"][0]
            key = "upload:chunked:" + orig
            stored = sorted(map(int, CACHE.smembers(key + ":parts")))
            reported = api(session, "GET", "/media/upload-status", params={"uploadId": orig})
            require(stored == sorted(reported) == list(range(cut)), "confirmed index mismatch")
            row.update(upload_id=orig, checkpoint_parts=stored, checkpoint_ttl_s=CACHE.ttl(key))
            if mode == "partial":
                row["partial_bytes_sent"] = interrupt_partial_request(path, orig, cut, row["parts"], token)
                time.sleep(0.3)
                after = api(session, "GET", "/media/upload-status", params={"uploadId": orig})
                require(sorted(after) == stored, "partial chunk was marked complete")
            if mode == "offline":
                ctx.set_offline(True)
                page.evaluate("() => window.releaseBenchGate()")
                state(page, "window.benchState.failedNetwork > 0")
                page.evaluate("() => window.cancelBench()")
                state(page, "window.benchState.finished")
                require(any("INTERNET_DISCONNECTED" in (msg or "") for msg in failures), failures)
                row["network_failure"] = "net::ERR_INTERNET_DISCONNECTED"
                ctx.set_offline(False)
        elif mode == "lost_ack":
            initial = state(page, "window.benchState.finished")
            require(initial["error"] and len(initial["completed"]) == 1, initial)
            orig = initial["initialized"][0]
            row.update(upload_id=orig, first_media_id=initial["completed"][0])
        else:
            initial = state(page, "window.benchState.blockedMerge")
            require(initial["blockedMerge"], initial)
            orig = initial["initialized"][0]
            replies = competing_merges(token, orig, mode == "race_dual")
            row.update(upload_id=orig, competitors=replies)
            page.evaluate("() => window.releaseBenchGate()")
        if browser_mode != "race":
            page.reload()
            cached = page.evaluate("""() => Object.keys(localStorage).filter(k=>k.startsWith('upload:'))
                                                    .map(k=>localStorage.getItem(k))""")
            require(cached == [orig], "stored upload ID missing on refresh")
            prep_page(page, path, token, "normal", -1)
        final = state(page, "window.benchState.finished")
        require(final.get("media") and not final["error"], final)
        media = final["media"]
        row.update(media_id=media, resumed_parts=final["resumed"], final_sent=sorted(final["sent"]),
                   resume_status=final["statuses"], new_sessions=final["initialized"] if browser_mode != "race" else [])
        if mode in ("reload", "offline", "partial"):
            require(final["resumed"] == cut and final["statuses"] == [200] and not final["initialized"]
                    and row["final_sent"] == list(range(cut, row["parts"])), "unexpected transfer after resume")
        direct = api(session, "POST", "/media/complete-upload", params={"uploadId": orig})
        completed_key = "upload:chunked:" + orig + ":completed"
        row.update(original_retry_id=direct["id"], completion_ttl_s=CACHE.ttl(completed_key))
        require(str(direct["id"]) == CACHE.get(completed_key), "completion mapping mismatch")
        rows = snapshot_ids(path.name)
        downloads = [downloaded(session, mid) for mid in rows]
        row.update(db_media_ids=list(rows), downloads=downloads)
        require(media in rows and all(h == row["md5"] for h in rows.values()), "database digest mismatch")
        require(all(d["sha256"] == row["sha256"] and d["bytes"] == row["bytes"] for d in downloads),
                "download digest/size mismatch")
        if browser_mode == "race":
            require(all(x["status"] == 409 or (x["status"] == 200 and x["media_id"] == media)
                        for x in row["competitors"]) and any(x["status"] == 200 for x in row["competitors"])
                    and any(x["status"] == 409 for x in row["competitors"]), "lock behavior")
        row["content_ok"] = True
        row["exactly_once"] = len(rows) == 1 and media == direct["id"]
        if mode != "lost_ack":
            require(row["exactly_once"], "multiple media rows")
    finally:
        ctx.close()


def plan(group):
    if group == "capacity":
        return [("reload", CAP, 205)]
    if group == "partial":
        return [("partial", 8 * PART + 234569 + i, (1, 4, 7)[i % 3]) for i in range(6)]
    if group == "resume":
        cases = []
        for rep in range(10):
            for position in range(3):
                for index, mode in enumerate(("reload", "offline")):
                    n = (8, 11)[(rep + index + position) % 2]
                    cases.append((mode, (n - 1) * PART + 786433 + rep, (1, n // 2, n - 1)[position]))
        return cases
    return [(group, 5 * PART + 184321 + i, 0) for i in range(6)]


def run(work, groups):
    work.mkdir(parents=True, exist_ok=True)
    output = work / "trials.jsonl"
    if output.exists():
        raise ValueError("new output directory required")
    base = work / "seed.mp4"
    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-loglevel", "error", "-y", "-f", "lavfi",
                    "-i", "color=c=blue:s=160x90:d=1", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    str(base)], check=True)
    seed = base.read_bytes()
    with requests.Session() as s, sync_playwright() as pw:
        s.trust_env = False
        api(s, "GET", "/health")
        s.get(WEB + "/src/chunkUpload.js", timeout=5).raise_for_status()
        name = "bench" + uuid.uuid4().hex[:12]
        login = {"username": name, "password": "benchmarkUpload9"}
        api(s, "POST", "/user/register", json=login)
        token = api(s, "POST", "/user/login", json=login)["token"]
        s.headers["Authorization"] = "Bearer " + token
        browser = pw.chromium.launch()
        try:
            for group in groups:
                for i, (mode, size, cut) in enumerate(plan(group)):
                    filename = f"{name}-{group}-{i:02d}.mp4"
                    path = work / filename
                    sha, md5 = fixture(path, size, seed)
                    row = dict(group=group, index=i, mode=mode, filename=filename, bytes=size,
                               parts=(size + PART - 1)//PART, cut=cut, sha256=sha, md5=md5)
                    started = time.perf_counter()
                    try:
                        case(browser, s, token, path, mode, cut, row)
                    except Exception as exc:
                        row["error"] = str(exc)
                    finally:
                        row["elapsed_s"] = round(time.perf_counter() - started, 3)
                        with output.open("a", encoding="utf-8") as log:
                            log.write(json.dumps(row, ensure_ascii=False) + "\n")
                        path.unlink()
                    print(group, i + 1, row.get("content_ok"), row.get("exactly_once"), row.get("error", "")[:170], flush=True)
                    if row.get("error"):
                        raise RuntimeError("Harness or transfer failure recorded; investigate before continuing")
            if "capacity" in groups:
                page = browser.new_page()
                page.goto(WEB)
                checks = page.evaluate("""async () => {
                    const m=await import('/src/chunkUpload.js'); const limit=m.MAX_UPLOAD_BYTES;
                    return {limit, at_limit:m.validateVideoFile({size:limit}), above:m.validateVideoFile({size:limit+1})}
                }""")
                checks["init_411_http"] = s.post(API + "/media/init-upload",
                    params={"filename":"above.mp4","totalChunks":411}, timeout=10).status_code
                temp = api(s, "POST", "/media/init-upload", params={"filename":"one.mp4","totalChunks":1})
                checks["part_limit_plus_one_http"] = s.post(API + "/media/upload-chunk",
                    data={"uploadId":temp,"chunkIndex":0,"totalChunks":1},
                    files={"file":("part",bytes(PART+1))}, timeout=30).status_code
                require(checks["limit"] == CAP and not checks["at_limit"] and checks["above"] and
                        checks["init_411_http"] == checks["part_limit_plus_one_http"] == 400, checks)
                (work / "boundary.json").write_text(json.dumps(checks, ensure_ascii=False, indent=2), encoding="utf-8")
        finally:
            browser.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("output", type=Path)
    p.add_argument("groups", nargs="+", choices=["capacity","resume","lost_ack","race","race_dual","partial"])
    args = p.parse_args()
    run(args.output.resolve(), args.groups)

