"""Config file loading and layered resolution (PRODUCT.md §12, CFG-002, CFG-008).

Precedence (highest wins): runtime overrides > environment variables > config file >
built-in defaults. JSON is always supported; YAML requires the optional ``yaml``
extra and is imported only when a YAML file is loaded.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

from obslog.config.env import env_mapping
from obslog.config.schema import Config


def load_file(path: str | Path) -> dict[str, object]:
    """Load a ``.json``/``.yaml``/``.yml`` config file into a mapping."""
    p = Path(path)
    text = p.read_text(encoding="utf-8")
    suffix = p.suffix.lower()

    if suffix in (".yaml", ".yml"):
        try:
            import yaml
        except ImportError:
            raise ImportError(
                "YAML config requires the optional dependency: pip install obslog-sdk[yaml]"
            ) from None
        data = yaml.safe_load(text)
    elif suffix == ".json":
        data = json.loads(text)
    else:
        raise ValueError(f"unsupported config file type {p.suffix!r}; use .yaml, .yml, or .json")

    if not isinstance(data, Mapping):
        raise ValueError("config file must contain a mapping at the top level")
    return dict(data)


def resolve(
    *,
    file: str | Path | None = None,
    use_env: bool = True,
    overrides: Mapping[str, object] | None = None,
) -> Config:
    """Merge defaults < file < env < overrides into a validated :class:`Config`."""
    merged: dict[str, object] = {}
    if file is not None:
        merged.update(load_file(file))
    if use_env:
        merged.update(env_mapping())
    if overrides:
        merged.update({k: v for k, v in overrides.items() if v is not None})
    return Config.from_mapping(merged)
