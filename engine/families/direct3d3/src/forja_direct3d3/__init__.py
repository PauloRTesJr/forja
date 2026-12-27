"""Direct3D-V3 1.1 (MIT), Nanjing University and DreamTech: diffusion over the signed distance
grid itself, with no latent space, so fine relief survives. Two models share it: the shape, a
cascade that refines a coarse mesh from VecShape, and the albedo, painted on a given mesh.

The upstream sources are fetched at install time and put on the path; weights come from
wushuang98/Direct3D-V3-1.1 and wushuang98/VecShape at pinned revisions, plus Meta's DINOv3
(gated on Hugging Face, under the DINOv3 License) and DINOv2 image encoders. Everything loads
from those local files: upstream would fetch the encoders by name, and BiRefNet as remote code
to cut out a background Forja already removed.

Upstream's command first turns the reference into a normal map with Qwen-Image-2.1-Turbo, whose
license is for research only. That step is left out: both models read the reference itself,
upstream's own --no-enhance.
"""

from __future__ import annotations

import gc
import math
import os
from collections.abc import Iterator
from contextlib import contextmanager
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
# Folders inside the weights folder, as the manifests name them.
DINOV3, DINOV2, VECSHAPE = "dinov3", "dinov2", "vecshape"
RESOLUTIONS = (512, 1024, 1536)
#: Tokens a stage may use when the model exceeds the VRAM budget. Memory grows with them;
#: upstream's default is 180,000.
OFFLOAD_TOKENS = 100_000


def cutout(path: Any) -> Image.Image:
    """The reference as upstream takes one whose background is already removed."""
    img = Image.open(path).convert("RGBA")
    if img.getchannel("A").getextrema()[1] == 0:
        raise ValueError("direct3d3: the cut-out shows no subject")
    return img


def rotate_y(mesh: trimesh.Trimesh, degrees: float) -> None:
    if degrees:
        mesh.apply_transform(trimesh.transformations.rotation_matrix(math.radians(degrees), [0, 1, 0]))


def sequential(base: type) -> type:
    """Upstream's pipeline, with each denoiser on the GPU only for its own stage."""

    class Sequential(base):  # type: ignore[valid-type, misc]
        def to(self, device: Any) -> Any:
            """Picks the device; upstream's moves every denoiser there at once."""
            import torch

            self.device = torch.device("cuda", torch.cuda.current_device())
            return self

        def _read_config(self, filename: str) -> Any:
            """Without the albedo model when the shape is loaded: upstream loads any the index names."""
            config = super()._read_config(filename)
            if self._stages:
                config = {k: v for k, v in config.items() if not k.startswith("texture_transformers_")}
            return config

        def remove_background(self, image: Any) -> Any:
            """The reference as it is: Forja's own stage already cut it out."""
            return image

        @contextmanager
        def on_gpu(self, model: Any) -> Iterator[None]:
            import torch

            model.to(self.device)
            try:
                yield
            finally:
                model.cpu()
                torch.cuda.empty_cache()

        def _generate_stage(self, vertices: Any, faces: Any, pixels: Any, stage: int, *args: Any) -> Any:
            with self.on_gpu(self._denoisers[stage][1]):
                return super()._generate_stage(vertices, faces, pixels, stage, *args)

        def texture_mesh(self, *args: Any, **kwargs: Any) -> Any:
            with self.on_gpu(self._texture_stage[1]):
                return super().texture_mesh(*args, **kwargs)

    return Sequential


class _Direct3D(Adapter):
    version = "1"
    task: StageType

    def __init__(self) -> None:
        self.pipe: Any = None
        self.torch: Any = None

    def capabilities(self) -> Capabilities:
        return Capabilities(tasks=(self.task,), devices=(Device.CUDA,), vram_bytes=12 * GB)

    def _pipeline(self, stages: tuple[int, ...]) -> Any:
        os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")
        import torch
        from direct3d import Direct3DV3Pipeline

        if self.weights_dir is None:
            raise RuntimeError("direct3d3: no weights folder; run forja models install")
        self.torch = torch
        pipe = sequential(Direct3DV3Pipeline)(
            str(self.weights_dir),
            image_encoder=str(self.weights_dir / DINOV3),
            torch_dtype=None,  # the checkpoint's own, bf16
            revision=None,
            local_files_only=True,
            stages=stages,
        )
        return pipe.to("cuda")

    def unload(self) -> None:
        self.pipe = None
        gc.collect()
        if self.torch is not None:
            self.torch.cuda.empty_cache()

    @contextmanager
    def _each_call(self, ctx: StageContext, model: Any, count: int, total: int) -> Iterator[None]:
        """Progress and cancellation from a denoiser upstream samples without a callback."""
        calls = 0

        def before(*_: Any) -> None:
            nonlocal calls
            ctx.check_cancel()
            ctx.progress(min(calls, count), total)
            calls += 1

        hook = model.register_forward_pre_hook(before)
        try:
            yield
        finally:
            hook.remove()


class Direct3DShape(_Direct3D):
    """VecShape's coarse mesh from the reference, then the cascade over it."""

    task = StageType.SHAPE

    def __init__(self) -> None:
        super().__init__()
        self.vecshape: Any = None

    def load(self, device: Device, dtype: str = "fp16") -> None:
        # The last stage never runs offloaded, so its 6 GB are not read.
        self.pipe = self._pipeline(RESOLUTIONS[:2] if self.offload else RESOLUTIONS)
        from vecshape import VecShapePipeline

        assert self.weights_dir is not None
        # Upstream's: each of its models visits the GPU only for its own step.
        self.vecshape = VecShapePipeline.from_pretrained(
            str(self.weights_dir / VECSHAPE), local_files_only=True
        ).to("cuda")
        self.vecshape.vision = {**self.vecshape.vision, "model": str(self.weights_dir / DINOV2)}

    def unload(self) -> None:
        self.vecshape = None
        super().unload()

    def run(self, ctx: StageContext) -> list[StageOutput]:
        resolution = int(ctx.params.get("resolution", 1024))
        if resolution not in RESOLUTIONS:
            raise ValueError(f"direct3d3: resolution must be 512, 1024 or 1536, not {resolution}")
        tokens = int(ctx.params.get("max_tokens", 180_000))
        if self.offload or ctx.params.get("offload"):
            resolution, tokens = min(resolution, 1024), min(tokens, OFFLOAD_TOKENS)
        image = cutout(ctx.input(ArtifactKind.IMAGE_PNG).path)
        steps = int(ctx.params.get("steps", 15))
        coarse_steps = int(ctx.params.get("coarse_steps", 50))
        stages = [r for r in RESOLUTIONS if r <= resolution]
        total = coarse_steps + steps * len(stages) + 1

        with self._each_call(ctx, self.vecshape.dit, coarse_steps, total):
            coarse = self.vecshape(image, num_inference_steps=coarse_steps, seed=ctx.seed)
        ctx.check_cancel()

        def on_step(stage: int, done: int, _total: int) -> None:
            ctx.progress(coarse_steps + stages.index(stage) * steps + done, total)
            ctx.check_cancel()

        mesh = self.pipe(
            image,
            trimesh.Trimesh(coarse.vertices, coarse.faces, process=False),
            resolution=resolution,
            num_inference_steps=steps,
            guidance_scale=float(ctx.params.get("guidance_scale", 4.0)),
            seed=ctx.seed,
            max_tokens=tokens,
            target_faces=int(ctx.params.get("max_faces", 1_000_000)),
            background_removed=True,
            on_sampling_step=on_step,
        )
        mesh = trimesh.Trimesh(np.asarray(mesh.vertices, dtype=np.float64), mesh.faces, process=True)
        rotate_y(mesh, float(ctx.params.get("yaw_degrees", 0)))
        path = mesh_ops.save(mesh, ctx.out_dir / "shape.glb")
        ctx.progress(total, total)
        return [StageOutput(path, ArtifactKind.MESH_GLB, preview=True)]


class Direct3DTexture(_Direct3D):
    """The albedo model, on any mesh in the frame the shape models make."""

    task = StageType.TEXTURE

    def load(self, device: Device, dtype: str = "fp16") -> None:
        self.pipe = self._pipeline(())

    def run(self, ctx: StageContext) -> list[StageOutput]:
        mesh = mesh_ops.load(ctx.input(ArtifactKind.MESH_GLB).path)
        image = cutout(ctx.input(ArtifactKind.IMAGE_PNG).path)
        yaw = float(ctx.params.get("yaw_degrees", 0))
        rotate_y(mesh, yaw)
        steps = int(ctx.params.get("steps", 15))
        # At most two calls a step: guidance is on for the middle of the schedule only.
        calls = 2 * steps
        with self._each_call(ctx, self.pipe._texture_stage[1], calls, calls + 1):
            painted = self.pipe.texture_mesh(
                image,
                mesh,
                texture_size=int(ctx.params.get("texture_size", 2048)),
                num_inference_steps=steps,
                guidance_scale=float(ctx.params.get("guidance_scale", 2.0)),
                seed=ctx.seed,
            )
        ctx.check_cancel()
        rotate_y(painted, -yaw)
        color = painted.visual.material.baseColorTexture.convert("RGB")
        out = mesh_ops.textured(painted, color, roughness=0.8, metallic=0.0)
        path = mesh_ops.save(out, ctx.out_dir / "textured.glb")
        ctx.progress(calls + 1, calls + 1)
        return [StageOutput(path, ArtifactKind.MESH_GLB)]
