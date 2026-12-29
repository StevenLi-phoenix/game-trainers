"""P1 geometry (§2.3.2, §3.2, §7 P1 row): geometry from the recorded telemetry snapshot, legal dimensions,
θ_max, footprint sampling, and the rear-axle state convention (rig.py DEVIATION D1)."""
from __future__ import annotations

import copy
import math

import numpy as np
import pytest

from ets2bot import rig
from ets2bot.contracts import LegalLimits

LEGAL = LegalLimits()
# §4.1 row "L, a, L2": "this rig: L = 3.55, a = −0.45, L2 = 7.28 m". The values are quoted to 2 decimals,
# so the test tolerance is half a unit of the last quoted digit.
QUOTED = {"L": 3.55, "a": -0.45, "L2": 7.28}
HALF_LAST_DIGIT = 0.005


def test_snapshot_geometry_matches_quoted_values(geom):
    for k, v in QUOTED.items():
        assert abs(getattr(geom, k) - v) <= HALF_LAST_DIGIT, (k, getattr(geom, k))


def test_snapshot_has_stale_wheels_beyond_wheel_count(telem_raw, geom):
    """The SDK leaves stale wheel positions after wheel_count; using them would give L = 3.96."""
    t, _ = telem_raw
    n = int(t.wheel_count)
    assert n == 4 and any(t.wheel_pos[n][k] != 0.0 for k in range(3))
    z_all_rear = np.mean([t.wheel_pos[i][2] for i in range(n + 2) if not t.wheel_steerable[i]])
    assert abs((z_all_rear - t.wheel_pos[0][2]) - QUOTED["L"]) > HALF_LAST_DIGIT
    assert abs(geom.L - QUOTED["L"]) <= HALF_LAST_DIGIT


def test_decoded_snapshot_gives_identical_geometry(telem_decoded, geom):
    t, cfg = telem_decoded
    g2 = rig.geometry_from_telemetry(t, cfg)
    for f in ("L", "a", "L2", "w", "tractor_front", "tractor_rear", "trailer_front", "trailer_rear", "theta_max"):
        assert getattr(g2, f) == pytest.approx(getattr(geom, f), rel=1e-6), f   # float32 vs JSON decimal


def test_ident_snapshot_agrees(ident_snapshot, geom, classes):
    """data/ident/rig_snapshot.json (decoded by the ident package) gives the same L and L2."""
    tr = ident_snapshot["truck"]
    wheels = tr["wheels"]
    trailer = ident_snapshot["trailers"][0]
    t = classes.ns({
        "truck_cfg_valid": 1, "wheel_count": len(wheels),
        "wheel_pos": [w["pos"] for w in wheels], "wheel_steerable": [w["steerable"] for w in wheels],
        "wheel_radius": [w["radius"] for w in wheels],
        "hook_position": [0.0, 0.0, float("nan")],        # not recorded in this snapshot: a is not tested here
        "trailer": [{"connected": trailer["connected"], "cfg_valid": 1, "wheel_count": len(trailer["wheel_pos"]),
                     "wheel_pos": trailer["wheel_pos"], "hook_position": trailer["hook_position"],
                     "body_type": trailer["body_type"]}],
    })
    g = rig.geometry_from_telemetry(t, {})
    assert g.L == pytest.approx(tr["wheelbase_m"], abs=HALF_LAST_DIGIT)
    assert g.L == pytest.approx(geom.L, abs=HALF_LAST_DIGIT)
    assert g.L2 == pytest.approx(geom.L2, abs=HALF_LAST_DIGIT)


def test_legal_dimensions_and_provenance(geom, telem_raw):
    t, _ = telem_raw
    assert geom.w == LEGAL.w_body                          # silo is not a conditioned body
    assert geom.tractor_front == pytest.approx(LEGAL.len_articulated - LEGAL.kingpin_to_rear - geom.a)
    assert geom.trailer_front == LEGAL.kingpin_front_swing
    assert geom.trailer_rear == LEGAL.kingpin_to_rear
    rear_z = np.mean([t.wheel_pos[i][2] for i in range(t.wheel_count) if not t.wheel_steerable[i]])
    tyre_edge = max(t.wheel_pos[i][2] + t.wheel_radius[i] for i in range(t.wheel_count))
    assert geom.tractor_rear == pytest.approx(tyre_edge - rear_z)
    for f in ("L", "a", "L2", "w", "tractor_front", "tractor_rear", "trailer_front", "trailer_rear", "theta_max"):
        assert f in geom.provenance and geom.provenance[f]
    assert "R1" in geom.provenance["tractor_rear"] and "LOWER BOUND" in geom.provenance["tractor_rear"]


def test_conditioned_body_width(telem_decoded):
    t, cfg = telem_decoded
    cfg2 = copy.deepcopy(cfg)
    for key in ("trailer", "trailer.0"):
        cfg2[key]["body.type"] = "refrigerated"
    g = rig.geometry_from_telemetry(t, cfg2)
    assert g.w == LEGAL.w_body_conditioned
    assert "conditioned" in g.provenance["w"]


def test_dims_override(telem_raw, geom):
    t, cfg = telem_raw
    g = rig.geometry_from_telemetry(t, cfg, {"trailer_rear": 11.0, "w": 2.5, "source": "E7 test box"})
    assert g.trailer_rear == 11.0 and g.w == 2.5
    assert "E7 test box" in g.provenance["trailer_rear"]
    assert g.theta_max > geom.theta_max                    # a narrower rig swings further before contact
    with pytest.raises(KeyError):
        rig.geometry_from_telemetry(t, cfg, {"cab_back": 1.0})


def test_no_trailer(telem_decoded):
    t, cfg = telem_decoded
    t2 = copy.deepcopy(t)
    t2.trailer[0].connected = 0
    g = rig.geometry_from_telemetry(t2, cfg)
    assert g.L2 is None and g.theta_max == math.pi
    X = np.zeros((1, rig.STATE_DIM))
    assert rig.footprint_points(X, g, math.inf).shape == (1, 4, 2)


# ---------------------------------------------------------------------------------------------- θ_max
def _clip(poly: np.ndarray, axis: int, bound: float, keep_below: bool) -> np.ndarray:
    """Sutherland-Hodgman clip of a convex polygon by the half-plane p[axis] <= bound (or >= bound)."""
    out = []
    n = len(poly)
    for i in range(n):
        p, q = poly[i], poly[(i + 1) % n]
        ip = (p[axis] <= bound) if keep_below else (p[axis] >= bound)
        iq = (q[axis] <= bound) if keep_below else (q[axis] >= bound)
        if ip:
            out.append(p)
        if ip != iq:
            s = (bound - p[axis]) / (q[axis] - p[axis])
            out.append(p + s * (q - p))
    return np.array(out) if out else np.zeros((0, 2))


def _contact(theta: float, g) -> bool:
    """Exact 2-D test: does the trailer body behind the kingpin (strip |y2| <= w/2) meet the tractor
    outside the front-swing circle and ahead of the kingpin? Tractor frame, kingpin origin, X ahead,
    Y left; the trailer is turned by -theta (psi2 = psi1 - theta)."""
    h, R = 0.5 * g.w, LEGAL.kingpin_front_swing
    F = g.tractor_front + g.a                              # tractor front ahead of the kingpin
    f2 = np.array([math.cos(theta), -math.sin(theta)])
    l2 = np.array([math.sin(theta), math.cos(theta)])
    strip = np.array([0.0 * f2 - h * l2, 0.0 * f2 + h * l2, -g.trailer_rear * f2 + h * l2,
                      -g.trailer_rear * f2 - h * l2])
    P = strip
    for axis, bound, below in ((0, 0.0, False), (0, F, True), (1, h, True), (1, -h, False)):
        P = _clip(P, axis, bound, below)
        if len(P) == 0:
            return False
    return bool(np.max(np.hypot(P[:, 0], P[:, 1])) > R)   # convex P inside the disc iff all vertices are


def test_theta_max_is_first_contact(geom):
    lo, hi = 0.0, math.pi
    assert not _contact(lo, geom) and _contact(hi, geom)
    for _ in range(np.finfo(float).nmant + 1):             # bisection to one ulp (P)
        mid = 0.5 * (lo + hi)
        if _contact(mid, geom):
            hi = mid
        else:
            lo = mid
    assert hi == pytest.approx(geom.theta_max, abs=4 * np.finfo(float).eps * math.pi)
    # no contact anywhere below the bound (the contact set is an interval [theta_max, pi])
    for th in np.linspace(0.0, geom.theta_max, 64, endpoint=False):
        assert not _contact(float(th), geom) and not _contact(float(-th), geom)


# ---------------------------------------------------------------------------------------------- footprint
def test_footprint_sampling(geom):
    W = 4.5            # §4.1 "W (lane width)" (D)
    e_max = (W - geom.w) / 2.0
    cell = e_max / 2.0  # §2.3.4 r = e_max / 2
    X = np.array([[10.0, -3.0, 0.7, 0.3, 0.0, 0.0, 1.0], [0.0, 0.0, -2.0, -0.5, 0.0, 0.0, 1.0]])
    P = rig.footprint_points(X, geom, cell)
    C = rig.footprint_points(X, geom, math.inf)
    assert P.shape[0] == 2 and P.shape[2] == 2 and C.shape == (2, 8, 2)
    n_tr = len(rig._perimeter(geom.tractor_front, geom.tractor_rear, geom.w / 2, cell))
    for body, sl in (("tractor", slice(0, n_tr)), ("trailer", slice(n_tr, None))):
        pts = P[:, sl]
        gaps = np.linalg.norm(np.roll(pts, -1, axis=1) - pts, axis=2)
        assert gaps.max() <= cell * (1 + 4 * np.finfo(float).eps), body
    # corners: the samples include them; tractor rectangle about the rear axle, trailer about the kingpin
    for r in range(2):
        x, z, psi, th = X[r, :4]
        f1, r1 = np.array([-math.sin(psi), -math.cos(psi)]), np.array([math.cos(psi), -math.sin(psi)])
        psi2 = psi - th
        f2, r2 = np.array([-math.sin(psi2), -math.cos(psi2)]), np.array([math.cos(psi2), -math.sin(psi2)])
        rear = np.array([x, z])
        kp = rear - geom.a * f1
        exp = [rear + geom.tractor_front * f1 + geom.w / 2 * r1, rear - geom.tractor_rear * f1 - geom.w / 2 * r1,
               kp + geom.trailer_front * f2 - geom.w / 2 * r2, kp - geom.trailer_rear * f2 + geom.w / 2 * r2]
        for e in exp:
            assert np.min(np.linalg.norm(P[r] - e, axis=1)) < 1e-9
            assert np.min(np.linalg.norm(C[r] - e, axis=1)) < 1e-9


# ---------------------------------------------------------------------------------------------- state
EPS = float(np.finfo(float).eps)


def _tilt_bound(t) -> float:
    """Bound (m) on how far the 2-D model of the 3-D poses misplaces the trailer origin reconstructed from the
    truck placement (through the truck's hook) and the trailer's hook: each vehicle-space offset l is turned
    by its body's pitch and roll before it is projected, by an angle phi <= |pitch| + |roll| (radians; the
    SDK's Euler angles are in turns), so its horizontal projection moves by at most |R l - l| = 2 sin(phi/2)
    |l| <= phi |l|."""
    tr = t.trailer[0]
    return sum(2.0 * math.pi * (abs(pl.pitch) + abs(pl.roll)) * math.hypot(*(float(c) for c in hook))
               for pl, hook in ((t.placement, t.hook_position), (tr.placement, tr.hook_position)))


def test_state_from_telemetry_frames(telem_raw, geom):
    """Rear-axle state + kingpin geometry reproduce the measured trailer placement (frames, signs, a, θ)."""
    t, _ = telem_raw
    X = rig.state_from_telemetry(t)
    x, z, psi1, th = X[:4]
    f1 = np.array([-math.sin(psi1), -math.cos(psi1)])
    rear_z = np.mean([t.wheel_pos[i][2] for i in range(t.wheel_count) if not t.wheel_steerable[i]])
    assert np.allclose(np.array([x, z]) + f1 * rear_z, [t.placement.x, t.placement.z], atol=1e-9)
    tr = t.trailer[0]
    psi2 = psi1 - th
    f2 = np.array([-math.sin(psi2), -math.cos(psi2)])
    kp = np.array([x, z]) - geom.a * f1
    origin2 = kp + f2 * float(tr.hook_position[2])         # trailer origin = kingpin - f2 * (-hook_z)
    meas = np.array([tr.placement.x, tr.placement.z])
    assert np.linalg.norm(origin2 - meas) <= _tilt_bound(t)     # 2-D model of a 3-D pose
    assert X[rig.IV] == pytest.approx(t.speed) and X[rig.IG] == np.sign(t.gear)
    assert X.shape == (rig.STATE_DIM,) and np.isnan(X[rig.IUT]) and np.isnan(X[rig.IUB])   # lag unknown
    Xh = rig.state_from_telemetry(t, (0.25, 0.5))                       # from the command history
    assert Xh[rig.IUT] == 0.25 and Xh[rig.IUB] == 0.5 and np.array_equal(Xh[:rig.IUT], X[:rig.IUT])
    Xt = rig.state_from_telemetry(t, lag_from_telemetry=True)           # once E4 confirms the fields
    assert Xt[rig.IUT] == pytest.approx(t.effective_throttle) and Xt[rig.IUB] == pytest.approx(t.effective_brake)


def test_mark_reference_offsets(telem_raw, telem_decoded, geom):
    """rd47 (§2.3.8 mark pass, P4a): tractor_ref is the truck placement ahead of the rear axle and trailer_ref
    the trailer placement ahead of the kingpin. From the state row they reproduce both measured placements:
    the truck's up to the rounding of the two operations at the placement's magnitude, the trailer's within
    the tilt bound (that reconstruction runs through the hooks and the trailer heading)."""
    for k in ("tractor_ref", "trailer_ref"):
        assert geom.provenance[k]
    t, _ = telem_raw
    X = rig.state_from_telemetry(t)
    x, z, psi1, th = X[:4]
    f1 = np.array([-math.sin(psi1), -math.cos(psi1)])
    P = np.array([t.placement.x, t.placement.z])
    err = np.abs(np.array([x, z]) + f1 * geom.tractor_ref - P)
    assert np.all(err <= 4 * EPS * (np.abs(P) + abs(geom.tractor_ref)))
    psi2 = psi1 - th
    f2 = np.array([-math.sin(psi2), -math.cos(psi2)])
    tr = t.trailer[0]
    origin2 = np.array([x, z]) - geom.a * f1 + f2 * geom.trailer_ref
    assert np.linalg.norm(origin2 - [tr.placement.x, tr.placement.z]) <= _tilt_bound(t)
    assert geom.tractor_ref > 0.0 > geom.trailer_ref    # this rig: ahead of the rear axle, behind the kingpin
    td, cfg = telem_decoded
    td = copy.deepcopy(td)
    td.trailer[0].connected = 0
    g = rig.geometry_from_telemetry(td, cfg)
    assert g.trailer_ref is None
    assert g.tractor_ref == pytest.approx(geom.tractor_ref, rel=1e-6)    # float32 vs JSON decimal


def test_e7_tractor_box_replaces_the_lower_bound(telem_raw, geom):
    """§2.3.2 R1: the E7 tractor box replaces the tyre-edge lower bound when given."""
    t, cfg = telem_raw
    box = geom.tractor_rear + 1.0                                      # a synthetic E7 value (test input)
    g = rig.geometry_from_telemetry(t, cfg, {"tractor_rear": box, "source": "E7 tractor box"})
    assert g.tractor_rear == box and "E7" in g.provenance["tractor_rear"]


# ------------------------------------------------------------------------------- E7 tractor box (§2.3.2 rd11)
RIG_C = ("vehicle.iveco.hiway", "4x2")      # the recorded snapshot's truck (configs truck.id; 4 wheels, 4x2)
MIRROR_LOCATORS = ("mirror", "s_mirror")    # the box components that are mirror pieces (rig_dims.json)


def _rig_c_dims():
    """The runner's dims from the accepted E7 box of rig C (§3.2 load_tractor_box note), from its entry in
    data/ident/rig_dims.json. half_width_body: the entry's field once E7 writes it, else the same quantity from
    the box's recorded components without the mirror pieces (max |x| about the rear axle centre line).
    ident.load_tractor_box must give the same box (checked when it loads)."""
    import json  # noqa: PLC0415

    from ets2bot import ident  # noqa: PLC0415
    try:
        with open(ident.RIG_DIMS_FILE, encoding="utf-8") as f:
            ent = [e for e in json.load(f)["tractors"] if e.get("accepted") is True
                   and e["truck_id"] == RIG_C[0] and e["chassis"] == RIG_C[1]][-1]
    except (OSError, ValueError, KeyError, IndexError):
        pytest.skip("no accepted E7 tractor box for rig C in data/ident/rig_dims.json")
    hwb = ent.get("half_width_body")
    if hwb is None:
        hwb = max(max(abs(c["min"][0]), abs(c["max"][0])) for c in ent["components"]
                  if c.get("locator") not in MIRROR_LOCATORS)
    try:
        box = ident.load_tractor_box(*RIG_C)
    except TypeError:            # ident not yet on the §3.2 TractorBox (half_width_body required): reported
        box = None
    ext = (ent.get("mirror_extent") or {}).get("ahead_of_rear_axle_m") or [None, None]
    if box is not None:
        assert (box.front, box.rear, box.half_width) == (ent["front"], ent["rear"], ent["half_width"])
        assert box.half_width_body == pytest.approx(hwb, abs=1e-12)
        assert (getattr(box, "mirror_rear", None), getattr(box, "mirror_front", None)) == tuple(ext)
    return {"tractor_front": ent["front"], "tractor_rear": ent["rear"], "tractor_w": 2.0 * hwb,
            "mirror_half": ent["half_width"], "mirror_rear": ext[0], "mirror_front": ext[1],
            "source": "E7 tractor box " + RIG_C[0]}


def test_rig_c_box_front_width_mirrors(telem_raw):
    """§7 P1 row: with the rig C box, tractor_front = 5.031 m, w = 2.587 m, mirror_half = 1.605 m (quoted to
    3 decimals: half a unit of the last digit), e_max = (W - w)/2 = 0.957 m at W = 4.5 m (§2.3.4)."""
    t, cfg = telem_raw
    g = rig.geometry_from_telemetry(t, cfg, _rig_c_dims())
    assert abs(g.tractor_front - 5.031) <= 0.0005 and abs(g.w - 2.587) <= 0.0005
    assert abs(g.mirror_half - 1.605) <= 0.0005 and rig.mirror_half(g) == g.mirror_half
    assert abs((4.5 - g.w) / 2 - 0.957) <= 0.0005
    assert "E7" in g.provenance["tractor_front"] and "half_width_body" in g.provenance["w"]
    assert "mirrors" in g.provenance["mirror_half"]


def _local(P, X, ref_x, ref_z, psi):
    """World points -> (s ahead, y right) about a reference point with heading psi."""
    dx, dz = P[..., 0] - ref_x, P[..., 1] - ref_z
    return -dx * math.sin(psi) - dz * math.cos(psi), dx * math.cos(psi) - dz * math.sin(psi)


def _outer_parts(g, sp):
    nt = rig._perimeter(g.tractor_front, g.tractor_rear, 0.5 * g.w, sp).shape[0]
    nl = rig._perimeter(g.trailer_front, g.trailer_rear, 0.5 * g.w, sp).shape[0] if g.L2 is not None else 0
    return nt, nl


def test_rig_c_mirror_extent(telem_raw):
    """§7 P1 row (rd15): mirror_half = 1.605 m over mirror_rear 3.758 - mirror_front 4.721 m ahead of the rear
    axle (quoted to 3 decimals)."""
    t, cfg = telem_raw
    g = rig.geometry_from_telemetry(t, cfg, _rig_c_dims())
    assert abs(g.mirror_rear - 3.758) <= 0.0005 and abs(g.mirror_front - 4.721) <= 0.0005
    assert "mirror" in g.provenance["mirror_extent"]


@pytest.mark.parametrize("extent", [True, False])
def test_outer_outline_contains_the_body_outline(telem_raw, extent):
    """§2.3.2 "Two outlines" (rd15): the outer outline is the body outline plus the mirror block [mirror_rear,
    mirror_front] x [-mirror_half, mirror_half] about the rear axle, so it contains the body outline and equals
    it outside the extent; without an extent (None) the tractor is widened over its whole length."""
    t, cfg = telem_raw
    dims = _rig_c_dims()
    if not extent:
        dims["mirror_rear"] = dims["mirror_front"] = None
    g = rig.geometry_from_telemetry(t, cfg, dims)
    assert (g.mirror_rear is None) == (not extent)
    rng = np.random.default_rng(6)
    X = np.zeros((50, rig.STATE_DIM))
    X[:, rig.IX], X[:, rig.IZ] = rng.normal(0, 50, 50), rng.normal(0, 50, 50)
    X[:, rig.IPSI], X[:, rig.ITH] = rng.uniform(-math.pi, math.pi, 50), rng.uniform(-1.0, 1.0, 50) * g.theta_max
    sp = 0.05
    B, O = rig.footprint_points(X, g, sp, "body"), rig.footprint_points(X, g, sp, "outer")
    nt, nl = _outer_parts(g, sp)
    hw, hm = 0.5 * g.w, g.mirror_half
    if extent:
        assert np.array_equal(B, O[:, :nt + nl])                      # the body outline itself, then the block
        blk = O[:, nt + nl:]
        assert blk.shape[1] == rig._perimeter(g.mirror_front, -g.mirror_rear, hm, sp).shape[0]
    else:
        assert np.array_equal(B[:, nt:], O[:, -nl:] if nl else O[:, :0])  # trailer unchanged
        blk = O[:, :O.shape[1] - nl]
    s_lo, s_hi = (g.mirror_rear, g.mirror_front) if extent else (-g.tractor_rear, g.tractor_front)
    for i in range(len(X)):
        tol = 64 * np.finfo(float).eps * (np.abs(X[i, :2]).max() + g.tractor_front)
        s_b, y_b = _local(B[i, :nt], X[i], X[i, rig.IX], X[i, rig.IZ], X[i, rig.IPSI])
        s_o, y_o = _local(blk[i], X[i], X[i, rig.IX], X[i, rig.IZ], X[i, rig.IPSI])
        assert np.max(np.abs(y_b)) == pytest.approx(hw, abs=tol)           # body: half-width w/2
        assert np.max(np.abs(y_o)) == pytest.approx(hm, abs=tol)           # mirrors at mirror_half
        assert np.allclose([s_o.min(), s_o.max()], [s_lo, s_hi], atol=tol)  # over the extent only
        # containment: every body tractor point lies in the tractor rectangle at w/2 <= mirror_half
        assert np.all((s_b >= -g.tractor_rear - tol) & (s_b <= g.tractor_front + tol))
        assert np.all(np.abs(y_b) <= hm + tol)
    with pytest.raises(ValueError):
        rig.footprint_points(X, g, sp, "mirrors")


def test_mirror_extent_checks(telem_raw):
    t, cfg = telem_raw
    dims = _rig_c_dims()
    with pytest.raises(ValueError):
        rig.geometry_from_telemetry(t, cfg, {**dims, "mirror_front": None})           # both or neither
    with pytest.raises(ValueError):
        rig.geometry_from_telemetry(t, cfg, {**dims, "mirror_front": dims["tractor_front"] + 0.1})
    with pytest.raises(ValueError):
        rig.geometry_from_telemetry(t, cfg, {**dims, "mirror_rear": 4.8, "mirror_front": 4.7})


def test_without_a_box_the_legal_front_and_w_half(telem_raw, geom):
    """§2.3.2: without a box (sim only) the legal front kingpin - 4.50 m, w the legal width, mirror_half = w/2
    and the outer outline equals the body outline."""
    t, cfg = telem_raw
    assert geom.tractor_front == pytest.approx(LEGAL.len_articulated - LEGAL.kingpin_to_rear - geom.a, rel=1e-15)
    assert geom.w == LEGAL.w_body and rig.mirror_half(geom) == 0.5 * geom.w
    X = np.array([[1.0, 2.0, 0.3, 0.2, 0.0, 5.0, 1.0, 0.0, 0.0]])
    assert np.array_equal(rig.footprint_points(X, geom, 0.1, "outer"), rig.footprint_points(X, geom, 0.1))


def test_width_is_the_wider_body(telem_raw):
    """w = max(tractor body width, trailer width) (§2.3.2); 'w' is the trailer width key of a trailer record."""
    t, cfg = telem_raw
    assert rig.geometry_from_telemetry(t, cfg, {"tractor_w": 2.5}).w == LEGAL.w_body          # trailer wider
    assert rig.geometry_from_telemetry(t, cfg, {"tractor_w": 2.6}).w == 2.6
    assert rig.geometry_from_telemetry(t, cfg, {"tractor_w": 2.5, "trailer_w": 2.45}).w == 2.5
    assert rig.geometry_from_telemetry(t, cfg, {"w": 2.45}).w == 2.45
    with pytest.raises(ValueError):
        rig.geometry_from_telemetry(t, cfg, {"w": 2.45, "trailer_w": 2.5})
    with pytest.raises(ValueError):
        rig.geometry_from_telemetry(t, cfg, {"tractor_w": 2.6, "mirror_half": 1.2})      # mirrors inside body
    with pytest.raises(ValueError):
        rig.geometry_from_telemetry(t, cfg, {"tractor_front": -1.0})
