"""Start the production upload API and serve its client modules on the loopback interface."""
import argparse
import os
from pathlib import Path
import subprocess
import time

ROOT = Path(__file__).resolve().parents[2]


def serve(work, peer_only):
    work.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env.update(DB_URL="jdbc:mysql://127.0.0.1:19831/media_db?useSSL=false&allowPublicKeyRetrieval=true&serverTimezone=UTC",
               DB_USERNAME="root", DB_PASSWORD="upload-bench-local", REDIS_HOST="127.0.0.1",
               REDIS_PORT="19832", REDIS_DATABASE="0", REDIS_PASSWORD="upload-bench-local", MINIO_ENDPOINT="http://127.0.0.1:19833",
               MINIO_ACCESS_KEY="uploadbench", MINIO_SECRET_KEY="upload-bench-local", MINIO_BUCKET="upload-bench",
               SERVER_ADDRESS="127.0.0.1", SERVER_PORT="18891", QDRANT_ENABLED="false",
               CORS_ALLOWED_ORIGINS="http://127.0.0.1:18892", SILICONFLOW_API_KEY="unused-local-benchmark",
               VITE_API_BASE_URL="http://127.0.0.1:18891")
    java = Path(os.environ["JAVA_HOME"]) / "bin/java.exe"
    commands = [
        ("api", work, [str(java), "-Xmx1500m", "-jar", str(ROOT / "server/target/server-0.0.1-SNAPSHOT.jar"),
                       "--rocketmq.consumer.listeners.video-analysis-consumer.video-analysis-topic=false",
                       "--rocketmq.name-server=127.0.0.1:19876"]),
        ("vite", ROOT / "client", ["node", "node_modules/vite/bin/vite.js", "--host", "127.0.0.1",
                                   "--port", "18892", "--strictPort"]),
    ]
    if peer_only:
        commands = [("api-peer", work, [*commands[0][2], "--server.port=18893"])]
    children = []
    try:
        for name, cwd, argv in commands:
            with (work / (name + ".log")).open("wb") as log:
                children.append(subprocess.Popen(argv, cwd=cwd, env=env, stdout=log, stderr=log))
        while not (work / "stop.flag").exists():
            for child in children:
                if child.poll() is not None:
                    raise RuntimeError(f"service exited {child.returncode}; check {work}")
            time.sleep(1)
    finally:
        for child in children:
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=30)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("work", type=Path)
    p.add_argument("--peer-only", action="store_true")
    args = p.parse_args()
    serve(args.work.resolve(), args.peer_only)

