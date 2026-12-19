"""Detect native leaders and angular arcs that enter their own displayed text."""

import math

from nx_compat import editing, require, updated
from nx_line_audit import MINIMUM_CROSSING_MM, frame_crossing_length, native_arrows, native_lines


DIMENSION_TYPES = ("DiameterDimension", "HoleDimension", "CylindricalDimension", "RadiusDimension",
                   "MinorAngularDimension", "MajorAngularDimension")
LINEAR_TYPES = ("HorizontalDimension", "VerticalDimension")


def text_components(part, obj):
    data = part.Annotations.CreateComponentData(obj)
    components = []
    try:
        components = data.GetTextComponents()
        result = []
        for component in components:
            text = list(component.GetText())
            length, height = component.Length, component.Height
            if not any(text) or not (math.isfinite(length) and math.isfinite(height) and length > .001 and height > .001):
                continue
            origin = component.AdjustedOrigin
            top = component.GetDistanceToTop()
            result.append(
                {
                    "text": text,
                    "origin": [origin.X, origin.Y],
                    "angle": component.GetAngle(),
                    "box": {
                        "xmin": 0.0,
                        "xmax": length,
                        "ymin": top - height,
                        "ymax": top,
                    },
                }
            )
        return result
    finally:
        for resource in list(components) + [data]:
            if hasattr(resource, "Dispose"):
                resource.Dispose()


def component_crossings(components, lines, allowed_types):
    found = []
    for i, text in enumerate(components):
        for j, line in enumerate(lines):
            if line["type"] not in allowed_types:
                continue
            length = frame_crossing_length(line, text)
            if length > MINIMUM_CROSSING_MM:
                found.append(
                    {
                        "text_index": i,
                        "text": text["text"],
                        "line_index": j,
                        "line_type": line["type"],
                        "length_inside_mm": round(length, 3),
                    }
                )
    return found


def _basic_frames(lines, components):
    """Recover a TED's rotated frame from its four plotted tolerance edges."""
    edges = [line for line in lines if line["type"] == "Tolerance"]
    frames = []
    for i in range(len(edges) - 3):
        ring = edges[i : i + 4]
        near = lambda a, b: math.hypot(a[0] - b[0], a[1] - b[1]) < 0.001
        if not all(near(ring[j]["end"], ring[(j + 1) % 4]["start"]) for j in range(4)):
            continue
        a, b, c, d = [line["start"] for line in ring]
        dx, dy = b[0] - a[0], b[1] - a[1]
        w = math.hypot(dx, dy)
        if w < 0.001:
            continue
        ux, uy = dx / w, dy / w
        vx, vy = d[0] - a[0], d[1] - a[1]
        h = -uy * vx + ux * vy
        if abs(ux * vx + uy * vy) > 0.001 or abs(h) < 0.001 or not near(c, [b[0] + vx, b[1] + vy]):
            continue
        frames.append(
            {
                "text": [s for comp in components for s in comp["text"]],
                "origin": a,
                "angle": math.atan2(dy, dx),
                "box": {"xmin": 0.0, "xmax": w, "ymin": min(0.0, h), "ymax": max(0.0, h)},
            }
        )
    return frames


def native_basic_frames(part, obj, lines=None):
    import NXOpen.Annotations as ann

    kind = type(obj).__name__
    if (
        kind == "DraftingFcf"
        or not isinstance(obj, ann.Dimension)
        or obj.ToleranceType != ann.ToleranceType.Basic
    ):
        return []
    return _basic_frames(native_lines(part, obj) if lines is None else lines, text_components(part, obj))


def _text_projection(areas, direction):
    points = []
    for area in areas:
        x,y = area["origin"]
        c,s = math.cos(area["angle"]),math.sin(area["angle"])
        box = area["box"]
        for u in (box["xmin"],box["xmax"]):
            for v in (box["ymin"],box["ymax"]):
                points.append((x+c*u-s*v)*direction[0]+(y+s*u+c*v)*direction[1])
    return min(points),max(points)


def dimension_presentation(part, obj):
    """Audit the printed shape independently of the style used at creation."""
    lines = native_lines(part,obj)
    components = text_components(part,obj)
    require(components,"Dimension must have native text")
    areas = components+native_basic_frames(part,obj,lines)
    elbows = [l for l in lines if l["type"] in ("Stub","NarrowLeader","Jog")
              and math.hypot(l["end"][0]-l["start"][0],l["end"][1]-l["start"][1])>.08]
    if "Angular" in type(obj).__name__:
        arcs = [l for l in lines if l["type"]=="DimensionArc"]
        require(arcs,"Angular dimension is missing a plotted arc")
        arc = max(arcs,key=lambda a:(a["end_angle_rad"]-a["start_angle_rad"])%(2.*math.pi))
        span = math.radians(abs(float(obj.ComputedSize)))*arc["radius"]
        axis = math.cos(components[0]["angle"]),math.sin(components[0]["angle"])
        lo,hi = _text_projection(areas,axis)
        prefs = obj.GetLineAndArrowPreferences()
        try:
            required = hi-lo+2.*float(prefs.ArrowheadLength)+4.
        finally:
            if hasattr(prefs,"Dispose"):
                prefs.Dispose()
        require(not elbows or span+.05 < required,
                "Angular label has a narrow leader although it fits on its native arc")
        if not elbows and len(arcs)==1:
            sweep = (arc["end_angle_rad"]-arc["start_angle_rad"])%(2.*math.pi)
            tangent = arc["start_angle_rad"]+sweep/2.+math.pi/2.
            require(abs(math.sin(tangent-components[0]["angle"]))<.025,
                    "Angular label is not tangent to the middle of its arc")
        return {"type":"angular", "paper_arc_span_mm":span, "required_text_span_mm":required,
                "narrow_leader":bool(elbows)}
    arrows = native_arrows(part,obj)
    stems = [l for l in lines if l["type"]=="Leader"]
    require(len(arrows)==1 and len(stems)==1 and len(elbows)==1 and elbows[0]["type"]=="Stub",
            "Radial dimension needs one native arrow, one stem and one horizontal landing")
    landing = elbows[0]
    a,b = landing["start"],landing["end"]
    x0,x1 = sorted((a[0],b[0]))
    lo,hi = _text_projection(areas,(1.,0.))
    bottom,_ = _text_projection(areas,(0.,1.))
    ends = [stems[0]["start"],stems[0]["end"]]
    tip = arrows[0]
    ends.sort(key=lambda p:math.hypot(p[0]-tip[0],p[1]-tip[1]))
    require(math.hypot(ends[0][0]-tip[0],ends[0][1]-tip[1])<.08
            and min(math.hypot(ends[1][0]-p[0],ends[1][1]-p[1]) for p in (a,b))<.08,
            "Radial arrow and horizontal landing do not form one native size line")
    require(abs(a[1]-b[1])<.05 and all(abs(t["angle"]%(2.*math.pi))<.02
            or abs(t["angle"]%(2.*math.pi)-2.*math.pi)<.02 for t in components)
            and lo >= x0-.15 and hi <= x1+.15 and -.08 <= bottom-a[1] <= 4.5,
            "Radial lettering must be horizontal directly above the connected landing")
    return {"type":"radial", "arrow_mm":list(tip), "landing_start_mm":a, "landing_end_mm":b,
            "paper_text_span_mm":hi-lo, "text_to_landing_mm":bottom-a[1]}


def self_text_hits(part, obj):
    import NXOpen.Annotations as ann

    kind = type(obj).__name__
    if kind in LINEAR_TYPES:
        if obj.ToleranceType not in (ann.ToleranceType.BilateralOneLine, ann.ToleranceType.BilateralTwoLines):
            return []
        # A dimension's own extension may pass through the whitespace
        # separating its value and tolerance. Test each actual text run.
        return component_crossings(text_components(part, obj), native_lines(part, obj),
                                   ("Extension", "SecondaryExtension"))
    if kind not in DIMENSION_TYPES and kind != "DraftingFcf":
        return []
    # The frame border and underline intentionally touch their own text box.
    # Check only the entering leader or the native angle arc, in the component's local basis.
    lines = native_lines(part, obj)
    components = text_components(part, obj)
    kinds = (
        ("DimensionArc", "Extension", "SecondaryExtension", "Leader", "NarrowLeader")
        if "Angular" in kind
        else ("Extension", "SecondaryExtension", "Leader", "NarrowLeader")
        if kind == "CylindricalDimension"
        else ("Leader", "NarrowLeader")
    )
    frames = (
        _basic_frames(lines, components)
        if kind in DIMENSION_TYPES and obj.ToleranceType == ann.ToleranceType.Basic
        else []
    )
    if frames:
        # The value can sit above an extension line while that line still cuts
        # the box and enters the number's baseline. The native frame is measurable.
        framed = component_crossings(frames, lines, kinds)
        for hit in framed:
            hit["region"] = "basic_dimension_frame"
        if framed:
            return framed
    return component_crossings(components, lines, kinds)


def _replace_frame_leader(part, obj, side, extend_stub=False):
    import NXOpen
    import NXOpen.Annotations as ann

    with editing(part.Annotations.CreateDraftingFeatureControlFrameBuilder(obj)) as builder:
        leaders = builder.Leader.Leaders
        if leaders.Length != 1:
            raise ValueError("Cannot reorient a frame without exactly one native leader")
        old = leaders.FindItem(0)
        target, view, point = old.Leader.GetValue()
        if target is None:
            raise ValueError("Cannot reorient a leader without its source")
        arrow, stub = old.Arrowhead, old.StubSize
        new = part.Annotations.CreateLeaderData()
        new.Arrowhead = arrow
        new.TerminatorType = ann.LeaderData.LeaderType.Plain if extend_stub else old.TerminatorType
        new.StubSize = max(stub, 5.0) if extend_stub else stub
        new.Leader.SetValue(target, view, point)
        new.StubSide = getattr(ann.LeaderSide, side)
        # Clear() without the argument leaves the detached LeaderData and its
        # selection list alive. NX rejects unloading a part with that back-reference.
        leaders.Clear(NXOpen.ObjectList.DeleteOption.Delete)
        leaders.Append(new)
        builder.Commit()


def _change_dimension(part, obj, kind, choice, offset=None):
    import NXOpen
    import NXOpen.Annotations as ann

    factory = (
        part.Dimensions.CreateAngularDimensionBuilder
        if "Angular" in kind
        else part.Dimensions.CreateChamferDimensionBuilder
        if "Chamfer" in kind
        else part.Dimensions.CreateHoleCalloutDimensionBuilder
        if kind == "HoleCalloutDimension"
        else part.Dimensions.CreateLinearDimensionBuilder
        if kind == "CylindricalDimension" or kind in LINEAR_TYPES
        else part.Dimensions.CreateRadialDimensionBuilder
    )
    with editing(factory(obj)) as builder:
        style = builder.Style.DimensionStyle
        if choice == "between_extension_lines":
            # NX keeps the value, fit or tolerance between the extensions
            # with its native lettering clearance from the dimension line.
            style.NarrowDisplayType = ann.NarrowDisplayOption.NoLeader
            style.NarrowTextOffset = 0.
            builder.Commit()
            return
        if choice == "horizontal_after_stub":
            style.Orientation = ann.TextOrientation.Horizontal
            style.TextPosition = ann.TextPosition.AfterStub
        elif choice == "over_dimension_line":
            style.Orientation = ann.TextOrientation.OverDimensionLine
        else:
            style.Orientation = ann.TextOrientation.Aligned
        builder.Style.LetteringStyle.DimLineSpaceFactor = 0.85
        if offset:
            point = obj.AnnotationOrigin
            style.TextCentered = False
            style.TextArrowPlacement = ann.TextPlacement.ManualArrowsIn
            builder.Origin.OriginPoint = NXOpen.Point3d(point.X + offset[0], point.Y + offset[1], point.Z)
        builder.Commit()


def _text_bounds(part, obj):
    from layout_and_scale import Rect2D

    comp = text_components(part, obj)
    areas = comp + _basic_frames(native_lines(part, obj), comp)
    points = []
    for area in areas:
        ox, oy = area["origin"]
        cs, sn = math.cos(area["angle"]), math.sin(area["angle"])
        box = area["box"]
        for x in (box["xmin"], box["xmax"]):
            for y in (box["ymin"], box["ymax"]):
                points.append((ox + cs * x - sn * y, oy + sn * x + cs * y))
    return Rect2D(
        min(p[0] for p in points),
        min(p[1] for p in points),
        max(p[0] for p in points),
        max(p[1] for p in points),
    )


def repair_self_text(part, obj, allow_offset=True, view_bbox=None):
    """Try real NX style changes. Keep a change only when the component text measures clear."""
    import NXOpen

    before = self_text_hits(part, obj)
    if not before:
        return None
    kind = type(obj).__name__
    choices = (
        ("Left", "Right")
        if kind == "DraftingFcf"
        else ("between_extension_lines", "horizontal_after_stub")
        if kind == "CylindricalDimension" or kind in LINEAR_TYPES
        else ("horizontal_after_stub", "over_dimension_line", "aligned")
        if "Angular" in kind
        else ("over_dimension_line", "aligned", "horizontal_after_stub")
    )
    trials = [(choice, None) for choice in choices]
    if "Angular" in kind and allow_offset:
        # At a narrow angle the native arc can run across a horizontal label.
        # Moving the native text site outside the sector gives NX room for a leader.
        height = max(t["box"]["ymax"] - t["box"]["ymin"] for t in text_components(part, obj))
        relative = obj.AnnotationOrigin
        arcs = [l for l in native_lines(part, obj) if l["type"] == "DimensionArc"]
        center = arcs[0]["center"] if arcs else (relative.X, relative.Y)
        outward = (relative.X - center[0], relative.Y - center[1])
        directions = (
            (1.0, 0.0),
            (-1.0, 0.0),
            (0.0, 1.0),
            (0.0, -1.0),
            (1.0, 1.0),
            (1.0, -1.0),
            (-1.0, 1.0),
            (-1.0, -1.0),
        )
        directions = sorted(
            directions, key=lambda d: -(d[0] * outward[0] + d[1] * outward[1]) / math.hypot(*d)
        )
        for distance in (2 * height, 4 * height, 8 * height, 12 * height):
            for dx, dy in directions:
                trials.append(("horizontal_after_stub", (dx * distance, dy * distance)))
    elif kind == "DraftingFcf":
        trials.extend((side, True) for side in choices)
    session = NXOpen.Session.GetSession()
    errors = []
    for choice, offset in trials:
        mark = session.SetUndoMark(NXOpen.Session.MarkVisibility.Invisible, "Verify native text clearance")
        keep = False
        try:
            if kind == "DraftingFcf":
                _replace_frame_leader(part, obj, choice, bool(offset))
            else:
                _change_dimension(part, obj, kind, choice, offset)
            updated("Read adjusted annotation geometry")
            clear_of_view = (
                not offset
                or kind == "DraftingFcf"
                or view_bbox is None
                or not _text_bounds(part, obj).inflated(1.0).intersects(view_bbox)
            )
            if clear_of_view and not self_text_hits(part, obj):
                keep = True
                return {
                    "style": choice,
                    "offset_mm": None if kind == "DraftingFcf" else offset,
                    "extended_stub": bool(offset) if kind == "DraftingFcf" else False,
                    "before": before,
                    "remaining": [],
                }
        except Exception as exc:
            errors.append(str(exc))
        finally:
            if not keep:
                session.UndoToMark(mark, None)
            session.DeleteUndoMark(mark, None)
    return {"style": None, "before": before, "remaining": self_text_hits(part, obj), "errors": errors}
