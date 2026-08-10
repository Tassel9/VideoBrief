FROM nvidia/cuda:12.1.1-cudnn8-runtime-ubuntu22.04

ARG DEBIAN_FRONTEND=noninteractive
ARG EVO_REQUIREMENTS=requirements-evoembedding-4b.txt

RUN apt-get update \
    && apt-get install -y --no-install-recommends git python3 python3-pip ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt
RUN git clone https://github.com/MiG-NJU/EvoEmbedding.git evoembedding \
    && git -C evoembedding checkout "a040ef1e0023077eb8641175858f070ba9bb86cb" \
    && test "$(git -C evoembedding rev-parse HEAD)" = "a040ef1e0023077eb8641175858f070ba9bb86cb"

RUN python3 -m pip install --no-cache-dir -r "/opt/evoembedding/${EVO_REQUIREMENTS}"

WORKDIR /app
COPY services/evo_reranker/requirements.txt /tmp/docflow-evo-requirements.txt
RUN python3 -m pip install --no-cache-dir -r /tmp/docflow-evo-requirements.txt
COPY core /app/core
COPY services /app/services

ENV PYTHONPATH=/app \
    EVO_UPSTREAM_ROOT=/opt/evoembedding \
    EVO_BACKEND=official \
    EVO_MODEL_ID=MiG-NJU/EvoEmbedding-4B \
    EVO_MODEL_REVISION=ca0c93477b664acadd895f20755c12a0bd2855bb \
    EVO_TOKENIZER_ID=Qwen/Qwen3-4B-Instruct-2507 \
    EVO_TOKENIZER_REVISION=cdbee75f17c01a7cc42f958dc650907174af0554 \
    EVO_DEVICE=cuda

EXPOSE 8080
CMD ["python3", "-m", "uvicorn", "services.evo_reranker.app:app", "--host", "0.0.0.0", "--port", "8080", "--no-access-log"]
