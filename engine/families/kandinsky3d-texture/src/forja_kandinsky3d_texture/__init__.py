"""Kandinsky3D's painter (Apache-2.0), Sber: six views of base color, roughness and metallic at
once from the reference and the mesh's geometry, projected onto its UVs.

The upstream sources are fetched at install time and put on the path; weights come from
ai-forever/Kandinsky3D-tex at a pinned revision. Three things differ from upstream's own call:
the geometry passes come from Embree instead of Blender (see views.py), the reference is never
cut out here (upstream would fetch RMBG-2.0, non-commercial, as remote code), and the denoiser
leaves the GPU before the views are decoded.
"""

from __future__ import annotations

import gc
import importlib
import json
import math
import os
import sys
import types
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import numpy as np
import trimesh
from PIL import Image

from forja_engine.ops import mesh as mesh_ops
from forja_engine.sdk import (
    Adapter,
    ArtifactKind,
    Capabilities,
    Device,
    StageContext,
    StageOutput,
    StageType,
)

GB = 1 << 30
VIEWS = 6
#: Upstream's first camera looks from +X, and Forja's meshes face +Z.
FRONT_YAW = 90.0


def upstream() -> tuple[Any, Any, Any]:
    """The painter's pipeline, its denoiser and its projection.

    Importing upstream's `pipelines` package also imports the shape pipeline, whose CUDA kernels
    the painter does not use: an empty stand-in for that package leaves them out, so this family
    installs without the CUDA toolkit or a compiler.
    """
    import kandinsky3d

    root = Path(next(iter(kandinsky3d.__path__)))
    for package in ("pipelines", "models/transformers"):
        name = "kandinsky3d." + package.replace("/", ".")
        if name not in sys.modules:
            stand_in = types.ModuleType(name)
            stand_in.__path__ = [str(root / package)]
            sys.modules[name] = stand_in
    pipeline = importlib.import_module("kandinsky3d.pipelines.kandinsky3d_texture")
    denoiser = importlib.import_module("kandinsky3d.models.transformers.cogview_texture")
    projection = importlib.import_module("kandinsky3d.texture_projection")
    return pipeline.Kandinsky3DTexturePipeline, denoiser.Kandinsky3DTextureTransformer, projection.run_def


def cutout(path: Any) -> Image.Image:
    img = Image.open(path).convert("RGBA")
    if img.getchannel("A").getextrema()[1] == 0:
        raise ValueError("kandinsky3d-texture: the cut-out shows no subject")
    return img


def rotate_y(mesh: trimesh.Trimesh, degrees: float) -> None:
    if degrees:
        mesh.apply_transform(trimesh.transformations.rotation_matrix(math.radians(degrees), [0, 1, 0]))


def place(pipe: Any, device: Any, offload: bool) -> None:
    """Puts the models on the GPU, each only while it works; `offload` is for a small GPU."""
    if offload:
        # One block of the denoiser at a time, the next one already on its way: the same
        # arithmetic as keeping it whole, for the time the weights take to cross the bus.
        pipe.transformer.enable_group_offload(
            onload_device=device,
            offload_type="block_level",
            num_blocks_per_group=1,
            use_stream=True,
        )
        pipe.vae.to(device)
        pipe.vae.enable_tiling()
        return
    pipe.enable_model_cpu_offload(device=device)
    # Upstream declares "vae->transformer->vae", but diffusers counts each model once, so the
    # denoiser would stay on the GPU while the views are decoded: 12 GB more at the peak.
    vae, transformer = pipe._all_hooks
    vae.hook.prev_module_hook = transformer


class KandinskyTexture(Adapter):
    version = "1"

    def __init__(self) -> None:
        self.pipe: Any = None
        self.project: Any = None
        self.torch: Any = None

    def capabilities(self) -> Capabilities:
        return Capabilities(tasks=(StageType.TEXTURE,), devices=(Device.CUDA,), vram_bytes=14 * GB)

    def load(self, device: Device, dtype: str = "bf16") -> None:
        # The allocator upstream sets on each system: Windows has no expandable segments.
        allocator = "backend:cudaMallocAsync" if sys.platform == "win32" else "expandable_segments:True"
        os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", allocator)
        import torch
        from diffusers import AutoencoderKL, FlowMatchEulerDiscreteScheduler

        if self.weights_dir is None:
            raise RuntimeError("kandinsky3d-texture: no weights folder; run forja models install")
        self.torch = torch
        pipeline, denoiser, self.project = upstream()
        # bf16 whatever the worker asks for: upstream refuses fp16, which overflows here.
        options = {"torch_dtype": torch.bfloat16, "local_files_only": True}
        index = json.loads((self.weights_dir / "model_index.json").read_text(encoding="utf-8"))
        self.pipe = pipeline(
            denoiser.from_pretrained(str(self.weights_dir / "transformer"), **options),
            AutoencoderKL.from_pretrained(str(self.weights_dir / "vae"), **options),
            FlowMatchEulerDiscreteScheduler.from_pretrained(
                str(self.weights_dir / "scheduler"), local_files_only=True
            ),
            **{k: v for k, v in index.items() if not k.startswith("_") and not isinstance(v, list)},
        )
        self.pipe.set_progress_bar_config(disable=True)
        place(self.pipe, torch.device("cuda"), self.offload)

    def unload(self) -> None:
        self.pipe = None
        gc.collect()
        if self.torch is not None:
            self.torch.cuda.empty_cache()

    @contextmanager
    def _each_call(self, ctx: StageContext, count: int, total: int) -> Iterator[None]:
        """Progress and cancellation from a denoiser upstream samples without a callback."""
        calls = 0

        def before(*_: Any) -> None:
            nonlocal calls
            ctx.check_cancel()
            ctx.progress(min(calls, count), total)
            calls += 1

        hook = self.pipe.transformer.register_forward_pre_hook(before)
        try:
            yield
        finally:
            hook.remove()

    def run(self, ctx: StageContext) -> list[StageOutput]:
        from forja_kandinsky3d_texture import views

        torch, pipe = self.torch, self.pipe
        mesh = mesh_ops.load(ctx.input(ArtifactKind.MESH_GLB).path)
        image = cutout(ctx.input(ArtifactKind.IMAGE_PNG).path)
        yaw = float(ctx.params.get("yaw_degrees", 0)) + FRONT_YAW
        rotate_y(mesh, yaw)
        uv = getattr(mesh.visual, "uv", None)
        if uv is None or len(uv) != len(mesh.vertices):
            mesh = mesh_ops.unwrap(mesh)
        steps = int(ctx.params.get("steps", 20))
        guidance = float(ctx.params.get("guidance_scale", 2.5))
        material_guidance = float(ctx.params.get("material_guidance_scale", 1.5))
        calls = steps * (2 if max(guidance, material_guidance) > 1 else 1)

        bundles, normals, positions = views.render(mesh, pipe.config.render_resolution)
        image = pipe._align_image_to_depth(
            image, [b["depth"] for b in bundles], size=pipe.config.canvas_height // pipe.config.n_rows
        )
        ctx.check_cancel()
        # The encoder samples from torch's global generator, so that is the one to seed.
        torch.manual_seed(ctx.seed)
        with self._each_call(ctx, calls, calls + 1):
            painted = pipe.generate_texture_maps(
                image,
                position_maps=positions,
                normal_maps=normals,
                num_inference_steps=steps,
                guidance_scale=guidance,
                material_guidance_scale=material_guidance,
            )
        ctx.progress(calls, calls + 1)
        ctx.check_cancel()
        # The material sheet holds metallic in red and roughness in green.
        tiles = [
            np.concatenate([color, material[..., 1:2], material[..., :1]], axis=-1)
            for color, material in zip(
                pipe._split_contact_sheet(painted.albedo[0]),
                pipe._split_contact_sheet(painted.material[0]),
                strict=True,
            )
        ]
        texels, _, _ = self.project(
            mesh,
            tiles,
            bundles,
            int(ctx.params.get("texture_size", 2048)),
            pipe._execution_device,
            [1.0] * VIEWS,
        )
        del painted
        rotate_y(mesh, -yaw)
        orm = np.dstack([np.full(texels.shape[:2], 255, np.uint8), texels[..., 3], texels[..., 4]])
        out = mesh_ops.textured(
            mesh,
            Image.fromarray(texels[..., :3], "RGB"),
            roughness=1.0,
            metallic=1.0,
            metallic_roughness=Image.fromarray(orm, "RGB"),
        )
        path = mesh_ops.save(out, ctx.out_dir / "textured.glb")
        ctx.progress(calls + 1, calls + 1)
        return [StageOutput(path, ArtifactKind.MESH_GLB)]
