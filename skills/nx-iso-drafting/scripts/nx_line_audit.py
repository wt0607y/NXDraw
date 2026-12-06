"""Measure native drafting lines against other annotations on the same paper sheet."""

import math


# A touching stroke or an arrow tip at a frame edge is a valid drafting contact.
INTERIOR_MARGIN_MM = 0.15
MINIMUM_CROSSING_MM = 0.25
# Measured on the NX 12 and 2606 58 A3 vector exports, in paper millimetres.
# Only explicitly calibrated drafting components use this print-clearance check.
DIMENSION_PENS_MM = {"Leader": 0.50}
TEXT_PEN_MM = 0.50
PAPER_PIXEL_MM = 25.4 / 300.0
RADIAL_PARALLEL_CLEARANCE_MM = DIMENSION_PENS_MM["Leader"] + PAPER_PIXEL_MM
PEN_SOURCE = "NX 12 and NX 2606, 58 A3 vector PDF stroke calibration"


def shift_clearance_criteria(shifted_ids):
    return {"shifted_ids":sorted(shifted_ids), "pen_source":PEN_SOURCE,
            "dimension_pen_by_component_mm":dict(DIMENSION_PENS_MM), "text_pen_mm":TEXT_PEN_MM,
            "raster_dpi":300, "required_white_gap_mm":PAPER_PIXEL_MM}


def interior_length(start, end, bounds, margin=INTERIOR_MARGIN_MM):
    """Clip a finite segment against the strict interior of a text bounding box."""
    first, last = 0.0, 1.0
    delta = [end[axis] - start[axis] for axis in (0, 1)]
    for axis, side in enumerate(("x", "y")):
        low = bounds[side + "min"] + margin
        high = bounds[side + "max"] - margin
        if low >= high:
            return 0.0
        if abs(delta[axis]) < 1.0e-10:
            if not low < start[axis] < high:
                return 0.0
            continue
        a, b = sorted(((low - start[axis]) / delta[axis], (high - start[axis]) / delta[axis]))
        first, last = max(first, a), min(last, b)
        if first >= last:
            return 0.0
    return (last - first) * math.hypot(*delta)


def arc_interior_length(arc, bounds, margin=INTERIOR_MARGIN_MM):
    """Split the native circular arc at rectangle sides and sum its interior subarcs."""
    cx, cy = arc["center"]
    radius = arc["radius"]
    x0, x1 = bounds["xmin"] + margin, bounds["xmax"] - margin
    y0, y1 = bounds["ymin"] + margin, bounds["ymax"] - margin
    if radius <= 0.0 or x1 <= x0 or y1 <= y0:
        return 0.0
    turn = 2 * math.pi
    start = arc["start_angle_rad"]
    raw = arc["end_angle_rad"] - start
    sweep = turn if abs(raw) >= turn - 1.0e-10 else raw % turn
    breaks = [0.0, sweep]
    angles = []
    for x in (x0, x1):
        ratio = (x - cx) / radius
        if -1.0 <= ratio <= 1.0:
            angle = math.acos(ratio)
            angles.extend((angle, -angle))
    for y in (y0, y1):
        ratio = (y - cy) / radius
        if -1.0 <= ratio <= 1.0:
            angle = math.asin(ratio)
            angles.extend((angle, math.pi - angle))
    for angle in angles:
        position = (angle - start) % turn
        if 0.0 < position < sweep:
            breaks.append(position)
    breaks.sort()
    length = 0.0
    for a, b in zip(breaks, breaks[1:]):
        mid = start + (a + b) / 2.0
        if x0 < cx + radius * math.cos(mid) < x1 and y0 < cy + radius * math.sin(mid) < y1:
            length += radius * (b - a)
    return length


def native_arrows(part, obj):
    data = part.Annotations.CreateComponentData(obj)
    arrows = []
    try:
        arrows = data.GetArrowComponents()
        return [(a.Origin.X, a.Origin.Y) for a in arrows]
    finally:
        for resource in list(arrows) + [data]:
            if hasattr(resource, "Dispose"):
                resource.Dispose()


def native_lines(part, obj):
    """Collect finite line and circular arc components in native drawing-sheet coordinates."""
    from NXOpen.Annotations import ArcComponent, LineComponent

    kinds = (
        "Extension",
        "Leader",
        "NarrowLeader",
        "Stub",
        "DualBracket",
        "Annotation",
        "Inspection",
        "SecondaryExtension",
        "Tolerance",
        "Jog",
    )
    names = [(getattr(LineComponent.LineType, k), k) for k in kinds if hasattr(LineComponent.LineType, k)]
    data = part.Annotations.CreateComponentData(obj)
    items = []
    arcs = []
    try:
        items = data.GetLineComponents()
        lines = []
        for item in items:
            start, end = item.StartPoint, item.EndPoint
            kind = next((name for member, name in names if member == item.Type), str(item.Type))
            lines.append({"type": kind, "start": [start.X, start.Y], "end": [end.X, end.Y]})
        arcs = data.GetArcComponents()
        arc_types = ("Extension", "Dimension", "AllAround", "Annotation", "Inspection", "AllOver", "GbDatum")
        for arc in arcs:
            kind = next(
                (k for k in arc_types if arc.Type == getattr(ArcComponent.ArcType, k, None)), str(arc.Type)
            )
            c, r = arc.CenterPoint, arc.Radius
            a, b = arc.StartAngle, arc.EndAngle
            lines.append(
                {
                    "type": kind + "Arc",
                    "center": [c.X, c.Y],
                    "radius": r,
                    "start_angle_rad": a,
                    "end_angle_rad": b,
                    "start": [c.X + r * math.cos(a), c.Y + r * math.sin(a)],
                    "end": [c.X + r * math.cos(b), c.Y + r * math.sin(b)],
                }
            )
        return lines
    finally:
        for resource in list(items) + list(arcs) + [data]:
            if hasattr(resource, "Dispose"):
                resource.Dispose()


def _parent_contact(owner, target, line, box, length):
    # A native dimension leader may terminate just inside its parent's outline.
    # A line that passes through both sides of that outline is still a crossing.
    if (
        owner.get("attachment_method") != "dimension_leader"
        or owner.get("parent_dimension") != target
        or line["type"] not in ("Leader", "NarrowLeader")
        or length > 0.5
    ):
        return False
    return any(
        box["xmin"] <= x <= box["xmax"] and box["ymin"] <= y <= box["ymax"]
        for x, y in (line["start"], line["end"])
    )


def _local_curve(line, frame):
    """Express a finite native curve in the rotated coordinate system of a text run."""
    angle = frame["angle"]
    cs, sn = math.cos(angle), math.sin(angle)
    ox, oy = frame["origin"]

    def local(p):
        dx, dy = p[0] - ox, p[1] - oy
        return [cs * dx + sn * dy, -sn * dx + cs * dy]

    arc = dict(line, start=local(line["start"]), end=local(line["end"]))
    if "radius" in line:
        arc.update(center=local(line["center"]), start_angle_rad=line["start_angle_rad"] - angle,
                   end_angle_rad=line["end_angle_rad"] - angle)
    return arc


def frame_crossing_length(line, frame):
    """Measure a native curve in the coordinate system of a boxed dimension."""
    arc = _local_curve(line, frame)
    if "radius" in arc:
        return arc_interior_length(arc, frame["box"])
    return interior_length(arc["start"], arc["end"], frame["box"])


def _curve_box_gap(line, box):
    """Minimum Euclidean distance between a finite curve and an axis-aligned box."""
    xmin, xmax, ymin, ymax = (box[k] for k in ("xmin", "xmax", "ymin", "ymax"))
    corners = [(x, y) for x in (xmin, xmax) for y in (ymin, ymax)]

    def point_gap(x, y):
        return math.hypot(max(xmin - x, 0.0, x - xmax), max(ymin - y, 0.0, y - ymax))

    a, b = line["start"], line["end"]
    gap = min(point_gap(*a), point_gap(*b))
    if gap == 0:
        return 0.0
    if "radius" not in line:
        if interior_length(a, b, box, 0.0) > 0.0:
            return 0.0
        dx, dy = b[0] - a[0], b[1] - a[1]
        squared = dx * dx + dy * dy
        if squared:
            for x, y in corners:
                t = max(0., min(1., ((x - a[0]) * dx + (y - a[1]) * dy) / squared))
                gap = min(gap, math.hypot(x - a[0] - t * dx, y - a[1] - t * dy))
        return gap
    if arc_interior_length(line, box, 0.0) > 0.0:
        return 0.0
    cx, cy = line["center"]
    radius = line["radius"]
    start = line["start_angle_rad"]
    raw_sweep = line["end_angle_rad"] - start
    turn = 2.0 * math.pi
    sweep = turn if abs(raw_sweep) >= turn - 1e-10 else raw_sweep % turn

    def on_arc(angle):
        return (angle - start) % turn <= sweep + 1e-10

    # An interior arc minimum occurs at a side normal or on a corner radius.
    for angle in (0., math.pi / 2., math.pi, 3. * math.pi / 2.):
        if on_arc(angle):
            gap = min(gap, point_gap(cx + radius * math.cos(angle), cy + radius * math.sin(angle)))
    for x, y in corners:
        if on_arc(math.atan2(y - cy, x - cx)):
            gap = min(gap, abs(math.hypot(x - cx, y - cy) - radius))
    return gap


def shifted_text_clearances(rows, shifted_ids):
    """Check native text runs of a SHIFT target and symbols following that dimension."""
    hits = []
    for target, item in rows.items():
        parent = item.get("parent_dimension")
        if target not in shifted_ids and not (parent in shifted_ids and item.get("attachment_method") == "associative_origin"):
            continue
        for owner, other in rows.items():
            if not other.get("is_dimension") or owner in (target, parent):
                continue
            for index, line in enumerate(other["lines"]):
                line_pen = DIMENSION_PENS_MM.get(line["type"])
                if line_pen is None:
                    continue
                if line["start"] == line["end"] and "radius" not in line:
                    continue
                for component in item["text_components"]:
                    center_gap = _curve_box_gap(_local_curve(line, component), component["box"])
                    ink_gap = center_gap - (line_pen + TEXT_PEN_MM) / 2.0
                    if ink_gap + 1e-8 < PAPER_PIXEL_MM:
                        hits.append({"text_owner":target, "line_owner":owner, "line_index":index,
                                     "line_type":line["type"], "text":component["text"],
                                     "dimension_pen_mm":line_pen, "text_pen_mm":TEXT_PEN_MM,"pen_source":PEN_SOURCE,
                                     "centerline_gap_mm":round(center_gap, 5), "ink_gap_mm":round(ink_gap, 5),
                                     "required_white_gap_mm":PAPER_PIXEL_MM})
    return hits


def crossings(rows, changed_id=None):
    """Given a single sheet's id→{text_bbox_mm,lines} records, return interior crossings."""
    hits = []
    for owner, record in rows.items():
        for index, line in enumerate(record["lines"]):
            for target, other in rows.items():
                size = other.get("stacked_radial_parent")
                if owner == target or (changed_id is not None and changed_id not in (owner, target, size)):
                    continue
                box = other.get("text_bbox_mm")
                if box is None:
                    continue
                length = (
                    arc_interior_length(line, box)
                    if "radius" in line
                    else interior_length(line["start"], line["end"], box)
                )
                region = "text"
                if other.get("radial") and line["type"] in (
                        "Leader","NarrowLeader","Stub","Extension","SecondaryExtension",
                        "DimensionArc","SectionArrow","CuttingPlane"):
                    margin = -RADIAL_PARALLEL_CLEARANCE_MM
                    distance = (arc_interior_length(line,box,margin) if "radius" in line else
                                interior_length(line["start"],line["end"],box,margin))
                    if distance > length:
                        length,region = distance,"radial_text_clearance"
                triangle = other.get("datum_triangle_bbox_mm")
                if record.get("radial") and triangle and line["type"] in ("Leader","Stub"):
                    distance = interior_length(line["start"],line["end"],triangle,0.)
                    if distance > length:
                        length,region = distance,"datum_triangle"
                for frame in other.get("frames", []):
                    distance = frame_crossing_length(line, frame)
                    if distance > length:
                        length, region = distance, "basic_dimension_frame"
                if size and owner!=size and size in rows:
                    landing = next((s for s in rows[size]["lines"] if s["type"]=="Stub"),None)
                    if landing is not None:
                        x0,x1 = sorted((landing["start"][0],landing["end"][0]))
                        pad = RADIAL_PARALLEL_CLEARANCE_MM + INTERIOR_MARGIN_MM
                        gap = dict(xmin=max(x0,box["xmin"]),xmax=min(x1,box["xmax"]),
                                   ymin=box["ymax"]-pad,ymax=landing["start"][1]+pad)
                        distance = (arc_interior_length(line,gap) if "radius" in line else
                                    interior_length(line["start"],line["end"],gap))
                        if distance > length:
                            length,region = distance,"radial_frame_gap"
                if length <= MINIMUM_CROSSING_MM or _parent_contact(record, target, line, box, length):
                    continue
                hits.append(
                    {
                        "line_owner": owner,
                        "line_index": index,
                        "line_type": line["type"],
                        "text_owner": target,
                        "region": region,
                        "length_inside_mm": round(length, 3),
                    }
                )
    return hits


def _stroke_paths(line):
    if "radius" not in line:
        return [(line["start"],line["end"])]
    r = line["radius"]
    if r <= .05:
        return []
    a = line["start_angle_rad"]
    raw = line["end_angle_rad"]-a
    sweep = 2.*math.pi if abs(raw)>=2.*math.pi-1.e-8 else raw%(2.*math.pi)
    # Sagitta below .02 paper-mm, comfortably below a 300 DPI pixel.
    n = max(1,int(math.ceil(sweep/(2.*math.acos(max(-1.,1.-.02/r))))))
    x,y = line["center"]
    points = [(x+r*math.cos(a+sweep*i/n),y+r*math.sin(a+sweep*i/n)) for i in range(n+1)]
    return list(zip(points,points[1:]))


def _stroke_role(line, row):
    kind = line["type"]
    if kind in ("Extension","SecondaryExtension"):
        return "extension"
    carrier = row.get("linear")
    if kind=="Leader" and carrier:
        axis = 1-carrier["axis"]
        if max(abs(line[p][axis]-carrier["tier_mm"]) for p in ("start","end")) < .1:
            return "dimension"
    return "leader"


def _attachment_station_contact(annotation, target, line, parent_role, start, end):
    """Allow the verified tip to meet its own dimension or extension."""
    station = annotation.get("frame_station") or {}
    mode = station.get("mode", annotation.get("datum_mode"))
    tip = station.get("tip_mm", annotation.get("datum_tip"))
    if (mode not in ("DIM_LINE_ALIGNED","EXT_LINE_OFFSET") or tip is None or
            annotation.get("parent_dimension")!=target or line["type"]!="Leader" or
            parent_role not in ("extension","dimension")):
        return False
    if mode == "EXT_LINE_OFFSET" and parent_role != "extension":
        return False
    if not any(math.hypot(p[0]-tip[0],p[1]-tip[1])<=.08 for p in (line["start"],line["end"])):
        return False
    dx,dy = end[0]-start[0],end[1]-start[1]
    n = math.hypot(dx,dy)
    if n <= .05:
        return False
    x,y = tip[0]-start[0],tip[1]-start[1]
    return abs(x*dy-y*dx)/n<=.08 and -.08 <= (x*dx+y*dy)/n <= n+.08


def _shared_angular_station(arc, row, other):
    if arc["type"] != "DimensionArc" or other["type"] not in ("Extension","SecondaryExtension"):
        return False
    from layout_and_scale import segment_contact
    from nx_geom_map import point_on_segment
    for own in row["lines"]:
        if own["type"] not in ("Extension","SecondaryExtension"):
            continue
        if segment_contact(own["start"],own["end"],other["start"],other["end"])!="overlap":
            continue
        if any(point_on_segment(p,own["start"],own["end"]) and
               point_on_segment(p,other["start"],other["end"]) for p in (arc["start"],arc["end"])):
            return True
    return False


def parallel_radial_contact(a,b,c,d):
    """Detect ink merging along a radial stroke and a nearby parallel line."""
    ux,uy = b[0]-a[0],b[1]-a[1]
    size = math.hypot(ux,uy)
    if size <= .5:
        return False
    ux,uy = ux/size,uy/size
    x,y = c[0]-a[0],c[1]-a[1]
    q,r = d[0]-a[0],d[1]-a[1]
    first,last = sorted(((x*ux+y*uy,-x*uy+y*ux),(q*ux+r*uy,-q*uy+r*ux)))
    span = last[0]-first[0]
    if span <= .5 or abs(last[1]-first[1]) > .18*span:
        return False
    lo,hi = max(0.,first[0]),min(size,last[0])
    if hi-lo <= .5:
        return False
    slope = (last[1]-first[1])/span
    offset = first[1]+slope*(lo-first[0])
    if abs(slope) < 1.e-8:
        return abs(offset) < RADIAL_PARALLEL_CLEARANCE_MM
    limits = sorted((lo+(-RADIAL_PARALLEL_CLEARANCE_MM-offset)/slope,
                     lo+(RADIAL_PARALLEL_CLEARANCE_MM-offset)/slope))
    return min(hi,limits[1])-max(lo,limits[0]) > .5


def line_conflicts(rows, changed_id=None):
    """Flag crossed drafting strokes using their finite, actually rendered geometry."""
    from itertools import combinations
    from layout_and_scale import segment_contact, _shared_linear_support

    types = {"Extension","SecondaryExtension","Leader","NarrowLeader","Stub","DimensionArc",
             "SectionArrow","CuttingPlane"}
    inks = {key:[(i,line,_stroke_role(line,row),_stroke_paths(line)) for i,line in enumerate(row["lines"])
                 if line["type"] in types and ("radius" in line or math.hypot(
                     line["end"][0]-line["start"][0],line["end"][1]-line["start"][1])>.05)]
            for key,row in rows.items()}
    for left,right in combinations(rows,2):
        if changed_id is not None and changed_id not in (left,right):
            continue
        la,rb = rows[left],rows[right]
        same_view = la.get("view_id") is not None and la.get("view_id")==rb.get("view_id")
        for i,line,role,segments in inks[left]:
            for j,other,other_role,paths in inks[right]:
                radial = la.get("radial") and line["type"] in ("Leader","Stub")
                other_radial = rb.get("radial") and other["type"] in ("Leader","Stub")
                bad = None
                for a,b in segments:
                    for c,d in paths:
                        relation = segment_contact(a,b,c,d)
                        if relation is None:
                            if ((radial and parallel_radial_contact(a,b,c,d))
                                    or (other_radial and parallel_radial_contact(c,d,a,b))):
                                bad = "parallel_ink_clearance"
                                break
                            continue
                        if same_view and role in ("extension","dimension") and other_role in ("extension","dimension"):
                            if _shared_linear_support(role,a,b,other_role,c,d,relation):
                                continue
                        if relation=="endpoint" and (la.get("parent_dimension")==right or rb.get("parent_dimension")==left):
                            continue
                        if relation in ("endpoint","junction") and (
                                _attachment_station_contact(la,right,line,other_role,c,d) or
                                _attachment_station_contact(rb,left,other,role,a,b)):
                            continue
                        if same_view and relation in ("endpoint","junction") and (
                                _shared_angular_station(line,la,other) or _shared_angular_station(other,rb,line)):
                            continue
                        bad = relation
                        break
                    if bad:
                        break
                if bad:
                    yield {"line_owner":left,"line_index":i,"line_type":line["type"],
                           "text_owner":right,"other_line_index":j,"other_line_type":other["type"],
                           "region":"linework","relationship":bad,"length_inside_mm":1.}
