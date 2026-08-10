from pathlib import Path
from typing import Optional


def _env_value(path: Path, key: str) -> Optional[str]:
    prefix = f"{key}="
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped.startswith(prefix):
            return stripped[len(prefix):]
    return None


def test_env_example_enables_multimodel_registry():
    env_example = Path(__file__).resolve().parents[1] / ".env.example"

    models = _env_value(env_example, "MODELS")
    assert models

    names = {entry.split(":", 1)[0] for entry in models.split(",") if entry}
    assert {
        "deepseek-v4-flash",
        "deepseek-v4-pro",
        "glm-5.1",
        "cjb_v1",
        "cjb_flash",
    }.issubset(names)
    assert _env_value(env_example, "DEFAULT_MODEL") == "deepseek-v4-flash"
