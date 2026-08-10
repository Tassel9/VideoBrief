# DocFlow 智能文档处理助手 — Docker 多阶段构建
# 目标：生产镜像尽量精简，开发镜像包含调试工具

# ── 阶段 1：基础环境 ──────────────────────────────────────────────────────────
FROM python:3.12-slim AS base

WORKDIR /app

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app

# curl 用于健康检查；Node.js 20.x 用于 MCP 服务器（npx）
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    ca-certificates \
    gnupg \
    ffmpeg \
    && mkdir -p /etc/apt/keyrings \
    && curl -fsSL https://deb.nodesource.com/gpgkey/nodesource-repo.gpg.key | gpg --dearmor -o /etc/apt/keyrings/nodesource.gpg \
    && echo "deb [signed-by=/etc/apt/keyrings/nodesource.gpg] https://deb.nodesource.com/node_20.x nodistro main" > /etc/apt/sources.list.d/nodesource.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends nodejs \
    && rm -rf /var/lib/apt/lists/*

# ── 阶段 2：安装 Python 依赖 ──────────────────────────────────────────────────
# 真实 FFmpeg/RabbitMQ/Redis/MinIO 闭环的轻量验收镜像。
FROM base AS video-e2e

RUN pip install --no-cache-dir \
    aio-pika==9.5.7 \
    minio==7.2.15 \
    "redis>=5,<7" \
    "Pillow>=10,<12" \
    chromadb==0.5.23 \
    "posthog>=2.4,<5"

# ── 阶段 2：安装完整 Python 依赖 ─────────────────────────────────────────────
FROM base AS dependencies

ARG INSTALL_HEADROOM=0
COPY requirements.txt .
COPY requirements-headroom.txt .
RUN pip install --upgrade pip && \
    pip install -r requirements.txt && \
    if [ "$INSTALL_HEADROOM" = "1" ]; then pip install -r requirements-headroom.txt && pip install --no-deps headroom-ai==0.27.0; fi && \
    pip install uv

# 预下载 ChromaDB 内置的 ONNX embedding 模型（~79MB），避免运行时下载超时
RUN mkdir -p /root/.cache/chroma/onnx_models/all-MiniLM-L6-v2 && \
    curl -L --retry 3 --retry-delay 5 -o /root/.cache/chroma/onnx_models/all-MiniLM-L6-v2/onnx.tar.gz \
    https://chroma-onnx-models.s3.amazonaws.com/all-MiniLM-L6-v2/onnx.tar.gz && \
    cd /root/.cache/chroma/onnx_models/all-MiniLM-L6-v2 && \
    tar -xzf onnx.tar.gz && \
    rm onnx.tar.gz

# ── 阶段 3：生产镜像 ──────────────────────────────────────────────────────────
FROM base AS production

# 从依赖阶段复制已安装的包
COPY --from=dependencies /usr/local/lib/python3.12/site-packages /usr/local/lib/python3.12/site-packages
COPY --from=dependencies /usr/local/bin /usr/local/bin
# 复制预下载的 ONNX 模型缓存
COPY --from=dependencies /root/.cache/chroma /home/docflow/.cache/chroma

# 复制应用代码
COPY . .
RUN python scripts/verify_harness_retirement.py

# 创建必要目录
RUN mkdir -p /app/data/chroma /app/data/docflow /app/data/uploads /app/logs /app/config

# 非 root 用户运行
RUN useradd -m -u 1000 docflow && \
    mkdir -p /home/docflow/.npm /home/docflow/.cache/huggingface && \
    chown -R docflow:docflow /app && \
    chown -R docflow:docflow /home/docflow
USER docflow

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=10s --start-period=60s --retries=3 \
    CMD curl -f http://localhost:8000/health || exit 1

CMD ["python", "-m", "uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000"]

# ── 阶段 4：开发镜像 ──────────────────────────────────────────────────────────
FROM dependencies AS development

COPY . .
RUN python scripts/verify_harness_retirement.py

# Development-only worksheet rendering for chart/image XLSX OCR.  Production
# stays slim until the document quality gate is promoted.
RUN apt-get update && apt-get install -y --no-install-recommends \
    libreoffice-calc \
    fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*

RUN mkdir -p /app/data/chroma /app/data/docflow /app/data/uploads /app/logs /app/config /app/tests && \
    chmod -R 777 /app/data /app/logs

EXPOSE 8000

CMD ["python", "-m", "uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000", "--reload"]

# ── 阶段 5：独立评测镜像（不用于生产）────────────────────────────────────────
FROM dependencies AS evaluation-dependencies
COPY requirements-evaluation.txt .
RUN pip install --timeout 120 --retries 8 -r requirements-evaluation.txt && \
    pip uninstall -y opencv-python && \
    pip install --timeout 120 --retries 8 "opencv-python-headless>=4.10,<6"

FROM development AS evaluation

COPY --from=evaluation-dependencies /usr/local/lib/python3.12/site-packages /usr/local/lib/python3.12/site-packages
COPY --from=evaluation-dependencies /usr/local/bin /usr/local/bin
RUN mkdir -p /app/data/evaluation/runtime /app/reports/document_benchmark

ENV DOCFLOW_EVALUATION_MODE=1 \
    CHROMA_PATH=/app/data/evaluation/runtime/chroma-eval \
    BM25_INDEX_PATH=/app/data/evaluation/runtime/bm25-eval.json \
    REDIS_STREAM=docflow:evaluation:jobs

CMD ["python", "scripts/run_document_benchmark.py", "--help"]
