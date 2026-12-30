import json
import struct

import numpy as np
import trimesh

from forja_engine.ops import mesh as m


def glb_json(path) -> dict:
    """The JSON chunk, parsed as strictly as browsers and glTFast do: NaN is not JSON."""
    raw = path.read_bytes()
    n = struct.unpack_from("<I", raw, 12)[0]

    def refuse(token: str) -> None:
        raise ValueError(f"{token} is not valid JSON")

    return json.loads(raw[20 : 20 + n], parse_constant=refuse)


def test_tangents_go_only_into_the_tangent_attribute(tmp_path):
    mesh = m.unwrap(trimesh.creation.icosphere(subdivisions=2))
    mesh.metadata[m.TANGENTS] = m.vertex_tangents(mesh, m.uvs_of(mesh))
    doc = glb_json(m.save(mesh, tmp_path / "t.glb"))
    prim = doc["meshes"][0]["primitives"][0]
    assert "TANGENT" in prim["attributes"]
    assert m.TANGENTS not in doc["meshes"][0].get("extras", {})
    assert m.TANGENTS in mesh.metadata  # the caller's mesh keeps them


def test_a_vertex_without_a_normal_still_gets_a_finite_tangent():
    mesh = m.unwrap(trimesh.creation.box())
    # A sliver: three collinear vertices make a face with no area, hence no normal.
    v = np.vstack([mesh.vertices, [[2, 0, 0], [3, 0, 0], [4, 0, 0]]])
    uv = np.vstack([m.uvs_of(mesh), [[0.1, 0.1], [0.2, 0.1], [0.3, 0.1]]])
    faces = np.vstack([mesh.faces, [[len(v) - 3, len(v) - 2, len(v) - 1]]])
    sliver = trimesh.Trimesh(v, faces, process=False)
    t = m.vertex_tangents(sliver, uv)
    assert np.isfinite(t).all()
    assert np.allclose(np.linalg.norm(t[:, :3], axis=1), 1, atol=1e-5)


def test_decimation_leaves_no_zero_area_faces_or_normal_less_vertices():
    # Both inputs are ones where plain edge collapse left slivers or orphaned vertices behind.
    box = trimesh.creation.box().subdivide().subdivide().subdivide().subdivide()
    low = m.decimate(box, 1000)
    assert low.nondegenerate_faces().all()
    staff = trimesh.util.concatenate(
        [
            trimesh.creation.capsule(height=1, radius=0.3, count=[64, 64]),
            trimesh.creation.cylinder(radius=0.01, height=2, sections=48).subdivide(),
        ]
    )
    staff.vertices += np.random.default_rng(2).normal(0, 0.002, staff.vertices.shape)
    low = m.decimate(staff, 2000)
    assert len(np.unique(low.faces)) == len(low.vertices)
    # The thin cylinder folds into a two-sided sheet whose normals cancel: tangents must cope.
    assert np.isfinite(m.vertex_tangents(low, np.zeros((len(low.vertices), 2)))).all()


def test_loading_drops_tangents_older_files_kept_in_extras(tmp_path):
    mesh = trimesh.creation.box()
    mesh.metadata[m.TANGENTS] = np.zeros((len(mesh.vertices), 4)).tolist()
    path = tmp_path / "old.glb"
    path.write_bytes(trimesh.exchange.gltf.export_glb(trimesh.Scene(mesh)))  # the old writer path
    assert m.TANGENTS not in m.load(path).metadata


def test_cleanup_keeps_the_texture_of_a_mesh_with_floaters(tmp_path):
    """A hosted model's textured mesh has UV seams; cleanup must neither crash nor drop colors."""
    import trimesh
    from PIL import Image

    from forja_engine.ops import bake
    from forja_engine.ops import mesh as m

    body = m.unwrap(trimesh.creation.icosphere(subdivisions=3))
    floater = m.unwrap(trimesh.creation.icosphere(subdivisions=1, radius=0.05))
    floater.apply_translation([3, 0, 0])
    material = trimesh.visual.material.PBRMaterial(baseColorTexture=Image.new("RGB", (16, 16), (200, 30, 30)))
    for part in (body, floater):
        part.visual = trimesh.visual.TextureVisuals(uv=part.visual.uv, material=material)
    path = m.save(trimesh.util.concatenate([body, floater]), tmp_path / "in.glb")
    clean = m.cleanup(m.load(path))
    assert len(clean.faces) == len(body.faces)
    assert bake.has_color(clean)


def test_cleanup_keeps_small_parts_set_on_the_body_and_drops_loose_ones():
    """Eyes and buttons are under 1% of a character's surface, as loose specks are."""
    head = trimesh.creation.icosphere(subdivisions=3)
    eye = trimesh.creation.icosphere(subdivisions=2, radius=0.05)
    eyes = [eye.copy().apply_translation([x, 0, 0.98]) for x in (-0.15, 0.15)]
    speck = eye.copy().apply_translation([0, 0, 1.2])
    clean = m.cleanup(trimesh.util.concatenate([head, *eyes, speck]))
    assert len(clean.faces) == len(head.faces) + 2 * len(eye.faces)
    assert clean.bounds[1][2] < 1.1


def test_cleanup_drops_flaps_hanging_from_an_edge_of_the_body():
    """Shape models leave them; they touch the body, and keeping them would leave it open."""
    ball = trimesh.creation.icosphere(subdivisions=4)
    a, b, _ = ball.faces[0]
    tip = ball.vertices[a] * 1.05
    faces = np.vstack([ball.faces, [a, b, len(ball.vertices)]])
    clean = m.cleanup(trimesh.Trimesh(np.vstack([ball.vertices, tip]), faces, process=False))
    assert clean.is_watertight and len(clean.faces) == len(ball.faces)


def test_a_box_meets_a_triangle_only_where_they_cross():
    """The triangle's own bounding box covers both boxes; its surface reaches one."""
    triangle = np.array([[[0, 0, 0], [4, 0, 0], [0, 4, 0]]], dtype=float)
    centers = np.array([[1, 1, 0], [3.5, 3.5, 0], [1, 1, 1]], dtype=float)
    assert m._boxes_meet(centers - 0.2, centers + 0.2, triangle).tolist() == [True, False, False]


def test_cleanup_orients_a_separate_inside_out_part():
    body = trimesh.creation.box()
    part = trimesh.creation.box((0.25, 0.25, 0.25))
    part.apply_translation([1, 0, 0])
    part.invert()
    clean = m.cleanup(trimesh.util.concatenate([body, part]))
    parts = clean.split()
    assert len(parts) == 2
    assert all(p.volume > 0 for p in parts)


def test_cleanup_turns_flipped_faces_of_a_textured_mesh_outward():
    """Winding is fixed across UV seams, not island by island, and the UVs stay."""
    import trimesh
    from PIL import Image

    from forja_engine.ops import bake

    sphere = m.unwrap(trimesh.creation.icosphere(subdivisions=3))
    material = trimesh.visual.material.PBRMaterial(baseColorTexture=Image.new("RGB", (16, 16), (200, 30, 30)))
    sphere.visual = trimesh.visual.TextureVisuals(uv=sphere.visual.uv, material=material)
    faces = sphere.faces.copy()
    faces[::7] = faces[::7, ::-1]
    sphere.faces = faces
    clean = m.cleanup(sphere)
    outward = np.einsum("ij,ij->i", clean.face_normals, clean.triangles_center)
    assert (outward > 0).all()
    assert bake.has_color(clean)
    assert len(clean.visual.uv) == len(clean.vertices)


def test_decimate_reads_the_mesh_input_its_source_names(tmp_path):
    from forja_engine.adapters.builtin import Decimate
    from forja_engine.sdk import ArtifactKind, StageContext, StageInput, StageType

    small = trimesh.creation.icosphere(subdivisions=3)  # 1,280 triangles, 2 wide
    big = trimesh.creation.box((4, 4, 4)).subdivide().subdivide().subdivide()  # 768 triangles, 4 wide
    paths = [m.save(big, tmp_path / "big.glb"), m.save(small, tmp_path / "small.glb")]
    inputs = [StageInput(p, ArtifactKind.MESH_GLB, "") for p in paths]

    def run(name: str, **params) -> trimesh.Trimesh:
        out = tmp_path / name
        out.mkdir()
        ctx = StageContext("d", StageType.MESH_DECIMATE, inputs, {"target_tris": 200, **params}, 0, out)
        return m.load(Decimate().run(ctx)[0].path)

    first, explicit, second = run("a"), run("b", source=0), run("c", source=1)
    assert explicit.bounds.tolist() == first.bounds.tolist()  # 0 is the default
    assert first.extents.max() > 3.5  # the box
    assert second.extents.max() < 2.1  # the sphere
    assert 0 < len(second.faces) <= 200


def test_decimating_a_mesh_split_along_uv_seams_leaves_no_holes():
    # A textured mesh from a shape model has its vertices split along its UV seams. Simplified
    # as is, each UV island shrinks apart from its neighbors and the surface tears open.
    sphere = m.unwrap(trimesh.creation.icosphere(subdivisions=5))
    welded = trimesh.Trimesh(sphere.vertices, sphere.faces, process=False)
    welded.merge_vertices(merge_tex=True, merge_norm=True)
    assert len(sphere.vertices) > len(welded.vertices)  # split along its seams
    low = m.decimate(sphere, 1000)
    joined = trimesh.Trimesh(low.vertices, low.faces, process=False)
    joined.merge_vertices(merge_tex=True, merge_norm=True)
    assert joined.is_watertight
