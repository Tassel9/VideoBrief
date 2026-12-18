"""Combine predeclared cohorts and cross-check durable outcomes before retiring the test stack."""
import argparse
import collections
import csv
import json
from pathlib import Path
import re
import subprocess
from urllib.parse import urlparse

import boto3
import redis
from botocore.config import Config


def summarize(rows):
    counts = collections.Counter(r["group"] for r in rows)
    if counts != {"capacity": 1, "resume": 60, "partial": 6, "race": 6, "race_dual": 6, "lost_ack": 6}:
        raise ValueError(f"incomplete run: {counts}")
    if len({r["filename"] for r in rows}) != len(rows):
        raise ValueError("duplicate test filenames")
    summary = {}
    for name in counts:
        subset = [r for r in rows if r["group"] == name]
        summary[name] = dict(trials=len(subset), content_ok=sum(r.get("content_ok", False) for r in subset),
                             exactly_once=sum(r.get("exactly_once", False) for r in subset),
                             source_bytes=sum(r["bytes"] for r in subset),
                             resumed_chunks=sum(r.get("resumed_parts", 0) for r in subset))
    summary["merge_statuses"] = dict(collections.Counter(str(x["status"]) for r in rows
                                                         for x in r.get("competitors", [])))
    return summary


def storage_audit(rows):
    cache = redis.Redis(host="127.0.0.1", port=19832, password="upload-bench-local", decode_responses=True)
    client = boto3.client("s3", endpoint_url="http://127.0.0.1:19833", region_name="us-east-1",
                          aws_access_key_id="uploadbench", aws_secret_access_key="upload-bench-local",
                          config=Config(signature_version="s3v4", proxies={}))
    objects = {obj["Key"]: obj["Size"] for page in client.get_paginator("list_objects_v2").paginate(
        Bucket="upload-bench") for obj in page.get("Contents", [])}
    names = [r["filename"] for r in rows]
    if not all(re.fullmatch(r"[a-z0-9_-]+\.mp4", name) for name in names):
        raise ValueError("unexpected fixture name")
    sql = "SELECT filename,id,file_path,content_hash FROM media_files WHERE filename IN (" + ",".join(
        "'" + name + "'" for name in names) + ") ORDER BY id"
    data = subprocess.check_output(["docker", "exec", "-e", "MYSQL_PWD=upload-bench-local",
                                    "dvupload1209-mysql-1", "mysql", "-uroot", "-N", "-B",
                                    "media_db", "-e", sql], text=True)
    by_file = collections.defaultdict(list)
    for line in data.splitlines():
        name, mid, url, md5 = line.split("\t")
        key = urlparse(url).path.removeprefix("/upload-bench/")
        by_file[name].append((int(mid), key, md5))
    records = []
    for r in rows:
        saved = by_file[r["filename"]]
        ids = [mid for mid, _, _ in saved]
        keys = [key for _, key, _ in saved]
        if ids != r["db_media_ids"] or len(set(keys)) != len(ids):
            raise ValueError("database/object identity mismatch")
        if any(objects.get(key) != r["bytes"] or md5 != r["md5"] for _, key, md5 in saved):
            raise ValueError("stored object size or database digest mismatch")
        uploads = [r["upload_id"]] + r["new_sessions"]
        completed = [int(cache.get("upload:chunked:" + uid + ":completed")) for uid in uploads]
        if set(completed) != set(ids) or any(any(k.startswith(f"chunk-uploads/{uid}/") for k in objects)
                                              for uid in uploads):
            raise ValueError("completion mapping or part cleanup mismatch")
        records.append(dict(filename=r["filename"], media_ids=ids, object_keys=keys,
                            completed_mappings=completed, remaining_chunk_objects=0))
    return records


def main():
    p = argparse.ArgumentParser()
    p.add_argument("output", type=Path)
    p.add_argument("runs", type=Path, nargs="+")
    p.add_argument("--audit-live", action="store_true")
    args = p.parse_args()
    rows = [json.loads(line) for src in args.runs for line in src.read_text(encoding="utf-8").splitlines()]
    summary = summarize(rows)
    out = args.output
    out.mkdir(exist_ok=True, parents=True)
    if args.audit_live:
        audit = storage_audit(rows)
        (out / "storage.json").write_text(json.dumps(audit, indent=2), encoding="utf-8")
    (out / "trials.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False)+"\n" for r in rows), encoding="utf-8")
    (out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    columns = ["group","index","mode","bytes","parts","cut","resumed_parts","media_id","original_retry_id",
               "db_media_ids","content_ok","exactly_once","sha256","elapsed_s"]
    with (out / "trials.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    print(json.dumps(summary))


if __name__ == "__main__":
    main()

