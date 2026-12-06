"""
Double-sided faces: which side of a game model's panels faces out.

Many IL-2 models draw a skin panel twice, on the same three corners wound both ways: the outside, and an inside copy
the game shows from the cockpit or through a shot-open skin (`Fin_I_00` beside `^1_Fin_00`, `Glass_In_...`). The game
culls back faces, so from outside only the outer copy is ever seen. The 3DHeat viewer draws without culling and keeps
one of two such triangles by a rule of thumb (the one facing away from the part's middle), which picks the inside copy
wherever a panel lies on the far side of the middle (a low wing's upper skin): that panel is then lit as if it faced
away. `drop_inner_twins` settles it by looking: from each of the pair, a ray along its normal; the one whose ray meets
the model again faces in and is left out, as long as its twin's ray gets out. A pair where both or neither get out (a
lone plate, a panel in a corner) stays as it is.
"""

from __future__ import annotations

import numpy as np


def twin_pairs(f: np.ndarray) -> np.ndarray:
    """Index pairs (a, b) of triangles on the same three corners wound the other way round (each pair once)."""
    f = np.asarray(f, np.int64).reshape(-1, 3)
    if not len(f):
        return np.zeros((0, 2), np.int64)
    k = np.argmin(f, 1)
    i = np.arange(len(f))
    # each triangle with its smallest corner first, winding kept: (a, b, c); its twin is (a, c, b)
    cw = np.stack([f[i, k], f[i, (k + 1) % 3], f[i, (k + 2) % 3]], 1)
    tw = cw[:, [0, 2, 1]]
    n = int(f.max()) + 1
    key = (cw[:, 0] * n + cw[:, 1]) * n + cw[:, 2]
    tkey = (tw[:, 0] * n + tw[:, 1]) * n + tw[:, 2]
    order = np.argsort(key, kind="stable")
    pos = np.searchsorted(key[order], tkey)
    pos = np.minimum(pos, len(order) - 1)
    hit = key[order][pos] == tkey
    a = i[hit]
    b = order[pos[hit]]
    keep = a < b
    return np.stack([a[keep], b[keep]], 1)


class _Grid:
    """The voxels a set of triangles passes through (their surface sampled finer than a voxel)."""

    def __init__(self, tris: np.ndarray, cell: float):
        self.cell = cell
        lo = tris.reshape(-1, 3).min(0) - 4 * cell
        hi = tris.reshape(-1, 3).max(0) + 4 * cell
        self.lo, self.hi = lo, hi
        self.dims = np.ceil((hi - lo) / cell).astype(np.int64) + 1
        n = int(np.prod(self.dims))
        # a bit per voxel while that stays small (about 120 MB at most), else the sorted voxel keys
        self.bits = np.zeros((n + 7) // 8, np.uint8) if n <= 1_000_000_000 else None
        keys = []
        # corners in voxel units: a sample's voxel is its integer part
        tv = ((tris - lo) / cell).astype(np.float32)
        edge = np.max(np.linalg.norm(tv - np.roll(tv, 1, axis=1), axis=2), axis=1)
        steps = np.clip(np.ceil(edge / 0.8), 1, 600).astype(np.int64)
        d1, d2 = int(self.dims[1]), int(self.dims[2])
        for k in np.unique(steps):
            t = tv[steps == k]
            u, w = np.meshgrid(np.arange(k + 1), np.arange(k + 1), indexing="ij")
            m = (u + w) <= k
            bu, bw = (u[m] / k).astype(np.float32), (w[m] / k).astype(np.float32)
            b0 = 1 - bu - bw
            # in batches, so a model of large panels stays within memory
            per = max(1, 4_000_000 // len(bu))
            for s in range(0, len(t), per):
                tt = t[s:s + per]
                q = [(tt[:, None, 0, a] * b0 + tt[:, None, 1, a] * bu + tt[:, None, 2, a] * bw).astype(np.int64).ravel()
                     for a in range(3)]
                kk = (q[0] * d1 + q[1]) * d2 + q[2]
                if self.bits is not None:
                    np.bitwise_or.at(self.bits, kk >> 3, (1 << (kk & 7)).astype(np.uint8))
                else:
                    keys.append(np.unique(kk))
        self.keys = np.unique(np.concatenate(keys)) if keys else np.zeros(0, np.int64)

    def key(self, p: np.ndarray) -> np.ndarray:
        q = np.floor((p - self.lo) / self.cell).astype(np.int64)
        q = np.clip(q, 0, self.dims - 1)
        return (q[:, 0] * self.dims[1] + q[:, 1]) * self.dims[2] + q[:, 2]

    def occupied(self, p: np.ndarray) -> np.ndarray:
        k = self.key(p)
        if self.bits is not None:
            return ((self.bits[k >> 3] >> (k & 7)) & 1).astype(bool)
        at = np.minimum(np.searchsorted(self.keys, k), max(0, len(self.keys) - 1))
        return self.keys[at] == k if len(self.keys) else np.zeros(len(p), bool)

    def escapes(self, start: np.ndarray, d: np.ndarray) -> np.ndarray:
        """Whether a ray from each start along its direction leaves the grid without entering an occupied voxel."""
        out = np.zeros(len(start), bool)
        live = np.arange(len(start))
        p = start.copy()
        step = 0.5 * self.cell
        for _ in range(int(np.linalg.norm(self.hi - self.lo) / step) + 2):
            if not len(live):
                break
            q = p[live]
            gone = ((q < self.lo) | (q > self.hi)).any(1)
            out[live[gone]] = True
            live, q = live[~gone], q[~gone]
            hit = self.occupied(q)
            live = live[~hit]
            p[live] += d[live] * step
        return out


def _side_out(grid: _Grid, c: np.ndarray, n: np.ndarray, off: float) -> tuple[np.ndarray, np.ndarray]:
    """Whether each side of a panel (along its normal `n`, and against it) sees out: one of five rays from just off
    its middle (along the normal and tilted 35 degrees four ways) leaves the model."""
    # two directions across the panel
    t1 = np.cross(n, np.where(np.abs(n[:, :1]) < 0.9, [[1.0, 0.0, 0.0]], [[0.0, 1.0, 0.0]]))
    t1 /= np.linalg.norm(t1, axis=1, keepdims=True).clip(1e-12)
    t2 = np.cross(n, t1)
    cs, sn = np.cos(np.radians(35)), np.sin(np.radians(35))
    out = []
    for sign in (1.0, -1.0):
        d0 = n * sign
        seen = np.zeros(len(c), bool)
        for d in (d0, cs * d0 + sn * t1, cs * d0 - sn * t1, cs * d0 + sn * t2, cs * d0 - sn * t2):
            todo = ~seen
            if todo.any():
                seen[todo] = grid.escapes(c[todo] + d0[todo] * off, d[todo])
        out.append(seen)
    return out[0], out[1]


def _corners(v: np.ndarray, f: np.ndarray) -> np.ndarray:
    """Faces by their corners' places: textured vertices (position, UV, material) at one place counted as one, so the
    inside copy of a panel, mapped elsewhere in the texture, is still found as its outside's twin."""
    f = np.asarray(f, np.int64)
    if v.shape[1] <= 3 or not len(f):
        return f
    _, inv = np.unique(np.round(np.asarray(v[:, :3], np.float64) / 1e-4).astype(np.int64), axis=0,
                       return_inverse=True)
    return inv.reshape(-1)[f]


def drop_inner_twins(parts: dict, cell: float | None = None) -> tuple[dict, int]:
    """Part -> (verts, faces) with each double-sided panel's inside copy left out (module doc). Twins are found within
    a part, on shared corners (weld the part first). Returns the parts and how many triangles were left out."""
    allt = [np.asarray(v, np.float64)[:, :3][np.asarray(f, np.int64)] for v, f in parts.values() if len(f)]
    if not allt:
        return parts, 0
    tris_all = np.concatenate(allt)
    if cell is None:
        diag = float(np.linalg.norm(tris_all.reshape(-1, 3).max(0) - tris_all.reshape(-1, 3).min(0)))
        cell = min(0.1, max(0.01, diag / 1500))
    pairs = {}
    for name, (v, f) in parts.items():
        pr = twin_pairs(_corners(v, f))
        if len(pr):
            pairs[name] = pr
    if not pairs:
        return parts, 0
    grid = _Grid(tris_all, cell)
    out = dict(parts)
    dropped = 0
    for name, pr in pairs.items():
        v, f = parts[name]
        v = np.asarray(v, np.float64)[:, :3]
        t = v[f[pr[:, 0]]]
        c = t.mean(1)
        n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
        ln = np.linalg.norm(n, axis=1)
        ok = ln > 1e-12
        n = n / np.where(ok, ln, 1.0)[:, None]
        a_out, b_out = _side_out(grid, c, n, 2.2 * cell)
        drop = np.r_[pr[ok & a_out & ~b_out, 1], pr[ok & b_out & ~a_out, 0]]
        if len(drop):
            keep = np.ones(len(f), bool)
            keep[drop] = False
            out[name] = (parts[name][0], np.asarray(f)[keep])
            dropped += len(drop)
    return out, dropped
