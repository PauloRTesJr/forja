<p align="center">
  <img src="docs/media/banner.png" alt="Forja: one image in, a game-ready 3D asset out" width="100%">
</p>

<p align="center">
  <a href="https://github.com/PauloRTesJr/forja/actions/workflows/ci.yml"><img src="https://github.com/PauloRTesJr/forja/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/PauloRTesJr/forja/releases"><img src="https://img.shields.io/github/v/release/PauloRTesJr/forja?include_prereleases&color=ffad50&label=release" alt="Latest release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-cf9850" alt="Apache-2.0"></a>
  <img src="https://img.shields.io/badge/Windows%20%C2%B7%20macOS%20%C2%B7%20Linux-desktop%20%2B%20CLI-9fb1ba" alt="Windows, macOS and Linux">
  <img src="https://img.shields.io/badge/cloud-optional-86d8ad" alt="Cloud optional">
</p>

<p align="center">
  <a href="https://paulortesjr.github.io/forja/"><b>Website</b></a> ·
  <a href="https://github.com/PauloRTesJr/forja/releases"><b>Download</b></a> ·
  <a href="docs/install.md"><b>Get started</b></a> ·
  <a href="docs/README.md"><b>Docs</b></a> ·
  <a href="docs/cli.md"><b>CLI</b></a>
</p>

---

**Forja** (Portuguese for *forge*) turns a reference image into a game-ready 3D asset. Drop in a picture, and out comes a GLB with a low-poly mesh, a base color texture, baked normal and ambient occlusion maps, and LODs, ready for Godot, Unity, Unreal, Blender or the web.

It runs open models on **your own GPU**, on **another computer on your network**, or on **a cloud you configure**. No account, no subscription, no upload unless you ask for one.

<p align="center">
  <img src="docs/media/robot.gif" alt="A rendered robot blacksmith on the left becomes a spinning, textured 3D model on the right" width="100%">
</p>

<p align="center"><sub>A real run: this reference went through the <code>hero-character</code> preset on a 12 GB RTX 4070 Ti in 79 seconds. The model on the right is the GLB Forja wrote, back and all, spun on a turntable in Blender.</sub></p>

## ✨ What you get

<table>
<tr>
<td width="50%" valign="top">

🖼️ **One picture is enough.** Background removal, framing, shape, cleanup, low-poly, paint, bake, LODs: eight stages, zero clicks between them.

🎯 **Budgets, not vibes.** Presets from an untextured draft to a 30,000-triangle hero character, each with its triangle count and texture size.

🦴 **Rig it.** Characters can come out with a humanoid skeleton that game engines retarget to.

</td>
<td width="50%" valign="top">

🏠 **Local-first.** Open models on your GPU. A laptop or a Mac can borrow the desktop's GPU with a six-digit code.

☁️ **Cloud when you want it.** RunPod, Modal, ComfyUI, fal.ai or OpenRouter, with estimates before a job runs and hard spending limits.

📦 **Goes where your game is.** Export to GLB, FBX, OBJ, glTF, USDZ, STL and .blend, open in Blender, or drag straight into another app.

</td>
</tr>
</table>

<p align="center">
  <img src="docs/media/chest.gif" alt="A rendered treasure chest becomes a spinning, textured low-poly 3D model" width="100%">
</p>

<p align="center"><sub>Same thing for a prop: the <code>mobile-prop</code> preset, 5,000 triangles and a 1K texture.</sub></p>

## 🖥️ The app

<p align="center">
  <img src="docs/media/app.png" alt="Forja’s Generate tab with the anvil drop area on the left and the Mobile prop preset, local models, finishing options and Forge button on the right" width="100%">
  <br><sub>Generate workspace on <code>main</code> with the Mobile prop preset selected.</sub>
</p>

On **Generate**, drop a reference image onto the anvil or choose **Browse images**. Pick an **Asset preset** on the right, review the estimate, then click **Forge 1 asset**. Follow the job in **Queue** and open the finished model in **Library** to inspect the mesh, adjust materials or export it.

The `forja` CLI uses the same local service. The **Hero character** preset matches the reference colors by default. Use `--skip match` to keep the painter's output.

```console
$ forja generate robot.png --preset hero-character
  robot      bg                   done in 1.32s
  robot      frame                done in 0.09s
  robot      shape                done in 26.56s
  robot      cleanup              done in 2.58s
  robot      lowpoly              done in 1.45s
  robot      paint                done in 26.14s
  robot      match                done in 9.54s
  robot      bake                 done in 8.85s
  robot      lods                 done in 2.09s
  robot      export               done in 0.03s
  robot      lods                 LOD cracks: 0 open edges
✓ robot (hero-character) in 78.6s
```

## 🔥 How the forge works

```mermaid
flowchart LR
    A[🖼️ Your image] --> B[✂️ Cut out<br/><sub>BiRefNet</sub>]
    B --> C[🔲 Frame<br/><sub>1024 px</sub>]
    C --> D[🗿 Shape<br/><sub>TripoSG · Hunyuan3D-2mv</sub>]
    D --> E[🧹 Clean up]
    E --> F[🔻 Low-poly<br/><sub>to the preset's budget</sub>]
    F --> G[🎨 Paint<br/><sub>Hunyuan3D-2 Paint</sub>]
    G --> H[🔥 Bake<br/><sub>normal + AO</sub>]
    H --> I[📦 LODs + GLB]
```

A preset names stage *types*, never models, so a new model is a manifest plus an adapter and the rest of Forja doesn't change. CPU stages of one job overlap GPU stages of the next, so the GPU is never left waiting.

| Preset | Triangles | Texture | LODs | For |
|---|---|---|---|---|
| `draft` | as generated | none | none | Judging the shape before spending time on texture |
| `mobile-prop` | 5,000 | 1K + normal + AO | 50%, 25% | Props for mobile and the web (the default) |
| `environment-piece` | 15,000 | 2K + normal + AO | 50%, 25% | Buildings, rocks, set dressing |
| `hero-character` | 30,000 | 2K + normal + AO | 50%, 25% | Characters seen up close, optionally rigged |

Optional switches per job: match the reference colors, quad remesh and Smart UV Project through Blender, paint a denser mesh, and rig. Or write your own preset in YAML ([presets](docs/presets.md)).

## 🌍 Runs where your GPU is

| | Where | How |
|---|---|---|
| 🖥️ | **This computer** | An NVIDIA GPU, or a Mac's GPU for some stages; each model is marked runnable, runnable with offload, or remote-only for your hardware ([hardware guide](docs/hardware.md)) |
| 🔗 | **Another computer on your network** | Turn on sharing, type the six-digit code on the other machine ([sharing](docs/sharing.md)) |
| ☁️ | **A rented GPU** | The engine's Docker image, RunPod serverless and pods, Modal, a ComfyUI bridge ([cloud](docs/cloud.md)) |
| 🛒 | **A model hub** | Hosted models on fal.ai or OpenRouter, with a spending budget ([model hubs](docs/hubs.md)) |

Routing picks a provider per stage by price or speed, falls back when one is down, and never spends past your limits ([routing](docs/routing.md)).

## 🚀 Quick start

**Grab an installer** from [Releases](https://github.com/PauloRTesJr/forja/releases), or build from source. You need Git, [Go](https://go.dev/dl/), [uv](https://docs.astral.sh/uv/), Node.js 22 or newer with pnpm 10 (`corepack enable`), and `make` (on Windows, run it from Git Bash).

```sh
git clone https://github.com/PauloRTesJr/forja.git
cd forja
make setup      # Python, Go and Node dependencies
make desktop    # builds the core and starts the app
```

On first launch, choose **Set up models** on **Generate** or open **Models** from the top bar. Follow the hardware checks, review the licenses and install the models. Choose **Run the sample** to test the setup. You can change providers and spending limits in **Settings**.

Prefer a terminal?

```sh
make core
core/bin/forja setup             # install the models the presets need, then test them
core/bin/forja generate photo.png
```

No GPU? `forja config set models.stubs=true` turns on stub models: deterministic CPU stand-ins that run the whole pipeline. Their output is a placeholder, not a real asset, but everything else is real.

The full walk-through: [Install and first asset](docs/install.md).

## 🚧 Status

Forja is **pre-1.0** and works for its author: Windows with an NVIDIA GPU (built and tested on a 12 GB RTX 4070 Ti), with a Mac joining as a client of that GPU over the network. Unsigned Windows installers are on the [Releases](https://github.com/PauloRTesJr/forja/releases) page; the release workflow also builds macOS and Linux packages, which are not yet tested on those systems. Expect breaking changes until 1.0.

<details>
<summary><b>Everything that works today</b></summary>

- Four presets, from an untextured draft to a 30,000-triangle hero character ([presets](docs/presets.md)).
- Local models: BiRefNet (background removal), TripoSG and Hunyuan3D-2mv (shape), Hunyuan3D-2 Paint (texture). Install them from the app or the CLI; each gets its own Python environment ([models](docs/models.md), [hardware](docs/hardware.md)).
- Side and back views, and turnaround sheets split into views.
- A library that exports to GLB, FBX, OBJ, glTF, USDZ, STL and .blend, opens assets in Blender, and drags them into other apps ([library](docs/library.md)).
- Sharing a GPU with another computer by a six-digit pairing code ([sharing](docs/sharing.md)), and hosted models on fal.ai and OpenRouter with a spending budget ([model hubs](docs/hubs.md)).
- Rigging a character with UniRig or SkinTokens, with standard humanoid bone names that game engines retarget to, kept through the LODs and the FBX, glTF and .blend exports ([rigging](docs/rigging.md)).
- Quad remesh and Smart UV Project through Blender, and a bake in MikkTSpace tangents ([remesh and bake](docs/remesh.md)).
- Rented GPUs: the engine's Docker image, RunPod serverless and pods, Modal, and a ComfyUI bridge ([cloud](docs/cloud.md)); routing by price or speed, estimates before a job runs, an editable price table and hard spending limits ([routing](docs/routing.md)).
- A Mac running Hunyuan3D-2mv's shape on its GPU and sending the rest to another computer ([macOS](docs/macos.md)).
- `forja bench`: a measured benchmark suite with a regression check ([benchmarks](docs/bench.md)).
- Every feature from the command line too ([CLI](docs/cli.md)).

</details>

## 🧱 Under the hood

Three processes, each owning exactly one thing:

| Process | Language | Owns |
|---|---|---|
| `apps/desktop` | Electron, TypeScript, React, three.js | View state and rendering |
| `core` (`forja`) | Go, one static binary | Jobs, routing, config, secrets, the SQLite library, the object store |
| `engine` (`forja-engine`) | Python | Running stage batches on its GPUs: scheduling, VRAM, model workers |

Artifacts are content-addressed (BLAKE3), so a stage never runs twice within a job and a remote engine only receives the bytes it doesn't already have. More in [architecture](docs/contributing/architecture.md).

## 📚 Documentation

[docs/README.md](docs/README.md) lists every guide: using Forja, the hardware guide, and how to add a model, a stage type or a provider.

## 🤝 Contributing

New models, providers, presets and bug reports are all welcome. Start with [CONTRIBUTING.md](CONTRIBUTING.md). Commits are signed off under the [DCO](https://developercertificate.org/); there is no CLA. Report security problems privately as described in [SECURITY.md](SECURITY.md).

## ⚖️ License

Forja's own code is [Apache-2.0](LICENSE). Models are not part of Forja: install downloads each from its publisher, under its own license, which the Models screen shows before you accept it. Some are restricted; for example, the Hunyuan3D-2 license does not cover the EU, the UK or South Korea. Upstream model code with such a license is fetched at install time and never stored in this repository.

<p align="center"><sub>The robot and the chest above are original models made for this README, rendered in Blender and then run through Forja. Hammer responsibly. 🔨</sub></p>
