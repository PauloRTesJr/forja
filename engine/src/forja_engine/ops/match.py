"""Pull a painted texture back toward the reference image it was painted from.

Multiview painters regenerate every view, the one the reference shows included, so colors
drift per material and detail the reference has is lost. Seen from the reference's own camera,
the reference is ground truth. Shape models return a canonical pose, not the image's view
(concept art is often drawn from a three-quarter angle), so this module first fits that
camera, then:

1. learns per-color corrections in CIELAB on the surface the camera sees and applies them to
   every texel by color, so the back follows the front;
2. blends the reference onto texels that face the camera and are visible, feathered by how
   directly they face it and by the distance to the silhouette edge, after bending it a few
   pixels onto the surface it belongs to.

Cameras are orthographic along -Z after the view rotation (glTF front is +Z); image right is
+X and image up is +Y.
"""

from __future__ import annotations

import logging
import math
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import numpy as np
import trimesh
from numpy.typing import NDArray
from PIL import Image
from scipy import ndimage, signal
from scipy.cluster.vq import kmeans2
from scipy.spatial import cKDTree

from forja_engine.ops import bake
from forja_engine.ops import mesh as mesh_ops

log = logging.getLogger(__name__)

F64 = NDArray[np.float64]

_XYZ = np.array(
    [[0.4124564, 0.3575761, 0.1804375], [0.2126729, 0.7151522, 0.0721750], [0.0193339, 0.1191920, 0.9503041]]
)
_WHITE = np.array([0.95047, 1.0, 1.08883])
_D = 6 / 29
_LUMA = np.array([0.2126, 0.7152, 0.0722])


def srgb_to_lab(rgb: F64) -> F64:
    """sRGB in 0..1 (any leading shape, last axis 3) to CIELAB under D65."""
    lin = np.where(rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4)
    t = (lin @ _XYZ.T) / _WHITE
    f = np.where(t > _D**3, np.cbrt(t), t / (3 * _D**2) + 4 / 29)
    return np.stack([116 * f[..., 1] - 16, 500 * (f[..., 0] - f[..., 1]), 200 * (f[..., 1] - f[..., 2])], -1)


def lab_to_srgb(lab: F64) -> F64:
    fy = (lab[..., 0] + 16) / 116
    f = np.stack([fy + lab[..., 1] / 500, fy, fy - lab[..., 2] / 200], -1)
    t = np.where(f > _D, f**3, 3 * _D**2 * (f - 4 / 29)) * _WHITE
    lin = np.clip(t @ np.linalg.inv(_XYZ).T, 0, 1)
    return np.where(lin <= 0.0031308, lin * 12.92, 1.055 * lin ** (1 / 2.4) - 0.055)


@dataclass(frozen=True)
class Projection:
    """Front orthographic camera: pixel = (x * scale + ox, -y * scale + oy)."""

    scale: float
    ox: float
    oy: float

    def __call__(self, xyz: F64) -> F64:
        return np.stack([xyz[:, 0] * self.scale + self.ox, -xyz[:, 1] * self.scale + self.oy], -1)

    def resized(self, factor: float) -> Projection:
        return Projection(self.scale * factor, self.ox * factor, self.oy * factor)


@dataclass(frozen=True)
class View:
    """Where the reference was seen from: the mesh is turned by yaw (about +Y), then tilted by
    pitch (about +X, positive shows the top), then projected orthographically along -Z."""

    yaw: float
    pitch: float
    proj: Projection

    def rotation(self) -> F64:
        y, p = np.radians(self.yaw), np.radians(self.pitch)
        ry = np.array([[np.cos(y), 0, np.sin(y)], [0, 1, 0], [-np.sin(y), 0, np.cos(y)]])
        rx = np.array([[1, 0, 0], [0, np.cos(p), -np.sin(p)], [0, np.sin(p), np.cos(p)]])
        return rx @ ry


@dataclass(frozen=True)
class MatchResult:
    texture: Image.Image
    view: View
    iou: float  # silhouette vs reference alpha in the fitted view; low means a bad fit
    shift_lab: tuple[float, float, float]  # mean change applied to L, a, b
    reprojected: float  # share of texels that took any of the reference
    # Per side view given: (IoU of its best fit, share of texels it reached, used as labelled).
    # A view that was skipped reaches 0.0; one used opposite to its label is drawn facing the
    # other way than its name says.
    sides: dict[str, tuple[float, float, bool]] = field(default_factory=dict)


def _iou(a: NDArray[np.bool_], b: NDArray[np.bool_]) -> float:
    union = int(np.count_nonzero(a | b))
    return int(np.count_nonzero(a & b)) / union if union else 0.0


def _rot(yaw: float, pitch: float) -> F64:
    return View(yaw, pitch, Projection(1, 0, 0)).rotation()


def _splat(
    xyz: F64, nz: F64, values: F64, proj: Projection, size: int
) -> tuple[NDArray[np.bool_], F64, NDArray[np.bool_]]:
    """Silhouette of all points, plus the mean value of camera-facing points per pixel.

    No depth test: the silhouette does not need one, and averaging only facing points is close
    enough to the visible surface for scoring. Skipping the sort keeps each candidate cheap.
    """
    px = proj(xyz)
    ix, iy = np.floor(px[:, 0]).astype(int), np.floor(px[:, 1]).astype(int)
    ok = (ix >= 0) & (ix < size) & (iy >= 0) & (iy < size)
    pix = iy[ok] * size + ix[ok]
    covered = np.bincount(pix, minlength=size * size) > 0
    front = nz[ok] > 0.2
    count = np.bincount(pix[front], minlength=size * size)
    total = np.bincount(pix[front], weights=values[ok][front], minlength=size * size)
    mean = np.where(count > 0, total / np.maximum(count, 1), 0.0)
    return covered.reshape(size, size), mean.reshape(size, size), (count > 0).reshape(size, size)


_PITCH_RANGE = (-10.0, 30.0)


def _ncc(a: F64, b: F64, where: NDArray[np.bool_]) -> float:
    if np.count_nonzero(where) < 64:
        return 0.0
    x, y = a[where], b[where]
    x, y = x - x.mean(), y - y.mean()
    return float(np.sum(x * y) / max(np.sqrt(np.sum(x * x) * np.sum(y * y)), 1e-12))


def fit(
    points: F64,
    normals: F64,
    luma: F64,
    alpha: NDArray[np.bool_],
    ref_luma: F64,
    yaw0: float = 0.0,
    yaw_range: float = 45.0,
    pitch_range: tuple[float, float] = _PITCH_RANGE,
    work: int = 256,
) -> tuple[View, float]:
    """Camera that best overlays the mesh on the reference: yaw and pitch by coarse-to-fine
    search, scale and offset from the bounding box, scored by silhouette overlap plus
    correlation of luminance with the painted surface (which places eyes, straps and edges).

    Points are surface samples, so the cost does not grow with the triangle count.
    """
    view, iou, _ = _fit_scored(points, normals, luma, alpha, ref_luma, yaw0, yaw_range, pitch_range, work)
    return view, iou


def _fit_scored(
    points: F64,
    normals: F64,
    luma: F64,
    alpha: NDArray[np.bool_],
    ref_luma: F64,
    yaw0: float,
    yaw_range: float,
    pitch_range: tuple[float, float],
    work: int,
) -> tuple[View, float, float]:
    """`fit` plus the search score of the chosen angles (silhouette overlap plus luminance
    correlation), which tells two candidate cameras apart where their silhouettes agree."""
    size = alpha.shape[0]
    k = work / size
    target = np.asarray(Image.fromarray(alpha).resize((work, work), Image.Resampling.BOX)) > 0
    target_luma = ndimage.gaussian_filter(
        np.asarray(Image.fromarray(ref_luma.astype(np.float32)).resize((work, work), Image.Resampling.BOX)),
        1.0,
    )
    ys, xs = np.nonzero(alpha)
    top, bottom = int(np.min(ys)), int(np.max(ys)) + 1
    cx = (int(np.min(xs)) + int(np.max(xs)) + 1) / 2

    def place(yaw: float, pitch: float) -> tuple[View, float]:
        rot = _rot(yaw, pitch)
        xyz = points @ rot.T
        lo, hi = xyz[:, :2].min(0), xyz[:, :2].max(0)
        # Height is the steadier anchor: thin parts (a staff, a tail) change the width more.
        s = (bottom - top) / max(hi[1] - lo[1], 1e-9)
        proj = Projection(s, cx - s * (lo[0] + hi[0]) / 2, (top + bottom) / 2 + s * (lo[1] + hi[1]) / 2)
        covered, lum, front = _splat(xyz, normals @ rot[2], luma, proj.resized(k), work)
        mask = ndimage.binary_closing(covered, iterations=2)
        lum = ndimage.gaussian_filter(_fill(lum, front), 1.0)
        both = mask & target
        score = _iou(mask, target) + 0.5 * _ncc(lum, target_luma, ndimage.binary_erosion(both, iterations=2))
        return View(yaw, pitch, proj), score

    best_view, best = place(yaw0, 0.0)
    tried = {(yaw0, 0.0)}
    step = (15.0, 10.0)
    center = (yaw0, 0.0)
    while step[0] >= 1.0:
        for i in (-2, -1, 0, 1, 2):
            for j in (-1, 0, 1):
                yaw = float(np.clip(center[0] + i * step[0], yaw0 - yaw_range, yaw0 + yaw_range))
                pitch = float(np.clip(center[1] + j * step[1], *pitch_range))
                if (yaw, pitch) in tried:
                    continue
                tried.add((yaw, pitch))
                view, score = place(yaw, pitch)
                if score > best + 1e-6:
                    best_view, best = view, score
        center = (best_view.yaw, best_view.pitch)
        step = (step[0] / 2, step[1] / 2)

    # Final 2D refinement on silhouette overlap at the chosen angles.
    xyz = points @ best_view.rotation().T
    base = best_view.proj
    covered, _, _ = _splat(xyz, normals @ best_view.rotation()[2], luma, base.resized(k), work)
    mask = ndimage.binary_closing(covered, iterations=2)
    img = Image.fromarray(mask)
    c = work / 2

    def warped(z: float, dx: float, dy: float) -> NDArray[np.bool_]:
        coeffs = (1 / z, 0, c - (c + dx) / z, 0, 1 / z, c - (c + dy) / z)
        return (
            np.asarray(img.transform(img.size, Image.Transform.AFFINE, coeffs, Image.Resampling.NEAREST)) > 0
        )

    cur, iou = (1.0, 0.0, 0.0), _iou(mask, target)
    steps = [0.04, work * 0.02]
    while steps[1] >= 0.25:
        improved = False
        for dim, st in ((0, steps[0]), (1, steps[1]), (2, steps[1])):
            for sign in (-1, 1):
                cand = list(cur)
                cand[dim] += sign * st
                score = _iou(warped(*cand), target)
                if score > iou + 1e-6:
                    cur, iou, improved = (cand[0], cand[1], cand[2]), score, True
        if not improved:
            steps = [steps[0] / 2, steps[1] / 2]
    z, dx, dy = cur
    # Undo the warp in full-size pixels: p' = z * (p - c) + c + d.
    cf, dxf, dyf = size / 2, dx / k, dy / k
    proj = Projection(base.scale * z, z * (base.ox - cf) + cf + dxf, z * (base.oy - cf) + cf + dyf)
    return View(best_view.yaw, best_view.pitch, proj), iou, best


def _fill(values: F64, mask: NDArray[np.bool_]) -> F64:
    """Fill holes in a splatted image from the nearest covered pixel."""
    if mask.all() or not mask.any():
        return values
    _, (iy, ix) = ndimage.distance_transform_edt(~mask, return_indices=True)
    return values[iy, ix]


_ZBUFFER_BATCH = 1 << 18  # candidate pixels per batch: small enough to stay in cache


def zbuffer(
    vertices: F64, faces: NDArray[np.int64], proj: Projection, size: int
) -> tuple[NDArray[np.int64], NDArray[np.float32], F64]:
    """Nearest triangle id (-1 where empty), its barycentrics and its depth (+Z is near) per pixel.

    Triangles are rasterized over their bounding boxes in batches, in parallel; the batches are
    merged in order, so where two triangles are equally near the lower id wins, as when drawing
    them one after the other and replacing a pixel only by a nearer one.
    """
    tri_id = np.full(size * size, -1, dtype=np.int64)
    bary = np.zeros((size * size, 3), dtype=np.float32)
    depth = np.full(size * size, -np.inf)
    tri = proj(vertices)[faces] - 0.5  # pixel centers
    lo = np.clip(np.floor(tri.min(axis=1)).astype(np.int64), 0, size - 1)
    span = np.clip(np.ceil(tri.max(axis=1)).astype(np.int64), 0, size - 1) - lo + 1
    a, b, c = tri[:, 0], tri[:, 1], tri[:, 2]
    # Per-triangle terms of the barycentric formula, each computed as the per-pixel one would be.
    det = (b[:, 1] - c[:, 1]) * (a[:, 0] - c[:, 0]) + (c[:, 0] - b[:, 0]) * (a[:, 1] - c[:, 1])
    coef = np.stack(
        [b[:, 1] - c[:, 1], c[:, 0] - b[:, 0], c[:, 1] - a[:, 1], a[:, 0] - c[:, 0], c[:, 0], c[:, 1], det],
        1,
    )
    tz = vertices[:, 2][faces]
    ids = np.nonzero(np.abs(det) >= 1e-12)[0]
    ends = np.cumsum(span[ids, 0] * span[ids, 1])
    bounds: list[NDArray[np.int64]] = []
    start = 0
    while start < len(ids):
        done = ends[start - 1] if start else 0
        stop = min(len(ids), max(start + 1, int(np.searchsorted(ends, done + _ZBUFFER_BATCH, side="right"))))
        bounds.append(ids[start:stop])
        start = stop

    def batch(t: NDArray[np.int64]) -> tuple[NDArray[np.int64], F64, NDArray[np.int64], F64]:
        n = span[t, 0] * span[t, 1]
        owner = np.repeat(t, n)
        local = np.arange(int(n.sum())) - np.repeat(np.cumsum(n) - n, n)
        xs = lo[owner, 0] + local % span[owner, 0]
        ys = lo[owner, 1] + local // span[owner, 0]
        k = coef[owner]
        dx, dy = xs - k[:, 4], ys - k[:, 5]
        w0 = (k[:, 0] * dx + k[:, 1] * dy) / k[:, 6]
        w1 = (k[:, 2] * dx + k[:, 3] * dy) / k[:, 6]
        w2 = 1.0 - w0 - w1
        inside = np.nonzero((w0 >= -1e-4) & (w1 >= -1e-4) & (w2 >= -1e-4))[0]
        w0, w1, w2, h = w0[inside], w1[inside], w2[inside], tz[owner[inside]]
        z = w0 * h[:, 0] + w1 * h[:, 1] + w2 * h[:, 2]
        return (ys * size + xs)[inside], z, owner[inside], np.stack([w0, w1, w2], axis=-1)

    threads = max(1, min(4, os.cpu_count() or 1, len(bounds)))
    with ThreadPoolExecutor(threads) as pool:
        for first in range(0, len(bounds), 4 * threads):  # a few waves in flight bound the memory
            for texel, z, owner, w in pool.map(batch, bounds[first : first + 4 * threads]):
                # Of equally near triangles in one batch the lowest id stays, so the candidates
                # are written last-to-first and the lowest lands last.
                before = depth[texel]
                np.maximum.at(depth, texel, z)
                won = ((z == depth[texel]) & (z > before))[::-1]
                tri_id[texel[::-1][won]] = owner[::-1][won]
                bary[texel[::-1][won]] = w[::-1][won]
    return tri_id.reshape(size, size), bary.reshape(size, size, 3), depth.reshape(size, size)


def _sample(img: F64, px: F64) -> F64:
    """Bilinear sample of an (h, w, c) array at pixel coordinates (x, y), centers at +0.5."""
    coords = [px[:, 1] - 0.5, px[:, 0] - 0.5]
    return np.stack(
        [
            ndimage.map_coordinates(img[..., ch], coords, order=1, mode="nearest")
            for ch in range(img.shape[-1])
        ],
        -1,
    )


def color_transfer(
    rendered: F64,
    target: F64,
    lab: F64,
    color: float = 1.0,
    lightness: float = 0.0,
    clusters: int = 8,
    seed: int = 0,
    sigma: float = 12.0,
    prior: int = 500,
) -> F64:
    """Per-color corrections learned on the visible front, applied to every texel by color.

    Painters drift per material (a robe too green and too saturated, fur about right), and the
    back drifts further than the front, so neither one global transform nor fixed offsets fit.
    The front's rendered colors are clustered; each cluster learns a hue rotation and chroma
    scale about the neutral axis (a complex least-squares fit in the a/b plane) and a median
    lightness offset. Clusters with few samples lean on the global fit. Texels blend their
    nearest clusters' corrections, so the back follows the front by color, not by position.
    """
    rng = np.random.default_rng(seed)
    if len(rendered) > 50_000:
        pick = rng.choice(len(rendered), 50_000, replace=False)
        rendered, target = rendered[pick], target[pick]
    zr = rendered[:, 1] + 1j * rendered[:, 2]
    zt = target[:, 1] + 1j * target[:, 2]

    def chroma_fit(r: NDArray[np.complex128], t: NDArray[np.complex128]) -> complex:
        power = float(np.mean(np.abs(r) ** 2))
        if power < 4.0:
            return 1 + 0j  # near-gray: a hue angle means nothing and a scale stays near zero anyway
        w = complex(np.mean(t * np.conj(r)) / power)
        k, theta = np.clip(abs(w), 0.5, 1.5), np.clip(np.angle(w), -np.pi / 6, np.pi / 6)
        return complex(k * np.exp(1j * theta))

    overall_w, overall_l = chroma_fit(zr, zt), float(np.median(target[:, 0] - rendered[:, 0]))
    distinct = len(np.unique(np.round(rendered), axis=0))
    if distinct < 2:
        centers, label = rendered[:1], np.zeros(len(rendered), dtype=np.int64)
    else:
        centers, label = kmeans2(rendered, min(clusters, distinct), minit="++", seed=rng)
    ws = np.empty(len(centers), dtype=np.complex128)
    ls = np.empty(len(centers))
    for j in range(len(centers)):
        mem = label == j
        n = int(np.count_nonzero(mem))
        wj = chroma_fit(zr[mem], zt[mem]) if n else overall_w
        lj = float(np.median(target[mem, 0] - rendered[mem, 0])) if n else overall_l
        ws[j] = (n * wj + prior * overall_w) / (n + prior)
        ls[j] = (n * lj + prior * overall_l) / (n + prior)

    out = np.empty_like(lab)
    for start in range(0, len(lab), 1 << 18):  # chunks keep the texel x cluster table small
        part = lab[start : start + (1 << 18)]
        d2 = ((part[:, None, :] - centers[None]) ** 2).sum(-1)
        p = np.exp(-(d2 - d2.min(1, keepdims=True)) / (2 * sigma**2))
        p /= p.sum(1, keepdims=True)
        w = 1 + color * (p @ ws - 1)
        z = (part[:, 1] + 1j * part[:, 2]) * w
        out[start : start + len(part)] = np.stack([part[:, 0] + lightness * (p @ ls), z.real, z.imag], -1)
    return out


def flow(
    rendered: F64,
    reference: F64,
    mask: NDArray[np.bool_],
    block: int = 48,
    stride: int = 24,
    radius: int = 16,
    min_ncc: float = 0.3,
) -> F64:
    """Per-pixel (dx, dy) such that reference(p + d) shows what rendered(p) shows.

    The generated shape is never a pixel-exact match for the image, so a strap or a hand sits
    a few pixels off and reprojection would draw it twice. Blocks of the rendered view are
    matched against the reference by normalized cross-correlation of high-passed luminance
    (shading differs between the delit texture and the lit image, edges do not). Weak or
    featureless blocks keep zero motion; the field is smoothed so it bends, never tears.
    """
    size = rendered.shape[0]

    def highpass(x: F64) -> F64:
        return x - ndimage.gaussian_filter(x, block / 6)

    r, t = highpass(rendered), highpass(reference)
    t = np.pad(t, radius, mode="edge")
    half = block // 2
    centers = np.arange(half, size - half, stride)
    grid = np.zeros((len(centers), len(centers), 2))
    weight = np.zeros((len(centers), len(centers)))
    side = 2 * radius + 1
    for gi, cy in enumerate(centers):
        for gj, cx in enumerate(centers):
            if mask[cy - half : cy + half, cx - half : cx + half].mean() < 0.6:
                continue
            p = r[cy - half : cy + half, cx - half : cx + half]
            p = p - p.mean()
            pn = float(np.sqrt(np.sum(p * p)))
            if pn < 1e-3 * block:
                continue  # featureless: nothing to align on
            w = t[cy - half : cy + half + 2 * radius, cx - half : cx + half + 2 * radius]
            num = signal.correlate(w, p, mode="valid", method="fft")
            box = np.ones((block, block))
            s1 = signal.correlate(w, box, mode="valid", method="fft")
            s2 = signal.correlate(w * w, box, mode="valid", method="fft")
            var = np.maximum(s2 - s1 * s1 / block**2, 1e-12)
            ncc = num / (pn * np.sqrt(var))
            k = int(np.argmax(ncc))
            dy, dx = divmod(k, side)
            peak = float(ncc.flat[k])
            if peak >= min_ncc and peak > float(ncc[radius, radius]) + 0.02:
                grid[gi, gj] = (dx - radius, dy - radius)
                weight[gi, gj] = peak
            elif float(ncc[radius, radius]) >= min_ncc:
                weight[gi, gj] = float(ncc[radius, radius])  # already aligned: anchor zero motion
    # A median rejects lone outliers, a weighted blur fills the gaps between confident blocks.
    for ch in range(2):
        grid[..., ch] = ndimage.median_filter(grid[..., ch], size=3) * (weight > 0)
    num = ndimage.gaussian_filter(grid * weight[..., None], (1.0, 1.0, 0))
    den = ndimage.gaussian_filter(weight, 1.0)[..., None]
    smooth = np.where(den > 1e-6, num / np.maximum(den, 1e-6), 0.0)
    # Grid cell (i, j) sits at pixel (half + j * stride, half + i * stride).
    gy, gx = np.meshgrid((np.arange(size) - half) / stride, (np.arange(size) - half) / stride, indexing="ij")
    full = np.stack(
        [ndimage.map_coordinates(smooth[..., ch], [gy, gx], order=1, mode="nearest") for ch in range(2)], -1
    )
    return full


def _smoothstep(e0: float, e1: float, x: F64) -> F64:
    t = np.clip((x - e0) / max(e1 - e0, 1e-9), 0, 1)
    return t * t * (3 - 2 * t)


def _tex_at(uv: F64, f: NDArray[np.int64], face: NDArray[np.int64], weights: F64, image: F64) -> F64:
    puv = np.einsum("ij,ijk->ik", weights, uv[f[face]])
    return _sample(image, np.stack([puv[:, 0] * image.shape[1], (1 - puv[:, 1]) * image.shape[0]], -1))


_TUNED_AT = 1024


def _scale(size: int) -> float:
    """How much larger than the 1024 px the alignment and visibility widths were tuned at a
    picture is. Smaller pictures keep those widths: blocks shrunk below them would lock onto
    noise."""
    return max(1.0, size / _TUNED_AT)


_FRONT_IOU = 0.80
_SIDE_IOU = 0.75
_RECOVERY_IOU = 0.70


def _outline_flow(target: F64, source: F64) -> F64:
    """Small, smooth shifts from the rendered outline to the reference, in (y, x) order."""
    coords = np.indices(target.shape, dtype=float)
    delta = np.zeros_like(coords)
    # A broad edge first catches displaced limbs. Narrow edges then locate their tips.
    for sigma, smooth in ((3.0, 5), (1.5, 3), (0.75, 2)):
        goal = ndimage.gaussian_filter(target, sigma)
        blurred = ndimage.gaussian_filter(source, sigma)
        for _ in range(4):
            moved = ndimage.map_coordinates(blurred, coords + delta, order=1)
            error = goal - moved
            grad = np.array(np.gradient(moved))
            step = grad * error / ((grad**2).sum(axis=0) + (error / sigma) ** 2 + 0.002)
            delta += 2 * ndimage.gaussian_filter(step, (0, smooth, smooth))
            delta = ndimage.gaussian_filter(delta, (0, 0.85, 0.85))
    return delta


def _accents(rgb: F64, mask: F64) -> NDArray[np.int64]:
    """Isolated color peaks relative to their surroundings, independent of lighting."""
    local = ndimage.gaussian_filter(rgb, (3.5, 3.5, 0))
    local /= np.maximum(0.01, ndimage.gaussian_filter(mask, 3.5))[..., None]
    diff = rgb - local * mask[..., None]
    chroma = diff - diff.mean(-1, keepdims=True)
    strength = ndimage.gaussian_filter(np.maximum(chroma - 0.065, 0), (0.5, 0.5, 0))
    peak = ndimage.maximum_filter(strength, (7, 7, 1))
    return np.argwhere((strength == peak) & (strength > 0.045) & (mask[..., None] > 0.9))


def _anchor_accents(delta: F64, painted: NDArray[np.int64], reference: NDArray[np.int64]) -> None:
    # An eye can sit well inside a matching outline. Anchor it only if the same color
    # stands out in both pictures and there is no competing peak in either direction.
    offsets = np.zeros_like(delta)
    weights = np.zeros(delta.shape[1:])
    for channel in range(3):
        a = painted[painted[:, 2] == channel, :2]
        b = reference[reference[:, 2] == channel, :2]
        if not len(a) or not len(b):
            continue
        predicted = a + delta[:, a[:, 0], a[:, 1]].T
        dist, ids = cKDTree(b).query(predicted, k=2)
        reverse, _ = cKDTree(predicted).query(b, k=2)
        keep = (dist[:, 0] <= 7) & (dist[:, 1] > 8) & (reverse[ids[:, 0], 1] > 8)
        y, x = a[keep].T
        offsets[:, y, x] += (b[ids[keep, 0]] - predicted[keep]).T
        weights[y, x] += 1
    if weights.any():
        sigma = 5.25
        norm = ndimage.gaussian_filter(weights, sigma)
        delta += ndimage.gaussian_filter(offsets, (0, sigma, sigma)) / np.maximum(
            norm, 1 / (2 * math.pi * sigma**2)
        )


def _recover(
    hit: NDArray[np.bool_], alpha: NDArray[np.bool_], painted: F64, rgb: F64, required: float
) -> F64 | None:
    """Try a bounded registration on a borderline fit. Return (dx, dy, confidence)
    at working resolution, or reject the view if the usual overlap is still out of reach.
    """
    work = 256

    def shrink(channel: F64) -> F64:
        img = Image.fromarray(channel.astype(np.float32))
        return np.asarray(img.resize((work, work), Image.Resampling.BOX), dtype=float)

    def small_rgb(image: F64, mask: NDArray[np.bool_]) -> F64:
        return np.stack([shrink(c * mask) for c in image.transpose(2, 0, 1)], -1)

    target = shrink(hit.astype(float))
    source = shrink(alpha.astype(float))
    paint = small_rgb(painted, hit)
    ref = small_rgb(rgb, alpha)
    delta = _outline_flow(target, source)
    _anchor_accents(delta, _accents(paint, target), _accents(ref, source))
    delta *= np.minimum(1, (work * 0.025) / np.maximum(1e-8, np.linalg.norm(delta, axis=0)))
    coords = np.indices(target.shape) + delta
    moved = ndimage.map_coordinates(source, coords, order=1)
    if _iou(target > 0.5, moved > 0.5) < required:
        return None

    # A good global match can hide a missing limb. Require support in the original
    # neighbourhood as well as after alignment, so a nearby part cannot take its place.
    def overlap(other: F64) -> F64:
        intersection = ndimage.uniform_filter(np.minimum(target, other), 41)
        union = ndimage.uniform_filter(np.maximum(target, other), 41)
        return intersection / np.maximum(union, 1e-6)

    # Where the outlines disagree, avoid painting a different material across the
    # boundary. Compare broad color regions so fine markings can still be restored.
    def tint(colors: F64, mask: F64) -> F64:
        mean = ndimage.gaussian_filter(colors, (3, 3, 0))
        mean /= np.maximum(0.01, ndimage.gaussian_filter(mask, 3))[..., None]
        return mean - mean.mean(axis=-1, keepdims=True)

    aligned = np.stack(
        [ndimage.map_coordinates(c, coords, order=1) for c in tint(ref, source).transpose(2, 0, 1)], -1
    )
    change = np.linalg.norm(tint(paint, target) - aligned, axis=-1)
    prior = overlap(source)
    support = overlap(moved)
    trust = _smoothstep(0.53, 0.76, prior) * _smoothstep(0.65, 0.9, support)
    conflict = _smoothstep(0.07, 0.14, change)
    trust *= 1 - ndimage.maximum_filter(conflict, 9) * (1 - _smoothstep(0.72, 0.85, prior))
    return np.stack([delta[1], delta[0], trust], -1)


def _project(
    out: F64,
    mesh: trimesh.Trimesh,
    uv: F64,
    f: NDArray[np.int64],
    raster: tuple[NDArray[np.int64], NDArray[np.float32]],
    view: View,
    geom: tuple[F64, NDArray[np.int64], NDArray[np.float32], F64],
    rgb: F64,
    alpha: NDArray[np.bool_],
    reproject: float,
    facing: tuple[float, float],
    feather: float,
    align: bool,
    recover_to: float | None = None,
) -> float:
    """Blend one reference into the texture `out`, in place, on the texels that face its camera
    and are visible from it. `geom` is the mesh turned into the view and its z-buffer (vertices,
    triangle ids, barycentrics, depth). Returns the share of texels it touched."""
    v, tri_id, bary, depth = geom
    size = rgb.shape[0]
    rot = view.rotation()
    hit = tri_id >= 0
    motion = recovery = None
    if align and size > 48:
        colors = _tex_at(uv, f, tri_id[hit], bary[hit].astype(np.float64), out)
        if recover_to is not None:
            painted = np.zeros_like(rgb)
            painted[hit] = colors
            recovery = _recover(hit, alpha, painted, rgb, recover_to)
            del painted
            if recovery is None:
                return 0.0
            # Local confidence already softens mismatched edges. Keep narrow features
            # such as fingers and horns from being feathered away a second time.
            feather *= 0.5
            facing = (facing[0] * 0.75, facing[1] * 0.87)
        else:
            seen = np.zeros((size, size))
            seen[hit] = colors @ _LUMA
            block = 2 * round(24 * _scale(size))
            radius = round(16 * _scale(size))
            motion = flow(_fill(seen, hit), rgb @ _LUMA, hit & alpha, block, block // 2, radius)
        del colors
    elif recover_to is not None:
        return 0.0
    tid, tb = raster
    ty, tx = np.nonzero(tid >= 0)
    corners = f[tid[ty, tx]]
    w = tb[ty, tx].astype(np.float64)[..., None]
    pos = np.sum(v[corners] * w, axis=1)
    nrm = np.sum((np.asarray(mesh.vertex_normals, dtype=np.float64) @ rot.T)[corners] * w, axis=1)
    nrm /= np.maximum(np.linalg.norm(nrm, axis=1, keepdims=True), 1e-12)
    px = view.proj(pos)
    ix = np.clip(px[:, 0].astype(int), 0, size - 1)
    iy = np.clip(px[:, 1].astype(int), 0, size - 1)
    # Visible when nothing in the 3x3 neighbourhood (at 1024 px) is nearer: conservative at
    # silhouette edges, and as wide in the picture whatever its resolution.
    near = ndimage.maximum_filter(depth, size=2 * math.ceil(_scale(size)) + 1)
    tol = 0.005 * float(np.linalg.norm(mesh.extents))
    front = (mesh.face_normals @ rot[2])[tid[ty, tx]] > 0
    visible = (pos[:, 2] >= near[iy, ix] - tol) & hit[iy, ix] & front
    edge = ndimage.distance_transform_edt(alpha)
    amount = reproject * _smoothstep(*facing, nrm[:, 2]) * visible
    if recovery is None:
        amount *= alpha[iy, ix]
    keep = np.flatnonzero(amount > 0)
    source = px[keep]
    if recovery is not None:
        scale = len(recovery) / size
        adjustment = _sample(recovery, source * scale)
        source += adjustment[:, :2] / scale
        amount[keep] *= adjustment[:, 2]
    elif motion is not None:
        source += _sample(motion, source)
    # Alignment can push a valid surface sample into transparent background. Require
    # the whole bilinear footprint to be inside the matte. Only the registered
    # silhouette can support points outside the original outline.
    distance = _sample(edge[..., None], source)[:, 0]
    inside = (source >= 0.5).all(1) & (source <= size - 0.5).all(1)
    valid = inside & (distance >= math.sqrt(2)) & (amount[keep] > 0)
    keep = keep[valid]
    clearance = distance[valid]
    if recovery is None:
        clearance = np.minimum(clearance, edge[iy[keep], ix[keep]])
    blend = amount[keep] * np.minimum(1, clearance / max(feather * size, 1.0))
    ref_at = _sample(rgb, source[valid])
    y, x = ty[keep], tx[keep]
    out[y, x] += (ref_at - out[y, x]) * blend[:, None]
    return len(keep) / len(amount) if len(amount) else 0.0


# `_rot` turns the mesh about +Y and the camera looks along -Z with image right = +X. Forja's
# subject faces +Z with its left at +X (decision 32). At yaw +90 the front points to image
# right and -X, the subject's right, faces the camera: that is how a `right` reference is drawn
# (facing the image's right edge). At yaw -90 it is the left side, facing the left edge.
_SIDE_YAW = {"back": 180.0, "left": -90.0, "right": 90.0}
_SIDE_YAW_RANGE = 20.0


@dataclass(frozen=True)
class _Side:
    name: str
    view: View | None  # None: skipped
    rgb: F64
    alpha: NDArray[np.bool_]
    iou: float
    as_labelled: bool


def _arrays(image: Image.Image) -> tuple[F64, NDArray[np.bool_]]:
    """RGB and silhouette of a reference, on a square canvas (the fit assumes one)."""
    img = image.convert("RGBA")
    side = max(img.size)
    if img.size != (side, side):
        canvas = Image.new("RGBA", (side, side), (0, 0, 0, 0))
        canvas.paste(img, ((side - img.width) // 2, (side - img.height) // 2))
        img = canvas
    rgba = np.asarray(img, dtype=np.float64) / 255
    return rgba[..., :3], rgba[..., 3] > 0.5


_SAME_PICTURE_IOU = 0.9


def _same_picture(hi: Image.Image | None, alpha: NDArray[np.bool_]) -> tuple[F64, NDArray[np.bool_]] | None:
    """RGB and silhouette of a larger version of the reference, or None when `hi` is not one:
    not larger, not square, or its outline does not match, which would put the picture on the
    wrong texels."""
    size = alpha.shape[0]
    if hi is None or hi.width != hi.height or hi.width <= size:
        return None
    rgb, big = _arrays(hi)
    shrunk = Image.fromarray(big.astype(np.uint8) * 255).resize((size, size), Image.Resampling.BOX)
    if _iou(np.asarray(shrunk) > 127, alpha) < _SAME_PICTURE_IOU:
        log.warning("texture.match: the larger reference is not the same picture as the framed one: ignored")
        return None
    return rgb, big


def _fit_sides(
    sides: dict[str, Image.Image],
    points: F64,
    normals: F64,
    luma: F64,
    front: View,
    min_iou: float,
) -> list[_Side]:
    """A camera for each side reference, in the order back, left, right.

    Whoever made a sheet may have swapped its two sides, and an outline cannot tell which way a
    side view faces, so `left` and `right` are each fitted facing both ways and take the better.
    If both choose one way, the better fit keeps it and the other takes the opposite way when
    its fit there is good enough. A view that fits nowhere is skipped.
    """
    names: list[str] = [n for n in ("back", "left", "right") if n in sides]
    arrays = {n: _arrays(sides[n]) for n in names}
    fits: dict[str, dict[float, tuple[View, float, float]]] = {}
    for n in names:
        rgb, alpha = arrays[n]
        offsets = (_SIDE_YAW[n],) if n == "back" else (-90.0, 90.0)
        fits[n] = (
            {
                off: _fit_scored(
                    points,
                    normals,
                    luma,
                    alpha,
                    rgb @ _LUMA,
                    front.yaw + off,
                    _SIDE_YAW_RANGE,
                    _PITCH_RANGE,
                    256,
                )
                for off in offsets
            }
            if alpha.any()
            else {}
        )

    chosen: dict[str, float] = {}
    for n in names:
        good = {off: c for off, c in fits[n].items() if c[1] >= min_iou}
        if good:
            chosen[n] = max(good, key=lambda off: good[off][2])
    shown = {n: max((c[1] for c in fits[n].values()), default=0.0) for n in names}
    if "left" in chosen and "right" in chosen and chosen["left"] == chosen["right"]:
        way = chosen["left"]
        loser = "right" if fits["left"][way][2] >= fits["right"][way][2] else "left"
        other = fits[loser][-way]
        shown[loser] = other[1]
        if other[1] >= min_iou:
            chosen[loser] = -way
        else:
            del chosen[loser]

    out = []
    for n in names:
        rgb, alpha = arrays[n]
        if n not in chosen:
            log.warning(
                "texture.match: the %s reference does not fit the mesh (IoU %.2f, needs %.2f): skipped",
                n,
                shown[n],
                min_iou,
            )
            out.append(_Side(n, None, rgb, alpha, shown[n], True))
            continue
        side, iou, _ = fits[n][chosen[n]]
        as_labelled = chosen[n] == _SIDE_YAW[n]
        if not as_labelled:
            log.info(
                "texture.match: the %s reference fits the other side of the mesh; used opposite to its label",
                n,
            )
        out.append(_Side(n, side, rgb, alpha, iou, as_labelled))
    return out


def match(
    mesh: trimesh.Trimesh,
    texture: Image.Image,
    reference: Image.Image,
    color: float = 1.0,
    lightness: float = 0.0,
    reproject: float = 1.0,
    facing: tuple[float, float] = (0.35, 0.75),
    feather: float = 0.015,
    min_iou: float | None = None,
    samples: int = 200_000,
    clusters: int = 8,
    align: bool = True,
    yaw: float = 0.0,
    seed: int = 0,
    sides: dict[str, Image.Image] | None = None,
    min_side_iou: float | None = None,
    reference_hi: Image.Image | None = None,
) -> MatchResult:
    """`color` and `lightness` weight the chroma and lightness parts of the color transfer;
    `reproject` weights the reference on texels that face the fitted camera, and `align` lets
    it bend a few pixels onto the surface it belongs to. `yaw` is where the camera search
    starts, for shapes generated facing away from +Z. A borderline fit gets one bounded
    alignment attempt by default. Explicit IoU limits always apply to the original fit.

    `sides` are the other views of the subject (`left`, `back`, `right`), framed like the
    reference. Each is fitted around the front's camera and projected like the front, which
    goes last. Colors are learned from the front alone. Their usual threshold is a little
    below the front's bar: the shape model saw only the front, so its back and sides are a
    guess that fits their drawings less tightly, and the alignment absorbs the difference.

    `reference_hi` is the same picture as `reference` at a larger size (framed from the
    original cut-out instead of the downscaled one). Only the front's final projection reads it,
    so a large texture gets the detail the reference has; the camera fit and the colors keep
    the small one, and a picture that is not larger, square and the same silhouette is ignored.

    Lightness stays off by default: the reference carries its lighting, the painted texture is
    delit, so matching L would paint the key light into the albedo everywhere.
    """
    rgba = np.asarray(reference.convert("RGBA"), dtype=np.float64) / 255
    size = rgba.shape[0]
    alpha = rgba[..., 3] > 0.5
    ref_rgb = rgba[..., :3]
    tex = np.asarray(texture.convert("RGB"), dtype=np.float64) / 255
    uv = mesh_ops.uvs_of(mesh)
    f = np.asarray(mesh.faces, dtype=np.int64)

    def tex_at(face: NDArray[np.int64], weights: F64, image: F64 = tex) -> F64:
        return _tex_at(uv, f, face, weights, image)

    points, face = trimesh.sample.sample_surface(mesh, samples, seed=seed)
    luma = tex_at(face, trimesh.triangles.points_to_barycentric(mesh.triangles[face], points)) @ _LUMA
    normals = mesh.face_normals[face]
    view, iou = fit(np.asarray(points, dtype=np.float64), normals, luma, alpha, ref_rgb @ _LUMA, yaw0=yaw)
    rot = view.rotation()
    v = np.asarray(mesh.vertices, dtype=np.float64) @ rot.T
    tri_id, bary, depth = zbuffer(v, f, view.proj, size)

    # A poor silhouette makes pixel correspondences unreliable even for chroma.
    confidence = float(np.clip((iou - 0.5) / 0.3, 0, 1))
    front_limit = min_iou if min_iou is not None else (_RECOVERY_IOU if align else _FRONT_IOU)
    side_limit = min_side_iou if min_side_iou is not None else (_RECOVERY_IOU if align else _SIDE_IOU)
    if confidence == 0 and iou < front_limit:
        return MatchResult(
            texture=texture.convert("RGB"), view=view, iou=iou, shift_lab=(0.0, 0.0, 0.0), reprojected=0.0
        )

    # Pixels where the fitted render and the reference describe the same surface, seen head-on.
    inner = ndimage.binary_erosion(alpha, iterations=max(1, int(size * 0.006)))
    hit = tri_id >= 0
    face_nz = np.zeros((size, size))
    face_nz[hit] = (mesh.face_normals @ rot.T)[tri_id[hit], 2]
    ys, xs = np.nonzero(hit & inner & (face_nz > 0.5))
    if len(ys) < 20 * clusters:
        # The mesh and the reference barely overlap: nothing trustworthy to learn from.
        return MatchResult(
            texture=texture.convert("RGB"), view=view, iou=iou, shift_lab=(0.0, 0.0, 0.0), reprojected=0.0
        )
    rendered = srgb_to_lab(tex_at(tri_id[ys, xs], bary[ys, xs].astype(np.float64)))
    target = srgb_to_lab(ref_rgb[ys, xs])

    lab = srgb_to_lab(tex).reshape(-1, 3)
    moved = color_transfer(rendered, target, lab, color * confidence, lightness * confidence, clusters, seed)
    out: F64 = lab_to_srgb(moved).reshape(tex.shape)
    dl, da, db = (float(x) for x in (moved - lab).mean(0))

    reprojected = 0.0
    done: dict[str, tuple[float, float, bool]] = {}
    if reproject > 0 and iou >= front_limit:
        raster = bake.raster_uv(uv, f, tex.shape[0])
        front_retry = _FRONT_IOU if min_iou is None and iou < _FRONT_IOU else None

        def project(
            at: View,
            seen: tuple[F64, NDArray[np.int64], NDArray[np.float32], F64],
            rgb: F64,
            mask: NDArray[np.bool_],
            retry: float | None,
        ) -> float:
            return _project(
                out, mesh, uv, f, raster, at, seen, rgb, mask, reproject, facing, feather, align, retry
            )

        # Sides first, the front last: where two references see a texel the front wins, and the
        # others fill what the front cannot see.
        for side in _fit_sides(
            sides or {}, np.asarray(points, dtype=np.float64), normals, luma, view, side_limit
        ):
            if side.view is None:
                done[side.name] = (side.iou, 0.0, True)
                continue
            sv = np.asarray(mesh.vertices, dtype=np.float64) @ side.view.rotation().T
            ids = zbuffer(sv, f, side.view.proj, side.rgb.shape[0])
            retry = _SIDE_IOU if min_side_iou is None and side.iou < _SIDE_IOU else None
            share = project(side.view, (sv, *ids), side.rgb, side.alpha, retry)
            done[side.name] = (side.iou, share, side.as_labelled)
        hi = _same_picture(reference_hi, alpha)
        if hi is None:
            reprojected = project(view, (v, tri_id, bary, depth), ref_rgb, alpha, front_retry)
        else:
            hi_rgb, hi_alpha = hi
            hi_size = hi_rgb.shape[0]
            hi_view = View(view.yaw, view.pitch, view.proj.resized(hi_size / size))
            hi_ids = zbuffer(v, f, hi_view.proj, hi_size)
            reprojected = project(hi_view, (v, *hi_ids), hi_rgb, hi_alpha, front_retry)

        # Filtering across a UV seam must see the newly projected colors on both sides.
        if reprojected or any(share for _, share, _ in done.values()):
            out = bake.fill_gutters(out, raster[0] >= 0)

    img = Image.fromarray((np.clip(out, 0, 1) * 255).round().astype(np.uint8), "RGB")
    return MatchResult(
        texture=img, view=view, iou=iou, shift_lab=(dl, da, db), reprojected=reprojected, sides=done
    )
