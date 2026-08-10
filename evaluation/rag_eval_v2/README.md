# rag-eval-v2 data intake

This directory intentionally contains no synthetic replacement for the production holdout.
Build the frozen dataset only from 200 reviewed, sanitized real-query JSONL records:

```powershell
.venv\Scripts\python.exe scripts\build_rag_eval_v2_dataset.py `
  --input <reviewed-real-queries.jsonl> `
  --output-dir evaluation\rag_eval_v2
```

Every record must include `id`, `query`, `type`, `tenant_id` (an anonymized tenant alias),
`modality`, `answerability`, `source="sanitized_real_query"`,
`sanitization_reviewed_by`, and retrieval gold fields. Raw identity fields are rejected.
The builder requires three or more tenant aliases and writes 80 calibration, 40 validation,
and 80 frozen-holdout cases plus content hashes. Until this manifest exists and is signed,
production release remains blocked.
