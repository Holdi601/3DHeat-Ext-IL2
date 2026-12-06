"""The pack's levels of detail: the game's own levels picked whole, parts split for the viewer, double-sided panels,
an aircraft's gunner stations. Synthetic data only."""

from __future__ import annotations

import json
import struct

import numpy as np
import pytest

import synth
import synth_mgm
from heat3d_ext_il2 import faces, models
from heat3d_ext_il2.modelpack import VERT_CAP, Pack, fit_parts, part_extras


def _grid(n: int, z: float = 0.0, x0: float = 0.0):
    """A flat sheet of n x n quads (2 n^2 triangles, (n+1)^2 vertices) at height z."""
    xs = np.arange(n + 1, dtype=float)
    gx, gy = np.meshgrid(xs, xs, indexing="ij")
    v = np.c_[gx.ravel() + x0, gy.ravel(), np.full(gx.size, z)] * 0.01
    i = np.arange(n * n)
    a = (i // n) * (n + 1) + i % n
    f = np.r_[np.c_[a, a + n + 1, a + 1], np.c_[a + 1, a + n + 1, a + n + 2]]
    return v, f


def _level(tris_per_part: dict) -> dict:
    """A posed level: part -> [(verts, faces)] with about the given number of triangles each."""
    out = {}
    for p, n in tris_per_part.items():
        k = max(1, int(np.sqrt(n / 2)))
        out[p] = [_grid(k, z=len(out))]
    return out


def test_a_part_over_the_vertex_cap_is_split_whole():
    big = _grid(300)  # 90,601 vertices, 180,000 triangles
    parts, cut = fit_parts({"hull": [big], "gear": [_grid(10)]})
    assert not cut
    assert sorted(parts) == ["gear", "hull", "hull.2"]
    assert all(len(v) <= VERT_CAP for v, _ in parts.values())
    # nothing lost: every triangle in one of the pieces
    assert sum(len(parts[p][1]) for p in ("hull", "hull.2")) == len(big[1])


def test_a_split_landing_gear_folds_as_one():
    parts, _cut = fit_parts({"gear": [_grid(300)]})
    assert sorted(parts) == ["gear", "gear.2"]
    pivots = {"gear": [0.0, 1.0, 0.0]}
    assert part_extras("gear.2", pivots, {}) == {"retract": True, "pivot": [0.0, 1.0, 0.0]}


def test_a_jointed_part_over_the_cap_is_simplified_not_split():
    parts, cut = fit_parts({"turret": [_grid(300)]})
    assert list(parts) == ["turret"] and cut
    assert len(parts["turret"][0]) <= VERT_CAP


def test_levels_are_the_games_own_whole():
    full, coarse, tiny, far = _level({"hull": 20000}), _level({"hull": 5000}), _level({"hull": 300}), \
        _level({"hull": 1200})
    lods, cut = models.pick_lods([full, coarse, tiny, far], "ground")
    n = [sum(len(f) for _v, f in lod.values()) for lod in lods]
    # full and coarse whole; the far one is the first after the coarse with at least 600 triangles
    assert n == [models._count(full), models._count(coarse), models._count(far)]
    assert cut == [False, False, False]


def test_a_far_level_the_game_lacks_is_made_with_at_least_600_triangles():
    full, coarse, tiny = _level({"hull": 20000}), _level({"hull": 5000}), _level({"hull": 200})
    lods, cut = models.pick_lods([full, coarse, tiny], "ground")
    n = [sum(len(f) for _v, f in lod.values()) for lod in lods]
    assert n[0] == models._count(full) and n[1] == models._count(coarse)
    assert models.FAR_MIN <= n[2] < n[1] and cut == [False, False, True]
    # one level only: the full one is never touched, the others made from it
    lods, cut = models.pick_lods([full], "air")
    assert sum(len(f) for _v, f in lods[0].values()) == models._count(full) and cut[0] is False


def _box_shell(c, s):
    v, f = synth_mgm.box(c, s)
    return v, f[:, ::-1]  # the box's faces wound outward (counter-clockwise)


def test_the_inside_copy_of_a_double_sided_panel_is_left_out():
    v, f = _box_shell((0, 0, 0), (2.0, 1.0, 1.0))
    # every panel drawn twice: the outside and an inside copy on the same corners
    both = np.r_[f, f[:, ::-1]]
    out, dropped = faces.drop_inner_twins({"hull": (v, both)}, cell=0.05)
    kept = out["hull"][1]
    assert dropped == len(f) and len(kept) == len(f)
    # the faces kept are the outward ones
    c = v[kept].mean(1)
    n = np.cross(v[kept[:, 1]] - v[kept[:, 0]], v[kept[:, 2]] - v[kept[:, 0]])
    assert (np.einsum("ij,ij->i", n, c) > 0).all()


def test_a_lone_double_sided_plate_keeps_both_sides():
    v = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0]], float)
    f = np.array([[0, 1, 2], [1, 3, 2]])
    out, dropped = faces.drop_inner_twins({"hull": (v, np.r_[f, f[:, ::-1]])}, cell=0.05)
    assert dropped == 0 and len(out["hull"][1]) == 4
    assert len(faces.twin_pairs(np.r_[f, f[:, ::-1]])) == 2


def test_game_chain_is_the_model_then_its_listed_levels():
    txt = b'lod="graphics\\Planes\\Test\\10_Test.MGM",400\r\nlod="graphics\\Planes\\Test\\20_Test.MGM",150\r\n' \
          b"DefArg=-1,0.5\r\n"
    g = "/graphics/planes/test/"
    plane = synth_mgm.plane()
    files = {g + "test.mgm": plane, g + "10_test.mgm": plane, g + "20_test.mgm": plane, g + "30_test.mgm": plane,
             g + "test.txt": txt}
    u = models.UnitFiles("test", "planes", "air", {k.rsplit("/", 1)[-1]: _Entry(k, v) for k, v in files.items()})
    chain, _args, base = models.game_chain(u, "test.mgm")
    # the model itself, then the levels its .txt lists (the 30_ beside them is not listed)
    assert [e.name for e in chain] == ["test.mgm", "10_test.mgm", "20_test.mgm"] and base == 0.5


class _Entry:
    def __init__(self, name, data):
        self.name = name.rsplit("/", 1)[-1]
        self.data = data

    def read(self, n=None):
        return self.data


def test_an_aircraft_gets_its_gunner_station_faced_as_its_script_turns_it(tmp_path):
    g = "/graphics/planes/test/"
    s = "/luascripts/worldobjects/planes/"
    station = synth_mgm.tank_turret()  # any small model: its gun points along +x in its own frame
    files = {g + "test.mgm": synth_mgm.plane(), g + "test.txt": synth_mgm.plane_txt(),
             g + "test-c2-low.mgm": station}
    scripts = {s + "test.txt": (b'VisualImage=0,"graphics/planes/Test/Test.mgm",true,true\r\n'
                                b'[attach=1]\r\n\tposition= -2.0, 1.0, 0.0\r\n'
                                b'//\tobject = "LuaScripts/WorldObjects/Planes/Turrets/Test_T1.txt"\r\n[end]\r\n'
                                b'[attach=2]\r\n\tposition= -2.0, 1.0, 0.0\r\n'
                                b'\tobject = "LuaScripts/WorldObjects/Planes/Turrets/Test_T2.txt"\r\n'
                                b'\trotation= 0, 180, 0\r\n[end]\r\n'),
               s + "turrets/test_t1.txt": b'VisualImage=0,"graphics/planes/Test/Test-C1-low.mgm",true\r\n',
               s + "turrets/test_t2.txt": b'VisualImage=0,"graphics/planes/Test/Test-C2-low.mgm",true\r\n'}
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "Planes.gtp").write_bytes(synth.gtp(files))
    (tmp_path / "data" / "Scripts.gtp").write_bytes(synth.gtp(scripts))
    u = models.scan(tmp_path)["planes/test"]
    sc = models.vehicle_scripts(tmp_path)
    # the commented-out station is left off, the other one found
    assert [st.index for st in models.plane_stations(u, sc)] == [2]
    pack = Pack(tmp_path / "pack", "il2", "test", "heat3d-ext-il2 test")
    e = models.build_unit(u, pack, "Test", "bomber", [], {}, scripts=sc)
    assert e["stations"] == 1 and e["fingerprint"] == models.fingerprint(u, sc) != u.fingerprint
    glb = (tmp_path / "pack" / e["file"]).read_bytes()
    n = struct.unpack_from("<I", glb, 12)[0]
    # the station's gun (3 m, 30 degrees up at its default), turned to face backwards: it reaches 1 + 3 cos 30 m
    # behind the attach point
    assert e["box"][0] == pytest.approx(-2.0 - 1.0 - 3 * np.cos(np.radians(30)), abs=0.05)
    assert json.loads(glb[20:20 + n])["nodes"][0]["name"] == "unit"
