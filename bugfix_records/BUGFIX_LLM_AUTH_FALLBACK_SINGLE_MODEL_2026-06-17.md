# 2026-06-17 - LLM auth fallback and manual model selection recovery

## Status

Verified.

## Symptom

Document chat retrieved chunks successfully, but the final answer returned the generic frontend message:

```text
抱歉，处理您的请求时出现问题，请稍后重试。
```

The UI trace still showed document retrieval and tool execution, so the failure was in the model generation stage, not ingestion or retrieval.

## Root Cause

Runtime logs showed provider authentication failures:

- DeepSeek `/chat/completions` returned HTTP 401 `invalid api key`.
- GLM `/chat/completions` returned HTTP 401 `令牌已过期或验证不正确`.
- CJB Flash returned HTTP 401 `missing or invalid gateway API key`.
- CJB V1 `/v1/messages` returned HTTP 200 in a direct smoke test.

A temporary single-model runtime workaround forced every request to `cjb_v1`. That made manual DeepSeek selection appear to answer as Qwen, because `cjb_v1` maps to `qwen3-32b-awq-vllm`.

The orchestrator also treated `auth` failures as non-fallback errors, so a selected model with an expired or invalid provider key could stop the request before a later healthy provider was tried.

## Fix

- Changed model fallback handling so `auth` failures are eligible for model fallback.
- Updated the model fallback regression test to assert that a 401 on the primary model switches to the next model.
- Restored the active multi-model `MODELS` list so DeepSeek, GLM, and CJB entries remain selectable:

```text
MODELS=deepseek-v4-flash:deepseek:deepseek-v4-flash:0.06:chat:4096,deepseek-v4-pro:deepseek:deepseek-v4-pro:0.16:chat:32000,glm-5.1:glm:glm-5.1:0.08:chat;function_calling:131072,cjb_v1:cjb_v1:qwen3-32b-awq-vllm:1.0:chat:131072,cjb_flash:cjb_flash:opus:1.0:chat:131072
DEFAULT_MODEL=deepseek-v4-flash
```

- Updated `.env.example` to keep the same multi-model default.
- Preserved manual model semantics: when `auto_mode=false`, the orchestrator does not use the fallback chain.
- Recreated the Docker `docflow` service so `.env` was reread.

## Verification

```text
.\.venv\Scripts\python.exe -m pytest tests\test_model_fallback.py -q
# 3 passed

docker compose up -d --build docflow
docker compose up -d --force-recreate docflow

GET http://localhost:8010/models
# default: deepseek-v4-flash
# models include deepseek-v4-flash, deepseek-v4-pro, glm-5.1, cjb_v1, cjb_flash

GET http://localhost:8010/health
# status: healthy

POST http://localhost:8010/documents/chat with model=cjb_v1 auto_mode=false
# HTTP 200, model_used=cjb_v1

POST http://localhost:8010/documents/chat with model=deepseek-v4-flash auto_mode=false
# does not fallback to cjb_v1; current runtime DeepSeek credential returns 401
```

## Remaining Risk

DeepSeek, GLM, and CJB Flash credentials are still invalid or expired in the current runtime. They remain visible for manual selection, but selecting them will fail until the corresponding provider credential is replaced or refreshed. Automatic mode can still fallback when enabled.
