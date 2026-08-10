# BUGFIX: Frontend session document binding (2026-06-17)

## Status

- Status: verified
- Priority: P1
- Area: frontend document workspace, conversation/session isolation, streaming chat model selection
- Related files:
  - `frontend/src/App.tsx`
  - `frontend/src/App.test.tsx`
  - `frontend/src/components/sidebar/ConfigPanel.tsx`
  - `agents/base.py`
  - `agents/orchestrator.py`

## Symptom

Two related frontend/runtime issues were observed:

1. A document uploaded in another conversation appeared in a new conversation.
2. After choosing `cjb_v1`, every streaming chat returned the fallback answer:

```text
抱歉，处理您的请求时出现问题，请稍后重试。
```

Earlier, when a historical document was sent as the active document without a session link, the backend could also return:

```text
{"detail":"文档不属于当前会话或无权访问"}
```

The backend behavior was correct: explicit document chat must only accept a `doc_id` that is linked to the current `conv_id`. The frontend could still send mismatched state.

## Root Cause

1. When uploading with no active conversation, the frontend generated `crypto.randomUUID()` inline for `/documents/upload`, but did not persist that UUID as the current conversation. The uploaded document was linked to a temporary conversation, while later chat used another or empty `conv_id`.
2. The document list loaded with `scope=user`, then set `currentDoc` to a ready document. Sending a question used that `currentDoc` directly, without first attaching it to the active conversation.
3. Switching, deleting, or starting conversations cleared `currentDoc` but left `activeDocs` in some paths, so the visible material pills could drift from the actual request target.
4. Streaming chat did not consistently forward model selection. The document stream call omitted `modelType`, and the generic `/chat/stream` backend endpoint did not accept `model`, `auto_mode`, or related fields. Runtime fell back to the default DeepSeek/GLM providers, whose keys returned 401 in the container.
5. `ConfigPanel` fallback skills missed the required `isBuiltin` field, which blocked `npm run build` after TypeScript checking was enabled.
6. Follow-up: `/documents/chat/stream` received `model=cjb_v1`, but orchestrator model fallback still treated the request as fallback-eligible. A failed or circuit-open candidate could silently switch a manually selected model to another provider such as `glm-5.1`, whose runtime key was invalid, producing the same fallback answer after document retrieval succeeded.

## Fix

1. Added `ensureConversationId()` with a ref-backed current conversation cache, so upload, media upload, recent-file attach, and chat all reuse the same conversation even before React rerenders.
2. Added `ensureDocumentAttached()` and call it before document chat and when selecting recent files. This keeps the backend's strict session-link guard intact instead of weakening access control.
3. Centralized document workspace updates through `rememberDocumentInWorkspace()`, including ready-status updates for existing active docs.
4. Cleared `activeDocs` when switching, deleting, or starting a conversation, and made removing a material pill update `currentDoc` consistently.
5. Initial `scope=user` loading now only fills the recent-file list; it no longer auto-selects a historical ready document for a new conversation.
6. Existing conversation selection reloads session-bound documents with `scope=session&conv_id=...`.
7. Streaming requests now forward `modelType`, `permissionLevel`, and web-search settings. The backend `/chat/stream` endpoint now accepts and forwards `model`, `auto_mode`, `auto_policy`, `permission_level`, and `web_search_enabled`.
8. Added frontend and backend regression coverage for restored user-scope documents, upload-before-conversation flows, streaming model FormData, and `/chat/stream` parameter forwarding.
9. Added `isBuiltin: true` to `ConfigPanel` fallback skills so production build passes.
10. Added request-level `allow_model_fallback`. Auto mode keeps the existing fallback chain; manual model selection sets it to `false`.
11. Orchestrator now keeps manual model requests on the selected model, including when an old circuit-breaker state exists. Critic revision requests inherit the same fallback policy.

## Verification

```powershell
cd E:\pythonProject\DocFlow\DocFlow\frontend
npm test -- --run
npm run build

cd E:\pythonProject\DocFlow\DocFlow
.\.venv\Scripts\python.exe -m pytest tests/test_reasoning_streaming_api.py tests/test_document_chat_sources.py tests/test_document_list_api.py -q
```

Results:

- Frontend Vitest: 5 test files, 41 tests passed.
- Frontend production build: passed.
- Backend document chat/list/streaming regression: 14 passed.
- Runtime Docker sync: `docker compose up -d --build docflow`.
- Runtime smoke: `/chat/stream` with `model=cjb_v1` and `auto_mode=false` returned a normal `done` event with answer content.
- Follow-up regression: `tests/test_model_fallback.py` verifies manual model requests do not use fallback chains and still attempt the selected model even when the circuit breaker had opened.
- Follow-up regression: `tests/test_reasoning_streaming_api.py` verifies `/documents/chat/stream` with `model=cjb_v1&auto_mode=false` reaches orchestrator as `model=cjb_v1` and `allow_model_fallback=False`.

## Regression Notes

- Do not change `/documents/chat` or `/documents/chat/stream` back to owner-only access. The correct contract is: same user owns the document, and explicit document chat must have a current `document_session_links` row.
- If a frontend path can set `currentDoc`, it must either attach that document to the current conversation first or avoid sending it as `doc_id`.
- Stream and non-stream chat paths must carry the same model-selection contract; otherwise the UI can show one selected model while the backend calls another provider.
- Manual model selection is a strict provider choice. Do not use registry fallback chains unless `auto_mode=true`.
