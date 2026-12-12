"""Data-only changes to bundled adapters. A variant keeps its base model's license and layout."""

from __future__ import annotations

import json
import logging
import os
from dataclasses import replace
from functools import cache
from pathlib import Path, PureWindowsPath
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from forja_engine.registry import Manifest, Registry


class Weights(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    repo: str = Field(pattern=r"^[a-zA-Z0-9_-]+/[a-zA-Z0-9_-][a-zA-Z0-9._-]*$")
    revision: str = Field(pattern=r"^[a-f0-9]{40}$")
    sha256: dict[str, str] = Field(min_length=1)

    def for_base(self, base: Manifest) -> dict[str, Any]:
        original = base.weights
        files = {f["path"]: f for f in original.get("files", [])}
        selected = []
        for path, digest in self.sha256.items():
            if path not in files or not path.endswith((".safetensors", ".onnx")):
                raise ValueError(f"{base.id}: cannot replace {path!r}")
            if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
                raise ValueError(f"{path}: expected a SHA-256 digest")
            selected.append({"path": files.pop(path)["path"], "sha256": digest})
        # Configuration files and all other weights still come from the original pinned sources.
        extra = list(original.get("extra", []))
        if files:
            extra.append(
                {
                    "repo": original["repo"],
                    "revision": original["revision"],
                    "dir": ".",
                    "files": list(files.values()),
                }
            )
        return {
            "hub": "huggingface",
            "repo": self.repo,
            "revision": self.revision,
            "files": selected,
            "extra": extra,
        }


class LocalModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]*$", max_length=96)
    base: str | None = Field(default=None, min_length=1)
    rank: int = Field(ge=0, le=1000000)
    name: str | None = Field(default=None, min_length=1)
    description: str | None = None
    vram_gb: float | None = Field(default=None, gt=0, le=100000)
    disk_gb: float | None = Field(default=None, gt=0, le=100000)
    defaults: dict[str, str | bool | int | float] = Field(default_factory=dict)
    weights: Weights | None = None

    def apply(self, base: Manifest) -> Manifest:
        params = base.params.copy()
        for key, value in self.defaults.items():
            spec = params.get(key, {})
            types = {"integer": (int,), "number": (int, float), "boolean": (bool,), "string": (str,)}
            if (
                type(value) not in types.get(spec.get("type", ""), ())
                or ("enum" in spec and value not in spec["enum"])
                or ("minimum" in spec and value < spec["minimum"])
                or ("maximum" in spec and value > spec["maximum"])
            ):
                raise ValueError(f"{self.id}: invalid default for {key!r}")
            params[key] = {**spec, "default": value}
        changes = self.model_dump(exclude_none=True, exclude={"base", "defaults", "weights"})
        if self.weights:
            if not self.base:
                raise ValueError(f"{self.id}: new weights require a new model id and base")
            changes["weights"] = self.weights.for_base(base)
        return replace(base, params=params, **changes)


def apply_catalog(registry: Registry, rows: Any) -> Registry:
    models = registry.models.copy()
    seen: set[str] = set()
    for item in TypeAdapter(list[LocalModel]).validate_python(rows):
        if (
            item.id in seen
            or ".." in item.id
            or item.id.endswith(".")
            or PureWindowsPath(item.id).is_reserved()
        ):
            raise ValueError(f"invalid or duplicate catalog id {item.id!r}")
        seen.add(item.id)
        base = registry.models.get(item.base or item.id)
        if base is None or base.id not in registry.bundled_ids:
            raise ValueError(f"{item.id}: expected a bundled model as base")
        if item.base is not None and item.id in registry.models:
            raise ValueError(f"{item.id}: variant would replace an existing model")
        models[item.id] = item.apply(base)
    return Registry(list(models.values()))


@cache
def _snapshot(path: str) -> Any:
    # A running engine must keep the same catalog even when it rebinds after an install.
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    if doc["version"] != 1:
        raise ValueError("unknown catalog version")
    return doc["local"]


def load_registry(dirs: list[Path]) -> Registry:
    registry = Registry.load(dirs)
    path = os.environ.get("FORJA_MODEL_CATALOG")
    if path:
        try:
            return apply_catalog(registry, _snapshot(path))
        except (OSError, KeyError, TypeError, ValueError) as exc:
            logging.getLogger(__name__).warning("Using bundled models: %s", exc)
    return registry
