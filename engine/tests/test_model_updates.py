import json
from pathlib import Path

import pytest

from forja_engine.model_updates import apply_catalog, load_registry
from forja_engine.registry import Registry

# Bundled after 0.4.1. The engines up to it read the published catalog too, and refuse the whole
# update over a row they do not know, recommended fal models included.
UNLISTED = {"direct3d3", "direct3d3-texture", "kandinsky3d", "kandinsky3d-texture"}


def test_default_catalog_covers_every_real_model() -> None:
    bundled = Registry.load()
    path = Path(__file__).resolve().parents[2] / "core/internal/config/catalog.json"
    rows = json.loads(path.read_text())["local"]
    listed = {item["id"] for item in rows}
    assert listed >= {m.id for m in bundled.models.values() if not m.stub} - UNLISTED
    assert not listed & UNLISTED
    apply_catalog(bundled, rows)


def test_snapshot_is_stable_when_install_rebinds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "catalog.cache.json"
    monkeypatch.setenv("FORJA_MODEL_CATALOG", str(path))
    rows = [
        {"id": "triposg", "rank": 32, "defaults": {"steps": 28}},
        {"id": "draft", "base": "triposg", "rank": 7, "name": "Draft", "defaults": {"steps": 10}},
    ]
    path.write_text(json.dumps({"version": 1, "local": rows}))
    models = load_registry([]).models
    assert models["triposg"].rank == 32
    assert models["triposg"].params["steps"]["default"] == 28
    assert models["draft"].params["steps"]["default"] == 10
    assert models["draft"].adapter == models["triposg"].adapter
    assert models["draft"].license == models["triposg"].license
    path.write_text("broken")
    assert load_registry([]).models == models
    monkeypatch.setenv("FORJA_MODEL_CATALOG", str(tmp_path / "missing"))
    assert load_registry([]).models == Registry.load().models


def test_variant_replaces_only_pinned_weight_files() -> None:
    r = Registry.load()
    base = r.models["trellis2"]
    file = next(f["path"] for f in base.weights["files"] if f["path"].endswith(".safetensors"))
    weights = {"repo": "test/variant", "revision": "a" * 40, "sha256": {file: "b" * 64}}
    row = {"id": "variant", "base": "trellis2", "rank": 2, "weights": weights}
    variant = apply_catalog(r, [row]).models["variant"]
    assert variant.weights["files"] == [{"path": file, "sha256": "b" * 64}]
    original = variant.weights["extra"][-1]
    assert original["repo"] == base.weights["repo"]
    assert original["files"] == [f for f in base.weights["files"] if f["path"] != file]
    for path in ["pipeline.json", "../escape.onnx", "unknown.safetensors", "model.ckpt"]:
        weights["sha256"] = {path: "b" * 64}
        with pytest.raises(ValueError):
            apply_catalog(r, [row])


@pytest.mark.parametrize(
    "patch",
    [
        {"id": "../bad", "base": "triposg"},
        {"id": "missing"},
        {"base": "trellis2"},
        {"adapter": "evil:Run"},
        {"python": "run"},
        {"license": {"commercial": True}},
        {"defaults": {"steps": 0}},
        {"defaults": {"steps": True}},
        {"defaults": {"foo": 1}},
        {"id": "trellis2", "defaults": {"pipeline_type": "oops"}},
    ],
)
def test_invalid_catalog_is_rejected(patch: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        apply_catalog(Registry.load(), [{"id": "triposg", "rank": 13, **patch}])
