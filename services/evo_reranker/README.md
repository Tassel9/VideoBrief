# DocFlow EvoEmbedding rerank service

This service isolates the pinned EvoEmbedding/PyTorch runtime from the DocFlow
API process. It implements the internal `evo-rerank-v1` contract only; it does
not change any public DocFlow HTTP API.

## Locked artifacts

`upstream.lock.json` is the release source of truth for the upstream code,
model, and tokenizer revisions. Startup downloads the exact Hugging Face
revision, hashes the resolved snapshot, and fails when `EVO_MODEL_SHA256` is
set but does not match. Record the first verified hash in the release ledger,
then require it for subsequent deployments.

Generate a Compose env file from the largest visible GPU. The selector chooses
4B at 24 GiB or above and automatically falls back to 0.8B below that limit:

```powershell
.venv\Scripts\python.exe -m services.evo_reranker.model_selection `
  --output-env data/evaluation/evo-model.env `
  --output-json data/evaluation/evo-model-selection.json
docker compose --env-file data/evaluation/evo-model.env `
  -f services/evo_reranker/docker-compose.yml build
```

The default build uses the 4B requirements and model. To select 0.8B manually:

```powershell
$env:EVO_REQUIREMENTS='requirements-evoembedding-lite.txt'
$env:EVO_MODEL_ID='MiG-NJU/EvoEmbedding-0.8B'
$env:EVO_MODEL_REVISION='d5b6c744808696915b7dc48d1f3b5bf4430418cd'
$env:EVO_TOKENIZER_ID='Qwen/Qwen3.5-0.8B'
$env:EVO_TOKENIZER_REVISION='2fc06364715b967f1860aea9cf38778875588b17'
```

## RTX 50-series local demonstration

The locked upstream lite requirements are not installable as written because
they combine Transformers 5.x with Sentence Transformers 5.1.1, which requires
Transformers below 5.x. RTX 50-series GPUs also need a CUDA 12.8-capable PyTorch
runtime. The Blackwell overlay is an inference-only local demonstration profile;
it keeps the upstream/model/tokenizer revisions locked, uses PyTorch 2.7.1 with
CUDA 12.8, and applies the auditable `blackwell-sdpa.patch`.

```powershell
$env:EVO_SERVICE_TOKEN='docflow-evo-local-demo'
$env:EVO_SERVICE_PORT='18081'
docker compose `
  -f services/evo_reranker/docker-compose.yml `
  -f services/evo_reranker/docker-compose.blackwell-demo.yml `
  up -d --build evo-reranker
```

This profile disables Hugging Face Xet because the highly concurrent Xet
download path can stall behind the local proxy. The ordinary HTTPS download
still uses the configured proxy and persists snapshots in the Compose volume.
Do not treat this local profile or its synthetic development-set report as a
production Release result.

## Secure deployment

Production must use the mTLS overlay and a private network. The base compose
file binds plain HTTP to loopback only for host-local smoke testing.

The certificate directory must contain `server.crt`, `server.key`, and
`client-ca.crt`:

```powershell
$env:EVO_SERVICE_TOKEN='<secret>'
$env:EVO_TLS_CERT_DIR='C:\secure\evo-tls'
docker compose `
  -f services/evo_reranker/docker-compose.yml `
  -f services/evo_reranker/docker-compose.mtls.yml `
  up -d --build
```

Configure DocFlow with the private HTTPS endpoint, bearer token, CA, client
certificate, and client key. The application and proxy disable access logs;
traces contain request IDs, hashes, model identity, duration, truncation, and
failure type only. Queries and segment text must not be logged by surrounding
load balancers or service meshes either.

For the repository production Compose, mount the DocFlow client certificate
with the opt-in overlay (the disabled base deployment does not require certs):

```powershell
$env:EVO_CLIENT_TLS_DIR='C:\secure\docflow-evo-client'
docker compose `
  -f docker-compose.yml `
  -f services/evo_reranker/docker-compose.docflow-client-mtls.yml `
  up -d docflow
```

## Limits and failure behavior

- 4 streams per request.
- 64 segments per stream.
- 12,000 estimated tokens total.
- 32 candidates per request.
- One call, no retry. DocFlow immediately preserves the control ordering on
  failure and opens the per-process circuit for 60 seconds after five
  consecutive failures.

`EVO_ALLOW_DETERMINISTIC_BACKEND=1` is test-only and must never be used for a
quality report or production deployment.
