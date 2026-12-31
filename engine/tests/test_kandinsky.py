"""Kandinsky3D adapter glue, tested against a fake upstream package.

The real pipelines need CUDA and tens of gigabytes of weights; these tests pin down what Forja
owns around them: loading from local files only, no CUDA kernels for the painter, the cameras its
geometry passes come from, frames, materials, progress and cancellation.
"""

import json
import sys
import types
from pathlib import Path

import numpy as np
import pytest
import trimesh
from PIL import Image

from forja_engine.ops import mesh as mesh_ops
from forja_engine.registry import Registry
from forja_engine.sdk import ArtifactKind, Cancelled, Device, StageContext, StageInput, StageType

KERNELS = "raise ImportError('needs the CUDA kernels')\n"
SOURCES = {
    "__init__.py": "",
    "pipelines/__init__.py": KERNELS,
    "pipelines/kandinsky3d_texture/__init__.py": "from fakes import Painter as Kandinsky3DTexturePipeline\n",
    "models/__init__.py": "",
    "models/transformers/__init__.py": KERNELS,
    "models/transformers/cogview_texture.py": "from fakes import Denoiser as Kandinsky3DTextureTransformer\n",
    "texture_projection.py": "from fakes import run_def\n",
}
COLOR, ROUGH, METAL = (0.2, 0.4, 0.6), 0.75, 0.25


class Loaded:
    """A model or scheduler as diffusers loads one from a folder."""

    def __init__(self, path):
        self.path, self.calls = path, []

    @classmethod
    def from_pretrained(cls, path, *, local_files_only, torch_dtype=None):
        assert local_files_only
        model = cls(path)
        model.dtype = torch_dtype
        return model

    def to(self, device):
        self.calls.append(("to", device))

    def enable_tiling(self):
        self.calls.append(("tiling",))


class Denoiser(Loaded):
    def __init__(self, path):
        super().__init__(path)
        self.hooks = []

    def enable_group_offload(self, **kw):
        self.calls.append(("groups", kw))

    def register_forward_pre_hook(self, hook):
        self.hooks.append(hook)
        return types.SimpleNamespace(remove=lambda: self.hooks.remove(hook))


class Painter:
    def __init__(self, transformer, vae, scheduler, **config):
        self.transformer, self.vae, self.scheduler = transformer, vae, scheduler
        self.config = types.SimpleNamespace(render_resolution=32, **config)
        self._execution_device, self.seen, self.offloaded_to = "cuda", {}, None

    def set_progress_bar_config(self, disable):
        pass

    def enable_model_cpu_offload(self, device):
        self.offloaded_to = device
        hooks = [types.SimpleNamespace(prev_module_hook=None) for _ in range(2)]
        self._all_hooks = [types.SimpleNamespace(hook=h) for h in hooks]

    def _align_image_to_depth(self, image, depths, size):
        self.seen.update(depths=depths, tile=size)
        return image

    def generate_texture_maps(self, image, *, num_inference_steps, guidance_scale, **kw):
        self.seen.update(image=image, guidance=guidance_scale, **kw)
        for _ in range(2 * num_inference_steps):
            for hook in list(self.transformer.hooks):
                hook(self.transformer, ())
        tile = np.ones((96, 64, 3))
        return types.SimpleNamespace(albedo=[tile * COLOR], material=[tile * (METAL, ROUGH, 0)])

    def _split_contact_sheet(self, sheet):
        rows, columns = self.config.n_rows, self.config.n_cols
        return [t for row in np.split(sheet, rows) for t in np.split(row, columns, axis=1)]


def run_def(mesh, views, bundles, size, device, weights):
    run_def.seen = dict(mesh=mesh.copy(), views=views, bundles=bundles, device=device, weights=weights)
    texels = np.round(views[0][0, 0] * 255).astype(np.uint8)
    return np.tile(texels, (size, size, 1)), None, None


@pytest.fixture
def painter(monkeypatch, tmp_path):
    """The adapter, loaded over a package whose shared modules do not import, as upstream's do
    not without compiled kernels."""
    for name, source in SOURCES.items():
        path = tmp_path / "upstream" / "kandinsky3d" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
    weights = tmp_path / "w"
    weights.mkdir()
    index = {"_class_name": "P", "transformer": ["a", "b"], "canvas_height": 96, "n_rows": 3, "n_cols": 2}
    (weights / "model_index.json").write_text(json.dumps(index), encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path / "upstream"))
    torch = types.ModuleType("torch")
    torch.bfloat16, torch.device, torch.seeds = "bf16", lambda name: name, []
    torch.manual_seed = torch.seeds.append
    torch.cuda = types.SimpleNamespace(empty_cache=lambda: None)
    diffusers = types.ModuleType("diffusers")
    diffusers.AutoencoderKL = diffusers.FlowMatchEulerDiscreteScheduler = Loaded
    fakes = types.ModuleType("fakes")
    fakes.Painter, fakes.Denoiser, fakes.run_def = Painter, Denoiser, run_def
    for module in (torch, diffusers, fakes):
        monkeypatch.setitem(sys.modules, module.__name__, module)
    from forja_kandinsky3d_texture import KandinskyTexture

    def load(offload=False):
        a = KandinskyTexture()
        a.weights_dir, a.offload = weights, offload
        a.load(Device.CUDA)
        return a

    yield load
    for name in [n for n in sys.modules if n.split(".")[0] == "kandinsky3d"]:
        del sys.modules[name]


def context(tmp_path, task, inputs, **params):
    return StageContext("s", task, [StageInput(Path(p), kind, "") for p, kind in inputs], params, 7, tmp_path)


def picture(path, alpha=255):
    Image.new("RGBA", (16, 16), (9, 9, 9, alpha)).save(path)
    return path, ArtifactKind.IMAGE_PNG


def test_the_painter_loads_local_files_and_frees_the_denoiser_before_decoding(painter):
    a = painter()
    pipe = a.pipe
    assert pipe.transformer.path == str(a.weights_dir / "transformer") and pipe.transformer.dtype == "bf16"
    assert pipe.vae.path == str(a.weights_dir / "vae")
    assert (pipe.config.canvas_height, pipe.config.n_rows, pipe.config.n_cols) == (96, 3, 2)
    vae, denoiser = pipe._all_hooks
    assert pipe.offloaded_to == "cuda" and vae.hook.prev_module_hook is denoiser
    assert not pipe.transformer.calls and not pipe.vae.calls


def test_the_painter_offloaded_keeps_one_block_of_the_denoiser_on_the_gpu(painter):
    pipe = painter(offload=True).pipe
    ((kind, how),) = pipe.transformer.calls
    assert kind == "groups" and (how["onload_device"], how["num_blocks_per_group"]) == ("cuda", 1)
    assert pipe.vae.calls == [("to", "cuda"), ("tiling",)] and pipe.offloaded_to is None


def test_the_painter_paints_in_place_and_undoes_its_turn(tmp_path, painter):
    a = painter()
    body = trimesh.creation.box((1.0, 2.0, 0.5))
    nose = trimesh.creation.box((0.1, 0.1, 0.4)).apply_translation([0.3, 0.2, 0.4])
    low = trimesh.util.concatenate([body, nose]).apply_translation([3.0, 0, 0])
    inputs = [(mesh_ops.save(low, tmp_path / "low.glb"), ArtifactKind.MESH_GLB), picture(tmp_path / "in.png")]
    seen = []
    c = context(tmp_path, StageType.TEXTURE, inputs, steps=3, texture_size=1024, guidance_scale=4)
    c.progress = lambda i, n: seen.append((i, n))
    out = a.run(c)

    assert seen == [(i, 7) for i in range(8)] and not a.pipe.transformer.hooks
    assert sys.modules["torch"].seeds == [7]
    assert (a.pipe.seen["guidance"], a.pipe.seen["material_guidance_scale"]) == (4, 1.5)
    assert a.pipe.seen["tile"] == 32 and len(a.pipe.seen["depths"]) == len(run_def.seen["bundles"]) == 6
    # Forja's front, +Z, is where upstream's first camera stands, +X, while it paints.
    assert np.allclose(run_def.seen["mesh"].extents, [low.extents[2], 2.0, 1.0])
    assert np.allclose(run_def.seen["views"][5][0, 0], [*COLOR, ROUGH, METAL])

    mesh = mesh_ops.load(out[0].path)
    assert np.allclose(mesh.bounds, low.bounds, atol=1e-6)
    material = mesh.visual.material
    assert material.baseColorTexture.size == (1024, 1024)
    assert material.baseColorTexture.convert("RGB").getpixel((0, 0)) == (51, 102, 153)
    # glTF: roughness in green, metallic in blue, both as painted.
    assert material.metallicRoughnessTexture.convert("RGB").getpixel((0, 0)) == (255, 191, 64)
    assert (material.roughnessFactor, material.metallicFactor) == (1.0, 1.0)

    c.cancelled = lambda: True
    with pytest.raises(Cancelled):
        a.run(c)
    assert not a.pipe.transformer.hooks
    with pytest.raises(ValueError, match="no subject"):
        a.run(context(tmp_path, StageType.TEXTURE, [inputs[0], picture(tmp_path / "clear.png", alpha=0)]))


def test_the_painter_sees_the_mesh_from_the_front_right_back_left_top_and_bottom():
    """The six cameras of upstream's Blender script; views.py was checked against its renders."""
    from forja_kandinsky3d_texture import views

    # Upstream's frame has +X in front, Y up. Each side carries a peg, off center to tell turns apart.
    body = trimesh.creation.box((1.0, 1.0, 1.0))
    peg = trimesh.creation.box((0.1, 0.1, 0.1))
    front = peg.copy().apply_translation([0.55, 0.3, -0.2])
    top = peg.copy().apply_translation([0.3, 0.55, 0.1])
    bundles, normals, positions = views.render(trimesh.util.concatenate([body, front, top]), size=128)
    assert len(bundles) == len(normals) == len(positions) == 6
    names = ("front", "right", "back", "left", "top", "bottom")
    nearest = {}
    for name, bundle in zip(names, bundles, strict=True):
        depth = bundle["depth"]
        rows, columns = np.nonzero(depth > depth.max() - 1e-4)
        nearest[name] = (round(columns.mean() / 128, 2), round(rows.mean() / 128, 2), len(rows))
    scale = 1 / 1.1  # the pegs make the longest side 1.1, brought to 1
    peg_pixels = round((0.1 * scale * 128) ** 2)
    for name, (column, row) in {"front": (0.68, 0.27), "top": (0.27, 0.41)}.items():
        assert nearest[name][:2] == pytest.approx((column, row), abs=0.02), name
        assert nearest[name][2] == pytest.approx(peg_pixels, rel=0.2), name
    for name in ("back", "bottom"):
        assert nearest[name][2] > 10 * peg_pixels, name
    for bundle, position in zip(bundles, positions, strict=True):
        seen = np.linalg.norm(position, axis=-1) > 0
        camera = bundle["world_to_camera"]
        # Each pixel's position, sent back through its camera, lands on that pixel.
        x, y, _ = (position[seen] @ camera[:, :3].T + camera[:, 3]).T
        rows, columns = np.nonzero(seen)
        assert np.abs((x + 0.5) * 128 - 0.5 - columns).max() < 0.1
        assert np.abs((0.5 - y) * 128 - 0.5 - rows).max() < 0.1


def test_the_shape_model_reads_local_files_and_faces_forward(tmp_path, monkeypatch):
    log = {}

    class Pipeline:
        def __init__(self):
            self.postprocess = {"n_faces": 600_000, "fix": True}

        @classmethod
        def from_pretrained(cls, path, **kw):
            log["loaded"] = (path, kw)
            return cls()

        def set_progress_bar_config(self, disable):
            pass

        def __call__(self, image, *, callback_on_step_end, **kw):
            log["run"] = dict(image=image, faces=self.postprocess["n_faces"], **kw)
            for stage, steps in (
                ("coarse", kw["coarse_num_inference_steps"]),
                ("detail", kw["num_inference_steps"]),
            ):
                for i in range(steps):
                    callback_on_step_end(self, i, None, {"latents": None, "stage": stage})
            # A nose at +X, where upstream's painter has its front camera.
            nose = trimesh.creation.box((1.0, 0.2, 0.2)).apply_translation([1.0, 0, 0])
            return types.SimpleNamespace(meshes=[nose])

    torch = types.ModuleType("torch")
    torch.float16, torch.cuda = "fp16", types.SimpleNamespace(empty_cache=lambda: None)
    upstream = types.ModuleType("kandinsky3d")
    upstream.Kandinsky3DGeometryPipeline = Pipeline
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setitem(sys.modules, "kandinsky3d", upstream)
    from forja_kandinsky3d import KandinskyShape

    a = KandinskyShape()
    a.weights_dir = tmp_path / "w"
    a.load(Device.CUDA)
    path, how = log["loaded"]
    assert path == str(tmp_path / "w") and how["local_files_only"]
    assert (how["dino_model_id"], how["dino_revision"]) == (str(tmp_path / "w" / "dinov3"), None)

    seen = []
    c = context(
        tmp_path, StageType.SHAPE, [picture(tmp_path / "in.png")], steps=3, coarse_steps=2, max_faces=5000
    )
    c.progress = lambda i, n: seen.append((i, n))
    mesh = mesh_ops.load(a.run(c)[0].path)
    assert seen == [(i, 6) for i in range(7)]
    assert (log["run"]["seed"], log["run"]["faces"], log["run"]["image"].mode) == (7, 5000, "RGBA")
    assert mesh.centroid == pytest.approx([0, 0, 1], abs=1e-6)

    c.cancelled = lambda: True
    with pytest.raises(Cancelled):
        a.run(c)
    with pytest.raises(ValueError, match="no subject"):
        a.run(context(tmp_path, StageType.SHAPE, [picture(tmp_path / "clear.png", alpha=0)]))


def test_kandinsky_changes_no_preset_until_a_bench_ranks_it():
    models = Registry.load().models
    for mine, task in (("kandinsky3d", StageType.SHAPE), ("kandinsky3d-texture", StageType.TEXTURE)):
        others = [
            m.rank
            for m in models.values()
            if task in m.tasks and not m.stub and not m.id.endswith("-mv") and m.id != mine
        ]
        assert models[mine].rank < min(others)
