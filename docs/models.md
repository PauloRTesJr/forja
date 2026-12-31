# Models and licenses

Forja ships no model weights. Each model is described by a manifest (where its weights live, what it needs, what its license allows), and installing one downloads it from its publisher.

## Refresh the model catalog

When the desktop opens, it checks the [Forja catalog](../core/internal/config/catalog.json) on GitHub in the background. If it has changed, choose **Update** in the notice or **Models → Apply catalog update**. The badge stays on Models until the update is applied. The check skips GitHub under `offline-only` and stays quiet if the network is down.

Choose **Models → Update catalog** to refresh manually. In the CLI, `forja models check-catalog` only checks for changes and `forja models update-catalog` applies the latest local model options, fal.ai recommendations and default prices. Your pins, selected hub models, custom prices and installed weights stay in place. To use a newly recommended fal.ai model on an existing connection, add it from the hub catalog.

For local updates, install an engine with `forja-engine check-catalog` support once. The [desktop installer](install.md) ships the app and core separately from the engine. Local changes take effect when the engine is idle. Install a new variant like any other model. If the download or validation fails, Forja keeps the last good copy and works offline. To test a change offline, put a complete `catalog.json` next to `config.toml` and use the same button. Remove that file to resume updates from GitHub.

## The models

| Model | id | Stage | License | VRAM | Disk | Runs on |
|---|---|---|---|---|---|---|
| BiRefNet (general) | `birefnet` | Background removal | MIT | 8 GB¹ | 3.8 GB | NVIDIA, CPU (a Mac's included) |
| BiRefNet lite | `birefnet-lite` | Background removal | MIT | 0.8 GB | 3.1 GB | NVIDIA, CPU (a Mac's included) |
| Pixal3D | `pixal3d` | Shape | MIT⁴ | 18 GB (needs 10) | 25.8 GB | NVIDIA, Linux⁵ |
| TRELLIS.2 | `trellis2` | Shape | MIT⁴ | 24 GB (needs 24) | 16.1 GB | NVIDIA⁵ |
| TripoSG | `triposg` | Shape | MIT | 8 GB (needs 8) | 12.5 GB | NVIDIA |
| Direct3D-V3 1.1 | `direct3d3` | Shape | MIT and Tencent FlashVDM⁶ | 12 GB⁷ (needs 10) | 48.3 GB | NVIDIA, Linux⁵ |
| Kandinsky3D | `kandinsky3d` | Shape | Apache-2.0⁸ | 16 GB (needs 14) | 26.0 GB | NVIDIA⁹ |
| Pixal3D multi-view | `pixal3d-mv` | Shape, from the front plus side and back views | MIT⁴ | 18 GB (needs 10) | 18.8 GB | NVIDIA, Linux⁵ |
| Hunyuan3D-2mv (turbo) | `hunyuan3d2-mv` | Shape, from the front plus side and back views | Tencent Hunyuan 3D 2.0 Community² | 6 GB (needs 6) | 5.0 GB | NVIDIA, Apple Silicon (experimental: [macOS](macos.md)) |
| TRELLIS.2 Paint | `trellis2-texture` | Texture (base color, roughness, metallic) | MIT⁴ | 24 GB (needs 24) | 8.0 GB | NVIDIA⁵ |
| Hunyuan3D-2 Paint (turbo) | `hunyuan3d2-paint` | Texture (base color) | Tencent Hunyuan 3D 2.0 Community² | 12.5 GB (needs 10) | 23.1 GB | NVIDIA |
| Direct3D-V3 Paint | `direct3d3-texture` | Texture (base color) | MIT⁶ | 12 GB⁷ (needs 10) | 9.7 GB | NVIDIA, Linux⁵ |
| Kandinsky3D Paint | `kandinsky3d-texture` | Texture (base color, roughness, metallic) | Apache-2.0 | 14 GB⁹ (needs 10) | 34.1 GB | NVIDIA |
| SkinTokens (TokenRig) | `skintokens` | Rig ([rigging](rigging.md)) | MIT | 14 GB (needs 14) | 8.1 GB | NVIDIA |
| UniRig | `unirig` | Rig ([rigging](rigging.md)) | MIT³ | 8.7 GB (needs 8) | 10.7 GB | NVIDIA |

Within a stage, the list runs from the highest-ranked model down: a job gets the best one ready, so installing Pixal3D or TRELLIS.2 upgrades every preset where they fit. VRAM is the peak at default settings; "needs" is the least the model runs in at all. The engine replaces these figures with the peaks it measures on your GPU. The [hardware guide](hardware.md) says what runs on 8, 12, 16 and 24 GB.

1. BiRefNet's figure is what ONNX Runtime's CUDA arena grows to on a 12 GB card, because cuDNN sizes its workspace to the free memory. It runs in much less.
2. Commercial use is allowed, with limits: the license does not cover the EU, the UK or South Korea, and above 1 million monthly active users a separate license is needed. Forja shows these terms; it does not block by location.
3. UniRig's upstream tree, fetched at install time, also carries the Michelangelo shape encoder under GPL-3.0.
4. Their image encoder is Meta's DINOv3, under the DINOv3 License: commercial use is allowed, but not military, weapons or other uses that trade controls forbid. Its weights are gated on Hugging Face: accept the license on [its page](https://huggingface.co/facebook/dinov3-vitl16-pretrain-lvd1689m) and set `HF_TOKEN` before installing.
5. Upstream tests these on Linux. Their CUDA extensions are built at install; Pixal3D's NATTEN does not build on Windows, so Forja does not offer to install Pixal3D there: a Windows computer sends it to a Linux one ([sharing](sharing.md), [cloud](cloud.md)). Disk figures are estimates until measured.
6. Direct3D-V3 refines a coarse mesh from its companion VecShape, which carries code under Tencent's FlashVDM license: the shape model has the limits of note 2. The paint model does not use VecShape. Both read the image with Meta's DINOv3 ViT-H+, under the terms of note 4 and gated on [its own page](https://huggingface.co/facebook/dinov3-vith16plus-pretrain-lvd1689m).
7. An estimate: upstream publishes no figure and Forja has not measured one yet. Loading the shape model reads a 15 GB file into system RAM, so plan for 32 GB of it. Its upstream first turns the image into a normal map with a model licensed for research only; Forja leaves that step out, which upstream supports.
8. Its image encoder is Meta's DINOv3 ViT-H+, under the terms of note 4 and gated on [its own page](https://huggingface.co/facebook/dinov3-vith16plus-pretrain-lvd1689m). Its upstream tree, fetched at install time, carries one NVIDIA source file under the CUDA EULA.
9. Neither Kandinsky3D model has run in Forja on a GPU yet. The shape figure is what upstream measured with each model on the GPU for its own step; upstream tested it on Linux and on Windows with a 16 GB card, and warns that a very detailed object may need more. Its CUDA extensions are built at install. The paint figure is an estimate. Loaded into system RAM, the shape models take about 16 GB and the painter about 14 GB, so plan for a computer with 32 GB.

Kandinsky3D Paint needs neither Blender nor the CUDA toolkit: Forja ray casts the six geometry views upstream renders in Blender, and takes the denoiser off the GPU before the views are decoded, which upstream's own offload does not. With less than 14 GB for models it moves the denoiser to the GPU one block at a time, slower.

Hunyuan3D-2 Paint draws its six views at 512 px, so Forja enlarges each 4x with Real-ESRGAN (BSD-3-Clause, a 67 MB file fetched with the model) before baking them, and seeds the painting with the job's seed, so a different seed gives a different texture. A model installed before the upscaler was added keeps working and paints unsharpened, with a note on the job, until you repair it on the Models screen; the `upscale` parameter turns the sharpening off.

The stub models (`stub-background`, `stub-shape`, `stub-paint`, `stub-rig`) are deterministic CPU stand-ins for tests and machines without a GPU. They are used only when `models.stubs = true`.

## Install, repair and remove

In the app, the Models screen lists every model with its status, where it runs, its cost and its license, and installs, repairs or removes it. From a terminal:

```sh
forja models ls                      # this computer's models; --all adds other providers'
forja models checks triposg          # what this computer still needs for it
forja models checks --stage mesh.remesh  # what it needs to run a stage type itself (Blender)
forja models fix <check>             # run a check's fix, such as installing the CUDA toolkit
forja models install triposg         # build its environment and fetch its weights
forja installs ls                    # installs, removals and fixes, running and recent
forja installs watch <task>          # follow one; forja installs cancel <task> stops it
forja models rm triposg              # remove its weights, and its environment once unused
```

Installing again repairs a model. `--provider <id>` installs on another computer you added ([sharing](sharing.md)).

An install runs these steps, each reported live:

1. **Check this computer**: the driver, and for models that compile GPU code, the CUDA toolkit and C++ compiler. Fixes install software, so the engine runs them only for a caller on its own computer.
2. **Python environment**: one per model family, built with uv, so models never share or break each other's dependencies.
3. **Model code**: upstream code, downloaded from a pinned commit and checked against its sha256. Code with a restrictive license is fetched here, never shipped with Forja.
4. **GPU extensions**: compiled against the environment's PyTorch.
5. **Weights**: downloaded at a pinned revision and checked by sha256. A gated Hugging Face repository needs your token in the `HF_TOKEN` environment variable.
6. **Test on this device**: imports the model and touches the GPU.

Every step can be resumed: an interrupted install continues when you run it again.

## Licenses

The Models screen shows each model's license, whether it allows commercial use, and its restrictions. A model whose license is custom (`LicenseRef-...`), non-commercial or restricted asks you to accept it once before installing; Forja records the acceptance and its time in your library. From the CLI, `forja models install` asks, and `--accept-license` accepts for scripts.

When a job runs inside a project (a folder with `forja.toml`), the asset copied into the project comes with a `<name>.forja.json` file that lists each stage's model and license, so provenance travels with the file.

## Pick the model for a stage

```sh
forja models pin shape triposg       # always use TripoSG for shape when a preset leaves it open
forja models unpin shape             # back to the highest-ranked ready model
```

The full order of choice is in [presets](presets.md#which-model-a-stage-uses).

## Models from a folder

A model package adds a model that is not in Forja's catalog: a folder with the family's `family.yaml`, a `manifests/` folder and the adapter. Add its full path to `config.toml`, restart the core (`forja daemon stop`, or quit the app), then install it like any other:

```toml
[engine]
manifest_dirs = ["/home/you/forja-models/mymodel"]
```

An adapter is code that runs on your computer with your permissions, in its own process but not in a sandbox. Add only packages whose source and author you trust. Writing one is covered in [adding a model](contributing/adding-a-model.md).

Hosted models (fal.ai, OpenRouter) are covered in [model hubs](hubs.md).
