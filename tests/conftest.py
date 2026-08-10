"""Hermetic test defaults; deployed DocFlow defaults to MySQL."""
from __future__ import annotations

import os


os.environ.setdefault("DOCFLOW_RELATIONAL_BACKEND", "sqlite")
os.environ.setdefault("DOCFLOW_REQUIRE_MYSQL", "0")
