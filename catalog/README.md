# Catalog

The official list of models Forja knows. It may move to its own repository (`forja-catalog`) later; the layout is meant to move with it.

```text
index.json                  one entry per official manifest: id, stage types, license, sha256
schema/manifest.schema.json what a model manifest may contain
schema/family.schema.json   what a family.yaml may contain
```

The manifests themselves live in the engine for now, at `engine/src/forja_engine/manifests/`, so every engine ships with them. Their families live in `engine/families/`. A model from anywhere else arrives as a model package (see `templates/adapter/`).

## Rules a manifest must meet

The engine's tests (`engine/tests/test_catalog.py`) enforce these on every bundled manifest and family:

- License metadata: an SPDX id (or `LicenseRef-<name>`), whether commercial use is allowed, and, for every model that is not a stub, a URL to the terms at a pinned revision. Restrictions (territories, user counts) are listed in plain words.
- Pinned downloads: weights at a 40-character commit `revision`, with a `sha256` for each large file; upstream code at one commit, with the archive's `sha256`.
- Only known fields and values: stage types, views, backends and parameter types from the schema.

Non-commercial models may be listed, and are always flagged by `license.commercial: false`. Weights are never bundled: install downloads them from the publisher.

## The index

`index.json` is generated from the manifests. After adding or changing one, rebuild it:

```sh
cd engine
uv run python -m forja_engine.catalog          # rewrite catalog/index.json
uv run python -m forja_engine.catalog --check  # exit 1 when it is stale
```

`make check` fails while the index is stale.

## Updating recommendations without a release

Edit [catalog.json](../core/internal/config/catalog.json) on `main`. The desktop compares this file to the active catalog at startup. It offers **Update** when they differ. The CLI can check without applying changes with `forja models check-catalog`. The generated index above describes the bundled adapters and stays separate.

1. For a preview, put a copy of the file next to your user `config.toml`. Run `forja models update-catalog` or choose **Models → Update catalog**. Check `forja models ls` and `forja prices ls`. Remove the preview file when done.
2. Publish the validated JSON on `main`. Users can now refresh it. To roll back, restore the previous file and refresh again.

Keep `version` at 1. The whole document is limited to 1 MiB. The core checks the file and asks the installed engine to validate local changes before replacing `catalog.cache.json`. A missing or invalid cache falls back to the bundled catalog. The app never uploads settings or keys to GitHub.

- `fal` lists supported endpoint IDs and positive ranks. Add only endpoints that map to a Forja stage. A new connection starts with this list. Existing connections keep their choices and see new recommendations first when browsing.
- OpenRouter has no list here: a connection starts with every model it lists that Forja can use. Do not add a new top-level field for one, since installed versions refuse a catalog with a field they do not know.
- `prices` supplies default USD rates per `generation`, `second` or `hour`. Use `views_usd` for the price of a generation with side views. User settings have priority.
- `local` sets each bundled model's `rank` and optionally `name`, `description`, `vram_gb`, `disk_gb` and `defaults`. Values must fit the adapter's parameter definitions. Omitted bundled models keep their original settings. Do not list a model that released engines lack: they refuse the whole update over an ID they do not know, and `main` reaches them at once. Leave it out, so its manifest's rank applies, and name it in `UNLISTED` in `engine/tests/test_model_updates.py`.

To offer a local variant, add a row like this to `local`.

```json
{ "id": "triposg-draft", "base": "triposg", "rank": 7, "name": "TripoSG Draft", "defaults": { "steps": 17 } }
```

A variant has its own installation and inherits the base adapter, hardware support, license and file layout. Use a new ID for each set of weights and keep published variants available so existing installs remain manageable. For a checkpoint under the same license, a variant may supply `weights` with a Hugging Face `repo`, a 40-character commit `revision` and a `sha256` object mapping existing ONNX or safetensors file paths to their digests. The original manifest supplies all other files. Installation remains explicit. A new inference implementation still needs a reviewed adapter or a separate model package.

## Adding a model to the catalog

1. Build and test it as a model package from `templates/adapter/`.
2. Move its family folder to `engine/families/<family>/` and its manifest to `engine/src/forja_engine/manifests/`.
3. Add the adapter's path to the `mypy` list in the Makefile, rebuild the index, and run `make check`.
4. Open a pull request. Catalog adapters are reviewed before merge: they run on users' machines as ordinary code.

The steps in full are in `docs/contributing/adding-a-model.md`.
