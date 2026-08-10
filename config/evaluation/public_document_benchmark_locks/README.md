# Public benchmark lock manifests

Run `scripts/prepare_public_document_benchmark.py` after legally acquiring and normalizing a dataset. The script writes a reviewable lock file here containing dataset/version/source/license, explicit acceptance state, artifact SHA-256, fixed seed, and smoke/release sample IDs.

Do not commit archives, document bodies, credentials, local paths, or derived training data. A dataset without a checked-in lock file is not eligible for a comparable Release run.
