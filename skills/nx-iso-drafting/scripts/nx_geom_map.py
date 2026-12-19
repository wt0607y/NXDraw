# -*- coding: utf-8 -*-
"""Resolve model faces through NX drafting curves and their actual parents."""
import json
import math
import ntpath

from nx_compat import EPS, VerificationError, require


def coordinates(p):
    return (p.X, p.Y, p.Z) if hasattr(p, "X") else tuple(p)


def norm(a, b):
    return math.sqrt(sum((x-y)**2 for x, y in zip(a, b)))


def point_on_segment(point, start, end, tolerance=.08):
    delta = [b-a for a,b in zip(start,end)]
    squared_length = sum(x*x for x in delta)
    if not squared_length:
        return norm(point,start)<=tolerance
    parameter = sum((x-a)*d for x,a,d in zip(point,start,delta))/squared_length
    closest = [a+max(0.,min(1.,parameter))*d for a,d in zip(start,delta)]
    return norm(point,closest)<=tolerance


def matrix_point(p, m):
    """UF arc centers are relative to the axes (rows) of their orientation matrix."""
    return tuple(sum(p[i] * m[3*i+j] for i in range(3)) for j in range(3))


def prototype(obj):
    return obj.Prototype if getattr(obj, "IsOccurrence", False) else obj


def persistent(obj):
    obj = prototype(obj)
    return ntpath.normcase(ntpath.normpath(obj.OwningPart.FullPath)), obj.JournalIdentifier


def source_key(source):
    return ntpath.normcase(ntpath.normpath(source["part_path"])), source["face_journal_id"]


def component_chain(obj):
    component = obj if hasattr(obj,"GetChildren") and hasattr(obj,"Parent") else getattr(obj,"OwningComponent",None)
    names = []
    while component is not None:
        names.append(str(component.JournalIdentifier or component.Name))
        component = component.Parent
    return list(reversed(names))


def stable_instance_chain(uf, component):
    result = []
    while component is not None and component.Parent is not None:
        instance = uf.Assem.AskInstOfPartOcc(component.Tag)
        require(instance, "Cannot identify native instance " + component.Name)
        handle = uf.Tag.AskHandleFromTag(instance)
        file_data, sub_file_id, _ = uf.Tag.DecomposeHandle(handle)
        result.append([file_data.casefold(),int(sub_file_id)])
        component = component.Parent
    return list(reversed(result))


def instance_matches(obj, source):
    key = source.get("occurrence_instance_key")
    if key:
        import NXOpen.UF
        expected = json.loads(key)
        actual = stable_instance_chain(NXOpen.UF.UFSession.GetUFSession(),getattr(obj,"OwningComponent",None))
        require(expected,"Extracted instance key is empty")
        return actual[-len(expected):] == expected
    requested = source.get("occurrence_path")
    if not requested:
        return True
    tokens = requested if isinstance(requested, list) else str(requested).replace("\\", "/").split("/")
    tokens = [t for t in tokens if t]
    chain = component_chain(obj)
    # Extraction is rooted at the source assembly. The drawing adds a
    # master-model component above its children, replacing that root token.
    relative = tokens[1:]
    return not relative or chain[-len(relative):] == relative


def parents(curve):
    if hasattr(curve, "GetDraftingCurveInfo"):
        info = curve.GetDraftingCurveInfo()
        if info is None:
            return []
        try:
            return list(info.GetParents())
        finally:
            if hasattr(info, "Dispose"):
                info.Dispose()
    if hasattr(curve, "GetFaces") or hasattr(curve, "SolidFaceType"):
        return [curve]
    return []


def faces_and_edges(items):
    faces, edges = [], []
    for parent in items:
        if hasattr(parent, "SolidFaceType"):
            faces.append(parent)
        elif hasattr(parent, "GetFaces"):
            edges.append(parent)
            faces.extend(parent.GetFaces())
    return faces, edges


def face_match(face, feature):
    sources = feature.get("source_faces", [])
    if not sources:
        return False
    key = persistent(face)
    return any(key == source_key(s) and
               (feature.get("coordinate_space") == "prototype" or instance_matches(face,s))
               for s in sources)


def resolve_legacy_faces(feature, curves, uf):
    """Recover only an unambiguous analytic face from an older metric context."""
    from extract_geometry import measure_area_mm2, part_units, uf_method
    kind = feature.get("type")
    expected_center = feature.get("centroid_mm")
    if kind not in ("PlanarFace","CylindricalFace") or not expected_center:
        return []
    candidates = set()
    for c in curves:
        for f in c["faces"]:
            candidates.add(prototype(f))
    # Search all faces in each owning prototype, including ones hidden in
    # this view. A unique visible edge cannot disambiguate two model faces.
    parts = {f.OwningPart for f in candidates}
    matches = []
    for p in parts:
        _, factor = part_units(p)
        for body in p.Bodies:
            for face in body.GetFaces():
                ty,point,axis,bb,radius,_,sense = uf_method(uf,"AskFaceData")(face.Tag)
                if ty != (16 if kind == "CylindricalFace" else 22):
                    continue
                center = [(bb[i]+bb[i+3])*factor/2 for i in range(3)]
                if norm(center,expected_center)>0.01:
                    continue
                target_axis = feature.get("axis") if ty==16 else feature.get("normal")
                if not target_axis or abs(abs(sum(v*w for v,w in zip(target_axis,axis)))-1.)>1.e-5:
                    continue
                if ty==16:
                    if feature.get("diameter_mm") is None or abs(2*radius*factor-feature["diameter_mm"])>EPS:
                        continue
                elif feature.get("area_mm2") is not None:
                    if abs(measure_area_mm2(p,face)-feature["area_mm2"])>max(.01,feature["area_mm2"]*1.e-4):
                        continue
                matches.append({"part_path":p.FullPath,"face_journal_id":face.JournalIdentifier})
    if len(matches) != 1:
        return []
    # Multiple occurrences of the same prototype are still ambiguous.
    seen = {tuple(component_chain(f)) for c in curves for f in c["faces"] if persistent(f) == source_key(matches[0])}
    return matches if len(seen)==1 else []


def _curve_geometry(obj, uf, view):
    locs = {}
    if hasattr(obj, "GetLocations"):
        for loc in obj.GetLocations():
            names = ("Start", "End", "Center", "Mid", "QuadrantPoint")
            token = str(loc.Type).split(".")[-1]
            name = names[int(token)] if token.isdigit() and int(token) < len(names) else token
            locs.setdefault(name, []).append(coordinates(loc.Location))
    start = (locs.get("Start") or [None])[0]
    end = (locs.get("End") or [None])[0]
    center = (locs.get("Center") or [None])[0]
    middle = (locs.get("Mid") or [None])[0]
    if center is not None and start is None and len(locs.get("QuadrantPoint", [])) == 4:
        start = end = locs["QuadrantPoint"][0]
    plane_samples = list(locs.get("QuadrantPoint", []))
    if start is None or end is None:
        try:
            line = uf.Curve.AskLineData(obj.Tag)
            start, end = coordinates(line.StartPoint), coordinates(line.EndPoint)
        except Exception:
            arc = uf.Curve.AskArcData(obj.Tag)
            mat = uf.Csys.AskMatrixValues(arc.MatrixTag)
            center = matrix_point(arc.ArcCenter, mat)
            def endpoint(angle):
                local = (arc.ArcCenter[0] + arc.Radius*math.cos(angle),
                         arc.ArcCenter[1] + arc.Radius*math.sin(angle), arc.ArcCenter[2])
                return matrix_point(local, mat)
            start, end = endpoint(arc.StartAngle), endpoint(arc.EndAngle)
            sweep = (arc.EndAngle - arc.StartAngle) % (2.0 * math.pi)
            middle = endpoint(arc.StartAngle + 0.5 * sweep)
            plane_samples = [endpoint(0.),endpoint(math.pi/2.),endpoint(math.pi/4.)]
    def sheet(p):
        return tuple(uf.View.MapModelToDrawing(view.Tag, list(p)))
    a, b = sheet(start), sheet(end)
    if center is not None:
        r = norm(center, start)
        if not r or any(abs(norm(q, center)-r) > EPS for q in locs.get("QuadrantPoint", [])):
            return None
        projected = [norm(sheet(center),sheet(q)) for q in plane_samples]
        if projected and max(projected)-min(projected) > EPS:
            return None  # ellipse or edge-on arc cannot carry a true diameter
        return {"type": "arc", "center": sheet(center), "model": center, "pick": start,
                "radius": r, "r_sheet": norm(sheet(center), a), "start": a, "end": b,
                "full": norm(start, end) < EPS, "mid": sheet(middle) if middle else None,
                "quadrant_picks": list(locs.get("QuadrantPoint", []))}
    # Degree > 1 curves (including truncated ellipses) must not masquerade as lines.
    if hasattr(obj, "GetLength") and abs(obj.GetLength()-norm(start, end)) > EPS:
        return None
    return {"type": "line", "center": tuple((x+y)/2 for x,y in zip(a,b)),
            "pick": tuple((x+y)/2 for x,y in zip(start,end)), "start": a, "end": b,
            "model_start":start, "model_end":end}


class ViewGeometry(object):
    def __init__(self, uf, view):
        self.view = view
        self.uf = uf
        self.curves = []
        self.ignored = []
        self.curves_by_face = {}
        identities = {}
        objects = [c for body in view.DraftingBodies for c in body.DraftingCurves] if hasattr(view, "DraftingBodies") else []
        if not objects:
            objects = list(view.AskVisibleObjects())
        for obj in objects:
            try:
                fs, es = faces_and_edges(parents(obj))
                if not fs:
                    continue
                data = _curve_geometry(obj, uf, view)
                if data is not None:
                    data.update(obj=obj, faces=fs, edges=es)
                    self.curves.append(data)
            except Exception as exc:
                self.ignored.append(str(exc))
        require(self.curves, "No measurable projected geometry with model parents in {}: {}".format(
            view.Name, self.ignored[:3]))
        for index, data in enumerate(self.curves):
            for face in data["faces"]:
                if face.Tag not in identities:
                    identities[face.Tag] = persistent(face)
                self.curves_by_face.setdefault(identities[face.Tag], []).append((index, face))

    def candidates(self, feature, item):
        if not feature.get("source_faces"):
            feature["source_faces"] = resolve_legacy_faces(feature,self.curves,self.uf)
        require(feature.get("source_faces"), "{} has no persistent source_faces; re-extract context".format(feature["feat_id"]))
        source_is_prototype = feature.get("coordinate_space") == "prototype"
        indices = set()
        for source in feature["source_faces"]:
            for index, face in self.curves_by_face.get(source_key(source), ()):
                if source_is_prototype or instance_matches(face, source):
                    indices.add(index)
        found = [self.curves[index] for index in sorted(indices)]
        ids = item.get("source_edge_ids") or []
        if ids:
            found = [c for edge_id in ids for c in found if any(persistent(e)[1] == edge_id for e in c["edges"])]
            require(len(found) == len(ids), "Explicit source edge missing or ambiguous in {}".format(self.view.Name))
        require(found, "No visible projection for {} in {}".format(feature["feat_id"], self.view.Name))
        return found


def choose_one(candidates, label):
    require(len(candidates) == 1, "{} has {} matching projected curves; specify source_edge_ids".format(label, len(candidates)))
    return candidates[0]


def representative(curves, feature, item):
    """Several render edges of the same requested face are equivalent leader supports."""
    if item.get("source_edge_ids"):
        return choose_one(curves, "explicit leader support")
    groups = {persistent(f) for c in curves for f in c["faces"] if face_match(f,feature)}
    require(len(groups) == 1 or (feature.get("count",0) > 1 and len(groups) <= feature["count"]),
            "Leader would address different physical features; specify source_edge_ids")
    return max(curves,key=lambda c:(norm(c["start"],c["end"]) if c["type"]=="line" else 2*c["r_sheet"],
                                     c["obj"].JournalIdentifier))


def arc_support_extent(curve, normal):
    """Project a trimmed circular arc onto a unit support normal."""
    nx, ny = normal
    cx, cy = curve["center"][:2]
    middle = curve.get("mid")
    radius = curve["r_sheet"]
    center = nx * cx + ny * cy
    if curve.get("full") or middle is None or abs(norm(middle, (cx, cy)) - radius) > EPS:
        # Without a point on the trimmed arc the full circle bounds are conservative.
        return center - radius, center + radius
    def angle(point):
        return math.atan2(point[1] - cy, point[0] - cx)
    start, end = angle(curve["start"]), angle(curve["end"])
    tau = 2.0 * math.pi
    if (angle(middle) - start) % tau > (end - start) % tau + 1.0e-8:
        start, end = end, start
    values = [nx * p[0] + ny * p[1] for p in (curve["start"], curve["end"])]
    direction = math.atan2(ny, nx)
    for extremum, value in ((direction, center + radius), (direction + math.pi, center - radius)):
        if (extremum - start) % tau <= (end - start) % tau + 1.0e-8:
            values.append(value)
    return min(values), max(values)


def collapse_pairs(pairs, envelope=False, visible=None):
    """Group collinear support fragments by actual signed sheet-space support offsets."""
    groups = {}
    for a,b in pairs:
        dx,dy = a["end"][0]-a["start"][0],a["end"][1]-a["start"][1]
        length = math.hypot(dx,dy)
        nx,ny = -dy/length, dx/length
        if nx < -EPS or (abs(nx)<=EPS and ny < 0):
            nx,ny = -nx,-ny
        lo, hi = sorted((nx * a["center"][0] + ny * a["center"][1],
                         nx * b["center"][0] + ny * b["center"][1]))
        normal = (nx, ny)
        key = tuple(round(v, 4) for v in (nx, ny, lo, hi))
        score = length + norm(b["start"], b["end"])
        groups.setdefault(key, []).append((score, a, b, normal, lo, hi))

    projected_bounds = {}
    result = []
    for rows in groups.values():
        # Keep exact offsets for the envelope check. Rounded values only group
        # fragments on the same supports.
        for score, a, b, normal, lo, hi in sorted(rows, key=lambda row: -row[0]):
            if envelope:
                if normal not in projected_bounds:
                    nx, ny = normal
                    extent = []
                    for c in visible:
                        if c["type"] == "arc":
                            extent.extend(arc_support_extent(c, normal))
                        else:
                            extent.extend((nx * c["start"][0] + ny * c["start"][1],
                                           nx * c["end"][0] + ny * c["end"][1]))
                    projected_bounds[normal] = min(extent), max(extent)
                edge_lo, edge_hi = projected_bounds[normal]
                if edge_lo < lo - EPS or edge_hi > hi + EPS:
                    continue
            result.append((a, b))
            break
    return result


def distinct_circles(candidates):
    # Only collapse two co-projected circular edges when they have the same
    # source face. Unrelated members remain distinct even if their positions coincide.
    unique = []
    for curve in candidates:
        if curve["type"] != "arc":
            continue
        if any(norm(old["center"], curve["center"]) < EPS and
               abs(old["radius"] - curve["radius"]) < EPS and
               {persistent(f) for f in old["faces"]}.intersection(persistent(f) for f in curve["faces"])
               for old in unique):
            continue
        unique.append(curve)
    return sorted(unique, key=lambda c: c["center"])


def parallel_pairs(curves, nominal, scale, secondary=None):
    pairs = []
    lines = [(c, c["obj"].Tag) for c in curves if c["type"] == "line"]
    others = [(c, c["obj"].Tag) for c in secondary if c["type"] == "line"] if secondary is not None else lines
    for idx, (a, a_tag) in enumerate(lines):
        vx, vy = (a["end"][i]-a["start"][i] for i in (0, 1))
        length = math.hypot(vx, vy)
        if length <= EPS:
            continue
        ax, ay = a["start"][:2]
        for b, b_tag in (others if secondary is not None else lines[idx+1:]):
            if a_tag == b_tag:
                continue
            bx, by = b["center"][:2]
            offset = (vx * (by - ay) - vy * (bx - ax)) / length
            if abs(abs(offset) / scale - nominal) > EPS:
                continue
            dx, dy = (b["end"][i] - b["start"][i] for i in (0, 1))
            if abs(vx * dy - vy * dx) / length <= EPS:
                pairs.append((a,b))
    return pairs
