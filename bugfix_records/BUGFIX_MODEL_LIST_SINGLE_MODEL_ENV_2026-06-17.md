# 2026-06-17 - Model selector only showed one model

## Status

Verified.

## Symptom

The Web model selector only showed `deepseek-v4-flash`, even though the project has the multi-model registry and the UI was expected to list multiple models.

Runtime evidence:

- `GET http://localhost:8010/models` returned only `deepseek-v4-flash`.
- `docflow-app` was mapped as `8010 -> 8000`; `localhost:8000` was not the DocFlow API in this compose setup.

## Root Cause

`.env` did not contain an active `MODELS=` line. It only had the commented example.

`core.model_registry.ModelRegistry` intentionally falls back to single-model compatibility mode when `MODELS` is missing, so it only reads `DEEPSEEK_MODEL`.

`.env.example` had the same problem, so copying the template could reproduce the same regression.

## Fix

- Restored active `MODELS` and `DEFAULT_MODEL` entries in local `.env`.
- Added active `MODELS` and `DEFAULT_MODEL` entries to `.env.example`.
- Added `tests/test_env_templates.py` so the template cannot silently regress to comment-only multi-model config.
- Recreated `docflow-app` so Docker reread `.env`.

Loaded model list after the fix:

- `deepseek-v4-flash`
- `glm-5.1`
- `deepseek-v4-pro`
- `cjb_v1`
- `cjb_flash`

## Verification

- `python -m pytest tests/test_env_templates.py tests/test_model_registry.py` -> 31 passed.
- `docker compose up -d --force-recreate --no-deps docflow` completed.
- `docker compose ps docflow` -> healthy.
- `GET http://localhost:8010/models` returned 5 models after adding `cjb_flash`.

## Remaining Risk

Startup logs showed a DeepSeek `401` after recreation, which means the key currently visible to the container is still a placeholder or invalid value. The model dropdown is restored, but actual generation requires replacing placeholder keys with valid provider credentials.
