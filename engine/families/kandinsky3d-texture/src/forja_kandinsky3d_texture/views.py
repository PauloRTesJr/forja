"""The six geometry passes Kandinsky3D's painter reads, without Blender.

Upstream renders them with Cycles in Blender 4.1.1, and later projects the painted views back
through the same passes, so they must match what the model was trained on: orthographic cameras
1.5 from the center of a mesh whose longest side is 1, in Blender's Z-up frame, one ray through
the center of each pixel, position and normal at half precision.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import trimesh
from embreex import rtcore_scene
from embreex.mesh_construction import TriangleMesh
from numpy.typing import NDArray

F32 = NDArray[np.float32]

RADIUS = 1.5
# World to camera, x right, y up, looking along -z: the front (+X), right, back, left, top and
# bottom. The last two are what Blender's to_track_quat gives a camera that looks straight down
# or up, where "up" alone does not say which way the image turns.
CAMERAS: F32 = np.array(
    [
        [[0, 1, 0, 0], [0, 0, 1, 0], [1, 0, 0, -RADIUS]],
        [[-1, 0, 0, 0], [0, 0, 1, 0], [0, 1, 0, -RADIUS]],
        [[0, -1, 0, 0], [0, 0, 1, 0], [-1, 0, 0, -RADIUS]],
        [[1, 0, 0, 0], [0, 0, 1, 0], [0, -1, 0, -RADIUS]],
        [[-1, 0, 0, 0], [0, -1, 0, 0], [0, 0, 1, -RADIUS]],
        [[-1, 0, 0, 0], [0, 1, 0, 0], [0, 0, -1, -RADIUS]],
    ],
    dtype=np.float32,
)


def blender_frame(vertices: NDArray[Any]) -> F32:
    """glTF's Y-up vertices in Blender's Z-up frame, centered, the longest side 1."""
    v = np.asarray(vertices, dtype=np.float64)[:, (0, 2, 1)] * (1, -1, 1)
    v = v / max(float(np.max(np.ptp(v, axis=0))), 1e-12)
    return (v - (v.min(axis=0) + v.max(axis=0)) / 2).astype(np.float32)


def render(mesh: trimesh.Trimesh, size: int = 512) -> tuple[list[dict[str, F32]], list[F32], list[F32]]:
    """What upstream's render_six_view returns: a bundle of passes per view, the normal maps and
    the position maps."""
    v, faces = blender_frame(mesh.vertices), np.asarray(mesh.faces, dtype=np.int32)
    corners = v[faces].astype(np.float64)
    cross = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    lengths = np.maximum(np.linalg.norm(cross, axis=1, keepdims=True), 1e-20)
    face_normals = (cross / lengths).astype(np.float32)
    scene = rtcore_scene.EmbreeScene()
    TriangleMesh(scene=scene, vertices=v, indices=faces)

    axis = (np.arange(size, dtype=np.float32) + 0.5) / size - 0.5
    x, y = (a.reshape(-1, 1) for a in np.meshgrid(axis, -axis))
    bundles, normals, positions = [], [], []
    for camera in CAMERAS:
        right, up, back = camera[:, :3]
        eye = back * RADIUS
        origins = (eye + x * right + y * up).astype(np.float32)
        hits = scene.run(origins, np.broadcast_to(-back, origins.shape).astype(np.float32), output=1)
        hit = hits["primID"] >= 0
        tri, distance = hits["primID"][hit], hits["tfar"][hit]
        point = origins[hit] - back * distance[:, None]
        normal = face_normals[tri]
        # Cycles turns the normal of a face seen from behind toward the ray.
        normal = np.where((normal @ back)[:, None] < 0, -normal, normal)

        position = np.zeros((size * size, 3), dtype=np.float16)
        position[hit] = point
        # Mapped to [0, 1] and then made unit length again, at half precision: what the model saw.
        color = np.zeros((size * size, 3), dtype=np.float16)
        color[hit] = normal * 0.5 + 0.5
        color /= np.sqrt(np.sum(color**2, axis=-1, keepdims=True)) + np.float16(1e-6)
        # Not a true cosine: upstream leaves the vector to the camera unnormalized.
        facing = np.zeros(size * size, dtype=np.float16)
        facing[hit] = np.clip(np.einsum("ij,ij->i", normal, eye - point) * 0.5 + 0.5, 0, 1)
        far = RADIUS + math.sqrt(3.0)
        depth = np.full(size * size, far, dtype=np.float32)
        depth[hit] = distance
        closest = float(np.min(depth))
        span = float(np.max(depth)) - closest
        near = 1.0 - (depth - closest) / span if span > 1e-8 else np.zeros_like(depth)

        positions.append(position.astype(np.float32).reshape(size, size, 3))
        normals.append(color.astype(np.float32).reshape(size, size, 3))
        bundles.append(
            {
                "position": positions[-1],
                "depth": near.astype(np.float32).reshape(size, size),
                "cosine": facing.astype(np.float32).reshape(size, size),
                "world_to_camera": camera,
            }
        )
    return bundles, normals, positions
