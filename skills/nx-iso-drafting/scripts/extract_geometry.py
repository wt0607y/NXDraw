"""Read-only, metric geometric evidence for NX drawing extraction (Python 3.6+)."""

import math


def dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def minus(a, b):
    return [x - y for x, y in zip(a, b)]


def scaled(vector, scale):
    return [float(v) * scale for v in vector]


def axis_distance(p, q, axis):
    delta = minus(p, q)
    axial = dot(delta, axis)
    return math.sqrt(sum((v - axial * a) ** 2 for v, a in zip(delta, axis)))


def part_units(part):
    # NX BasePart.Units.Inches = 0, Millimeters = 1. Do not guess unknown units.
    unit = part.PartUnits
    label = str(unit).lower()
    if "inch" in label or label == "0":
        return "inch", 25.4
    if "millimeter" in label or "millimetre" in label or label == "1":
        return "mm", 1.0
    raise ValueError("Unsupported NX part units {!r} on {!r}".format(unit, part.FullPath))


def uf_method(uf, name):
    for module in ("Modeling", "ModlGeneral", "Modl"):
        fn = getattr(getattr(uf, module, None), name, None)
        if fn:
            return fn
    raise AttributeError("UF modeling method unavailable: " + name)


def measure_area_mm2(part, face):
    units = part.UnitCollection
    area = units.FindObject("SquareMilliMeter")
    length = units.FindObject("MilliMeter")
    measure = part.MeasureManager.NewFaceProperties(area, length, 0.9999, [face])
    try:
        return float(measure.Area)
    finally:
        measure.Dispose()


def cylinder_interval(uf, tag, axis, box, scale):
    # The bounding box is exact along the cylinder only for principal axes.
    aligned = max(range(3), key=lambda i: abs(axis[i]))
    if all(abs(axis[i]) <= 1.0e-10 for i in range(3) if i != aligned):
        ends = sorted([box[aligned] * axis[aligned], box[aligned + 3] * axis[aligned]])
    else:
        ask = uf_method(uf, "AskExtreme")
        reference = min(range(3), key=lambda i: abs(axis[i]))
        j, k = (reference + 1) % 3, (reference + 2) % 3
        normal = [0.0, 0.0, 0.0]
        normal[j] = axis[k]
        normal[k] = -axis[j]
        normal = scaled(normal, 1.0 / math.sqrt(dot(normal, normal)))
        ax, ay, az = axis
        nx, ny, nz = normal
        binormal = [ay * nz - az * ny, az * nx - ax * nz, ax * ny - ay * nx]
        ends = []
        for sign in (-1.0, 1.0):
            # Parasolid requires a basis, even when only the axial extreme is used.
            _, pt = ask(tag, scaled(axis, sign), normal, scaled(binormal, sign))
            ends.append(dot(pt, axis))
    return [end * scale for end in ends]


def cylinder_angular_span(uf, tag):
    bounds = uf_method(uf, "AskFaceUvMinmax")(tag)
    u_status, u_period, v_status, v_period = uf_method(uf, "AskFacePeriodicity")(tag)
    periodic = [(hi - lo, period) for lo, hi, status, period in (
        (bounds[0], bounds[1], u_status, u_period),
        (bounds[2], bounds[3], v_status, v_period),
    ) if status == 1 and period > 0.0]
    if len(periodic) != 1:
        raise ValueError("Cylinder does not report one periodic surface parameter")
    span, period = periodic[0]
    if not math.isfinite(span) or span <= 0.0:
        raise ValueError("Invalid trimmed cylinder angular span")
    return min(360.0, 360.0 * span / period)


def source_face(face, part_path, occurrence_path=None):
    ref = {"part_path": part_path, "face_journal_id": str(face.JournalIdentifier)}
    if occurrence_path:
        ref["occurrence_path"] = occurrence_path
    return ref


def mark_wall_unknown(reason):
    return {"status": "unverified", "method": "nx_face_minimum_distance", "reason": reason, "neighbor_holes": []}


def hole_wall_evidence(uf, target, faces, scale, contact_tol_mm=0.005):
    """Minimum manufactured wall from the nominal trimmed cylindrical face.

    Skip normal end planes, including through-hole entry/exit faces. All other
    potential limiting faces of this solid take part, even spline/pocket walls.
    A measurement failure makes the aggregate unverified.
    """
    src, dst = target["obj"], target["feature"]
    radius = dst["diameter_mm"] * 0.5
    axis = dst["axis"]
    axis_pt = dst["axis_point_mm"]
    mins = []
    neighbors = []
    failures = []
    for face in faces:
        if face["obj"].Tag == src.Tag:
            continue
        normal = face.get("direction")
        kind = face.get("kind")
        bounds = face.get("bbox_mm")
        limits = dst.get("axis_interval_mm")
        if bounds is not None and limits is not None:
            # A different flange/boss that only touches an end plane does not
            # limit the wall at any station inside this hole's cylindrical span.
            lo = sum(min(bounds[i] * a, bounds[i + 3] * a) for i, a in enumerate(axis))
            hi = sum(max(bounds[i] * a, bounds[i + 3] * a) for i, a in enumerate(axis))
            if min(hi, limits[1]) - max(lo, limits[0]) <= 1.0e-6:
                continue
        if kind == 22 and normal and abs(dot(normal, axis)) >= 1.0 - 1.0e-8:
            continue
        f = face.get("feature") or {}
        boundary = "trimmed_body_face"
        if kind == 22:
            boundary = "trimmed_planar_sidewall"
            bbox = target.get("body_bbox_mm")
            if bbox is not None and normal:
                dim = max(range(3), key=lambda i: abs(normal[i]))
                if abs(normal[dim]) >= 1.0 - 1.0e-8:
                    location = face["point_mm"][dim]
                    outer = min(abs(location - bbox[i]) for i in (dim, dim + 3)) < contact_tol_mm
                    boundary = "outer_profile_sidewall" if outer else "step_notch_or_pocket_sidewall"
        if (kind == 16 and f.get("is_internal")
                and (f.get("native_hole") or (f.get("cylindrical_span_deg", 360.0) or 0.0) >= 359.99)):
            boundary = "other_hole"
            if abs(dot(f["axis"], axis)) >= 1.0 - 1.0e-8:
                separation = axis_distance(axis_pt, f["axis_point_mm"], axis)
                if separation <= contact_tol_mm:
                    # A stepped/coaxial bore has several cylindrical patches.
                    # Shared lateral walls on different axes are still tested.
                    continue
                ends1 = dst.get("axis_interval_mm")
                ends2 = f.get("axis_interval_mm")
                if ends1 is None or ends2 is None:
                    failures.append("unmeasured neighbor axial limits")
                else:
                    ends2 = sorted(v * (1 if dot(f["axis"], axis) > 0 else -1) for v in ends2)
                    if min(ends1[1], ends2[1]) > max(ends1[0], ends2[0]) + 1.0e-7:
                        neighbors.append(
                            {
                                "axis_distance_mm": separation,
                                "nominal_diameter_mm": f["diameter_mm"],
                                "source_face": face["source"],
                            }
                        )
        try:
            result = uf_method(uf, "AskMinimumDist")(src.Tag, face["obj"].Tag, 0, [0.0] * 3, 0, [0.0] * 3)
            dist = float(result[0]) * scale
            if not math.isfinite(dist) or dist < 0.0:
                raise ValueError("invalid minimum distance")
            mins.append((dist, boundary, face["source"]))
        except Exception as exc:
            failures.append(str(exc))
    if failures or not mins:
        ev = mark_wall_unknown(failures[0] if failures else "no radial boundary was measured")
        ev["neighbor_holes"] = neighbors
        return ev
    wall, kind, limiting = min(mins, key=lambda v: v[0])
    return {
        "status": "measured",
        "method": "nx_face_minimum_distance",
        "nominal_diameter_mm": radius * 2.0,
        "min_wall_mm": wall,
        "boundary_kind": kind,
        "limiting_face": limiting,
        "neighbor_holes": neighbors,
    }


def trimmed_planar_overlap(uf, a, b, pt1, pt2, normal, scale):
    """Certify positive-area overlap on both trimmed faces by an interior disk.

    The disk is a lower bound. A sparse search can miss a valid contact but can
    never turn a point/edge-only contact into a positive area.
    """
    contains = uf_method(uf, "AskPointContainment")
    ask_uv = uf_method(uf, "AskFaceUvMinmax")
    props = uf_method(uf, "AskFaceProps")
    mindist = uf_method(uf, "AskMinimumDist")
    edges1 = list(a.GetEdges())
    edges2 = list(b.GetEdges())
    if not edges1 or not edges2:
        return 0.0
    for face in (a, b):
        u0, u1, v0, v1 = ask_uv(face.Tag)
        for fu in (0.5, 0.25, 0.75, 0.1, 0.9):
            for fv in (0.5, 0.25, 0.75, 0.1, 0.9):
                pt = props(face.Tag, [u0 + (u1 - u0) * fu, v0 + (v1 - v0) * fv])[0]
                witnesses = []
                for check, plane in ((a, pt1), (b, pt2)):
                    offset = dot(minus(plane, pt), normal)
                    p = [x + offset * n for x, n in zip(pt, normal)]
                    if contains(p, check.Tag) not in (1, 3):
                        break
                    witnesses.append(p)
                if len(witnesses) != 2:
                    continue
                radii = [
                    float(mindist(0, e.Tag, 0, p, 0, [0.0] * 3)[0]) * scale
                    for p, edges in zip(witnesses, (edges1, edges2))
                    for e in edges
                ]
                radius = min(radii)
                if radius > 0.01:
                    return math.pi * radius * radius
    return 0.0


def rectangular_grid(centers, axis, tol=0.05):
    """A full orthogonal lattice, with no missing, repeated or off-plane members."""
    if len(centers) < 4:
        return False
    origin = centers[0]
    offsets = [minus(p, origin) for p in centers]
    if any(abs(dot(v, axis)) > tol for v in offsets):
        return False

    def levels(vals):
        representatives = []
        for val in sorted(vals):
            if not representatives or abs(val - representatives[-1]) > tol:
                representatives.append(val)
        if len(representatives) >= 3:
            steps = [b - a for a, b in zip(representatives, representatives[1:])]
            if max(steps) - min(steps) > tol:
                return []
        return representatives

    for vec in offsets[1:]:
        n = math.sqrt(dot(vec, vec))
        if n < tol:
            continue
        u = scaled(vec, 1.0 / n)
        v = [axis[1] * u[2] - axis[2] * u[1], axis[2] * u[0] - axis[0] * u[2], axis[0] * u[1] - axis[1] * u[0]]
        xy = [(dot(p, u), dot(p, v)) for p in offsets]
        xs, ys = levels([p[0] for p in xy]), levels([p[1] for p in xy])
        if len(xs) < 2 or len(ys) < 2 or len(xs) * len(ys) != len(xy):
            continue
        cells = {
            (min(range(len(xs)), key=lambda i: abs(xs[i] - x)), min(range(len(ys)), key=lambda i: abs(ys[i] - y)))
            for x, y in xy
        }
        if len(cells) == len(xy):
            return True
    return False
