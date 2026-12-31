"""Kandinsky3D's shape model (Apache-2.0), Sber: a coarse mesh on a 512 grid, then 32,768 points
on its surface that a second model decodes on a 2048 grid.

The upstream sources are fetched at install time and put on the path; weights come from
ai-forever/Kandinsky3D-geo at a pinned revision, plus Meta's DINOv3 image encoder (gated on
Hugging Face, under the DINOv3 License). Everything loads from those local files.
"""

from __future__ import annotations

import gc
import math
import os
import sys
from typing import Any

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
# Folder inside the weights folder, as the manifest names it.
DINOV3 = "dinov3"
#: Upstream's meshes face +X, where its painter's front camera stands; Forja's face +Z.
FRONT_YAW = -90.0


def cutout(path: Any) -> Image.Image:
    img = Image.open(path).convert("RGBA")
    if img.getchannel("A").getextrema()[1] == 0:
        raise ValueError("kandinsky3d: the cut-out shows no subject")
    return img


class KandinskyShape(Adapter):
    version = "1"

    def __init__(self) -> None:
        self.pipe: Any = None
        self.torch: Any = None

    def capabilities(self) -> Capabilities:
        return Capabilities(tasks=(StageType.SHAPE,), devices=(Device.CUDA,), vram_bytes=16 * GB)

    def load(self, device: Device, dtype: str = "fp16") -> None:
        # The allocator upstream sets on each system: Windows has no expandable segments.
        allocator = "backend:cudaMallocAsync" if sys.platform == "win32" else "expandable_segments:True"
        os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", allocator)
        import torch
        from kandinsky3d import Kandinsky3DGeometryPipeline

        if self.weights_dir is None:
            raise RuntimeError("kandinsky3d: no weights folder; run forja models install")
        self.torch = torch
        # Upstream's default placement: each model visits the GPU for its own step only, so
        # there is nothing left to offload when the VRAM budget is short.
        self.pipe = Kandinsky3DGeometryPipeline.from_pretrained(
            str(self.weights_dir),
            torch_dtype=torch.float16,
            dino_model_id=str(self.weights_dir / DINOV3),
            dino_revision=None,
            local_files_only=True,
        )
        self.pipe.set_progress_bar_config(disable=True)

    def unload(self) -> None:
        self.pipe = None
        gc.collect()
        if self.torch is not None:
            self.torch.cuda.empty_cache()

    def run(self, ctx: StageContext) -> list[StageOutput]:
        image = cutout(ctx.input(ArtifactKind.IMAGE_PNG).path)
        steps = int(ctx.params.get("steps", 30))
        coarse_steps = int(ctx.params.get("coarse_steps", 50))
        total = coarse_steps + steps + 1

        def after(_pipe: Any, index: int, _timestep: Any, state: dict[str, Any]) -> None:
            ctx.check_cancel()
            ctx.progress((0 if state["stage"] == "coarse" else coarse_steps) + index + 1, total)

        ctx.check_cancel()
        ctx.progress(0, total)
        self.pipe.postprocess["n_faces"] = int(ctx.params.get("max_faces", 600_000))
        mesh = self.pipe(
            image,
            num_inference_steps=steps,
            coarse_num_inference_steps=coarse_steps,
            guidance_scale=float(ctx.params.get("guidance_scale", 3.0)),
            coarse_guidance_scale=float(ctx.params.get("coarse_guidance_scale", 3.0)),
            seed=ctx.seed,
            callback_on_step_end=after,
        ).meshes[0]
        ctx.check_cancel()
        yaw = float(ctx.params.get("yaw_degrees", 0)) + FRONT_YAW
        if yaw:
            mesh.apply_transform(trimesh.transformations.rotation_matrix(math.radians(yaw), [0, 1, 0]))
        path = mesh_ops.save(mesh, ctx.out_dir / "shape.glb")
        ctx.progress(total, total)
        return [StageOutput(path, ArtifactKind.MESH_GLB)]
