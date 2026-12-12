import json
import struct

import numpy as np
import pytest
import trimesh
from PIL import Image
from scipy import ndimage

from forja_engine.ops import bake
from forja_engine.ops import mesh as m


def plane(n: int, size: float = 1.0) -> trimesh.Trimesh:
    """A grid in XY facing +Z, with UVs = XY, so image right = +X and image up = +Y."""
    g = np.linspace(0, size, n + 1)
    xs, ys = np.meshgrid(g, g)
    verts = np.stack([xs.ravel(), ys.ravel(), np.zeros(xs.size)], axis=1)
    idx = np.arange(verts.shape[0]).reshape(n + 1, n + 1)
    a, b, c, d = idx[:-1, :-1].ravel(), idx[:-1, 1:].ravel(), idx[1:, :-1].ravel(), idx[1:, 1:].ravel()
    faces = np.concatenate([np.stack([a, b, d], 1), np.stack([a, d, c], 1)])
    mesh = trimesh.Trimesh(verts, faces, process=False)
    mesh.visual = trimesh.visual.TextureVisuals(uv=verts[:, :2] / size)
    return mesh


def decode(img) -> np.ndarray:
    return np.asarray(img).astype(np.float64) / 255 * 2 - 1


def test_baking_a_mesh_onto_itself_is_flat():
    low = m.unwrap(trimesh.creation.icosphere(subdivisions=3))
    r = bake.bake(low, low, 128, ao_samples=4)
    n = decode(r.normal)
    assert r.hit_ratio > 0.99
    assert np.percentile(n[..., 2], 5) > 0.97  # (0.5, 0.5, 1): no detail to add


def test_tangent_space_follows_gltf_convention():
    """Tangent space must be +X = image right and +Y = image up (glTF), here equal to world X and Y."""
    low = plane(4)
    high = plane(64)
    high.vertices[:, 2] = 0.05 * (high.vertices[:, 0] + high.vertices[:, 1])  # rises toward +X and +Y
    high = trimesh.Trimesh(high.vertices, high.faces, process=False)
    r = bake.bake(low, high, 64, cage=0.2, ao_samples=4)
    n = decode(r.normal)[16:48, 16:48]
    # The surface rises toward +X and +Y, so its normal leans toward -X and -Y.
    assert n[..., 0].mean() < -0.03 and n[..., 1].mean() < -0.03
    assert abs(n[..., 0].mean() - n[..., 1].mean()) < 0.01


def test_ao_darkens_a_concave_corner():
    floor = trimesh.creation.box((2, 0.1, 2))
    wall = trimesh.creation.box((0.1, 2, 2))
    wall.apply_translation((-0.95, 1.0, 0))
    high = trimesh.util.concatenate([floor, wall])
    low = m.unwrap(high)
    r = bake.bake(low, high, 128, ao_samples=32, ao_radius=0.3)
    ao = np.asarray(r.orm)[..., 0]
    covered = ao[ao < 255]
    assert covered.min() < 140  # texels next to the corner see a quarter of the sky or less
    assert np.asarray(r.orm)[..., 1].min() == 255  # roughness channel passes the factor through


def test_glb_carries_normals_and_tangents(tmp_path):
    mesh = m.unwrap(trimesh.creation.icosphere(subdivisions=2))
    mesh.metadata[m.TANGENTS] = m.vertex_tangents(mesh, m.uvs_of(mesh))
    raw = m.save(mesh, tmp_path / "t.glb").read_bytes()
    json_len = struct.unpack_from("<I", raw, 12)[0]
    doc = json.loads(raw[20 : 20 + json_len])
    attrs = doc["meshes"][0]["primitives"][0]["attributes"]
    assert {"NORMAL", "TANGENT", "TEXCOORD_0"} <= set(attrs)
    acc = doc["accessors"][attrs["TANGENT"]]
    assert acc["type"] == "VEC4" and acc["count"] == len(mesh.vertices)
    view = doc["bufferViews"][acc["bufferView"]]
    start = 20 + json_len + 8 + view["byteOffset"]
    tan = np.frombuffer(raw[start : start + view["byteLength"]], dtype="<f4").reshape(-1, 4)
    assert np.allclose(np.linalg.norm(tan[:, :3], axis=1), 1, atol=1e-4)
    assert set(np.unique(tan[:, 3])) <= {-1.0, 1.0}
    assert len(trimesh.load(tmp_path / "t.glb", force="mesh").faces) == len(mesh.faces)  # still a valid GLB


def test_seam_normals_are_welded():
    mesh = m.unwrap(trimesh.creation.icosphere(subdivisions=3))
    _, inverse = trimesh.grouping.unique_rows(mesh.vertices, digits=6)
    normals = np.asarray(mesh.vertex_normals)
    for group in range(inverse.max() + 1):
        same = normals[inverse == group]
        assert np.allclose(same, same[0])
    assert np.allclose(np.linalg.norm(normals, axis=1), 1)


def test_bake_stage_writes_pbr_glb(tmp_path):
    from forja_engine.adapters.builtin import Bake
    from forja_engine.sdk import ArtifactKind, StageContext, StageInput, StageType

    high = trimesh.creation.icosphere(subdivisions=5)
    low = m.decimate(high, 400)
    low = m.textured(m.unwrap(low), Image.new("RGB", (256, 256), (180, 120, 60)), 0.6, 0.1)
    paths = [m.save(low, tmp_path / "low.glb"), m.save(high, tmp_path / "high.glb")]
    ctx = StageContext(
        "bake", StageType.BAKE, [StageInput(p, ArtifactKind.MESH_GLB, "") for p in paths], {}, 0, tmp_path
    )
    out = m.load(Bake().run(ctx)[0].path)
    mat = out.visual.material
    assert mat.normalTexture.size == (256, 256) and mat.occlusionTexture.size == (256, 256)
    assert mat.roughnessFactor == pytest.approx(0.6) and mat.metallicFactor == pytest.approx(0.1)


def test_bake_keeps_a_painted_roughness_and_metallic_map(tmp_path):
    from forja_engine.adapters.builtin import Bake
    from forja_engine.sdk import ArtifactKind, StageContext, StageInput, StageType

    high = trimesh.creation.icosphere(subdivisions=4)
    maps = Image.new("RGB", (64, 64), (0, 150, 30))  # glTF: G roughness, B metallic
    low = m.textured(m.unwrap(m.decimate(high, 300)), Image.new("RGB", (128, 128)), 1.0, 1.0, maps)
    paths = [m.save(low, tmp_path / "low.glb"), m.save(high, tmp_path / "high.glb")]
    ctx = StageContext(
        "bake", StageType.BAKE, [StageInput(p, ArtifactKind.MESH_GLB, "") for p in paths], {}, 0, tmp_path
    )
    mat = m.load(Bake().run(ctx)[0].path).visual.material
    orm = np.asarray(mat.metallicRoughnessTexture.convert("RGB"))
    assert orm.shape[:2] == (128, 128)  # at the bake's size, not the painter's
    assert (orm[..., 1] == 150).all() and (orm[..., 2] == 30).all()
    assert mat.roughnessFactor == pytest.approx(1.0) and mat.metallicFactor == pytest.approx(1.0)


def test_colors_of_a_textured_high_poly_are_baked_into_the_low_poly():
    """A model that does shape and texture in one pass hands bake a textured high-poly."""
    high = plane(16)
    tex = np.zeros((64, 64, 3), dtype=np.uint8)
    tex[:, :32] = (255, 0, 0)  # left half red (image left = -X)
    tex[:, 32:] = (0, 0, 255)  # right half blue
    high.visual = trimesh.visual.TextureVisuals(
        uv=np.asarray(high.visual.uv),
        material=trimesh.visual.material.PBRMaterial(baseColorTexture=Image.fromarray(tex)),
    )
    low = plane(2)
    r = bake.bake(low, high, 64, ao_samples=2, color=True)
    rgb = np.asarray(r.color)
    assert rgb[32, 8].tolist() == [255, 0, 0] and rgb[32, 56].tolist() == [0, 0, 255]


def test_vertex_colors_bake_too():
    high = trimesh.creation.icosphere(subdivisions=3)
    green = np.tile([0, 200, 0, 255], (len(high.vertices), 1))
    high.visual = trimesh.visual.ColorVisuals(high, vertex_colors=green)
    low = m.unwrap(trimesh.creation.icosphere(subdivisions=2))
    r = bake.bake(low, high, 64, ao_samples=2, color=True)
    assert r.color is not None and np.asarray(r.color)[..., 1].mean() > 150
    plain = trimesh.creation.icosphere(subdivisions=3)
    assert bake.bake(low, plain, 32, ao_samples=2, color=True).color is None


def test_bake_stage_unwraps_and_colors_an_unpainted_low_poly(tmp_path):
    from forja_engine.adapters.builtin import Bake
    from forja_engine.sdk import ArtifactKind, StageContext, StageInput, StageType

    high = trimesh.creation.icosphere(subdivisions=4)
    blue = np.tile([10, 20, 230, 255], (len(high.vertices), 1))
    high.visual = trimesh.visual.ColorVisuals(high, vertex_colors=blue)
    low = trimesh.creation.icosphere(subdivisions=2)  # as decimated: no UVs, no texture
    paths = [m.save(low, tmp_path / "low.glb"), m.save(high, tmp_path / "high.glb")]
    ctx = StageContext(
        "bake",
        StageType.BAKE,
        [StageInput(p, ArtifactKind.MESH_GLB, "") for p in paths],
        {"resolution": 64, "ao_samples": 2},
        0,
        tmp_path,
    )
    base = m.load(Bake().run(ctx)[0].path).visual.material.baseColorTexture
    assert base is not None and np.asarray(base.convert("RGB"))[..., 2].mean() > 150


def bumpy_pair(subdivisions: int = 6) -> tuple[trimesh.Trimesh, trimesh.Trimesh]:
    """A bumpy sphere and a coarse, unwrapped sphere inside it: the detail lives in the normal map."""
    high = trimesh.creation.icosphere(subdivisions=subdivisions)
    v = np.asarray(high.vertices)
    bump = 0.03 * np.sin(6 * v[:, 0]) * np.sin(6 * v[:, 1]) * np.sin(6 * v[:, 2])
    high = trimesh.Trimesh(v * (1 + bump)[:, None], high.faces, process=False)
    return m.unwrap(trimesh.creation.icosphere(subdivisions=3)), high


def read_back(
    r: bake.BakeResult, high: trimesh.Trimesh, points: int = 20000
) -> tuple[np.ndarray, np.ndarray]:
    """Angular error of the baked normal as a renderer reads it (bilinear fetch, MikkTSpace frame
    from the GLB's vertices) against the high-poly's normal under each point, and which points lie
    within 1.5 texels of a UV island's edge."""
    low = r.mesh
    rng = np.random.default_rng(0)
    area = low.area_faces
    faces = rng.choice(len(area), size=points, p=area / area.sum())
    s, t = np.sqrt(rng.random(points)), rng.random(points)
    bary = np.stack([1 - s, s * (1 - t), s * t], axis=1)
    corners = low.faces[faces]
    pos = np.einsum("ij,ijk->ik", bary, low.vertices[corners])
    n = bake._unit(np.einsum("ij,ijk->ik", bary, np.asarray(low.vertex_normals)[corners]))
    uv = np.einsum("ij,ijk->ik", bary, m.uvs_of(low)[corners])
    t4 = np.einsum("ij,ijk->ik", bary, m.vertex_tangents(low, m.uvs_of(low))[corners])
    tan = bake._unit(t4[:, :3])
    bit = bake._unit(np.cross(n, tan) * np.where(t4[:, 3:] < 0, -1.0, 1.0))
    x = bake._bilinear(np.asarray(r.normal, dtype=np.float32) / 255, uv) * 2 - 1
    seen = bake._unit(x[:, :1] * tan + x[:, 1:2] * bit + x[:, 2:] * n)
    rays = bake._Rays(np.asarray(high.vertices, np.float64), high.faces, np.asarray(high.vertex_normals))
    truth = np.zeros_like(seen)
    best = np.full(points, np.inf)
    for direction in (1.0, -1.0):
        res = rays.scene.run(
            pos.astype(np.float32),
            (n * direction).astype(np.float32),
            dists=np.full(points, 0.5, np.float32),
            output=1,
        )
        tri = res["primID"].astype(np.int64)
        closer = (tri >= 0) & (res["tfar"] < best)
        uvw = np.stack([1 - res["u"] - res["v"], res["u"], res["v"]], 1)
        truth[closer] = rays.smooth_normal(tri[closer], uvw[closer])
        best[closer] = res["tfar"][closer]
    err = np.degrees(np.arccos(np.clip(np.sum(seen * truth, axis=1), -1, 1)))
    size = r.normal.size[0]
    tri_id, _ = bake.raster_uv(m.uvs_of(low), low.faces, size)
    edge = ndimage.distance_transform_edt(tri_id >= 0)
    px = np.clip((uv[:, 0] * size).astype(int), 0, size - 1)
    py = np.clip(((1 - uv[:, 1]) * size).astype(int), 0, size - 1)
    found = np.isfinite(best)
    return err[found], (edge[py, px] <= 1.5)[found]


def test_the_normal_map_gives_back_the_high_polys_normals_seams_included():
    low, high = bumpy_pair()
    r = bake.bake(low, high, 256, ao_samples=4)
    assert r.ray_engine == "embree" and r.hit_ratio > 0.99
    err, seam = read_back(r, high)
    flat, _ = read_back(bake.bake(low, low, 256, ao_samples=4), high)  # what the low-poly alone shows
    assert flat.mean() > 4 * err.mean()
    assert err.mean() < 1.5 and np.percentile(err, 95) < 4
    assert err[seam].mean() < 3  # UV seams read nearly as well as island interiors


def test_gutters_are_filled_from_the_islands():
    low, high = bumpy_pair(4)
    r = bake.bake(low, high, 128, ao_samples=4)
    assert (decode(r.normal)[..., 2] > 0).all()  # every texel, gutters too, faces out
    tri_id, _ = bake.raster_uv(m.uvs_of(r.mesh), r.mesh.faces, 128)
    dist, (iy, ix) = ndimage.distance_transform_edt(tri_id < 0, return_indices=True)
    far = dist > 3  # past the baked ring: a copy of the island's nearest texel
    assert far.any()
    assert np.array_equal(np.asarray(r.normal)[far], np.asarray(r.normal)[iy[far], ix[far]])


def test_nearby_layers_do_not_inflate_the_cage_or_replace_surface_detail():
    pytest.importorskip("embreex")
    low = plane(4)
    # A sloping layer above the intended surface is within the largest probe distance.
    outer = plane(4)
    outer.vertices[:, 2] = 0.015 + 0.05 * outer.vertices[:, 0]
    high = trimesh.util.concatenate([plane(4), outer])
    result = bake.bake(low, high, 64, ao_samples=0)
    assert result.cage == pytest.approx(0.003)
    assert result.hit_ratio > 0.99
    assert np.abs(decode(result.normal)[..., :2]).max() < 0.01


def test_the_cage_follows_the_high_poly_and_misses_try_farther():
    low = m.unwrap(trimesh.creation.icosphere(subdivisions=3))
    high = trimesh.creation.icosphere(subdivisions=5, radius=1.15)  # 4% of the diagonal outside
    assert bake.bake(low, high, 64, cage=0.02, ao_samples=2).hit_ratio > 0.99  # 2% misses; 4% hits
    r = bake.bake(low, high, 64, ao_samples=2)
    assert 0.04 < r.cage < 0.0501 and r.hit_ratio > 0.99
    close = trimesh.creation.icosphere(subdivisions=5, radius=1.003)
    assert bake.bake(low, close, 64, ao_samples=2).cage < 0.01  # tight where the meshes are close


def test_four_samples_per_texel_alias_less_than_one():
    low, high = plane(2), plane(256)
    x, y = high.vertices[:, 0], high.vertices[:, 1]
    high.vertices[:, 2] = 0.004 * np.sin(97 * x) * np.sin(89 * y)  # finer than the 64 px map
    high = trimesh.Trimesh(high.vertices, high.faces, process=False)

    def bake_at(size, samples):
        return decode(bake.bake(low, high, size, cage=0.05, samples=samples, ao_samples=0).normal)

    ref = bake_at(256, 1).reshape(64, 4, 64, 4, 3).mean(axis=(1, 3))
    one, four = bake_at(64, 1), bake_at(64, 4)
    assert np.abs(four - ref).mean() < 0.8 * np.abs(one - ref).mean()


def test_a_bake_is_deterministic():
    low, high = bumpy_pair(4)
    a = bake.bake(low, high, 96, ao_samples=8, seed=3)
    b = bake.bake(low, high, 96, ao_samples=8, seed=3)
    assert a.normal.tobytes() == b.normal.tobytes() and a.orm.tobytes() == b.orm.tobytes()


def test_the_baked_glb_carries_mikktspace_tangents_of_its_own_normals(tmp_path):
    """Importers that ignore TANGENT (Blender, Unreal) derive the same frames from the GLB."""
    from forja_engine.adapters.builtin import Bake
    from forja_engine.sdk import ArtifactKind, StageContext, StageInput, StageType

    low, high = bumpy_pair(4)
    low = m.textured(low, Image.new("RGB", (64, 64), (200, 200, 200)), 0.7, 0.0)
    paths = [m.save(low, tmp_path / "low.glb"), m.save(high, tmp_path / "high.glb")]
    ctx = StageContext(
        "bake",
        StageType.BAKE,
        [StageInput(p, ArtifactKind.MESH_GLB, "") for p in paths],
        {"ao_samples": 2},
        0,
        tmp_path,
    )
    path = Bake().run(ctx)[0].path
    raw = path.read_bytes()
    json_len = struct.unpack_from("<I", raw, 12)[0]
    doc = json.loads(raw[20 : 20 + json_len])
    acc = doc["accessors"][doc["meshes"][0]["primitives"][0]["attributes"]["TANGENT"]]
    view = doc["bufferViews"][acc["bufferView"]]
    start = 20 + json_len + 8 + view["byteOffset"]
    written = np.frombuffer(raw[start : start + view["byteLength"]], dtype="<f4").reshape(-1, 4)
    out = m.load(path, keep_normals=True)
    assert np.allclose(written, m.vertex_tangents(out, m.uvs_of(out)), atol=1e-5)


def painted_sphere(
    subdivisions: int = 4, size: int = 256
) -> tuple[trimesh.Trimesh, trimesh.Trimesh, Image.Image]:
    """A dense unit sphere painted with its own position (RGB = position / 2 + 1/2) that carries
    the same texture as its metallic-roughness map, and its unpainted 10x-decimated low-poly."""
    dense = m.unwrap(trimesh.creation.icosphere(subdivisions=subdivisions))
    tri_id, b = bake.raster_uv(m.uvs_of(dense), dense.faces, size)
    covered = tri_id >= 0
    corners = np.asarray(dense.vertices)[dense.faces[tri_id[covered]]]
    tex = np.zeros((size, size, 3), dtype=np.float32)
    tex[covered] = np.einsum("nj,njk->nk", b[covered], corners) * 0.5 + 0.5
    tex = bake.fill_gutters(tex, covered)
    image = Image.fromarray((np.clip(tex, 0, 1) * 255).round().astype(np.uint8), "RGB")
    painted = m.textured(dense, image, 0.7, 0.2, metallic_roughness=image)
    low = m.decimate(trimesh.creation.icosphere(subdivisions=subdivisions), len(dense.faces) // 10)
    return painted, low, image


def covered_positions(low: trimesh.Trimesh, size: int) -> tuple[np.ndarray, np.ndarray]:
    """Where each covered texel of the low-poly lies on the unit sphere, and which texels are covered."""
    tri_id, b = bake.raster_uv(m.uvs_of(low), low.faces, size)
    covered = tri_id >= 0
    corners = np.asarray(low.vertices)[low.faces[tri_id[covered]]]
    p = np.einsum("nj,njk->nk", b[covered], corners)
    return p / np.linalg.norm(p, axis=1, keepdims=True), covered


def test_colors_of_a_denser_painted_mesh_land_on_the_low_poly():
    painted, low, _ = painted_sphere()
    high = trimesh.creation.icosphere(subdivisions=6)
    r = bake.bake(m.unwrap(low), high, 128, ao_samples=2, color_from=painted)
    assert r.hit_ratio >= 0.95 and r.color is not None and r.color.size == (128, 128)
    want, covered = covered_positions(r.mesh, 128)
    got = np.asarray(r.color, dtype=np.float64)[covered] / 255 * 2 - 1
    err = np.linalg.norm(got - want, axis=1)
    # The painted texture is read bilinearly and the low-poly sits a little inside the sphere, so
    # the match is close, not exact.
    assert np.median(err) < 0.03 and np.percentile(err, 95) < 0.15


def test_a_painted_metallic_roughness_map_follows_the_colors_onto_the_low_poly():
    painted, low, _ = painted_sphere()
    high = trimesh.creation.icosphere(subdivisions=6)
    r = bake.bake(m.unwrap(low), high, 128, ao_samples=2, color_from=painted)
    assert r.mr is not None and r.mr.size == (128, 128)
    covered = bake.raster_uv(m.uvs_of(r.mesh), r.mesh.faces, 128)[0] >= 0
    rgb, maps = np.asarray(r.color)[covered], np.asarray(r.mr)[covered]
    # The map is the colors' own texture, so on the low-poly its G and B are the colors' G and B.
    assert np.abs(maps[:, 1].astype(int) - rgb[:, 1]).max() <= 1
    assert np.abs(maps[:, 2].astype(int) - rgb[:, 2]).max() <= 1
    assert maps[:, 1].std() > 20  # it varies: not a constant that happens to match
    unmapped = painted.copy()
    unmapped.visual = trimesh.visual.TextureVisuals(
        uv=m.uvs_of(painted), material=trimesh.visual.material.PBRMaterial(baseColorTexture=r.color)
    )
    assert bake.bake(m.unwrap(low), high, 64, ao_samples=2, color_from=unmapped).mr is None


def bake_ctx(folder, *meshes, **params):
    from forja_engine.sdk import ArtifactKind, StageContext, StageInput, StageType

    folder.mkdir()
    paths = [m.save(mesh, folder / f"in{i}.glb") for i, mesh in enumerate(meshes)]
    (folder / "out").mkdir()
    return StageContext(
        "bake",
        StageType.BAKE,
        [StageInput(p, ArtifactKind.MESH_GLB, "") for p in paths],
        {"ao_samples": 2, **params},
        0,
        folder / "out",
    )


def test_bake_stage_takes_colors_from_a_denser_painted_first_input(tmp_path):
    from forja_engine.adapters.builtin import Bake

    painted, low, image = painted_sphere()
    high = trimesh.creation.icosphere(subdivisions=5)
    [out] = Bake().run(bake_ctx(tmp_path / "a", painted, high, low))
    baked = m.load(out.path, keep_normals=True)
    mat = baked.visual.material
    assert len(low.faces) <= len(baked.faces) < len(painted.faces)  # the low-poly's topology
    assert mat.baseColorTexture.size == image.size  # the painter's resolution
    assert mat.normalTexture.size == image.size
    assert mat.roughnessFactor == pytest.approx(0.7) and mat.metallicFactor == pytest.approx(0.2)
    orm = np.asarray(mat.metallicRoughnessTexture.convert("RGB"))
    assert orm[..., 1].std() > 10 and orm[..., 2].std() > 10  # the painted map, moved to the new UVs
    [forced] = Bake().run(bake_ctx(tmp_path / "b", painted, high, low, resolution=64))
    assert m.load(forced.path).visual.material.normalTexture.size == (64, 64)


def test_baking_a_textured_high_poly_keeps_its_material_factors(tmp_path):
    from forja_engine.adapters.builtin import Bake

    high, low, _ = painted_sphere()
    [out] = Bake().run(bake_ctx(tmp_path / "combined", low, high, resolution=128))
    mat = m.load(out.path).visual.material
    assert mat.baseColorTexture.size == (128, 128)
    assert mat.roughnessFactor == pytest.approx(0.7)
    assert mat.metallicFactor == pytest.approx(0.2)
    assert np.asarray(mat.metallicRoughnessTexture)[..., 2].std() > 10


def test_a_first_input_without_colors_bakes_the_high_polys_colors_as_before(tmp_path):
    """A hosted model did shape and texture, and the denser stage only made an unpainted mesh."""
    from forja_engine.adapters.builtin import Bake

    high = trimesh.creation.icosphere(subdivisions=4)
    blue = np.tile([10, 20, 230, 255], (len(high.vertices), 1))
    high.visual = trimesh.visual.ColorVisuals(high, vertex_colors=blue)
    dense = trimesh.creation.icosphere(subdivisions=3)
    low = m.decimate(trimesh.creation.icosphere(subdivisions=3), 100)
    [out] = Bake().run(bake_ctx(tmp_path / "x", dense, high, low, resolution=64))
    base = m.load(out.path).visual.material.baseColorTexture
    assert base is not None and np.asarray(base.convert("RGB"))[..., 2].mean() > 150


def test_a_third_input_with_as_many_triangles_changes_nothing(tmp_path):
    """Without a denser mesh the third input is the painted low-poly's own unpainted twin."""
    from forja_engine.adapters.builtin import Bake

    high = trimesh.creation.icosphere(subdivisions=4)
    plain = m.decimate(high, 300)
    maps = Image.new("RGB", (64, 64), (0, 150, 30))
    low = m.textured(m.unwrap(plain), Image.new("RGB", (128, 128), (9, 99, 199)), 1.0, 1.0, maps)
    two = Bake().run(bake_ctx(tmp_path / "two", low, high))[0].path.read_bytes()
    three = Bake().run(bake_ctx(tmp_path / "three", low, high, plain))[0].path.read_bytes()
    assert two == three
