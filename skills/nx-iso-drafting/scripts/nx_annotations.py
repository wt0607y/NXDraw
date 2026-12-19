# -*- coding: utf-8 -*-
"""Create and audit model-associated NX drafting annotations using native builders."""
import itertools
import math
import re
from collections import Counter

from drafting_rules import datum_attach, datum_dimension_candidates, datum_geometry, frame_attachment
from layout_and_scale import FIRST_DIMENSION_OFFSET_MM
from nx_compat import (EPS, VerificationError, editing, fit_enum, fit_parts, item_id,
                       limits_at_measurement, native_commit, near, require, tag_item, updated)
from nx_geom_map import (ViewGeometry, choose_one, collapse_pairs, coordinates, distinct_circles, face_match,
                         faces_and_edges, norm, parallel_pairs, parents, persistent, point_on_segment, representative)
from nx_hole_callouts import check_target, configure_callout, package_values, source_package, supplementary_text


def _nx():
    import NXOpen
    import NXOpen.Annotations
    import NXOpen.UF
    return NXOpen, NXOpen.Annotations, NXOpen.UF.UFSession.GetUFSession()


def _records(plan):
    for kind, field, key in (("dimension", "dimensions", "dim_id"), ("datum", "datums", "datum_label"),
                             ("fcf", "gdt_frames", "gdt_id"), ("finish", "surface_finish", "sf_id"),
                             ("note", "local_notes", "note_id")):
        for item in plan.get(field, []):
            ident = item.get(key)
            if kind == "datum":
                ident = "DATUM_" + ident
            if kind == "finish" and not ident:
                ident = "SF_" + item["feat_id"]
            if kind == "note" and not ident:
                ident = "NOTE_" + item["feat_id"]
            yield kind, ident, item


def _target_dimension(item, dimensions):
    _, candidates = frame_attachment(dict(item,attach_target="DIMENSION_LINE"), {}, dimensions, None)
    return choose_one(candidates, "dimension-line target")["dim_id"]


def _frame_targets(plan, features):
    views = {v["view_id"]:v["type"] for v in plan["views"]}
    targets = {}
    for item in plan["gdt_frames"]:
        mode, matches = frame_attachment(item, features[item["feat_id"]], plan["dimensions"],
                                         views[item["view_id"]])
        if mode != "SURFACE_OR_EDGE":
            dim = choose_one(matches, "compatible control-frame dimension")
            targets[item["gdt_id"]] = mode, dim["dim_id"]
    return targets


def _scale(uf, view):
    # A sheet-space displacement for each unit model axis is a row of the
    # orthographic projection. The squared norm of its first row is scale².
    basis = [(1.,0.,0.), (0.,1.,0.), (0.,0.,1.)]
    origin = uf.View.MapModelToDrawing(view.Tag, [0.,0.,0.])
    scale = math.sqrt(sum((uf.View.MapModelToDrawing(view.Tag, list(axis))[0]-origin[0])**2 for axis in basis))
    require(scale > 0, "NX view has zero scale")
    return scale


def _features(context):
    mapped = {f["feat_id"]:dict(f) for f in context["features"]}
    all_sources = [s for f in context["features"] for s in f.get("source_faces",[])]
    for f in mapped.values():
        if f.get("type") == "OverallEnvelope" and not f.get("source_faces"):
            # The extractor defines this feature as the envelope of the whole
            # selected model. Its support can be any face of that model.
            f["source_faces"] = all_sources
    return mapped


def _snap(curve, view, center=False):
    nx, _, _ = _nx()
    p = curve["model"] if center else curve["pick"]
    return (nx.InferSnapType.SnapType.Center if center else getattr(nx.InferSnapType.SnapType,curve.get("snap","Exist")),
            curve["obj"], view, nx.Point3d(*p), nx.NXObject.Null, nx.View.Null, nx.Point3d(0.,0.,0.))


def _radial_members(curves, feature, item):
    candidates = distinct_circles(curves)
    if item["dim_type"] == "OverallEnvelope":
        candidates = [c for c in candidates if abs(2*c["radius"] - item["nominal"]) <= EPS]
    elif item["dim_type"] in ("Diameter", "Radius", "Thread") and feature.get("diameter_mm") is not None:
        candidates = [c for c in candidates if abs(2*c["radius"]-feature["diameter_mm"]) <= EPS]
    return candidates


def _centerline(part, view, circles, ident):
    nx, ann, _ = _nx()
    require(len(circles) >= 3, "PCD requires at least three distinct hole centers")
    col = part.Annotations.Centerlines
    tags = {c["obj"].Tag for c in circles}
    for line in col:
        if not isinstance(line,ann.BoltCircleCenterline):
            continue
        with editing(col.CreateBoltCircleCenterlineBuilder(line)) as b:
            actual = {o.Tag for o in b.Locations.GetArray()}
            if tags <= actual and b.FullCircle:
                return line
    with editing(col.CreateBoltCircleCenterlineBuilder(ann.BoltCircleCenterline.Null)) as b:
        b.Type = ann.CircleCenterlineBuilder.Types.Through3Points
        b.FullCircle = True
        for c in circles:
            require(b.Locations.Add(*_snap(c, view, True)), "NX rejected a PCD hole center")
        line = native_commit(b)
    tag_item(line, ident)
    return line


def _ray(part, view, start_curve, end_curve, ident):
    nx, ann, _ = _nx()
    with editing(part.Annotations.Centerlines.CreateCenterline2dBuilder(ann.Centerline2d.Null)) as b:
        b.Type = ann.Centerline2dBuilder.Types.ByPoints
        b.Point1.SetValue(*_snap(start_curve, view, True))
        b.Point2.SetValue(*_snap(end_curve, view, True))
        line = native_commit(b)
    tag_item(line, ident)
    return line


def _angle_operands(part, geo, item, curves, extra, feature, ident, origin_feature, label_xy, occupied_arcs):
    nx, _, uf = _nx()
    circles = distinct_circles(curves)
    if not circles:
        lines = [c for c in curves if c["type"] == "line"]
        targets = [c for c in extra if c["type"] == "line"] if extra is not None else lines
        choices = []
        for i,a in enumerate(lines):
            for b in (targets if extra is not None else lines[i+1:]):
                if a["obj"].Tag == b["obj"].Tag:
                    continue
                u = [a["end"][j]-a["start"][j] for j in (0,1)]
                v = [b["end"][j]-b["start"][j] for j in (0,1)]
                angle = math.degrees(math.atan2(abs(u[0]*v[1]-u[1]*v[0]),sum(x*y for x,y in zip(u,v))))
                if abs(angle-item["nominal"]) <= EPS or abs(180-angle-item["nominal"]) <= EPS:
                    choices.append([(a["obj"],a["pick"]),(b["obj"],b["pick"])])
        return choose_one(choices,"angular edge pair"),label_xy
    require(len(circles) == feature.get("count"), "Hole pattern lacks visible, uniquely identified members")
    # The pattern centroid is never used as a free NX point. Each ray starts
    # at a native part-axis projection (a co-centred circular model edge).
    center = tuple(sum(c["center"][i] for c in circles)/len(circles) for i in (0,1))
    source = geo.candidates(origin_feature,{}) if origin_feature is not None else geo.curves
    axes = distinct_circles([c for c in source if c["type"] == "arc" and norm(c["center"],center) <= EPS])
    if origin_feature is None and len(circles) >= 3 and len(axes) != 1:
        pcd = _centerline(part,geo.view,circles,ident+"_ORIGIN")
        origin = {"obj":pcd,"model":tuple(sum(c["model"][j] for c in circles)/len(circles) for j in (0,1,2))}
    else:
        origin = choose_one(axes, "model-associated pattern origin")
    others = distinct_circles(extra) if extra is not None else circles
    choices = []
    for a,b in itertools.product(circles, others):
        if (a is b or norm(a["center"],b["center"]) < EPS or
                min(norm(a["center"],center),norm(b["center"],center)) < EPS):
            continue
        v = [a["center"][i]-center[i] for i in (0,1)]
        w = [b["center"][i]-center[i] for i in (0,1)]
        angle = math.degrees(math.atan2(abs(v[0]*w[1]-v[1]*w[0]),sum(x*y for x,y in zip(v,w))))
        if abs(angle-item["nominal"]) <= EPS:
            choices.append((a,b))
    require(choices, "No geometrically associated angular pair has the planned angle")
    # Members explicitly share this repeated pattern and the resulting unsigned angle.
    def directions(pair):
        return [[(c["center"][i]-center[i])/norm(c["center"],center) for i in (0,1)] for c in pair]

    if item["nominal"] < 180.-EPS:
        desired = [label_xy[i]-center[i] for i in (0,1)]
        arcs = [a for a in occupied_arcs if norm(a["center"],center)<.1]
        def occupied(ray):
            phi = math.atan2(ray[1],ray[0])
            return sum(.001 < (phi-a["start_angle_rad"])%(2.*math.pi) <
                       (a["end_angle_rad"]-a["start_angle_rad"])%(2.*math.pi)-.001 for a in arcs)
        def projection(pair):
            u,v = directions(pair)
            mid = (u[0]+v[0],u[1]+v[1])
            return occupied(u)+occupied(v)+occupied(mid),-sum(x*y for x,y in zip(mid,desired))
        choices.sort(key=projection)
        u,v = directions(choices[0])
        mid = (u[0]+v[0],u[1]+v[1])
        length = norm(label_xy,center)/math.hypot(*mid)
        label_xy = tuple(center[i]+mid[i]*length for i in (0,1))
    a,b = choices[0]
    if abs(item["nominal"]-180.) <= EPS:
        # NX treats two collinear 2D centerlines as an undirected 0° pair.
        # Smart points attached to real occurrence edges and directed model
        # lines retain which side of the vertex each bore occupies.
        edges = [choose_one(c["edges"], "model edge for directed angular ray") for c in (origin,a,b)]
        points = [part.Points.CreatePoint(edge,nx.SmartObject.UpdateOption.WithinModeling) for edge in edges]
        result = []
        for index,(point,curve) in enumerate(zip(points[1:],(a,b))):
            line = part.Curves.CreateLine(points[0],point)
            # Hidden smart lines leave the dimension retained even though
            # ComputedSize still reports 180. Make only the two rays visible
            # in the intended drawing view and style them as construction axes.
            line.SetVisibility(nx.SmartObject.VisibilityOption.Visible)
            line.LineFont = nx.DisplayableObject.ObjectFont.Centerline
            line.LineWidth = nx.DisplayableObject.ObjectWidth.Thin
            geo.view.DependentDisplay.MoveToView([line])
            tag_item(line,ident+"_R"+str(index+1))
            result.append((line,curve["model"]))
        return result,label_xy
    la = _ray(part,geo.view,origin,a,ident+"_R1")
    lb = _ray(part,geo.view,origin,b,ident+"_R2")
    return [(la,a["model"]), (lb,b["model"])],label_xy


def _radial_candidate(geo, item, feature, curves, placement=None):
    dtype = item["dim_type"]
    section_size = dtype == "Diameter" and type(geo.view).__name__ == "SectionView"
    if dtype in ("Diameter","Thread","Radius","OverallEnvelope") and not section_size:
        candidates = _radial_members(curves,feature,item)
        if candidates:
            if len(candidates)>1 and feature.get("count")==len(candidates)==item.get("count_prefix"):
                return min(candidates,key=lambda c:norm(c["center"],placement)) if placement else candidates[0]
            if len(candidates) > 1 and len(feature.get("source_faces",[])) == 1:
                share_center = all(norm(c["center"],candidates[0]["center"])<=EPS for c in candidates)
                if share_center:
                    candidates = [representative(candidates,feature,item)]
            return choose_one(candidates, dtype)
    return None


def _linear_operands(geo, item, feature, extra, curves, scale):
    dtype = item["dim_type"]
    if dtype in ("CoordX", "CoordY"):
        index = 0 if dtype == "CoordX" else 1
        other = 1 - index
        members = distinct_circles(curves)
        alternatives = (distinct_circles(extra) + [c for c in extra if c["type"] == "line"
                        and abs(c["start"][index]-c["end"][index]) <= EPS]) if extra is not None else members
        pairs = [(a,b) for i,a in enumerate(members) for b in (alternatives if extra is not None else members[i+1:])
                 if abs(abs(a["center"][index]-b["center"][index])/scale-item["nominal"]) <= EPS]
        if len(pairs) > 1 and len(members) == (feature.get("count") or 1):
            # Equivalent rows of a rectangular pattern can choose the side
            # with the shortest extension; two unequal pitches stay ambiguous.
            extents = {tuple(sorted((round(a["center"][index],4),round(b["center"][index],4)))) for a,b in pairs}
            same_ordinate = [p for p in pairs if abs(p[0]["center"][other]-p[1]["center"][other])<=EPS]
            if len(extents) == 1 and extra is None and same_ordinate:
                positive = (item.get("quadrant_hint") or "Top") in ("Top", "Right")
                pairs = [min(same_ordinate,key=lambda p:(-1 if positive else 1)*p[0]["center"][other])]
            elif len(extents) == 1 and extra is not None and all(b["type"] == "line" for _,b in pairs):
                # Several visible edges of the requested planar face can
                # project to the same dimension station. Pick its segment
                # closest to the selected pattern row, within that source.
                positive = (item.get("quadrant_hint") or "Top") in ("Top", "Right")
                def rank(pair):
                    a,b = pair
                    value = a["center"][other]
                    lo,hi = sorted((b["start"][other],b["end"][other]))
                    return ((-1 if positive else 1)*value,max(lo-value,value-hi,0.),-(hi-lo))
                pairs = [min(pairs,key=rank)]
    elif dtype == "Depth" and feature.get("axis") is not None:
        good = []
        for c in curves:
            if c["type"] != "line":
                continue
            delta = [c["model_end"][i]-c["model_start"][i] for i in (0,1,2)]
            if abs(abs(sum(a*b for a,b in zip(feature["axis"],delta))) - item["nominal"])<=EPS and abs(norm(c["start"],c["end"])/scale - item["nominal"])<=EPS:
                good.append(c)
        if good:
            side = item.get("quadrant_hint")
            if side in ("Top", "Bottom", "Left", "Right") and not item.get("source_edge_ids"):
                axis = 1 if side in ("Top", "Bottom") else 0
                distance = (max if side in ("Top", "Right") else min)(c["center"][axis] for c in good)
                good = [c for c in good if abs(c["center"][axis]-distance) <= EPS]
            chosen = representative(good,feature,item)
            pairs = [(dict(chosen,pick=chosen["model_start"],snap="Start"),
                      dict(chosen,pick=chosen["model_end"],snap="End"))]
        else:
            pairs = collapse_pairs(parallel_pairs(curves,item["nominal"],scale,extra))
    else:
        span = feature.get("diameter_mm",item["nominal"]) if dtype in ("Diameter","Thread") else item["nominal"]
        pairs = collapse_pairs(parallel_pairs(curves,span,scale,extra),dtype == "OverallEnvelope",curves)
    if len(pairs) != 1:
        raise VerificationError("{}: {} support pairs for {} mm: {}".format(
            dtype,len(pairs),item["nominal"],[(a["center"],b["center"]) for a,b in pairs[:8]]))
    return pairs[0]


def _paper_operands(geo, item, points, side=None):
    result = []
    for point in points:
        if point.get("snap"):
            p = point["start" if point["snap"] == "Start" else "end"]
        elif point["type"] == "arc":
            p = point["center"]
        elif side:
            normal = 1 if side in ("Top", "Bottom") else 0
            choose = max if side in ("Top", "Right") else min
            p = choose((point["start"], point["end"]), key=lambda xy: xy[normal])
        else:
            p = point["center"]
        result.append(p[:2])
    return tuple(result)


def _centered_dimension_style(b, ann, mode, axis):
    style = b.Style.DimensionStyle
    style.TextCentered = mode != "outside_text"
    style.LineBetweenArrows = True
    style.TextArrowPlacement = (ann.TextPlacement.Automatic if mode != "outside_text"
                                else ann.TextPlacement.ManualArrowsOut)
    narrow = ann.NarrowDisplayOption
    # 'None' is a reserved Python word and may not be a generated attribute.
    off = getattr(narrow, "None", None)
    if off is None:
        off = getattr(narrow, "NotSet", None)
    if off is None:
        off = narrow.ValueOf(0)
    style.NarrowDisplayType = {"normal":off,"arrows_outside":narrow.NoLeader,"outside_text":narrow.AfterStub}[mode]
    if mode != "outside_text":
        style.NarrowTextOffset = 0.
    else:
        # A steep short stem clears the extension of a wider dimension.
        style.NarrowLeaderAngle = 72. if axis==0 else 90.
        style.NarrowTextOffset = 15. if axis==0 else 10.


def _extension_clearance(curves, points, axis, side):
    """Start the extension beyond any coincident segment of the projected outline."""
    normal = 1-axis
    sign = 1. if side in ("Top","Right") else -1.
    gaps = []
    for point in points:
        reach = max((sign*(end[normal]-point[normal])
                     for c in curves if c["type"]=="line" and all(
                         abs(c[p][axis]-point[axis])<.05 for p in ("start","end"))
                     for end in (c["start"],c["end"])),default=0.)
        gaps.append(1.+max(0.,reach))
    return tuple(gaps)


def _apply_extension_gaps(builder, row):
    arrows = builder.Style.LineArrowStyle
    arrows.FirstPosToExtensionLineDistance, arrows.SecondPosToExtensionLineDistance = row["extension_gaps"]


def _chamfer_operands(geo, curves, extra):
    """Select an angled projected chamfer edge and an adjoining orthogonal reference edge."""
    from nx_views import measured_orientation

    angled = [c for c in curves if c["type"] == "line"
              and abs(c["start"][0] - c["end"][0]) > EPS
              and abs(c["start"][1] - c["end"][1]) > EPS]
    require(angled, "Chamfer dimension requires a visible angled chamfer edge in the target view")
    outline = {tuple(sorted(tuple(round(v, 4) for v in c[p]) for p in ("start", "end"))) for c in angled}
    require(len(outline) == 1, "Chamfer has multiple projected edges; specify source_edge_ids")
    _, normal = measured_orientation(geo.uf, geo.view)
    depth = lambda c: sum(p*d for p,d in zip(c["pick"], normal))
    chamfer_line = max(angled, key=depth)
    pool = extra if extra is not None else geo.curves
    endpoints = (chamfer_line["start"], chamfer_line["end"])
    ortho = [c for c in pool if c["type"] == "line" and c["obj"].Tag != chamfer_line["obj"].Tag
             and norm(c["start"], c["end"]) > EPS
             and (abs(c["start"][0] - c["end"][0]) <= 0.01 or abs(c["start"][1] - c["end"][1]) <= 0.01)
             and min(norm(p, q) for p in endpoints for q in (c["start"], c["end"])) <= 0.01]
    require(ortho, "Chamfer dimension requires an adjoining reference edge")
    adj_line = max(ortho, key=lambda c: (round(depth(c), 4), norm(c["start"], c["end"])))
    return chamfer_line, adj_line


def _native_hole_callout(collection, item):
    return ((item["dim_type"] == "Thread" or item.get("use_hole_callout"))
            and hasattr(collection, "CreateHoleCalloutDimensionBuilder")
            and not (item.get("upper_tol") is not None or (item.get("iso_fit_code") and item["dim_type"] != "Thread")
                     or item.get("is_reference") or _size_modifier_tokens(item)))


def _dimension(part, geo, item, feature, extra, xy, origin_feature=None, free_text=False, paper_layout=None,
               pitch_members=None, occupied_arcs=()):
    nx, ann, uf = _nx()
    curves = geo.candidates(feature,item)
    dtype = item["dim_type"]
    collection = part.Dimensions
    measurement = ann.DimensionMeasurementBuilder.MeasurementMethod
    scale = _scale(uf,geo.view)
    circle = _radial_candidate(geo, item, feature, curves,xy)
    points = None
    angle = None
    chamfer_pair = None
    package = values = occurrence = None
    if dtype == "Thread" or item.get("use_hole_callout"):
        require(circle is not None, "Hole callout requires a visible circular projection")
        package, occurrence = source_package(circle["faces"], feature)
        values = package_values(package)
        check_target(item, values, feature, package)
    use_hole_callout = _native_hole_callout(collection, item)
    if dtype == "PCD":
        require(pitch_members, "PCD is missing its verified native pattern members")
        members = pitch_members
        pcd = _centerline(part,geo.view,members,item["dim_id"]+"_PCD")
        center = tuple(sum(c["center"][i] for c in members)/len(members) for i in (0,1))
        circle = {"obj":pcd,"pick":members[0]["model"],"center":center,"radius":item["nominal"]/2.}
    if dtype == "Angle":
        angle,xy = _angle_operands(part,geo,item,curves,extra,feature,item["dim_id"],origin_feature,xy,occupied_arcs)
        factory = collection.CreateAngularDimensionBuilder
    elif dtype == "Chamfer":
        chamfer_pair = _chamfer_operands(geo, curves, extra)
        factory = collection.CreateChamferDimensionBuilder
        circle = None
    elif use_hole_callout:
        factory = collection.CreateHoleCalloutDimensionBuilder
    elif circle is not None:
        factory = collection.CreateRadialDimensionBuilder
    else:
        points = paper_layout["operands"] if paper_layout else _linear_operands(geo,item,feature,extra,curves,scale)
        factory = collection.CreateLinearDimensionBuilder
    null_arg = (ann.BaseAngularDimension.Null if angle is not None else
                ann.ChamferDimension.Null if chamfer_pair is not None else ann.Dimension.Null)
    with editing(factory(null_arg)) as b:
        if hasattr(b,"IsAutoplaced"):
            b.IsAutoplaced = False
        if paper_layout:
            _centered_dimension_style(b, ann, paper_layout["mode"], paper_layout["axis"])
            _apply_extension_gaps(b, paper_layout)
        elif free_text and angle is None and circle is None and chamfer_pair is None:
            b.Style.DimensionStyle.TextCentered = False
            b.Style.DimensionStyle.TextArrowPlacement = ann.TextPlacement.ManualArrowsIn
        if angle is not None:
            for select, (obj,pick) in zip((b.FirstAssociativity,b.SecondAssociativity),angle):
                select.SetValue(obj,geo.view,nx.Point3d(*pick))
        elif chamfer_pair is not None:
            for select, edge in zip((b.FirstAssociativity, b.SecondAssociativity), chamfer_pair):
                select.SetValue(edge["obj"], geo.view, nx.Point3d(*edge["pick"]))
            c_style = b.Style.DimensionStyle
            if hasattr(c_style, "ChamferForm") and hasattr(ann, "ChamferForm"):
                want_angle = item.get("chamfer_form") == "SizeAngle"
                c_style.ChamferForm = ann.ChamferForm.SizeAngle if want_angle else ann.ChamferForm.Symbol
            if hasattr(c_style, "ChamferSymbolPlacement") and hasattr(ann, "ChamferSymbolPlacement"):
                c_style.ChamferSymbolPlacement = ann.ChamferSymbolPlacement.Before
        elif circle is not None:
            if use_hole_callout:
                b.Type = ann.BaseHoleCalloutDimensionBuilder.HolecalloutType.Radial
                b.Measurement.Method = measurement.HoleCallout
                require(occurrence is not None, "Native hole callout requires the master-model occurrence")
                b.Measurement.PartOccurrence = occurrence
                b.FirstAssociativity.SetValue(package, geo.view, nx.Point3d(*circle["pick"]))
                configure_callout(part, b, item)
            else:
                b.Measurement.Method = measurement.Radial if dtype == "Radius" else measurement.Diametral
                if dtype != "Radius":
                    require(hasattr(b,"IsHoleStyle"),"NX cannot create a one-arrow diameter leader")
                    b.IsHoleStyle = True
                b.FirstAssociativity.SetValue(*_snap(circle,geo.view))
        else:
            methods = {"Diameter":"Cylindrical","Thread":"Cylindrical","CoordX":"Horizontal","CoordY":"Vertical"}
            if points[0].get("snap") == "Start":
                methods["Depth"] = "PointToPoint"
            # The NX linear builder's perpendicular method expects a point
            # and a line, whereas two parallel projected edges define a
            # horizontal/vertical distance in the sheet frame.
            a=points[0]
            horizontal = abs(a["start"][0]-a["end"][0]) < EPS
            vertical = abs(a["start"][1]-a["end"][1]) < EPS
            default_method = "Horizontal" if horizontal else "Vertical" if vertical else "Perpendicular"
            b.Measurement.Method = getattr(measurement,methods.get(dtype,default_method))
            for index,(select,point) in enumerate(zip((b.FirstAssociativity,b.SecondAssociativity),points)):
                if point["type"] == "line" and not point.get("snap"):
                    snap = "Mid"
                    if paper_layout:
                        snap = "Start" if norm(paper_layout["points"][index],point["start"]) <= EPS else "End"
                    if b.Measurement.Method != measurement.Cylindrical:
                        point = dict(point,snap=snap)
                    if snap != "Mid":
                        point = dict(point,pick=point["model_start" if snap == "Start" else "model_end"])
                select.SetValue(*_snap(point,geo.view,dtype in ("CoordX","CoordY") and point["type"] == "arc"))
        if angle is not None or use_hole_callout:
            # Reopening an angular editor on directed smart lines rejects
            # their associations. Set the style in the creating transaction.
            _dimension_style(part,b,item,item["nominal"],use_hole_callout)
        b.Origin.OriginPoint = nx.Point3d(xy[0],xy[1],0.)
        obj = native_commit(b)
    # Read the actual associative size first. Never substitute a literal size.
    measured = float(obj.ComputedSize)
    if use_hole_callout:
        circle = dict(circle, radius=measured/2.)
    if angle is not None and abs(measured-item["nominal"])>EPS:
        # Opposite collinear rays are a valid 180° pair. The initial NX
        # inference sometimes chooses their 0° supplement; use the native
        # vector flips, never an overridden dimension string.
        attempts = [measured]
        for first,second in ((False,True),(True,False),(True,True)):
            with editing(factory(obj)) as b:
                b.SetFirstAssociativityVectorFlipped(first)
                b.SetSecondAssociativityVectorFlipped(second)
                b.Commit()
            measured = float(obj.ComputedSize)
            attempts.append(measured)
            if abs(measured-item["nominal"])<=EPS:
                break
        require(abs(measured-item["nominal"])<=EPS,"Angular region failed for {}°, NX returned {}".format(item["nominal"],attempts))
    if angle is None and not use_hole_callout:
        with editing(factory(obj)) as b:
            style_item = item
            if values is not None:
                near(measured, values["diameter"], "associative pilot diameter")
                if dtype == "Thread":
                    style_item = dict(item, nominal=values["diameter"], dim_type="Diameter", iso_fit_code=None)
            _dimension_style(part,b,style_item,measured,circle is not None,
                             supplementary_text(values, item.get("iso_fit_code") if dtype == "Thread" else None,
                                                "thread_insert_length_mm" in item)
                             if values else "")
            if paper_layout:
                _centered_dimension_style(b, ann, paper_layout["mode"], paper_layout["axis"])
                _apply_extension_gaps(b, paper_layout)
                b.Origin.OriginPoint = nx.Point3d(xy[0],xy[1],0.)
            elif free_text and circle is None:
                b.Style.DimensionStyle.TextCentered = False
                b.Style.DimensionStyle.TextArrowPlacement = ann.TextPlacement.ManualArrowsIn
                if dtype in ("CoordX","CoordY") and not item.get("is_ted"):
                    b.Style.DimensionStyle.NarrowDisplayType = ann.NarrowDisplayOption.NoLeader
                    # NX adds its lettering clearance to this offset. The
                    # template's extra 10 mm leaves the value detached.
                    b.Style.DimensionStyle.NarrowTextOffset = 0.
                b.Origin.OriginPoint = nx.Point3d(xy[0],xy[1],0.)
            b.Commit()
    elif angle is not None:
        limits_at_measurement(item,measured)
    supports = ([o for o,_ in angle] if angle is not None else
                [c["obj"] for c in chamfer_pair] if chamfer_pair is not None else
                [] if use_hole_callout else [circle["obj"]] if circle is not None else [c["obj"] for c in points])
    return obj,sorted({item_id(o) or o.JournalIdentifier for o in supports}),circle


def _prepare_linear_layout(part, plan, features, geometry, locators, edits, profile, frame_sizes):
    from layout_and_scale import Rect2D, pack_linear_dimensions, parts_list_zone
    from nx_views import section_line_strokes

    _, ann, _ = _nx()
    with editing(part.Dimensions.CreateLinearDimensionBuilder(ann.Dimension.Null)) as builder:
        arrow = float(builder.Style.LineArrowStyle.ArrowheadLength)
    require(arrow > 0., "The drawing has no usable linear dimension arrow size")
    section_edges = {}
    for view in plan["views"]:
        if view["type"] in ("Section","HalfSection"):
            geo = geometry[view["view_id"]]
            strokes = section_line_strokes(part,geo.uf,geo.view)
            section_edges.setdefault(view["parent_view_id"],[]).extend(dict(line,type="line") for line in strokes)
    planned, supports = [], {}
    frames = {}
    targets = _frame_targets(plan,features)
    for frame in plan["gdt_frames"]:
        key = frame["gdt_id"]
        if key in targets:
            mode, dimension = targets[key]
            frames.setdefault(dimension,[]).append({
                "id":key, "surface":mode=="EXT_LINE_OFFSET",
                "side":edits.get(key,{}).get("new_quadrant"),
                "length":frame_sizes[key][0]+1.5})
    for dim in plan["dimensions"]:
        kind, vid, ident = dim["dim_type"], dim["view_id"], dim["dim_id"]
        if kind in ("PCD", "Angle", "Thread", "Radius", "Chamfer"):
            continue
        geo, feature = geometry[vid], features[dim["feat_id"]]
        curves = geo.candidates(feature, dim)
        if _radial_candidate(geo, dim, feature, curves) is not None:
            continue
        prior = edits.get(ident, {})
        preferred = prior.get("new_quadrant") or dim.get("quadrant_hint")
        bound = dict(dim, quadrant_hint=preferred) if preferred else dim
        extra = geo.candidates(features[dim["reference_feat_id"]], {}) if dim.get("reference_feat_id") else None
        scale = _scale(geo.uf, geo.view)
        points = _linear_operands(geo, bound, feature, extra, curves, scale)
        if kind in ("CoordX", "CoordY"):
            axis = 0 if kind == "CoordX" else 1
        elif points[0].get("snap") == "Start":
            a, b = points[0]["start"], points[0]["end"]
            axis = max((0, 1), key=lambda i: abs(a[i] - b[i]))
            require(abs(a[1-axis] - b[1-axis]) < .01, "Oblique depth needs an orientated detail view: " + ident)
        else:
            edge = points[0]
            axis = 0 if abs(edge["start"][0] - edge["end"][0]) < EPS else 1
            require(abs(edge["start"][axis] - edge["end"][axis]) < .01,
                    "Oblique linear measurement needs an orthogonal detail: " + ident)
        if preferred is None:
            preferred = "Top" if axis == 0 else "Right"
        paper = _paper_operands(geo, dim, points, preferred)
        sides = ("Top","Bottom") if axis == 0 else ("Left","Right")
        by_side = {side: points for side in sides}
        if kind in ("CoordX", "CoordY", "Depth"):
            for side in sides:
                if side != preferred:
                    by_side[side] = _linear_operands(geo, dict(dim, quadrant_hint=side), feature, extra, curves, scale)
        side_points = {side:_paper_operands(geo,dim,operands,side) for side,operands in by_side.items()}
        interfaces = geo.curves + section_edges.get(vid,[])
        gaps = {side:_extension_clearance(interfaces,ps,axis,side) for side,ps in side_points.items()}
        sheet = profile["sheet_a3_mm"]
        forbidden = [Rect2D(**sheet[k]).inflated(2.) for k in ("title_block_obstacle","general_notes_zone")]
        list_box = parts_list_zone(plan,profile)
        if list_box:
            forbidden.append(list_box)
        forbidden.extend(other.view_bbox.inflated(3.) for v,other in locators.items() if v!=vid)
        chars = len("{:g}".format(dim["nominal"]))
        size = 2.7 * chars + (3.5 if dim.get("is_ted") else 0.)
        if kind == "Diameter":
            size += 7.
        if dim.get("iso_fit_code"):
            size += 2.8 * len(dim["iso_fit_code"]) + 2.5
        if dim.get("modifier") == "E":
            size += 3.8
        if dim.get("upper_tol") is not None and not dim.get("iso_fit_code"):
            size += 12.
        size_frames = frames.get(ident,[])
        finish_shares_feature = any(s["feat_id"]==dim["feat_id"] and s.get("view_id",vid)==vid
                                    for s in plan["surface_finish"])
        # An inline frame extends the size line beyond its arrows. Keep a
        # corridor between this size and the profile for an independent
        # finish leader on the same surface.
        finish_corridor = 28. if kind=="Diameter" and finish_shares_feature and any(
            not frame["surface"] for frame in size_frames) else 0.
        planned.append({"id": ident, "view": vid, "axis": axis, "side": preferred,
                        "locked_side": prior.get("action") == "FLIP_QUADRANT",
                        "points": paper, "side_points": side_points, "path_obstacles": tuple(forbidden),
                        "extension_gaps": gaps,
                        "span": abs(paper[0][axis] - paper[1][axis]),
                        "text_width": size, "text_height": 7. if dim.get("is_ted") else 6., "arrow": arrow,
                        "size_frames":size_frames,"min_clearance":FIRST_DIMENSION_OFFSET_MM+finish_corridor})
        supports[ident] = by_side
    if not planned:
        return {}
    boxes = {vid: loc.view_bbox for vid, loc in locators.items()}
    # Extension lines necessarily start on their own model projection.
    obstacles = {vid: tuple(loc.obstacles[1:]) for vid, loc in locators.items()}
    packed = pack_linear_dimensions(planned, boxes, next(iter(locators.values())).sheet_bounds, obstacles)
    for ident, row in packed.items():
        row["operands"] = supports[ident][row["side"]]
    return packed


def _linear_readback(part, obj, row, view_bbox):
    from nx_line_audit import native_arrows, native_lines
    from nx_annotation_text import native_basic_frames
    from layout_and_scale import linear_text_mode

    axis = row["axis"]
    normal = 1 - axis
    arrows = sorted(native_arrows(part, obj), key=lambda p: p[axis])
    require(len(arrows) == 2, "Expected two native linear arrows")
    position = sum(a[normal] for a in arrows) / 2.
    require(abs(arrows[0][normal] - arrows[1][normal]) < .08, "Native arrows are not on the same dimension line")
    side = row["side"]
    edge = {"Top": view_bbox.ymax, "Bottom": view_bbox.ymin, "Left": view_bbox.xmin, "Right": view_bbox.xmax}[side]
    distance = (position - edge) * (1 if side in ("Top", "Right") else -1)
    span = arrows[1][axis] - arrows[0][axis]
    _, _, uf = _nx()
    box = _text_box(uf, obj)
    lines = native_lines(part, obj)
    frames = native_basic_frames(part, obj, lines)
    width = max([box.width if axis == 0 else box.height] + [f["box"]["xmax"] for f in frames])
    prefs = obj.GetLineAndArrowPreferences()
    try:
        arrow = float(prefs.ArrowheadLength)
    finally:
        if hasattr(prefs, "Dispose"):
            prefs.Dispose()
    actual_mode = linear_text_mode(span, width, arrow)
    narrow_lines = [line for line in lines if line["type"] == "NarrowLeader"]
    centered_error = box.center[axis] - (arrows[0][axis] + arrows[1][axis]) / 2.
    return {"tier_mm": position, "distance_from_view_mm": distance, "mode": actual_mode,
            "text_width_mm": width, "span_mm": span, "arrows": arrows, "side": side,
            "axis": axis, "narrow_leader": bool(narrow_lines), "minimum_distance_mm": FIRST_DIMENSION_OFFSET_MM,
            "arrowhead_length_mm": arrow, "centered_error_mm": centered_error}


def _place_native_linear(part, obj, row, view_bbox):
    nx, ann, _ = _nx()
    normal = 1 - row["axis"]
    for _ in range(4):
        actual = _linear_readback(part, obj, row, view_bbox)
        shift = row["tier_mm"] - actual["tier_mm"]
        if abs(shift) <= .03 and actual["mode"] == row["mode"]:
            return actual
        center = list(coordinates(obj.AnnotationOrigin))
        center[normal] += shift
        with editing(part.Dimensions.CreateLinearDimensionBuilder(obj)) as b:
            if actual["mode"] != row["mode"]:
                _centered_dimension_style(b, ann, actual["mode"], row["axis"])
                row["mode"] = actual["mode"]
            b.Origin.OriginPoint = nx.Point3d(*center)
            b.Commit()
        updated("Place measured native dimension line on its external tier")
    raise VerificationError("NX could not place a native dimension on tier {:.2f}: {}".format(row["tier_mm"], actual))


_SIZE_MOD_GLYPHS = {"E": "Ⓔ", "F": "Ⓕ"}
_BARE_SIZE_MODS = frozenset(("UF", "CT", "ACS", "SCS", "ALS"))


def _size_modifier_tokens(item):
    """Build ordered ISO 14405 appended-text tokens for a size dimension."""
    tokens = []
    if item.get("modifier") == "E":
        tokens.append("Ⓔ")
    for mod in item.get("size_modifiers") or []:
        tok = _SIZE_MOD_GLYPHS.get(mod) or (mod if mod in _BARE_SIZE_MODS else "({})".format(mod))
        if tok not in tokens:
            tokens.append(tok)
    return tokens


def _resolve_datum_member_modifiers(ref):
    """Return per-letter material modifiers for single or compound ISO 5459/2692 datums."""
    letters = ref["label"].split("-")
    member_mods = ref.get("member_modifiers")
    if member_mods is not None:
        require(len(member_mods) == len(letters),
                "Datum {} member_modifiers length mismatch".format(ref["label"]))
        return list(member_mods)
    return [ref["modifier"]] * len(letters)


def _dimension_style(part,b,item,measured,radial,auxiliary=""):
    from nx_hole_callouts import insert_text

    nx,ann,_ = _nx()
    dtype = item["dim_type"]
    deviations = limits_at_measurement(item,measured) if dtype != "Thread" else None
    style = b.Style.DimensionStyle
    latin = part.Fonts.AddFont("kanji", nx.FontCollection.Type.Nx)
    lettering = b.Style.LetteringStyle
    for slot in ("Dimension", "Tolerance", "Appended"):
        setattr(lettering, slot + "TextFont", latin)
        setattr(lettering, slot + "TextSize", 3.5)
        setattr(lettering, slot + "TextAspectRatio", 1.0)
        setattr(lettering, slot + "TextLineWidth", ann.LineWidth.Three)
    lettering.TwoLineToleranceTextSize = 3.5
    if radial or dtype == "Angle":
        # On a radial callout the horizontal landing carries the value.
        # Angular lettering stays tangent to the arc at the sector bisector.
        _centered_dimension_style(b,ann,"normal",0)
        style.Orientation = ann.TextOrientation.Horizontal if radial else ann.TextOrientation.OverDimensionLine
        style.TextPosition = ann.TextPosition.AboveStub
    if item.get("is_ted"):
        style.ToleranceType = ann.ToleranceType.Basic
    elif item.get("is_reference"):
        if hasattr(style,"ShowAsReferenceDimension"):
            style.DimensionReferenceIncludeType = ann.ReferenceIncludeType.ValuePrefixTolerance
            style.ShowAsReferenceDimension = True
        else:
            style.ReferenceDimension = True
    elif item.get("iso_fit_code") and dtype != "Thread":
        letter, grade = fit_parts(item["iso_fit_code"])
        style.ToleranceType = fit_enum(ann.ToleranceType)
        style.LimitFitDeviation, style.LimitFitGrade = letter,grade
    elif deviations is not None:
        lo, hi = deviations
        symmetric = abs(lo+hi) <= EPS and hi > 0
        style.ToleranceType = ann.ToleranceType.BilateralOneLine if symmetric else ann.ToleranceType.BilateralTwoLines
        style.UpperToleranceMetric = hi
        if not symmetric:
            style.LowerToleranceMetric = lo
    if item.get("count_prefix",1) and item.get("count_prefix",1) > 1:
        b.AppendedText.SetBefore(["{}x".format(item["count_prefix"])])
    after_tokens = _size_modifier_tokens(item) + [text for text in (auxiliary, insert_text(item)) if text]
    if after_tokens:
        from nx_notes import _encode, resolve_58_fonts
        chinese, symbols, latin = resolve_58_fonts(part)
        b.Style.LetteringStyle.AppendedTextFont = latin
        b.AppendedText.SetAfter([_encode(" ".join(after_tokens), latin, symbols, latin, chinese)])


_CHARACTERISTICS = {"ProfileLine":"ProfileOfALine", "ProfileSurface":"ProfileOfASurface", "Runout":"CircularRunout"}
_MODIFIERS = {"NONE":"NotSet", "M":"MaximumMaterialCondition", "L":"LeastMaterialCondition"}
_SLOTS = ("Primary","Secondary","Tertiary")


def _set_optional_bool(obj, names, value, label, write):
    for name in names:
        if hasattr(obj, name):
            if write:
                setattr(obj, name, bool(value))
            require(bool(getattr(obj, name)) == bool(value), "FCF {} changed".format(label))
            return True
    if value:
        raise VerificationError("This NX binding does not expose native FCF property for {}".format(label))
    return False


def _parse_tol_float(raw):
    text = str(raw or "").strip()
    m = re.match(r"^[+-]?\d+(?:\.\d+)?", text)
    if not m:
        raise VerificationError("Unparseable FCF tolerance value: {!r}".format(raw))
    return float(m.group(0))


def _apply_fcf_row(row, part, spec, ann, write):
    zone_enum = ann.FeatureControlFrameDataBuilder.ToleranceZoneShape
    mod_enum = ann.FeatureControlFrameDataBuilder.ToleranceMaterialModifier
    d_enum = ann.DatumReferenceBuilder.DatumReferenceMaterialCondition
    fields = {"ZoneShape": zone_enum.Diameter if spec["diameter_zone"] else zone_enum.NotSet,
              "MaterialModifier": getattr(mod_enum,_MODIFIERS[spec["zone_modifier"]]),
              "CommonZone": bool(spec["combined_zone"]),
              "Projected": spec.get("projected_zone_height_mm") is not None}
    for field, value in fields.items():
        if write:
            setattr(row,field,value)
        require(getattr(row,field) == value, "FCF field {} changed".format(field))
    if spec.get("reciprocity_modifier"):
        _set_optional_bool(row, ("ReciprocityRequirement", "Reciprocity"), True, "reciprocity (R)", write)
    if spec.get("free_state"):
        _set_optional_bool(row, ("FreeState",), True, "free state (F)", write)
    if spec.get("separate_zone"):
        _set_optional_bool(row, ("SeparateZone",), True, "separate zone (SZ)", write)
    uz = spec.get("unequal_zone_offset_mm")
    uz_val_attr = None
    if uz is not None:
        # Never set ASME CircleU; ISO 1101 requires native Uz toggle.
        flag_set = _set_optional_bool(row, ("Uz", "UnequalToleranceZone"), True, "unequal zone (UZ)", write)
        require(flag_set, "This NX binding does not support ISO UZ unequal zone")
        uz_val_attr = next((n for n in ("UnequalToleranceZoneValue", "UnequalZoneValue", "OffsetZoneValue") if hasattr(row, n)), None)
        if uz_val_attr is not None:
            if write:
                setattr(row, uz_val_attr, str(uz))
            near(float(getattr(row, uz_val_attr)), float(uz), "FCF UZ offset", 1.e-9)
    if write:
        if uz is not None and uz_val_attr is None:
            row.ToleranceValue = "{:g} {:+g}".format(float(spec["tolerance_value"]), float(uz))
        else:
            row.ToleranceValue = str(spec["tolerance_value"])
        if fields["Projected"]:
            row.ProjectedValue = str(spec["projected_zone_height_mm"])
    near(_parse_tol_float(row.ToleranceValue), spec["tolerance_value"], "FCF tolerance", 1.e-9)
    if uz is not None and uz_val_attr is None:
        parts = str(row.ToleranceValue).strip().split()
        require(len(parts) >= 2, "FCF UZ offset missing from tolerance string")
        near(float(parts[-1]), float(uz), "FCF UZ offset", 1.e-9)
    if fields["Projected"]:
        near(float(row.ProjectedValue),spec["projected_zone_height_mm"],"Projected zone height")
    refs = spec["datums"]
    require(len(refs) <= 3, "At most three native datum slots are available")
    actual_refs = []
    for idx,prefix in enumerate(_SLOTS):
        single = getattr(row,prefix+"DatumReference")
        compound = getattr(row,prefix+"CompoundDatumReference").DatumReferenceList
        ref = refs[idx] if idx < len(refs) else None
        letters = ref["label"].split("-") if ref else []
        member_mod_keys = _resolve_datum_member_modifiers(ref) if ref else []
        member_mods = [getattr(d_enum,_MODIFIERS[m]) for m in member_mod_keys]
        if len(letters) > 1:
            if write:
                for letter, m_enum in zip(letters, member_mods):
                    try:
                        data = part.Annotations.CreateDatumReferenceBuilder()
                    except (TypeError, SyntaxError):
                        data = part.Annotations.CreateDatumReferenceBuilder(
                            getattr(ann.DatumReference, "Null", None)
                        )
                    data.Letter, data.MaterialCondition = letter, m_enum
                    compound.Append(data)
            require(compound.Length == len(letters),"Common datum must contain each native reference")
            slots = [compound.FindItem(i) for i in range(compound.Length)]
        else:
            require(compound.Length == 0, "Unexpected compound datum")
            slots = [single] if letters else []
            if write and letters:
                single.Letter, single.MaterialCondition = letters[0], member_mods[0]
            if not letters:
                require(not single.Letter, "Unexpected datum reference")
        for slot, letter, m_enum in zip(slots, letters, member_mods):
            require(slot.Letter == letter and slot.MaterialCondition == m_enum, "Datum reference or modifier changed")
        if ref:
            read_mods = [next(k for k,v in _MODIFIERS.items() if getattr(d_enum,v) == s.MaterialCondition) for s in slots]
            entry = {"label":"-".join(s.Letter for s in slots), "modifier":read_mods[0]}
            if ref.get("member_modifiers") is not None:
                entry["member_modifiers"] = read_mods
            actual_refs.append(entry)
    row_result = {
        "zone_shape":"Diameter" if row.ZoneShape == zone_enum.Diameter else "None",
        "tolerance_value":_parse_tol_float(row.ToleranceValue),
        "material_modifier":next(k for k,v in _MODIFIERS.items() if row.MaterialModifier == getattr(mod_enum,v)),
        "combined_zone":row.CommonZone,
        "projected_zone_height_mm":float(row.ProjectedValue) if row.Projected else None,
        "datums":actual_refs,
    }
    if spec.get("reciprocity_modifier"):
        row_result["reciprocity_modifier"] = True
    if spec.get("free_state"):
        row_result["free_state"] = True
    if spec.get("separate_zone"):
        row_result["separate_zone"] = True
    if uz is not None:
        row_result["unequal_zone_offset_mm"] = float(uz)
    return row_result


def _frame(builder, part, item, write):
    """Use the same public NX fields for read-back; compare, never synthesize actuals.
    Strictly enforces ISO SingleFrame (never ASME CompositeFrame). Secondary ISO frames
    are persisted as independent stacked SingleFrame DraftingFcf annotations."""
    _, ann, _ = _nx()
    expected = getattr(ann.FeatureControlFrameBuilder.FcfCharacteristic,
                       _CHARACTERISTICS.get(item["symbol"],item["symbol"]))
    style_enum = ann.FeatureControlFrameBuilder.FcfFrameStyle
    target_style = style_enum.SingleFrame
    if write:
        builder.Characteristic = expected
        builder.FrameStyle = target_style
    require(builder.Characteristic == expected, "Wrong FCF characteristic")
    rows = builder.FeatureControlFrameDataList
    if write and rows.Length == 0:
        rows.Append(part.Annotations.CreateFeatureControlFrameDataBuilder(ann.FeatureControlFrameData.Null))
    require(builder.FrameStyle == target_style, "Unexpected FCF frame style (ISO forbids ASME CompositeFrame)")
    require(rows.Length >= 1, "NX feature control frame lacks tolerance row")
    primary_read = _apply_fcf_row(rows.FindItem(0), part, item, ann, write)
    char_enum = ann.FeatureControlFrameBuilder.FcfCharacteristic
    symbols = ("Position","Flatness","Straightness","Circularity","Cylindricity","Perpendicularity",
               "Parallelism","Angularity","Concentricity","Symmetry","Runout","TotalRunout","ProfileLine","ProfileSurface")
    actual_symbol = next(s for s in symbols if builder.Characteristic == getattr(char_enum,_CHARACTERISTICS.get(s,s)))
    result = dict(primary_read, characteristic=actual_symbol)
    if item.get("all_around"):
        if not write and hasattr(builder, "Leader") and builder.Leader.Leaders.Length > 0:
            leader0 = builder.Leader.Leaders.FindItem(0)
            all_around_enum = getattr(ann.LeaderData.LeaderType, "AllAround", None)
            if all_around_enum is not None:
                require(leader0.TerminatorType == all_around_enum, "FCF all-around leader symbol lost")
        result["all_around"] = True
    return result


def _create_secondary_fcf(part, uf, primary_obj, secondary_spec, primary_ident):
    """Create a second independent ISO SingleFrame DraftingFcf stacked directly below primary_obj."""
    nx, ann, _ = _nx()
    primary_box = _text_box(uf, primary_obj)
    with editing(_symbol_builder(part, "fcf", None)) as b:
        _frame(b, part, secondary_spec, True)
        b.Origin.Anchor = ann.OriginBuilder.AlignmentPosition.MidCenter
        b.Origin.OriginPoint = nx.Point3d(primary_box.center[0], primary_box.ymin - 4.0, 0.0)
        sec_obj = native_commit(b)
    sec_box = _text_box(uf, sec_obj)
    target_xy = (primary_box.center[0], primary_box.ymin - sec_box.height / 2.0)
    stacked = False
    if hasattr(sec_obj, "InsertIntoStack") and hasattr(ann, "StackAlignmentPosition"):
        try:
            sec_obj.InsertIntoStack(primary_obj, ann.StackAlignmentPosition.Below)
            stacked = True
        except Exception:
            stacked = False
    if not stacked:
        _bind_origin_to_dimension(uf, sec_obj, primary_obj, target_xy)
    tag_item(sec_obj, primary_ident + "__2")
    updated("Stack independent ISO secondary FCF below primary frame")
    return sec_obj


def _symbol_builder(part, kind, obj):
    _, ann, _ = _nx()
    if kind == "datum":
        return part.Annotations.Datums.CreateDraftingDatumFeatureSymbolBuilder(
            obj if obj is not None else ann.DraftingDatum.Null)
    if kind == "fcf":
        return part.Annotations.CreateDraftingFeatureControlFrameBuilder(obj if obj is not None else ann.Gdt.Null)
    if kind == "note":
        return part.Annotations.CreateDraftingNoteBuilder(
            obj if obj is not None else ann.SimpleDraftingAid.Null)
    return part.Annotations.DraftingSurfaceFinishSymbols.CreateDraftingSurfaceFinishBuilder(
        obj if obj is not None else ann.DraftingSurfaceFinish.Null)


def _measure_frame_sizes(part, uf, plan):
    nx, ann, _ = _nx()
    session = nx.Session.GetSession()
    sizes = {}
    for item in plan["gdt_frames"]:
        mark = session.SetUndoMark(nx.Session.MarkVisibility.Invisible,"Measure the planned native frame")
        try:
            with editing(_symbol_builder(part,"fcf",None)) as builder:
                _frame(builder,part,item,True)
                builder.Origin.Anchor = ann.OriginBuilder.AlignmentPosition.MidCenter
                builder.Origin.OriginPoint = nx.Point3d(0.,0.,0.)
                sample = native_commit(builder)
            box = _text_box(uf,sample)
            width, height = box.width, box.height
            if item.get("secondary_frame") is not None:
                with editing(_symbol_builder(part,"fcf",None)) as builder2:
                    _frame(builder2,part,item["secondary_frame"],True)
                    builder2.Origin.Anchor = ann.OriginBuilder.AlignmentPosition.MidCenter
                    builder2.Origin.OriginPoint = nx.Point3d(0.,0.,0.)
                    sample2 = native_commit(builder2)
                box2 = _text_box(uf,sample2)
                width, height = max(width, box2.width), height + box2.height
            sizes[item["gdt_id"]] = width, height
        finally:
            session.UndoToMark(mark,None)
            session.DeleteUndoMark(mark,None)
    return sizes


def _frame_leader_style(builder, leader, ann, side, all_around=False):
    builder.Style.LetteringStyle.Angle = {"Bottom":90., "Top":270.}.get(side, 0.)
    leader.StubSide = ann.LeaderSide.Left if side == "Right" else ann.LeaderSide.Right
    leader.VerticalAttachment = ann.LeaderVerticalAttachment.Center
    if all_around and hasattr(ann.LeaderData.LeaderType, "AllAround"):
        leader.TerminatorType = ann.LeaderData.LeaderType.AllAround
        leader.StubSize = 0.
        return
    # With PlainWithoutStub NX fixes a horizontal frame's join to its right
    # edge. Plain with a zero-length stub honors the selected horizontal end.
    leader.TerminatorType = (ann.LeaderData.LeaderType.Plain if side in ("Left","Right")
                             else ann.LeaderData.LeaderType.PlainWithoutStub)
    leader.StubSize = 0.


def _bind_origin_to_dimension(uf, obj, dimension, xy):
    import NXOpen.UF as uf_api
    origin = uf_api.Drf.AssociativeOrigin()
    origin.OriginType = uf_api.Drf.AssociativeOriginType.ORIGIN_OFFSET_FROM_TEXT
    origin.OffsetAlignmentPosition = uf_api.Drf.AlignPosition.ALIGN_MID_CENTER
    origin.OffsetAnnotation = dimension.Tag
    height = float(dimension.GetLetteringPreferences().GetDimensionText().Size)
    require(height>0., "Zero native dimension text height")
    origin.XOffsetFactor = (xy[0]-dimension.AnnotationOrigin.X)/height
    origin.YOffsetFactor = (xy[1]-dimension.AnnotationOrigin.Y)/height
    uf.Drf.SetAssociativeOrigin(obj.Tag,origin,[xy[0],xy[1],0.])


def _clear_leader_point(part,geo,curve,objects,planner,side):
    """Keep a straight datum leader separate from existing parallel extension lines."""
    from nx_line_audit import interior_length,native_lines
    horizontal = side in ("Left","Right")
    across = 1 if horizontal else 0
    along = 1-across
    bounds = planner.view_bbox
    limit = {"Left":bounds.xmin-30.,"Right":bounds.xmax+30.,
             "Bottom":bounds.ymin-30.,"Top":bounds.ymax+30.}[side]
    parallel = []
    for obj in objects.values():
        for line in native_lines(part,obj):
            if "center" in line:
                continue
            start,end = line["start"],line["end"]
            if abs(start[across]-end[across])<.1:
                parallel.append((start[across],min(start[along],end[along]),max(start[along],end[along])))
    best = None
    for fraction in (.5,.36,.64,.24,.76,.15,.85):
        p = tuple(x+fraction*(y-x) for x,y in zip(curve["model_start"],curve["model_end"]))
        tip = list(geo.uf.View.MapModelToDrawing(geo.view.Tag,list(p)))
        end = list(tip)
        end[along] = limit
        lo,hi = sorted((tip[along],limit))
        score = sum(abs(tip[across]-axis)<1. and min(hi,b)-max(lo,a)>1. for axis,a,b in parallel)
        score += sum(interior_length(tip,end,o.to_dict(),0.)>1. for o in planner.obstacles[1:])
        if best is None or score < best[0]:
            best = (score,p,tip)
        if not score:
            break
    curve["pick"] = best[1]
    return tuple(best[2])


def _surface_symbol_site(part, geo, curves, planner, objects, width, height, preferred=None, finish=False):
    from layout_and_scale import Rect2D, _draw_path_hits_box, segment_contact
    from nx_line_audit import _stroke_paths, native_lines

    view = planner.view_bbox
    strokes = [seg for obj in objects.values() for line in native_lines(part,obj) for seg in _stroke_paths(line)]
    directions = {"Left":(0,-1,view.xmin),"Right":(0,1,view.xmax),
                  "Bottom":(1,-1,view.ymin),"Top":(1,1,view.ymax)}
    options = {}
    for curve in curves:
        picks = [curve["pick"]] + (curve.get("quadrant_picks",[]) if curve.get("full") else [])
        if curve["type"]=="line":
            picks = [[x+f*(y-x) for x,y in zip(curve["model_start"],curve["model_end"])]
                     for f in (.5,.25,.75,.12,.88,.03,.97)]
        for model in picks:
            target = geo.uf.View.MapModelToDrawing(geo.view.Tag,list(model))[:2]
            for side in directions:
                axis, sign, edge = directions[side]
                other = 1-axis
                if not finish and curve["type"]=="line" and abs(curve["end"][other]-curve["start"][other])<.05:
                    continue
                if (curve["type"]=="line" and abs(curve["start"][axis]-curve["end"][axis])<.05
                        and sign*(target[axis]-view.center[axis])<-.05):
                    continue
                half = (width/2.,height/2.)
                if not finish and axis == 1:
                    half = tuple(reversed(half))
                slides = (0.,-8.,8.,-17.,17.,-24.,24.,-34.,34.,-50.,50.) if finish else (0.,)
                if finish and axis==0:
                    # The finish symbol's foot is at the bottom of its box.
                    # Probe both sides of a nearby extension without forcing
                    # a long diagonal through the next dimension tier.
                    slides += tuple(height/2.+gap for gap in (-4.,-2.5,-1.2,1.2,2.5,4.))
                for distance,slide in itertools.product((6.,10.,16.,24.,34.,44.,56.,62.,70.),slides):
                    pos = list(target)
                    pos[axis] = edge+sign*(distance+half[axis])
                    pos[other] += slide
                    box = Rect2D(pos[0]-half[0],pos[1]-half[1],pos[0]+half[0],pos[1]+half[1])
                    if not planner._within_sheet(box) or planner._has_collision(box):
                        continue
                    join = list(pos)
                    join[axis] -= sign*half[axis]
                    if finish:
                        # The 58 finish leader ends at the foot of the
                        # symbol. Its lettering extends above and to the right.
                        join = (box.xmin,box.ymin)
                    conflicts = sum(bool(segment_contact(target,join,p,q)) or _draw_path_hits_box(p,q,box)
                                    for p,q in strokes)
                    conflicts += sum(_draw_path_hits_box(target,join,r) for r in planner.obstacles[1:]+planner.occupied)
                    stem = norm(target,join)
                    score = (conflicts,int(not finish and axis==1),stem+abs(slide)*.25
                             +(0. if side==preferred else 5.))
                    key = side, round(pos[0]/4.), round(pos[1]/4.)
                    if key not in options or score < options[key][0]:
                        options[key] = score,dict(curve,pick=model),target,pos,side,box
    ranked = sorted(options.values(),key=lambda row:row[0])
    covered, different, remaining = set(), [], []
    for row in ranked:
        side = row[4]
        x,y = row[3]
        key = side,round((x if side in ("Top","Bottom") else y)/12.)
        if key not in covered:
            covered.add(key)
            different.append(row)
        else:
            remaining.append(row)
    # Try a paper region on each side before exhausting nearly identical
    # origins for one short leader whose native stroke may move after Commit.
    return different + remaining


def _layout_surface_symbol(part, uf, obj, kind, geometry, planner, objects, sites):
    from nx_annotation_text import native_basic_frames, self_text_hits
    from nx_line_audit import crossings, line_conflicts, native_lines
    from nx_sheets import section_letter_rows, section_stroke_rows

    nx,ann,_ = _nx()
    drawn = {}
    for key,other in objects.items():
        if other.Tag != obj.Tag:
            lines = native_lines(part,other)
            drawn[key] = {"text_bbox_mm":_text_box(uf,other).to_dict(),"lines":lines,
                          "frames":native_basic_frames(part,other,lines)}
    sheet = uf.Draw.AskCurrentDrawing()
    drawn.update(section_letter_rows(part,uf,sheet))
    drawn.update(section_stroke_rows(part,uf,sheet))

    def measure(site):
        _,curve,tip,pos,side,_ = site
        with editing(_symbol_builder(part,kind,obj)) as builder:
            leaders = builder.Leader.Leaders
            require(leaders.Length==1,"Surface annotation lost its single native leader")
            leader = leaders.FindItem(0)
            leader.Leader.SetValue(curve["obj"],geometry.view,nx.Point3d(*curve["pick"]))
            if kind=="fcf":
                _frame_leader_style(builder,leader,ann,side)
            builder.Origin.OriginPoint = nx.Point3d(*pos,0.)
            builder.Commit()
        if kind=="fcf":
            direction = {"Top":"FromBottom","Bottom":"FromTop","Left":"FromRight","Right":"FromLeft"}[side]
            obj.LeaderOrientation = getattr(ann.LeaderOrientation,direction)
        updated("Test the native surface leader in the selected paper position")
        box = _text_box(uf,obj)
        if norm(box.center,pos)>.06:
            _translate_annotation(part,obj,kind,pos[0]-box.center[0],pos[1]-box.center[1])
            updated("Align the native surface annotation footprint")
            box = _text_box(uf,obj)
        if kind=="fcf":
            from nx_annotation_layout import SIDES
            ends = _leader_endpoints(obj)
            if ends is not None:
                join,arrow = ends
                normal = 1-SIDES[side][0]
                correction = arrow[normal]-join[normal]
                if abs(correction)>.025:
                    dx,dy = (correction,0.) if normal==0 else (0.,correction)
                    _translate_annotation(part,obj,kind,dx,dy)
                    updated("Align the frame to the actual native surface arrow")
                    box = _text_box(uf,obj)
            _orthogonal_frame_geometry(part,obj,box,side)
        return box,side

    best = None
    failures = {}
    for site in sites[:180]:
        try:
            box,side = measure(site)
        except VerificationError as exc:
            if kind!="fcf":
                raise
            failures.setdefault(site[4],str(exc))
            continue
        if not planner._within_sheet(box) or planner._has_collision(box) or self_text_hits(part,obj):
            continue
        drawn["candidate"] = {"text_bbox_mm":box.to_dict(),"lines":native_lines(part,obj)}
        count = len(crossings(drawn,"candidate"))+len(list(line_conflicts(drawn,"candidate")))
        if not count:
            planner.occupied.append(box)
            return box,side
        if best is None or count < best[0]:
            best = count,site
    require(best,"No native surface annotation fits its proposed paper positions: {}".format(failures))
    box,side = measure(best[1])
    planner.occupied.append(box)
    return box,side


def _datum_target(part, geo, item, feature, dimensions, objects, planner, opposed=None, required_side=None):
    from layout_and_scale import Rect2D
    from nx_line_audit import native_arrows, native_lines

    mode = datum_attach(item)
    geometry = datum_geometry(feature, opposed)
    dim = choose_one(list(datum_dimension_candidates(item, dimensions, geometry)), "datum dimension")
    target = objects[dim["dim_id"]]
    arrows = native_arrows(part, target)
    require(len(arrows) == 2, "Datum size needs two native arrow endpoints")
    axis = max((0, 1),key=lambda i: abs(arrows[0][i]-arrows[1][i]))
    other = 1-axis
    require(abs(arrows[0][other]-arrows[1][other]) < .1,"Datum size line is not orthogonal")
    candidates = []
    if mode == "DIM_LINE_ALIGNED":
        if opposed is not None:
            for surface in (feature, opposed):
                require(any(face_match(f, surface) for f in _dim_parents(target, geo, part)[0]),
                        "Size dimension does not measure both datum faces")
        sides = ("Left","Right") if axis == 0 else ("Bottom","Top")
        candidates = list(zip(sorted(arrows,key=lambda point:point[axis]),sides))
    else:
        edge = representative(geo.candidates(feature, item), feature, item)
        coord = sum(edge[k][axis] for k in ("start","end"))/2.
        require(abs(edge["start"][axis]-edge["end"][axis])<.1,"Datum plane is not parallel to the extension")
        arrow = choose_one([p for p in arrows if abs(p[axis]-coord)<.1],"datum extension arrow")
        for line in native_lines(part,target):
            if line["type"] not in ("Extension","SecondaryExtension") or any(abs(line[k][axis]-coord)>.1 for k in ("start","end")):
                continue
            low,high = sorted((line["start"][other],line["end"][other]))
            for step in (6.,-6.,8.,-8.,4.2,-4.2):
                q = arrow[other]+step
                if low+.1 < q < high-.1:
                    point = list(arrow)
                    point[other] = q
                    side = ("Left" if arrow[0]<sum(p[0] for p in arrows)/2 else "Right") if axis==0 else (
                            "Bottom" if arrow[1]<sum(p[1] for p in arrows)/2 else "Top")
                    candidates.append((tuple(point),side))
    for length in (7.5,10.,14.,18.,22.,28.):
        for point, side in candidates:
            if required_side not in (None,side):
                continue
            dx,dy = {"Left":(-1,0),"Right":(1,0),"Top":(0,1),"Bottom":(0,-1)}[side]
            x,y = point[0]+dx*length,point[1]+dy*length
            box = Rect2D(x-4.,y-4.,x+4.,y+4.)
            if planner._within_sheet(box) and not planner._has_collision(box) and not any(
                    norm(tip,point)<.5 for obj in objects.values() if type(obj).__name__ in ("DraftingDatum","DraftingFcf")
                    for tip in native_arrows(part,obj)):
                return dim["dim_id"],point,(x,y),side
    raise VerificationError("No orthogonal datum position on the compatible size attachment")


def _surface_datum_spot(part, geo, curves, objects, planner, preferred=None):
    from layout_and_scale import Rect2D, _draw_path_hits_box, segment_contact
    from nx_line_audit import native_lines, _stroke_paths

    strokes = [seg for obj in objects.values() for line in native_lines(part,obj) for seg in _stroke_paths(line)]
    edges = sorted((c for c in curves if c["type"]=="line"),key=lambda c:-norm(c["start"],c["end"]))
    blocked = {}
    for length in (9.,12.,16.,20.,25.,28.,32.):
        for curve in edges:
            a,b = curve["start"],curve["end"]
            axis = max((0,1),key=lambda i:abs(b[i]-a[i]))
            if abs(b[1-axis]-a[1-axis])>=.08:
                continue
            center = planner.view_bbox.center[1-axis]
            sign = 1. if (a[1-axis]+b[1-axis])/2.>=center else -1.
            side = ("Top" if sign>0 else "Bottom") if axis==0 else ("Right" if sign>0 else "Left")
            if preferred not in (None,side):
                continue
            for f in (.5,.36,.64,.24,.76,.15,.85,.08,.92):
                model = [a+f*(b-a) for a,b in zip(curve["model_start"],curve["model_end"])]
                target = tuple(geo.uf.View.MapModelToDrawing(geo.view.Tag,model)[:2])
                pos = list(target)
                pos[1-axis] += sign*length
                x,y = pos
                box = Rect2D(x-3.6,y-3.6,x+3.6,y+3.6)
                if not planner._within_sheet(box) or planner._has_collision(box):
                    blocked.setdefault((a,b), "text or reserved area at {}".format(pos))
                    continue
                if any(_draw_path_hits_box(target,pos,r) for r in planner.occupied+planner.obstacles[1:]):
                    blocked.setdefault((a,b), "stem crosses adjacent text at {}".format(pos))
                    continue
                hits = [(p,q) for p,q in strokes if segment_contact(target,pos,p,q) or _draw_path_hits_box(p,q,box)]
                if hits:
                    blocked[(a,b)] = "stroke {} from {} to {}".format(hits[0],target,pos)
                    continue
                return dict(curve,pick=model),target,pos,side
    raise VerificationError("No clear orthogonal stem on the requested surface edge: {}".format(blocked))


def _symbol(part, geo, kind, item, feature, dimensions, objects, xy,curve=None, datum_attachment=None, side=None):
    nx, ann, _ = _nx()
    is_dim = datum_attachment is not None if kind == "datum" else item.get("attach_target") == "DIMENSION_LINE"
    if is_dim:
        did = datum_attachment[0] if kind == "datum" else _target_dimension(item,dimensions)
        target = objects[did]
    else:
        if curve is None:
            curve = representative(geo.candidates(feature,item),feature,item)
        target = curve["obj"]
    with editing(_symbol_builder(part,kind,None)) as b:
        if kind == "datum":
            b.Letter = item["datum_label"]
        elif kind == "fcf":
            _frame(b, part, item, True)
        elif kind == "note":
            from nx_notes import _encode, resolve_58_fonts
            font, sym, latin = resolve_58_fonts(part)
            b.Style.LetteringStyle.GeneralTextFont = font
            b.Style.LetteringStyle.GeneralTextSize = 3.5
            b.Style.LetteringStyle.GeneralTextAspectRatio = 1.0
            b.Style.LetteringStyle.GeneralTextLineWidth = ann.LineWidth.Three
            b.Style.LetteringStyle.HorizontalTextJustification = ann.TextJustification.Left
            raw_lines = item["text"] if isinstance(item["text"], list) else [str(item["text"])]
            b.Text.TextBlock.SetText([_encode(str(s), font, sym, latin) for s in raw_lines])
        else:
            b.Finish = ann.DraftingSurfaceFinishBuilder.FinishType.ModifierMaterialRemovalRequired
            b.C = "Ra {}".format(float(item["ra_um"]))
        p = nx.Point3d(xy[0],xy[1],0.)
        if kind == "datum" or (kind == "fcf" and not is_dim):
            # The default upper-left text anchor leaves the actual datum
            # leader skew even when the NX origin is on an orthogonal line.
            b.Origin.Anchor = ann.OriginBuilder.AlignmentPosition.MidCenter
        b.Origin.OriginPoint = p
        if not is_dim or kind == "datum":
            leader = part.Annotations.CreateLeaderData()
            leader.Arrowhead = (ann.LeaderData.ArrowheadType.FilledDatum if kind == "datum"
                                else ann.LeaderData.ArrowheadType.FilledArrow)
            if is_dim:
                leader.Leader.SetValue(target,part.Views.WorkView,nx.Point3d(*datum_attachment[1],0.))
            else:
                leader.Leader.SetValue(target,geo.view,nx.Point3d(*curve["pick"]))
            if kind == "datum" or (kind == "fcf" and not is_dim):
                # NXOpen headless "Inferred" defaults to Left. A datum placed
                # left of its target then draws its leader across the letter.
                tip_x = (datum_attachment[1][0] if is_dim else
                         geo.uf.View.MapModelToDrawing(geo.view.Tag,list(curve["pick"]))[0])
                leader.StubSide = ann.LeaderSide.Right if tip_x > xy[0] else ann.LeaderSide.Left
                leader.VerticalAttachment = ann.LeaderVerticalAttachment.Center
                leader.TerminatorType = (ann.LeaderData.LeaderType.Datum if kind == "datum"
                                         else ann.LeaderData.LeaderType.PlainWithoutStub)
                if kind == "datum":
                    leader.StubSize = 0.
                elif kind == "fcf":
                    _frame_leader_style(b,leader,ann,side,bool(item.get("all_around")))
            elif kind == "note":
                tip_x = geo.uf.View.MapModelToDrawing(geo.view.Tag, list(curve["pick"]))[0]
                leader.StubSide = ann.LeaderSide.Right if tip_x > xy[0] else ann.LeaderSide.Left
                leader.VerticalAttachment = ann.LeaderVerticalAttachment.Bottom
            b.Leader.Leaders.Append(leader)
        obj = native_commit(b)
    if is_dim:
        _, _, uf = _nx()
        _bind_origin_to_dimension(uf,obj,target,xy)
    if kind == "datum" and side in ("Top","Bottom","Left","Right"):
        direction = {"Top":"FromBottom","Bottom":"FromTop","Left":"FromRight","Right":"FromLeft"}[side]
        obj.LeaderOrientation = getattr(ann.LeaderOrientation, direction)
    return obj


def _dimension_read(obj, item):
    _, ann, _ = _nx()
    measured = float(obj.ComputedSize)
    dtype = item["dim_type"]
    result = {"computed_size":measured,"tolerance_type":str(obj.ToleranceType)}
    if dtype == "Chamfer":
        from nx_annotation_text import text_components
        require(isinstance(obj, ann.ChamferDimension), "Chamfer dimension must use native ChamferDimensionBuilder")
        with editing(obj.OwningPart.Dimensions.CreateChamferDimensionBuilder(obj)) as b:
            style = b.Style.DimensionStyle
            expected = ann.ChamferForm.SizeAngle if item.get("chamfer_form") == "SizeAngle" else ann.ChamferForm.Symbol
            require(style.ChamferForm == expected, "Native chamfer format changed after saving")
        result["chamfer_text"] = " ".join(s for row in text_components(obj.OwningPart,obj) for s in row["text"])
    limits = limits_at_measurement(item,measured)
    if item.get("is_ted"):
        require(obj.ToleranceType == ann.ToleranceType.Basic, "Missing native TED")
    elif item.get("is_reference"):
        if hasattr(ann,"ReferenceIncludeType"):
            collection = obj.OwningPart.Dimensions
            if isinstance(obj,ann.BaseAngularDimension):
                factory = collection.CreateAngularDimensionBuilder
            elif "Chamfer" in type(obj).__name__:
                factory = collection.CreateChamferDimensionBuilder
            elif type(obj).__name__ == "HoleCalloutDimension":
                factory = collection.CreateHoleCalloutDimensionBuilder
            elif type(obj).__name__ in ("DiameterDimension","HoleDimension","RadiusDimension"):
                factory = collection.CreateRadialDimensionBuilder
            else:
                factory = collection.CreateLinearDimensionBuilder
            with editing(factory(obj)) as builder:
                style = builder.Style.DimensionStyle
                require(style.ShowAsReferenceDimension and
                        style.DimensionReferenceIncludeType == ann.ReferenceIncludeType.ValuePrefixTolerance,
                        "Missing native reference display or inclusion of size prefix")
        else:
            require(obj.ReferenceDimensionFlag, "Missing reference dimension flag")
        result["is_reference"] = True
    elif item.get("iso_fit_code"):
        letter, grade = fit_parts(item["iso_fit_code"])
        require(obj.ToleranceType == fit_enum(ann.ToleranceType) and obj.LimitFitDeviation == letter
                and obj.LimitFitGrade == grade, "Native ISO fit letter, grade or type does not match")
        result["iso_fit_code"] = obj.LimitFitDeviation + str(obj.LimitFitGrade)
        require(result["iso_fit_code"] == item["iso_fit_code"],"NX changed the ISO fit designation")
        result["absolute_limits"] = [measured+float(obj.LowerMetricToleranceValue),
                                     measured+float(obj.UpperMetricToleranceValue)]
        require(result["absolute_limits"][1] > result["absolute_limits"][0],
                "NX did not resolve a positive ISO fit tolerance band")
    if limits is not None and not item.get("iso_fit_code"):
        require(obj.ToleranceType in (ann.ToleranceType.BilateralOneLine,ann.ToleranceType.BilateralTwoLines),
                "Missing or unexpected deviation type")
    if limits is not None and not (item.get("is_reference") or item.get("is_ted")):
        hi = float(obj.UpperMetricToleranceValue)
        lo = -hi if obj.ToleranceType == ann.ToleranceType.BilateralOneLine else float(obj.LowerMetricToleranceValue)
        near(measured+lo, item["nominal"]+item["lower_tol"], "native lower size limit")
        near(measured+hi, item["nominal"]+item["upper_tol"], "native upper size limit")
        result["absolute_limits"] = [measured+lo,measured+hi]
    text = obj.GetAppendedText()
    after_text = "".join(text.GetAfterText())
    for tok in _size_modifier_tokens(item):
        require(tok in after_text, "ISO size modifier '{}' missing after save".format(tok))
    if item.get("count_prefix") and item["count_prefix"] > 1:
        require("{}x".format(item["count_prefix"]) in "".join(text.GetBeforeText()),"Pattern count prefix missing")
    return result


def _hole_read(part, obj, item, feature, geo, faces):
    from nx_annotation_text import text_components
    from nx_hole_callouts import insert_text
    from nx_notes import _plain

    _, ann, _ = _nx()
    native = _native_hole_callout(part.Dimensions, item)
    require(type(obj).__name__ in ("HoleDimension", "HoleCalloutDimension"), "Missing native hole dimension")
    if native:
        projected = geo.candidates(feature, item)
        package, occurrence = source_package([f for c in projected for f in c["faces"]], feature)
        with editing(part.Dimensions.CreateHoleCalloutDimensionBuilder(obj)) as b:
            saved = b.Measurement.PartOccurrence
            require(saved is not None and occurrence is not None and saved.Tag == occurrence.Tag,
                    "Hole callout lost its master-model occurrence")
            associated = b.FirstAssociativity.Value
            require(associated is not None and associated.Tag == package.Tag,
                    "Hole callout lost its native Hole Package feature")
    else:
        package, _ = source_package(faces, feature)
    values = package_values(package)
    check_target(item, values, feature, package)
    suffix = insert_text(item)
    after = ""
    if suffix or not native:
        appended = obj.GetAppendedText()
        try:
            after = _plain("".join(appended.GetAfterText())).strip()
        finally:
            if hasattr(appended, "Dispose"):
                appended.Dispose()
    if suffix:
        require(after.endswith(suffix), "Native hole dimension lost its installed insert length")
    process = {"insert_callout_readback": after} if suffix else {}
    if native:
        plotted = [_plain(s) for row in text_components(part,obj) for s in row["text"]]
        numeric = [float(line.strip()) for line in plotted if re.fullmatch(r"[+-]?\d+(?:\.\d+)?",line.strip())]
        required = [values[key] for key in ("diameter", "depth", "counterbore_diameter", "counterbore_depth",
                                            "countersink_diameter", "countersink_angle", "thread_depth")
                    if key in values and not (key == "diameter" and "thread" in values)]
        for value in required:
            index = next((i for i, candidate in enumerate(numeric) if abs(candidate-value) <= EPS), None)
            require(index is not None, "Native hole callout missing plotted value {} in {}".format(value, plotted))
            numeric.pop(index)
        if values.get("thread"):
            text = "".join(plotted).replace(" ", "").replace("x", "×")
            require(values["thread"] in text and (not item.get("iso_fit_code") or item["iso_fit_code"] in text),
                    "Native hole callout lost the metric thread designation")
        if values.get("through"):
            require("通孔" in "".join(plotted), "Native hole callout lost the through-hole designation")
        return dict(process, hole_callout_mode="hole_package", hole_callout_text=plotted, hole_values=values,
                    computed_size=float(obj.ComputedSize), tolerance_type=str(obj.ToleranceType))
    expected = _plain(supplementary_text(values, item.get("iso_fit_code") if item["dim_type"] == "Thread" else None,
                                         bool(suffix))).strip()
    require(expected in after,"Native one-arrow hole dimension lost its supplementary callout")
    size = item if item["dim_type"] != "Thread" else dict(item, dim_type="Diameter", nominal=values["diameter"], iso_fit_code=None)
    return dict(_dimension_read(obj,size), hole_callout_mode="one_arrow_diameter",
                hole_callout_text=after, hole_values=values, **process)


def _geometry_view(item, feature, geometry):
    vid = item.get("view_id")
    if vid is None:
        viable = []
        for key,geo in geometry.items():
            try:
                geo.candidates(feature,item)
            except VerificationError:
                continue
            viable.append(key)
        vid = choose_one(viable,"roughness view")
    require(vid in geometry,"Missing planned view {}".format(vid))
    return geometry[vid]


def _view_bounds(view_geometry):
    from layout_and_scale import Rect2D
    from nx_geom_map import arc_support_extent
    from nx_views import measured_orientation
    points = []
    for c in view_geometry.curves:
        points.extend([c["start"],c["end"]])
        if c["type"] == "arc":
            left, right = arc_support_extent(c, (1., 0.))
            bottom, top = arc_support_extent(c, (0., 1.))
            points.extend([(left, bottom), (right, top)])
    view, uf = view_geometry.view, view_geometry.uf
    if type(view).__name__ == "DetailView":
        with editing(view.OwningPart.DraftingViews.CreateDetailViewBuilder(view)) as builder:
            parent = builder.Parent.View.Value
            r = norm(coordinates(builder.BoundaryPoint1.Coordinates), coordinates(builder.BoundaryPoint2.Coordinates))
            r *= measured_orientation(uf, view)[0] / measured_orientation(uf, parent)[0]
        x,y = uf.Draw.AskDrawingRefPt(view.Tag)[:2]
        points.extend([(x-r,y-r),(x+r,y+r)])
    return Rect2D(min(p[0] for p in points),min(p[1] for p in points),
                  max(p[0] for p in points),max(p[1] for p in points))


def _locators(layout, profile, geometry, list_box=None):
    from layout_and_scale import Rect2D, QuadrantLayoutPlanner
    from nx_sheets import native_view_mark_obstacles, section_letter_rows
    sheet = profile["sheet_a3_mm"]
    bounds = Rect2D(sheet["margin_left"],sheet["margin_bottom"],sheet["width"]-sheet["margin_right"],
                    sheet["height"]-sheet["margin_top"])
    obstacles = [Rect2D(**sheet[k]).inflated(2.) for k in ("title_block_obstacle","general_notes_zone")]
    obstacles.extend(native_view_mark_obstacles(geometry))
    if list_box:
        obstacles.append(list_box)
    first = next(iter(geometry.values()))
    markers = section_letter_rows(first.view.OwningPart, first.uf, first.uf.Draw.AskCurrentDrawing())
    obstacles.extend(Rect2D(**row["text_bbox_mm"]).inflated(1.) for row in markers.values())
    rects = {key:_view_bounds(g) for key,g in geometry.items()}
    occupied = []
    return {k:QuadrantLayoutPlanner(r,bounds,obstacles+[other.inflated(3.) for j,other in rects.items() if k != j],
                                    shared_occupied=occupied) for k,r in rects.items()}


def _oriented_box(x, y, width, height, angle):
    from layout_and_scale import Rect2D
    c, s = math.cos(angle), math.sin(angle)
    corners = [(x + u*c - v*s, y + u*s + v*c)
               for u in (0.,width) for v in (-height,0.)]
    return Rect2D(min(p[0] for p in corners),min(p[1] for p in corners),
                  max(p[0] for p in corners),max(p[1] for p in corners))


def _text_box(uf,obj):
    upper_left,width,height = uf.Drf.AskAnnotationTextBox(obj.Tag)
    require(width>0. and height>0.,"NX returned an empty annotation text box")
    # UF returns lengths along the annotation axes, not along the sheet axes.
    # TextComponent.GetAngle() is in radians, including the displayed angle of
    # a radial dimension. It is available from NX 12 onward.
    data = obj.OwningPart.Annotations.CreateComponentData(obj)
    components = []
    try:
        components = data.GetTextComponents()
        angle = components[0].GetAngle() if components else 0.
        return _oriented_box(upper_left[0],upper_left[1],width,height,angle)
    finally:
        for resource in list(components)+[data]:
            if hasattr(resource,"Dispose"):
                resource.Dispose()


def _leader_endpoints(obj, solid_datum=False):
    """Return the actual sheet-space attachment and arrow points of a straight leader."""
    _,ann,_ = _nx()
    data = obj.OwningPart.Annotations.CreateComponentData(obj)
    lines,arrows = [],[]
    try:
        lines = data.GetLineComponents()
        arrows = data.GetArrowComponents()
        segments = [c for c in lines if c.Type == ann.LineComponent.LineType.Leader]
        if len(segments)!=1 or len(arrows)!=1:
            return None
        if solid_datum:
            filled = getattr(ann.ArrowheadType,"FilledDatumArrow",None)
            require(filled is not None and arrows[0].Type == filled, "Datum triangle is not a native filled datum arrow")
        tip = coordinates(arrows[0].Origin)[:2]
        endpoints = [coordinates(p)[:2] for p in (segments[0].StartPoint,segments[0].EndPoint)]
        return max(endpoints,key=lambda p:norm(p,tip)),tip
    finally:
        for resource in list(lines)+list(arrows)+[data]:
            if hasattr(resource,"Dispose"):
                resource.Dispose()


def _orthogonal_frame_geometry(part, obj, box, expected_side=None):
    from nx_annotation_layout import frame_leader_side
    from nx_line_audit import native_lines

    ends = _leader_endpoints(obj)
    require(ends is not None, "Control frame needs one native arrow and one straight leader")
    join, tip = ends
    side = frame_leader_side(box, join, tip)
    require(side is not None and expected_side in (None, side),
            "Control frame must join the {} edge midpoint: join {}, arrow {}, frame {}".format(
                expected_side or "facing",join,tip,box.to_dict()))
    require(not any(l["type"] in ("Stub", "Jog", "NarrowLeader")
                    and norm(l["start"], l["end"]) > .08 for l in native_lines(part, obj)),
            "Control-frame leader has an extra segment")
    return {"side":side, "tip_mm":list(tip), "join_mm":list(join)}


def _datum_triangle_box(obj):
    from layout_and_scale import Rect2D

    ends = _leader_endpoints(obj,solid_datum=True)
    require(ends is not None,"Cannot measure the native datum triangle")
    join,tip = ends
    prefs = obj.GetLineAndArrowPreferences()
    try:
        size = float(prefs.ArrowheadLength)
    finally:
        if hasattr(prefs,"Dispose"):
            prefs.Dispose()
    axis = max((0,1),key=lambda i:abs(join[i]-tip[i]))
    base = list(tip)
    size = min(max(3.5,size),norm(join,tip))
    base[axis] += math.copysign(size,join[axis]-tip[axis])
    corners = [tip]+[tuple(base[i]+(0. if i==axis else s*size*.65) for i in (0,1)) for s in (-1.,1.)]
    x,y = zip(*corners)
    return Rect2D(min(x),min(y),max(x),max(y)).inflated(.35).to_dict()


def _frame_station_geometry(part, obj, box, parent, mode):
    from nx_annotation_layout import frame_station_valid
    from nx_line_audit import native_arrows, native_lines

    station = _orthogonal_frame_geometry(part, obj, box)
    surface = mode == "EXT_LINE_OFFSET"
    require(frame_station_valid(native_arrows(part,parent), native_lines(part,parent),
                                station["tip_mm"], station["side"], surface),
            "Frame misses its size arrow or the separated cylindrical-surface extension")
    station["mode"] = mode if surface else "DIM_LINE_ALIGNED"
    return station


def _build_station_frame(part, uf, item, parent_id, mode, required_side, planner, objects, items):
    from layout_and_scale import Rect2D, _draw_path_hits_box
    from nx_annotation_layout import SIDES, frame_join, size_stations
    from nx_annotation_text import native_basic_frames
    from nx_line_audit import crossings, line_conflicts, native_arrows, native_lines

    nx, ann, _ = _nx()
    parent = objects[parent_id]
    arrows, lines = native_arrows(part,parent), native_lines(part,parent)
    sites = size_stations(arrows,lines,mode=="EXT_LINE_OFFSET")
    reservation = (items[parent_id].get("linear_layout") or {}).get("frame_stations",{}).get(item["gdt_id"])
    if reservation:
        expected_tip,expected_side,expected_gap = reservation
        sites.sort(key=lambda s:(s[1]!=expected_side,norm(s[0],expected_tip)))
    drawn = {}
    for key,other in objects.items():
        ink = native_lines(part,other)
        info = items[key]
        drawn[key] = {"text_bbox_mm":_text_box(uf,other).to_dict(),"lines":ink,
                      "frames":native_basic_frames(part,other,ink),"view_id":info["view_id"],
                      "linear":info.get("linear_layout"),"frame_station":info.get("frame_station"),
                      "parent_dimension":info.get("frame_parent") or info.get("native_datum_parent"),
                      "datum_mode":info.get("datum_mode"),"datum_tip":info.get("datum_tip")}
    reserved = [p for o in objects.values() if type(o).__name__ in ("DraftingDatum","DraftingFcf")
                for p in native_arrows(part,o)]
    obj = None
    length = None
    height = 7.
    failure = "no compatible native arrow or extension"
    for tip,side in sites:
        if required_side not in (None,side) or any(norm(tip,p)<2. for p in reserved):
            continue
        axis, sign = SIDES[side]
        gaps = (5.,8.,12.,18.,25.)
        if reservation:
            gaps = (expected_gap,)+tuple(g for g in gaps if g!=expected_gap)
        for gap in gaps:
            width = length if length is not None else 24.+9.*len(item["datums"])
            half = (width/2.,height/2.) if axis==0 else (height/2.,width/2.)
            xy = list(tip)
            xy[axis] += sign*(gap+half[axis])
            bounds = Rect2D(xy[0]-half[0],xy[1]-half[1],xy[0]+half[0],xy[1]+half[1])
            if length is not None and (not planner._within_sheet(bounds) or planner._has_collision(bounds)
                    or any(_draw_path_hits_box(tip,frame_join(bounds,side),r)
                           for r in [planner.view_bbox]+planner.obstacles[1:]+planner.occupied)):
                failure = "frame or connector does not fit on the available side of the size"
                continue
            with editing(_symbol_builder(part,"fcf",obj)) as b:
                if obj is None:
                    _frame(b,part,item,True)
                    b.Origin.Anchor = ann.OriginBuilder.AlignmentPosition.MidCenter
                    leader = part.Annotations.CreateLeaderData()
                    b.Leader.Leaders.Append(leader)
                else:
                    leader = b.Leader.Leaders.FindItem(0)
                _frame_leader_style(b,leader,ann,side)
                leader.Arrowhead = ann.LeaderData.ArrowheadType.FilledArrow
                leader.Leader.SetValue(parent,part.Views.WorkView,nx.Point3d(*tip,0.))
                b.Origin.OriginPoint = nx.Point3d(*xy,0.)
                result = native_commit(b)
            if obj is None:
                obj = result
            _bind_origin_to_dimension(uf,obj,parent,xy)
            updated("Measure the native feature control frame at the selected size station")
            box = _text_box(uf,obj)
            length,height = (box.width,box.height) if axis==0 else (box.height,box.width)
            xy[axis] = tip[axis] + sign*(gap+length/2.)
            _translate_annotation(part,obj,"fcf",xy[0]-box.center[0],xy[1]-box.center[1])
            updated("Align the frame edge with its native arrow")
            box = _text_box(uf,obj)
            if not planner._within_sheet(box) or planner._has_collision(box):
                failure = "measured native frame footprint is occupied"
                continue
            try:
                geometry = _frame_station_geometry(part,obj,box,parent,mode)
            except VerificationError as exc:
                failure = str(exc)
                continue
            drawn["candidate"] = {"text_bbox_mm":box.to_dict(),"lines":native_lines(part,obj),
                                  "parent_dimension":parent_id,"frame_station":geometry,"view_id":item["view_id"]}
            if crossings(drawn,"candidate") or next(line_conflicts(drawn,"candidate"),None):
                failure = "native frame connector crosses other annotations"
                continue
            planner.occupied.append(box)
            return obj,box,side,geometry
    raise VerificationError("No clear feature control frame station on {}: {}".format(parent_id,failure))


def _adjacent_to_dimension(planner, uf, parent, width, height, linear=None):
    slot = _frame_slot(planner,_text_box(uf,parent),width,height,linear)
    if slot is not None:
        rect,side = slot
        planner.occupied.append(rect)
        return rect.xmin,rect.ymax,side
    return None


def _frame_slot(planner, box, width, height, linear=None):
    from layout_and_scale import Rect2D
    from nx_annotation_layout import _frame_offsets, frame_side
    for left,bottom in _frame_offsets(Rect2D(0.,0.,width,height),box,linear):
        rect = Rect2D(left,bottom,left+width,bottom+height)
        if planner._within_sheet(rect) and not planner._has_collision(rect):
            return rect,frame_side(linear)
    return None


def _place_dimension_group(part,planner,uf,parent,width,height):
    from layout_and_scale import Rect2D
    initial = _text_box(uf,parent)
    occupied = next((r for r in planner.occupied if r.to_dict()==initial.to_dict()),None)
    require(occupied is not None,"Missing occupied parent dimension rectangle")
    planner.occupied.remove(occupied)
    steps = [(x,y) for x in range(-10,11) for y in range(-10,11)]
    origin = parent.AnnotationOrigin
    for x,y in sorted(steps,key=lambda p:(p[0]**2+p[1]**2,abs(p[0]))):
        dx,dy = 6.*x,6.*y
        region = Rect2D(initial.xmin+dx,initial.ymin+dy,initial.xmax+dx,initial.ymax+dy)
        if not planner._within_sheet(region) or planner._has_collision(region):
            continue
        if _frame_slot(planner,region,width,height) is None:
            continue
        nx,_,_ = _nx()
        parent.AnnotationOrigin = nx.Point3d(origin.X+dx,origin.Y+dy,origin.Z)
        updated("Move the parent dimension and control frame as a group")
        actual = _text_box(uf,parent)
        if planner._within_sheet(actual) and not planner._has_collision(actual):
            slot = _frame_slot(planner,actual,width,height)
            if slot is not None:
                planner.occupied.append(actual)
                return slot
    parent.AnnotationOrigin = origin
    updated("Restore parent dimension after layout search")
    planner.occupied.append(initial)
    raise VerificationError("No collision-free position for the parent dimension and its frame")


def _translate_annotation(part, obj, kind, dx, dy):
    nx,_,uf = _nx()
    if kind != "dimension":
        import NXOpen.UF as uf_api
        assoc, origin = uf.Drf.AskAssociativeOrigin(obj.Tag)
        if assoc.OriginType == uf_api.Drf.AssociativeOriginType.ORIGIN_OFFSET_FROM_TEXT:
            owner = next(d for d in part.Dimensions if d.Tag == assoc.OffsetAnnotation)
            height = owner.GetLetteringPreferences().GetDimensionText().Size
            assoc.XOffsetFactor += dx/height
            assoc.YOffsetFactor += dy/height
            uf.Drf.SetAssociativeOrigin(obj.Tag,assoc,[origin[0]+dx,origin[1]+dy,origin[2]])
            return
    origin = obj.AnnotationOrigin
    obj.AnnotationOrigin = nx.Point3d(origin.X+dx,origin.Y+dy,origin.Z)


def _check_shift(shift,origin,box):
    """NX can accept a requested origin while snapping a text component back."""
    displacement = shift["requested_mm"]
    for label,actual in (("origin",origin),("text_center",box.center)):
        before = shift["baseline_"+label+"_mm"]
        measured = [actual[i]-before[i] for i in (0,1)]
        shift["measured_"+label+"_shift_mm"] = measured
        require(math.hypot(measured[0]-displacement[0],measured[1]-displacement[1]) <= .15,
                "Native SHIFT {} requested {}, measured {} mm".format(label,displacement,measured))


def _retarget_shifted_datum(part,obj,curve,geo,side,tip,shift):
    """Move a perpendicular datum's attachment along the same projected edge."""
    if curve is None or curve["type"]!="line" or tip is None:
        return False
    axis = 1 if side in ("Left","Right") else 0
    span = curve["end"][axis]-curve["start"][axis]
    if abs(span)<EPS or abs(shift[axis])<EPS:
        return False
    fraction = (tip[axis]+shift[axis]-curve["start"][axis])/span
    if not 0. <= fraction <= 1.:
        return False
    point = [s+fraction*(e-s) for s,e in zip(curve["model_start"],curve["model_end"])]
    nx,_,_ = _nx()
    with editing(_symbol_builder(part,"datum",obj)) as b:
        leaders = b.Leader.Leaders
        require(leaders.Length==1,"Cannot shift datum without its native geometry leader")
        old = leaders.FindItem(0)
        leader = part.Annotations.CreateLeaderData()
        leader.Arrowhead,leader.TerminatorType = old.Arrowhead,old.TerminatorType
        leader.StubSide,leader.VerticalAttachment = old.StubSide,old.VerticalAttachment
        leader.StubSize,leader.LeaderPerpendicular = old.StubSize,old.LeaderPerpendicular
        leader.Leader.SetValue(curve["obj"],geo.view,nx.Point3d(*point))
        leaders.Clear(nx.ObjectList.DeleteOption.Delete)
        leaders.Append(leader)
        b.Commit()
    updated("Move datum attachment on its original model edge")
    return True


def _position_radial(part,geo,obj,circle,alternatives,planner,objects,items,quad,edit,group):
    from layout_and_scale import Rect2D, _draw_path_hits_box, segment_contact
    from nx_annotation_layout import SIDES
    from nx_annotation_text import dimension_presentation, native_basic_frames, self_text_hits
    from nx_line_audit import _stroke_paths, crossings, line_conflicts, native_lines, parallel_radial_contact
    from nx_sheets import section_letter_rows, section_stroke_rows

    nx,_,_ = _nx()
    uf = geo.uf
    planner.occupied.pop()
    radius = circle["radius"]*_scale(uf,geo.view)
    current = coordinates(obj.AnnotationOrigin)
    initial = _text_box(uf,obj)
    text_length = initial.width
    prefs = obj.GetLineAndArrowPreferences()
    original_length = float(prefs.TextToLineDistance)
    lines = native_lines(part,obj)
    stem = next(l for l in lines if l["type"]=="Leader")
    landing = next(l for l in lines if l["type"]=="Stub")
    reach = max(0.,norm(stem["start"],stem["end"])-original_length)
    above = initial.ymax-landing["start"][1]
    drawn = {}
    for key,other in objects.items():
        if other.Tag == obj.Tag:
            continue
        data = items[key]
        if data.get("status")!="created":
            continue
        ink = native_lines(part,other)
        drawn[key] = {"text_bbox_mm":_text_box(uf,other).to_dict(),"lines":ink,
                      "frames":native_basic_frames(part,other,ink),"linear":data.get("linear_layout"),
                      "view_id":data["view_id"],"frame_station":data.get("frame_station"),
                      "radial":data.get("radial",False),
                      "stacked_radial_parent":data.get("stacked_radial_parent"),
                      "datum_triangle_bbox_mm":data.get("datum_triangle_bbox_mm"),
                      "parent_dimension":data.get("frame_parent") or data.get("native_datum_parent")}
    sheet = uf.Draw.AskCurrentDrawing()
    drawn.update(section_letter_rows(part,uf,sheet))
    drawn.update(section_stroke_rows(part,uf,sheet))
    strokes = [seg for row in drawn.values() for line in row["lines"] for seg in _stroke_paths(line)
               if line["type"]!="Tolerance"]
    bounds = planner.view_bbox
    sides = [quad] if edit.get("action")=="FLIP_QUADRANT" else [quad]+[s for s in SIDES if s!=quad]
    rays = []
    others = planner.obstacles[1:]
    for member in [circle]+[m for m in alternatives if m["obj"].Tag!=circle["obj"].Tag]:
        cx,cy = member["center"][:2]
        for side in sides:
            axis,sign = SIDES[side]
            for degrees in (0.,6.,-6.,12.,-12.,18.,-18.,24.,-24.,30.,-30.,36.,-36.,48.,-48.,60.,-60.,72.,-72.):
                phi = math.radians(degrees)
                u = (sign*math.cos(phi),math.sin(phi)) if axis==0 else (math.sin(phi),sign*math.cos(phi))
                distances = [(edge-c)/d for edge,c,d in (
                    (bounds.xmax if u[0]>0 else bounds.xmin,cx,u[0]),
                    (bounds.ymax if u[1]>0 else bounds.ymin,cy,u[1])) if abs(d)>EPS]
                exit_radius = max(radius,min(distances))
                tip = (cx+radius*u[0],cy+radius*u[1])
                for gap in (4.,6.,8.,11.,15.,21.,32.,48.,65.):
                    dist = exit_radius+gap
                    x,y = (cx+dist*u[0],cy+dist*u[1])
                    sign_x = 1. if u[0]>=0. else -1.
                    end = (x+sign_x*(text_length+prefs.StubLength),y)
                    left,right = sorted((x+sign_x*prefs.StubLength,end[0]))
                    box = Rect2D(left,y+above-initial.height,right,y+above)
                    if not planner._within_sheet(box) or planner._has_collision(box):
                        continue
                    if group and _frame_slot(planner,box,*group) is None:
                        continue
                    paths = [(tip,(x,y)),((x,y),end)]
                    if any(_draw_path_hits_box(a,b,r) for a,b in paths for r in others+planner.occupied):
                        continue
                    score = (sum(any(segment_contact(p,q,a,b) or parallel_radial_contact(p,q,a,b) for p,q in paths)
                                 or _draw_path_hits_box(a,b,box) for a,b in strokes),
                             dist + 5.*(side!=quad))
                    # The subject's radial stem and the horizontal landing
                    # have separate native length preferences.
                    request = (end[0],y+above)
                    length = max(1.,dist-radius-reach)
                    rays.append((score,request,side,length,member))
    rays.sort(key=lambda r:r[0])
    distinct, spare, seen = [],[],set()
    for ray in rays:
        _,position,side,_,member = ray
        key = side,member["obj"].Tag,round(position[0]/8.),round(position[1]/8.)
        (spare if key in seen else distinct).append(ray)
        seen.add(key)
    proposals = [(current[:2],quad,original_length,circle)]+[r[1:] for r in (distinct+spare)[:220]]
    best = None
    rejected = {}
    selected = [circle["obj"].Tag]

    def move(position, length, member):
        if member["obj"].Tag!=selected[0]:
            factory = (part.Dimensions.CreateHoleCalloutDimensionBuilder if type(obj).__name__=="HoleCalloutDimension"
                       else part.Dimensions.CreateRadialDimensionBuilder)
            with editing(factory(obj)) as builder:
                builder.FirstAssociativity.SetValue(*_snap(member,geo.view))
                builder.Commit()
            selected[0] = member["obj"].Tag
        prefs.TextToLineDistance = length
        obj.SetLineAndArrowPreferences(prefs)
        obj.AnnotationOrigin = nx.Point3d(*position,0.)

    for position,side,length,member in proposals:
        move(position,length,member)
        updated("Measure the projected radial text and its line")
        box = _text_box(uf,obj)
        axis, sign = SIDES[side]
        edge = {"Left":bounds.xmin,"Right":bounds.xmax,"Bottom":bounds.ymin,"Top":bounds.ymax}[side]
        if not planner._within_sheet(box) or planner._has_collision(box) or (
                edit.get("action")=="FLIP_QUADRANT" and sign*(box.center[axis]-edge)<0.):
            rejected["text position"] = (position,box.to_dict())
            continue
        frame_slot = _frame_slot(planner,box,*group) if group else None
        if group and frame_slot is None:
            rejected["group position"] = (position,box.to_dict())
            continue
        try:
            dimension_presentation(part,obj)
        except VerificationError as exc:
            rejected.setdefault(str(exc),box.to_dict())
            continue
        ink = native_lines(part,obj)
        drawn["candidate"] = {"text_bbox_mm":box.to_dict(),"lines":ink,"radial":True,
                              "frames":native_basic_frames(part,obj,ink)}
        if frame_slot is not None:
            drawn["candidate-frame"] = {"text_bbox_mm":frame_slot[0].to_dict(),"lines":[],
                                        "stacked_radial_parent":"candidate"}
        conflicts = crossings(drawn,"candidate")+list(line_conflicts(drawn,"candidate"))
        if frame_slot is not None:
            conflicts.extend(hit for hit in crossings(drawn,"candidate-frame")
                             if hit["region"]!="radial_frame_gap")
        score = (len(conflicts),norm(box.center,member["center"]))
        if not self_text_hits(part,obj) and (best is None or score<best[0]):
            best = score,position,side,length,member
            if not conflicts:
                break
    if best is not None:
        _,position,side,length,member = best
        move(position,length,member)
    if hasattr(prefs,"Dispose"):
        prefs.Dispose()
    require(best is not None,"No clear native position for the horizontal radial landing ({} rays, {})".format(
        len(rays),rejected))
    updated("Position radial text on the measured single size line")
    box = _text_box(uf,obj)
    require(planner._within_sheet(box) and not planner._has_collision(box),
            "Native radial text moved into an occupied paper position")
    planner.occupied.append(box)
    return box,side,member


def _position_text(part,uf,obj,kind,planner,anchor,quad,edit,parent=None,leader_tip=None,parent_linear=None):
    """Replace the provisional footprint with NX's live text bounds."""
    nx,ann,_ = _nx()
    planner.occupied.pop()
    if parent is not None and not edit:
        box = _text_box(uf,obj)
        target = _frame_slot(planner,_text_box(uf,parent),box.width,box.height,parent_linear)
        if target is None:
            require(not parent_linear,"No control frame fits below the fixed linear dimension")
            target = _place_dimension_group(part,planner,uf,parent,box.width,box.height)
        target,quad = target
        left,top = target.xmin,target.ymax
        for attempt in range(5):
            dx,dy = left-box.xmin,top-box.ymax
            if math.hypot(dx,dy) <= .1:
                break
            _translate_annotation(part,obj,kind,dx,dy)
            updated("Stack frame beside its parent dimension")
            box = _text_box(uf,obj)
        require(math.hypot(left-box.xmin,top-box.ymax) <= .1 and
                planner._within_sheet(box) and not planner._has_collision(box),
                "Native frame failed to align with its parent dimension")
        planner.occupied.append(box)
        return box,quad
    if leader_tip is not None:
        from layout_and_scale import Rect2D
        box = _text_box(uf,obj)
        # The leader attaches to the middle of the frame edge. The creation
        # origin is at its upper-left, so a tip-aligned origin alone is skewed.
        horizontal = quad in ("Left","Right")
        sign = -1. if quad in ("Left","Bottom") else 1.
        ends = _leader_endpoints(obj)
        if ends is not None:
            attachment,tip = ends
            # A datum with a vertical leader can still attach at the left or
            # right side of its frame. Use NX's display segments directly.
            aligned_x = box.center[0]+tip[0]-attachment[0]
            aligned_y = box.center[1]+tip[1]-attachment[1]
        else:
            aligned_x,aligned_y = leader_tip
        for extra in (0.,4.,8.,12.,18.,26.,36.):
            x = box.center[0]+sign*extra if horizontal else aligned_x
            y = aligned_y if horizontal else box.center[1]+sign*extra
            dx,dy = x-box.center[0],y-box.center[1]
            target = Rect2D(box.xmin+dx,box.ymin+dy,box.xmax+dx,box.ymax+dy)
            if not planner._within_sheet(target) or planner._has_collision(target):
                continue
            _translate_annotation(part,obj,kind,dx,dy)
            updated("Align native leader to the projected attachment point")
            actual = _text_box(uf,obj)
            if planner._within_sheet(actual) and not planner._has_collision(actual):
                planner.occupied.append(actual)
                return actual,quad
            box = actual
    directions = {"HorizontalDimension":("Top","Bottom"),"VerticalDimension":("Right","Left")}
    supported = directions.get(type(obj).__name__)
    angular = type(obj).__name__ in ("MinorAngularDimension","MajorAngularDimension")
    parallel = type(obj).__name__ == "ParallelDimension"
    if angular and abs(obj.ComputedSize-180.) <= EPS:
        box = _text_box(uf,obj)
        if planner._within_sheet(box) and not planner._has_collision(box):
            planner.occupied.append(box)
            return box,quad
        assoc = obj.GetFirstAssociativity()
        try:
            line,view = assoc.FirstObject,assoc.ObjectView
            vertex = uf.View.MapModelToDrawing(view.Tag,list(coordinates(line.StartPoint)))
            end = uf.View.MapModelToDrawing(view.Tag,list(coordinates(line.EndPoint)))
        finally:
            if hasattr(assoc,"Dispose"):
                assoc.Dispose()
        vx,vy = end[0]-vertex[0],end[1]-vertex[1]
        length = math.hypot(vx,vy)
        require(length>EPS,"Cannot project the native angular support")
        normal = (-vy/length,vx/length)
        sign = 1 if sum((box.center[i]-vertex[i])*normal[i] for i in (0,1))>=0 else -1
        span = int(math.hypot(planner.sheet_bounds.width,planner.sheet_bounds.height))
        # A straight-angle value can only move on its native perpendicular
        # bisector. Test the actual text after moving the dimension rather
        # than looking for an independently movable text rectangle.
        for radius in range(max(5,int(length)),span,3):
            for direction in (sign,-sign):
                x,y = (vertex[i]+direction*radius*normal[i] for i in (0,1))
                if not (planner.sheet_bounds.xmin<=x<=planner.sheet_bounds.xmax and
                        planner.sheet_bounds.ymin<=y<=planner.sheet_bounds.ymax):
                    continue
                obj.AnnotationOrigin = nx.Point3d(x,y,0.)
                trial = _text_box(uf,obj)
                if planner._within_sheet(trial) and not planner._has_collision(trial):
                    updated("Position native straight-angle dimension on its bisector")
                    trial = _text_box(uf,obj)
                    if planner._within_sheet(trial) and not planner._has_collision(trial):
                        planner.occupied.append(trial)
                        return trial,quad
        raise VerificationError("No free straight-angle text position on either native bisector")
    if parallel:
        a1,a2 = obj.GetFirstAssociativity(),obj.GetSecondAssociativity()
        try:
            p1,p2 = coordinates(a1.PickPoint),coordinates(a2.PickPoint)
            view = a1.ObjectView
            if view is not None:
                p1,p2 = [uf.View.MapModelToDrawing(view.Tag,list(p)) for p in (p1,p2)]
                supported = ("Top","Bottom") if abs(p1[0]-p2[0])>abs(p1[1]-p2[1]) else ("Right","Left")
        finally:
            for assoc in (a1,a2):
                if hasattr(assoc,"Dispose"):
                    assoc.Dispose()
    history = []
    rejected_positions = []
    for attempt in range(8):
        box = _text_box(uf,obj)
        history.append(box.to_dict())
        if planner._within_sheet(box) and not planner._has_collision(box):
            planner.occupied.append(box)
            return box,quad
        if angular and not edit and attempt < 2:
            vx,vy = box.center[0]-anchor[0],box.center[1]-anchor[1]
            length = math.hypot(vx,vy)
            if length>EPS:
                span = math.hypot(planner.view_bbox.width,planner.view_bbox.height)/2 + 10. + 8.*attempt
                ox,oy = anchor[0]+vx*span/length,anchor[1]+vy*span/length
                if abs(obj.ComputedSize-180.) <= EPS:
                    obj.AnnotationOrigin = nx.Point3d(ox,oy,0.)
                else:
                    with editing(part.Dimensions.CreateAngularDimensionBuilder(obj)) as b:
                        b.Origin.OriginPoint = nx.Point3d(ox,oy,0.)
                        b.Commit()
                updated("Reposition native angular dimension")
                continue
        quadrants = [quad] if not supported else ([quad] if quad in supported else []) + [q for q in supported if q!=quad]
        if angular and not edit:
            quadrants = [["Top","Bottom","Left","Right"][(attempt-2)%4]]
        if edit.get("action")=="FLIP_QUADRANT":
            quadrants=[quad]
        occupied_count = len(planner.occupied)
        planner.occupied.extend(rejected_positions)
        try:
            for candidate in quadrants:
                try:
                    cx,cy,quad = planner.place(anchor[0],anchor[1],box.width,box.height,candidate,
                                              shift=(edit.get("shift_dx_mm",0.),edit.get("shift_dy_mm",0.)),
                                              required_quadrant=bool(supported) or edit.get("action")=="FLIP_QUADRANT")
                    rejected_positions.append(planner.occupied[-1])
                    break
                except ValueError:
                    if candidate == quadrants[-1]:
                        raise
        finally:
            del planner.occupied[occupied_count:]
        dx,dy = cx-box.center[0],cy-box.center[1]
        if angular and abs(obj.ComputedSize-180.)>EPS:
            with editing(part.Dimensions.CreateAngularDimensionBuilder(obj)) as b:
                b.Origin.OriginPoint = nx.Point3d(cx,cy,0.)
                b.Commit()
        else:
            _translate_annotation(part,obj,kind,dx,dy)
        updated("Reposition native annotation text")
    box = _text_box(uf,obj)
    require(planner._within_sheet(box) and not planner._has_collision(box),
            "Measured text still collides: {} {} -> {}".format(type(obj).__name__,history,box.to_dict()))
    planner.occupied.append(box)
    return box,quad


def build_annotations(part, views, plan, context, layout, profile, patches, report, verify_immediately=True):
    from layout_and_scale import parts_list_zone
    from nx_annotation_text import repair_self_text
    from nx_line_audit import native_arrows, native_lines
    from nx_sheets import hole_center_marks, pitch_circle_members
    _, _, uf = _nx()
    objects = {}
    items = report.setdefault("annotation_items",{})
    features = _features(context)
    planned = list(_records(plan))
    require(len(set(k for _,k,_ in planned)) == len(planned), "Duplicate planned annotation ID")
    if "_pre_annotation_curves" not in report:
        report["_pre_annotation_curves"] = curve_inventory(part)
    updated("Update projected geometry before creating annotations")
    geometry = {k:ViewGeometry(uf,v) for k,v in views.items()}
    pitch = pitch_circle_members(geometry,plan,features)
    report.setdefault("hole_center_marks",{}).update(hole_center_marks(part,geometry,plan,features,True,pitch))
    locate = _locators(layout,profile,geometry,parts_list_zone(plan,profile))
    edits = patches or []
    if isinstance(edits,dict):
        edits = edits.get("layout_patches",list(edits.values()))
    edits = {p["target_id"]:p for p in edits if "target_id" in p}
    aliases = {}
    for kind,ident,item in planned:
        if kind == "finish":
            aliases.setdefault("SF_" + item["feat_id"],[]).append(ident)
    for alias,targets in aliases.items():
        if alias in edits and alias not in targets:
            require(len(targets)==1 and targets[0] not in edits,"Ambiguous surface finish patch: "+alias)
            edits[targets[0]] = edits.pop(alias)
    frame_sizes = _measure_frame_sizes(part,uf,plan)
    linear_layout = _prepare_linear_layout(part,plan,features,geometry,locate,edits,profile,frame_sizes)
    frame_targets = _frame_targets(plan,features)
    attached = {}
    ordered = []
    station_frames = set()
    for rec in planned:
        kind,ident,item = rec
        if ident in frame_targets:
            mode, parent_id = frame_targets[ident]
            if parent_id in linear_layout or mode == "EXT_LINE_OFFSET":
                station_frames.add(ident)
                ordered.append(rec)
            else:
                attached.setdefault(parent_id,[]).append(rec)
        else:
            ordered.append(rec)
    def annotation_order(rec):
        kind,key,item = rec
        feature = features[item["feat_id"]]
        if key in linear_layout:
            return (0,0)
        if key in station_frames:
            return (1,0)
        if kind=="datum":
            return (2,0) if datum_attach(item)!="SURFACE_EDGE" else (3,0)
        if kind=="dimension":
            if item["dim_type"]=="Angle":
                return (4,0) if abs(item["nominal"]-180.)<=EPS else (5,0)
            # A size with a dependent frame needs more room. A singleton or
            # two-hole group has fewer eligible arrow positions than a large pattern.
            return (6,feature.get("count") or 1) if key in attached else (7,0)
        if kind=="fcf":
            return (8,0)
        return (9,0) if feature.get("is_internal") else (10,0)
    ordered.sort(key=annotation_order)
    planned = [row for rec in ordered for row in [rec]+attached.get(rec[1],[])]
    failures = []
    leader_counts = {}
    for kind, ident, item in planned:
        try:
            feature = features[item["feat_id"]]
            geo = _geometry_view(item,feature,geometry)
            vid = next(k for k,v in geometry.items() if v is geo)
            temp = dict(item,view_id=vid)
            # The annotated feature, not the view midpoint, is the layout anchor.
            candidates = geo.candidates(feature,temp)
            anchor = tuple(sum(c["center"][i] for c in candidates)/len(candidates) for i in (0,1))
            patch = edits.get(ident,{})
            # SHIFT is relative to the native unpatched position. Applying it
            # to a provisional rectangle lets NX silently erase one axis.
            e = {} if patch.get("action")=="SHIFT" else patch
            preferred = e.get("new_quadrant") or item.get("quadrant_hint") or "Right"
            frame_station = None
            if ident in station_frames:
                mode, frame_parent = frame_targets[ident]
                require(len(native_arrows(part,objects[frame_parent])) == 2,
                        "Sectional feature control frame requires a two-arrow native size")
                obj,rect,q,frame_station = _build_station_frame(part,uf,temp,frame_parent,mode,
                                                               e.get("new_quadrant"),locate[vid],objects,items)
                x,y = coordinates(obj.AnnotationOrigin)[:2]
            if kind == "dimension" and not e and item.get("quadrant_hint") in (None,"Radial"):
                circle = _radial_candidate(geo,temp,feature,candidates)
                if circle:
                    view_box = locate[vid].view_bbox
                    hx,hy = circle["center"]
                    distances = {"Left":hx-view_box.xmin,"Right":view_box.xmax-hx,
                                 "Top":view_box.ymax-hy,"Bottom":hy-view_box.ymin}
                    preferred = min(distances,key=distances.get)
                    anchor = (hx,hy)
                    if min(distances["Left"],distances["Right"]) < view_box.width*.25 and min(distances["Top"],distances["Bottom"]) < view_box.height*.25:
                        x0 = view_box.xmin-13. if distances["Left"] < distances["Right"] else view_box.xmax+13.
                        y0 = view_box.ymin-13. if distances["Bottom"] < distances["Top"] else view_box.ymax+13.
                        anchor = (x0,y0)
                    elif len(_radial_members(candidates,feature,temp))==1 and temp["dim_type"]=="Diameter":
                        # Avoid running a radial leader along the same station
                        # as a centred hole's orthogonal location extension.
                        axis = 0 if preferred in ("Top","Bottom") else 1
                        direction = 1. if anchor[axis]<=view_box.center[axis] else -1.
                        anchor = tuple(value+direction*min(16.,(view_box.width,view_box.height)[axis]*.18)
                                       if i==axis else value for i,value in enumerate(anchor))
            leader_tip = None
            leader_curve = None
            surface_attachment = None
            attach_datum = kind=="datum" and datum_attach(item) != "SURFACE_EDGE"
            datum_attachment = None
            if attach_datum:
                datum_attachment = _datum_target(part,geo,temp,feature,plan["dimensions"],objects,locate[vid],
                                                 features.get(item.get("opposed_feat_id")),e.get("new_quadrant"))
                _, leader_tip, _, preferred = datum_attachment
            if kind != "dimension" and not attach_datum and ident not in frame_targets:
                leader_curve = dict(representative(candidates,feature,temp))
                count = leader_counts.get(leader_curve["obj"].Tag,0)
                if count and leader_curve["type"]=="line":
                    # Distribute arrows on the very same projected model edge
                    # without altering its geometry or selecting another face.
                    f = (.30,.70,.15,.85)[(count-1)%4]
                    start,end = leader_curve["model_start"],leader_curve["model_end"]
                    leader_curve["pick"] = tuple(a+f*(b-a) for a,b in zip(start,end))
                leader_counts[leader_curve["obj"].Tag] = count+1
            if kind == "datum" and leader_curve is not None:
                leader_curve,leader_tip,surface_attachment,preferred = _surface_datum_spot(
                    part,geo,candidates,objects,locate[vid],e.get("new_quadrant"))
            elif kind in ("fcf", "note") and leader_curve is not None:
                anchor = tuple(uf.View.MapModelToDrawing(geo.view.Tag,list(leader_curve["pick"])))
                leader_tip = anchor
                if not e and not item.get("quadrant_hint"):
                    view_box = locate[vid].view_bbox
                    sides = {"Left":abs(anchor[0]-view_box.xmin),"Right":abs(anchor[0]-view_box.xmax),
                             "Top":abs(anchor[1]-view_box.ymax),"Bottom":abs(anchor[1]-view_box.ymin)}
                    if leader_curve["type"] == "line":
                        start,end = leader_curve["start"],leader_curve["end"]
                        if abs(start[1]-end[1]) <= EPS:
                            sides = {k:sides[k] for k in ("Top","Bottom")}
                        elif abs(start[0]-end[0]) <= EPS:
                            sides = {k:sides[k] for k in ("Left","Right")}
                    preferred = min(sides,key=sides.get)
                if not count and leader_curve["type"]=="line" and preferred in ("Left","Right","Top","Bottom"):
                    anchor = _clear_leader_point(part,geo,leader_curve,objects,locate[vid],preferred)
                    leader_tip = anchor
            if preferred == "Radial":
                dx,dy = (anchor[i]-locate[vid].view_bbox.center[i] for i in (0,1))
                preferred = ("Right" if dx>=0 else "Left") if abs(dx)>abs(dy) else ("Top" if dy>=0 else "Bottom")
            width,height = {"dimension":(36.,10.),"fcf":(52.,10.),"datum":(13.,10.),"finish":(24.,11.),"note":(46.,10.)}[kind]
            if kind=="fcf":
                width,height = frame_sizes[ident]
            if kind=="dimension" and ident not in linear_layout and attached.get(ident):
                width,height=66.,19.
            sites = []
            if kind in ("fcf","finish") and leader_curve is not None:
                if kind=="fcf":
                    width,height = frame_sizes[ident]
                else:
                    width,height=28.,15.
                sites = _surface_symbol_site(part,geo,candidates,locate[vid],objects,width,height,preferred,kind=="finish")
                if e.get("action") == "FLIP_QUADRANT":
                    sites = [site for site in sites if site[4] == preferred]
                if kind == "fcf":
                    require(sites,"No orthogonal paper position on the selected feature surface")
                if sites:
                    _,leader_curve,leader_tip,_,_,_ = sites[0]
                    anchor = leader_tip
            adjacent = None
            parent = None
            parent_linear = None
            if kind == "fcf" and ident in frame_targets and not frame_station and not e:
                parent_id = _target_dimension(temp,plan["dimensions"])
                parent = objects[parent_id]
                parent_linear = linear_layout.get(parent_id)
                adjacent = _adjacent_to_dimension(locate[vid],uf,parent,width,height,parent_linear)
                anchor = (parent.AnnotationOrigin.X,parent.AnnotationOrigin.Y)
            placement = dict(shift=(e.get("shift_dx_mm",0.),e.get("shift_dy_mm",0.)),
                             required_quadrant=e.get("action") == "FLIP_QUADRANT")
            carrier = linear_layout.get(ident)
            if frame_station:
                pass
            elif carrier:
                x,y = carrier["origin"]
                q = carrier["side"]
            elif datum_attachment:
                x,y = datum_attachment[2]
                q = datum_attachment[3]
            elif surface_attachment:
                x,y = surface_attachment
                q = preferred
            elif sites:
                _,_,_,(x,y),q,_ = sites[0]
            else:
                x,y,q = adjacent or locate[vid].place(anchor[0],anchor[1],width,height,preferred,**placement)
            if kind == "dimension":
                extra = None
                if item.get("reference_feat_id"):
                    extra = geo.candidates(features[item["reference_feat_id"]],{})
                occupied_arcs = [line for key,other in objects.items() if items[key].get("view_id")==vid
                                 and "Angular" in type(other).__name__ for line in native_lines(part,other)
                                 if line["type"]=="DimensionArc"] if item["dim_type"]=="Angle" and not e else []
                obj,supports,radial = _dimension(part,geo,temp,feature,extra,(x,y),
                                                 features.get(item.get("origin_feat_id")),bool(e),carrier,
                                                 pitch.get(ident,(None,None))[1],occupied_arcs)
            elif not frame_station:
                obj = _symbol(part,geo,kind,temp,feature,plan["dimensions"],objects,(x,y),leader_curve,
                              datum_attachment,q)
            tag_item(obj,ident)
            objects[ident] = obj
            if kind == "fcf" and item.get("secondary_frame") is not None:
                _create_secondary_fcf(part, uf, obj, item["secondary_frame"], ident)
            adjustment = (repair_self_text(part,obj) if not carrier and type(obj).__name__
                          in ("HorizontalDimension","VerticalDimension","CylindricalDimension") else None)
            if adjustment:
                report.setdefault("self_text_adjustments",[]).append(dict(adjustment,id=ident,stage="creation"))
            liner = None
            if frame_station:
                pass
            elif carrier or datum_attachment or surface_attachment:
                if carrier:
                    liner = _place_native_linear(part,obj,carrier,locate[vid].view_bbox)
                else:
                    updated("Update orthogonal datum at its size attachment")
                    for _ in range(3):
                        cx,cy = _text_box(uf,obj).center
                        if math.hypot(x-cx,y-cy)<=.06:
                            break
                        _translate_annotation(part,obj,"datum",x-cx,y-cy)
                        updated("Align the actual letter box with the datum stem")
                rect = _text_box(uf,obj)
                planner = locate[vid]
                if carrier:
                    obstacles = [planner.view_bbox]+planner.obstacles[1:]+planner.occupied
                    overlaps = [r.to_dict() for r in obstacles if rect.inflated(.5).intersects(r)]
                else:
                    overlaps = [r.to_dict() for r in planner.obstacles+planner.occupied
                                if rect.inflated(planner.SAFETY_PAD).intersects(r)]
                if not planner._within_sheet(rect) or overlaps:
                    raise VerificationError("Native text on its required tier {} conflicts with {}".format(rect.to_dict(),overlaps))
                locate[vid].occupied.append(rect)
            elif sites:
                rect,q = _layout_surface_symbol(part,uf,obj,kind,geo,locate[vid],objects,sites)
            elif kind=="dimension" and radial is not None:
                group = max((frame_sizes[key] for _,key,_ in attached.get(ident,[])),default=None)
                members = [] if item["dim_type"]=="PCD" else _radial_members(candidates,feature,item)
                native_callout = _native_hole_callout(part.Dimensions, item)
                if native_callout or len(members)!=feature.get("count") or len(members)!=item.get("count_prefix"):
                    members = []
                rect,q,member = _position_radial(part,geo,obj,radial,members,locate[vid],objects,items,q,e,group)
                if not native_callout:
                    supports = [item_id(member["obj"]) or member["obj"].JournalIdentifier]
            else:
                rect,q = _position_text(part,uf,obj,kind,locate[vid],anchor,q,e,parent,leader_tip,parent_linear)
            record = {"status":"created","view_id":vid,"type":type(obj).__name__,
                            "journal_identifier":obj.JournalIdentifier,
                            "planned_position_mm":[x,y],"quadrant":q,"text_bbox_mm":rect.to_dict()}
            items[ident] = record
            if kind=="dimension" and radial is not None:
                record["radial"] = True
            if kind=="datum":
                record["datum_triangle_bbox_mm"] = _datum_triangle_box(obj)
            if frame_station:
                record.update(frame_station=frame_station,frame_parent=frame_parent)
            elif kind=="fcf" and ident in frame_targets:
                record["stacked_radial_parent"] = frame_targets[ident][1]
            if liner:
                record["linear_layout"] = {k:v for k,v in carrier.items() if k!="operands"}
            if datum_attachment:
                record["native_datum_parent"] = datum_attachment[0]
                record["datum_mode"] = datum_attach(item)
                record["datum_tip"] = list(datum_attachment[1])
            if patch.get("action")=="SHIFT":
                dx,dy = patch.get("shift_dx_mm",0.),patch.get("shift_dy_mm",0.)
                origin = list(coordinates(obj.AnnotationOrigin)[:2])
                shift = {"requested_mm":[dx,dy],"baseline_origin_mm":origin,
                         "baseline_text_center_mm":list(rect.center)}
                record["layout_shift"] = shift
                record["planned_position_mm"] = [origin[0]+dx,origin[1]+dy]
                _translate_annotation(part,obj,kind,dx,dy)
                updated("Apply explicit drawing-sheet displacement")
                target = record["planned_position_mm"]
                actual = coordinates(obj.AnnotationOrigin)
                if kind=="datum" and math.hypot(actual[0]-target[0],actual[1]-target[1])>.15:
                    if _retarget_shifted_datum(part,obj,leader_curve,geo,q,leader_tip,[dx,dy]):
                        current = coordinates(obj.AnnotationOrigin)
                        _translate_annotation(part,obj,kind,target[0]-current[0],target[1]-current[1])
                        updated("Position datum with the reassociated edge point")
                rect = _text_box(uf,obj)
                _check_shift(shift,coordinates(obj.AnnotationOrigin),rect)
                planner = locate[vid]
                planner.occupied.pop()
                require(planner._within_sheet(rect) and not planner._has_collision(rect),
                        "Native SHIFT ends at an occupied or out-of-sheet position")
                planner.occupied.append(rect)
                record["text_bbox_mm"] = rect.to_dict()
                if kind=="datum":
                    record["datum_triangle_bbox_mm"] = _datum_triangle_box(obj)
            if kind == "dimension":
                items[ident]["expected_supports"] = supports
        except Exception as exc:
            items.setdefault(ident,{}).update(status="pending_review",error=str(exc))
            report.setdefault("pending_review",[]).append({"id":ident,"reason":str(exc)})
            failures.append("{}: {}".format(ident,exc))
    if failures:
        report.setdefault("errors",[]).extend(failures)
        raise VerificationError("Native annotations failed: "+" | ".join(failures))
    updated("Update all native drafting annotations")
    from nx_annotation_layout import resolve_line_crossings
    for attempt in range(3):
        resolve_line_crossings(part,uf,objects,items,planned,locate,edits,plan,report)
        changed = False
        for ident,obj in objects.items():
            if ident in linear_layout or type(obj).__name__ not in ("HorizontalDimension","VerticalDimension","CylindricalDimension"):
                continue
            planner = locate[items[ident]["view_id"]]
            adjustment = repair_self_text(part,obj,allow_offset=not bool(edits.get(ident)),view_bbox=planner.view_bbox)
            if adjustment and adjustment.get("style"):
                report.setdefault("self_text_adjustments",[]).append(dict(adjustment,id=ident,stage="layout"))
                changed = True
        if not changed:
            break
    else:
        resolve_line_crossings(part,uf,objects,items,planned,locate,edits,plan,report)
    return reconcile_annotations(part,views,plan,context,report) if verify_immediately else items


def _selected_parents(obj, geo, part, seen=None):
    """Walk real associates including associative centerlines between the dimension and geometry."""
    seen = set() if seen is None else seen
    if obj is None or obj.Tag in seen:
        return []
    seen.add(obj.Tag)
    for rec in geo.curves:
        if obj.Tag == rec["obj"].Tag:
            return rec["faces"]
    nx, ann, uf = _nx()
    if isinstance(obj,nx.Line):
        # UF_SO_ASK_ALL_PARENTS | UF_SO_ASK_PARENTS_RECURSIVELY includes
        # the actual two solid edges upstream of the associative center points.
        _,tags = uf.So.AskParents(obj.Tag,8|16)
        edges = {e.Tag:e for rec in geo.curves for e in rec["edges"] if e.Tag in tags}
        require(len(edges)==2,"Directed angular ray lost a circle-center source")
        return faces_and_edges(edges.values())[0]
    fs, _ = faces_and_edges(parents(obj))
    if fs:
        return fs
    if isinstance(obj,ann.BoltCircleCenterline):
        with editing(part.Annotations.Centerlines.CreateBoltCircleCenterlineBuilder(obj)) as b:
            linked = b.Locations.GetArray()
    elif isinstance(obj,ann.Centerline2d):
        with editing(part.Annotations.Centerlines.CreateCenterline2dBuilder(obj)) as b:
            linked = [b.Point1.Value,b.Point2.Value]
    else:
        return []
    require(linked,"Empty native centerline")
    found = []
    for source in linked:
        sub = _selected_parents(source,geo,part,set(seen))
        require(sub,"Centerline lost its source")
        found.extend(sub)
    return found


def _dim_parents(obj,geo,part):
    refs = []
    supports = set()
    for idx in range(1,obj.NumberOfAssociativities+1):
        assoc = obj.GetAssociativity(idx)
        try:
            require(assoc.ObjectView is None or assoc.ObjectView.Tag == geo.view.Tag, "Dimension associated in wrong view")
            for parent in (assoc.FirstObject,assoc.SecondObject):
                if parent is not None:
                    supports.add(item_id(parent) or parent.JournalIdentifier)
                    refs.extend(_selected_parents(parent,geo,part))
        finally:
            if hasattr(assoc,"Dispose"):
                assoc.Dispose()
    return refs,sorted(supports)


def _curve_signature(curve):
    def xyz(point):
        return tuple(round(value, 6) or 0. for value in coordinates(point))

    kind = type(curve).__name__
    if kind == "Line":
        return repr((kind, sorted((xyz(curve.StartPoint), xyz(curve.EndPoint))), curve.Layer))
    if kind == "Arc":
        return repr((kind, xyz(curve.CenterPoint), round(curve.Radius, 6),
                     round(curve.StartAngle, 6), round(curve.EndAngle, 6), curve.Layer))
    return repr((kind, curve.JournalIdentifier))


def curve_inventory(part):
    # NX can assign different HANDLE journal IDs to copied template curves on save.
    return dict(Counter(_curve_signature(curve) for curve in part.Curves))


def _check_annotation_curves(part, actual, plan, geometry, baseline):
    remaining = Counter(baseline)
    half_turns = {d["dim_id"]:d for d in plan["dimensions"]
                  if d["dim_type"] == "Angle" and abs(d["nominal"]-180.) <= EPS}
    for curve in part.Curves:
        signature = _curve_signature(curve)
        if remaining[signature] > 0:
            remaining[signature] -= 1
            continue
        ident = item_id(curve) or ""
        dimension = half_turns.get(ident[:-3]) if ident.endswith(("_R1", "_R2")) else None
        if dimension is not None and dimension["dim_id"] in actual:
            kind, obj = actual[dimension["dim_id"]]
            geo = geometry[dimension["view_id"]]
            if (kind == "dimension" and type(curve).__name__ == "Line"
                    and "AngularDimension" in type(obj).__name__):
                _, supports = _dim_parents(obj, geo, part)
                if ident in supports and _selected_parents(curve, geo, part):
                    continue
        raise VerificationError("Illegal raw 2D curve detected (fake CreateLine leader/arrow/triangle forbidden): "
                                + curve.JournalIdentifier + " " + signature)


def _datum_ink(part, uf, obj, mode, curve=None, parent=None):
    from nx_line_audit import native_arrows, native_lines
    ends = _leader_endpoints(obj,solid_datum=True)
    require(ends is not None,"Datum needs one straight native leader and one triangle")
    stem,tip = ends
    box = _text_box(uf,obj)
    x,y = box.center
    if abs(stem[0]-tip[0]) <= .08:
        expected = (x,box.ymax if tip[1]>stem[1] else box.ymin)
    elif abs(stem[1]-tip[1]) <= .08:
        expected = (box.xmax if tip[0]>stem[0] else box.xmin,y)
    else:
        raise VerificationError("Datum leader is not orthogonal: {} to {}".format(stem,tip))
    require(norm(expected,stem)<.12,"Datum stem does not enter the middle of the frame edge")
    if mode == "SURFACE_EDGE":
        require(curve and curve["type"]=="line" and point_on_segment(tip,curve["start"],curve["end"]),
                "Datum triangle is off the supported surface edge")
    else:
        arrows = native_arrows(part,parent)
        require(len(arrows)==2,"Datum attachment requires two native size-dimension arrows")
        d = min((norm(tip,p) for p in arrows),default=float("inf"))
        if mode == "DIM_LINE_ALIGNED":
            require(d<.09,"Derived datum misses both dimension arrows")
            axis = max((0,1),key=lambda i: abs(arrows[0][i]-arrows[1][i]))
            require(abs(tip[1-axis]-stem[1-axis])<.08,"Derived datum stem is not collinear with its dimension")
            arrow_midpoint = sum(p[axis] for p in arrows)/2.
            require((tip[axis]-arrow_midpoint)*(stem[axis]-tip[axis])>0.,
                    "Derived datum stem points into the measured span")
        else:
            axis = max((0,1),key=lambda i: abs(arrows[0][i]-arrows[1][i]))
            require(curve and curve["type"]=="line" and
                    all(abs(curve[p][axis]-tip[axis])<.09 for p in ("start","end")),
                    "Surface datum is on a different physical dimension extension")
            require(d>=3.98 and any(point_on_segment(tip,line["start"],line["end"])
                    for line in native_lines(part,parent) if line["type"] in ("Extension","SecondaryExtension")),
                    "Surface datum must touch its dimension extension at least 4 mm from an arrow")
    return {"mode":mode,"triangle_mm":list(tip),"frame_connection_mm":list(stem)}


def reconcile_annotations(part, views, plan, context, report, supplemental=None, profile=None):
    from nx_annotation_layout import frame_side, stacked_frame_gap
    from nx_annotation_text import dimension_presentation, native_basic_frames, self_text_hits, text_components
    from nx_sheets import (hole_center_marks, pitch_circle_members, section_letter_rows,
                           section_stroke_rows, verify_pitch_circles)
    from nx_line_audit import crossings, line_conflicts, native_arrows, native_lines, shift_clearance_criteria, shifted_text_clearances
    nx, ann, uf = _nx()
    # Lightweight loading returns generic HANDLE R-* names for model faces.
    # Native feature-based identifiers become available after a full load.
    root = part.ComponentAssembly.RootComponent
    stack = list(root.GetChildren()) if root is not None else []
    loaded = set()
    while stack:
        component = stack.pop()
        if component.IsSuppressed:
            continue
        proto = component.Prototype
        if proto.Tag not in loaded:
            status = proto.LoadFully()
            if status is not None:
                try:
                    require(not status.NumberUnloadedParts,"Cannot resolve all source components")
                finally:
                    status.Dispose()
            loaded.add(proto.Tag)
        stack.extend(component.GetChildren())
    updated("Update reopened annotations before verification")
    geometry = {k:ViewGeometry(uf,v) for k,v in views.items()}
    view_boxes = {k:_view_bounds(g) for k,g in geometry.items()}
    report["view_bounds_readback_mm"] = {key: bounds.to_dict() for key, bounds in view_boxes.items()}
    if profile is not None:
        sheet = profile["sheet_a3_mm"]
        for vid, bounds in view_boxes.items():
            require(bounds.xmin >= sheet["margin_left"] and bounds.ymin >= sheet["margin_bottom"]
                    and bounds.xmax <= sheet["width"] - sheet["margin_right"]
                    and bounds.ymax <= sheet["height"] - sheet["margin_top"],
                    "Reopened view {} crosses the usable A3 border: {}".format(vid, bounds.to_dict()))
    features = _features(context)
    frame_targets = _frame_targets(plan, features)
    pitch = pitch_circle_members(geometry,plan,features)
    report["pitch_circle_centerlines"] = verify_pitch_circles(part,pitch)
    report.setdefault("hole_center_marks",{}).update(hole_center_marks(part,geometry,plan,features,False,pitch))
    actual = {}
    collections = (("dimension",part.Dimensions),("datum",part.Annotations.Datums),
                   ("fcf",part.Annotations.Fcfs),("gdt",part.Gdts),
                   ("finish",part.Annotations.DraftingSurfaceFinishSymbols),
                   ("note",part.Notes),("note",part.Labels))
    for kind,collection in collections:
        for obj in collection:
            ident = item_id(obj)
            if ident:
                native_kind = kind
                if kind == "gdt":
                    native_kind = {"DraftingFcf":"fcf","DraftingDatum":"datum"}.get(type(obj).__name__,kind)
                require(ident not in actual or actual[ident][1].Tag == obj.Tag,
                        "Duplicate native annotation {}".format(ident))
                actual[ident] = (native_kind,obj)
    planned = list(_records(plan))
    expected_ids = set(ident for _,ident,_ in planned)
    for kind, ident, item in planned:
        if kind == "fcf" and item.get("secondary_frame") is not None:
            expected_ids.add(ident + "__2")
    require(not set(actual).difference(expected_ids),"Unplanned native annotations")
    if "_pre_annotation_curves" in report:
        _check_annotation_curves(part, actual, plan, geometry, report["_pre_annotation_curves"])
    failures = []
    rows = report.setdefault("annotation_items",{})
    from layout_and_scale import Rect2D
    paper_geometry = {sheet:dict(items) for sheet,items in (supplemental or {}).items()}
    previous_boxes = {sheet:{ident:Rect2D(**item["text_bbox_mm"]) for ident,item in items.items()}
                      for sheet,items in paper_geometry.items()}
    own_text_crossings = []
    shifted_ids = {p["target_id"] for p in report.get("layout_patches", []) if p["action"] == "SHIFT"}
    sheet_for_view = {v.Tag:sheet for sheet in part.DrawingSheets for v in sheet.GetDraftingViews()}
    active_sheet = None
    for kind,ident,item in planned:
        try:
            feature = features[item["feat_id"]]
            geo = _geometry_view(item,feature,geometry)
            sheet = sheet_for_view[geo.view.Tag]
            if active_sheet != sheet.Tag:
                sheet.Open()
                active_sheet = sheet.Tag
            if ident not in actual and rows.get(ident,{}).get("journal_identifier"):
                obj = part.FindObject(rows[ident]["journal_identifier"])
                known = {"fcf":ann.DraftingFcf,"datum":ann.DraftingDatum,"finish":ann.DraftingSurfaceFinish,
                         "dimension":ann.Dimension,"note":ann.SimpleDraftingAid}
                require(isinstance(obj,known[kind]) and item_id(obj) == ident, "Object identity changed after reopening")
                actual[ident] = (kind,obj)
            require(ident in actual and actual[ident][0] == kind,"Missing or incorrect native type")
            obj = actual[ident][1]
            require(not obj.IsRetained and not getattr(obj,"IsOutOfDate",False),"Annotation is retained or out of date")
            vid = next(k for k,v in geometry.items() if v is geo)
            temp = dict(item,view_id=vid)
            if kind == "dimension":
                native_callout = _native_hole_callout(part.Dimensions,temp)
                faces,supports = _dim_parents(obj,geo,part)
                if temp["dim_type"] == "Thread" or temp.get("use_hole_callout"):
                    read = _hole_read(part,obj,temp,feature,geo,faces)
                else:
                    read = _dimension_read(obj,temp)
                expected = rows.get(ident,{}).get("expected_supports",[])
                if expected:
                    require(set(expected) <= set(supports),
                            "Associative support mismatch: expected {} observed {}".format(expected,supports))
                read["actual_supports"] = supports
                checked = ("reference_feat_id","origin_feat_id") if native_callout else ("feat_id","reference_feat_id","origin_feat_id")
                for fid in [temp[k] for k in checked if temp.get(k)]:
                    require(any(face_match(face,features[fid]) for face in faces),"No native reference to {}".format(fid))
                read["associated_faces"] = sorted(set(persistent(f) for f in faces))
                carrier = rows.get(ident,{}).get("linear_layout")
                if carrier:
                    observed = _linear_readback(part,obj,carrier,view_boxes[vid])
                    require(observed["distance_from_view_mm"] >= observed["minimum_distance_mm"]-.05,
                            "Linear dimension is too close to the actual view outline")
                    require(abs(observed["tier_mm"]-carrier["tier_mm"])<.08,"Native dimension moved off its external tier")
                    require(observed["mode"]=="outside_text" or not observed["narrow_leader"],
                            "Dimension has a crooked narrow leader despite space for text")
                    require(observed["mode"]=="outside_text" or abs(observed["centered_error_mm"])<=.1,
                            "Linear dimension text is not centered between the native arrows")
                    read["linear_readback"] = observed
                elif type(obj).__name__ in ("DiameterDimension","HoleDimension","RadiusDimension","HoleCalloutDimension",
                                            "MinorAngularDimension","MajorAngularDimension"):
                    read["dimension_presentation"] = dimension_presentation(part,obj)
                    if read["dimension_presentation"]["type"]=="radial":
                        read["radial_arrow_mm"] = read["dimension_presentation"]["arrow_mm"]
            else:
                with editing(_symbol_builder(part,kind,obj)) as b:
                    if kind == "fcf":
                        read = _frame(b,part,temp,False)
                        if temp.get("secondary_frame") is not None:
                            sec_id = ident + "__2"
                            require(sec_id in actual and actual[sec_id][0] == "fcf",
                                    "Missing stacked independent ISO secondary FCF: " + sec_id)
                            second = actual[sec_id][1]
                            require(not second.IsRetained and not getattr(second,"IsOutOfDate",False),
                                    "Secondary frame is retained or out of date")
                            origin, _ = uf.Drf.AskAssociativeOrigin(second.Tag)
                            import NXOpen.UF as uf_api
                            mode = uf_api.Drf.AssociativeOriginType
                            if origin.OriginType == mode.ORIGIN_STACK:
                                require(origin.StackAnnotation == obj.Tag, "Secondary frame lost its native stack parent")
                            else:
                                require(origin.OriginType == mode.ORIGIN_OFFSET_FROM_TEXT and origin.OffsetAnnotation == obj.Tag,
                                        "Secondary frame lost its associative offset to the primary frame")
                            first_box, second_box = _text_box(uf,obj),_text_box(uf,second)
                            require(second_box.ymax <= first_box.ymin + .1, "Secondary frame is no longer below its primary")
                            with editing(_symbol_builder(part, "fcf", second)) as b2:
                                read["secondary_frame"] = _frame(b2, part, temp["secondary_frame"], False)
                    elif kind == "datum":
                        require(b.Letter == temp["datum_label"],"Datum letter changed")
                        read = {"datum_label":b.Letter}
                    elif kind == "note":
                        from nx_notes import _plain
                        expected_txt = " ".join(temp["text"] if isinstance(temp["text"], list) else [str(temp["text"])])
                        actual_txt = _plain(" ".join(obj.GetText())).strip()
                        require(_plain(expected_txt).strip() == actual_txt, "Native leader note text changed")
                        require(b.Leader.Leaders.Length == 1 and
                                b.Leader.Leaders.FindItem(0).Arrowhead == ann.LeaderData.ArrowheadType.FilledArrow,
                                "Native local note lost its filled arrow")
                        lettering = b.Style.LetteringStyle
                        font = part.Fonts.GetFontName(lettering.GeneralTextFont)
                        require(font.lower() == "chinesef_fs", "Native local note lost its 58 font")
                        near(lettering.GeneralTextSize, 3.5, "local note text height")
                        near(lettering.GeneralTextAspectRatio, 1.0, "local note text aspect ratio")
                        read = {"note_text": actual_txt, "arrowhead": "FilledArrow", "font": font,
                                "text_height_mm": float(lettering.GeneralTextSize)}
                    else:
                        require(b.C.startswith("Ra"),"Ra parameter missing")
                        near(float(b.C[2:].strip()),item["ra_um"],"surface roughness")
                        read = {"ra_um":float(b.C[2:].strip())}
                    if (kind == "datum" and datum_attach(temp)!="SURFACE_EDGE") or ident in frame_targets:
                        target = (rows[ident]["native_datum_parent"] if kind=="datum"
                                  else frame_targets[ident][1])
                        import NXOpen.UF as uf_api
                        origin,_ = uf.Drf.AskAssociativeOrigin(obj.Tag)
                        require(origin.OriginType == uf_api.Drf.AssociativeOriginType.ORIGIN_OFFSET_FROM_TEXT
                                and origin.OffsetAnnotation == actual[target][1].Tag,
                                "Symbol origin does not follow planned dimension")
                        read["parent_dimension"] = target
                        read["attachment_method"] = "associative_origin"
                        if kind=="datum":
                            parent = actual[target][1]
                            require(b.Leader.Leaders.Length==1 and b.Leader.Leaders.FindItem(0).Leader.Value.Tag==parent.Tag,
                                    "Datum triangle lost its native dimension link")
                            mode = datum_attach(temp)
                            edge = representative(geo.candidates(feature,temp),feature,temp) if mode=="EXT_LINE_OFFSET" else None
                            read["datum_geometry"] = _datum_ink(part,uf,obj,mode,curve=edge,parent=parent)
                        elif len(native_arrows(part,actual[target][1]))==2:
                            parent = actual[target][1]
                            require(b.Leader.Leaders.Length==1 and b.Leader.Leaders.FindItem(0).Leader.Value.Tag==parent.Tag,
                                    "Frame leader lost its native size object")
                            read["frame_station"] = _frame_station_geometry(part,obj,_text_box(uf,obj),parent,
                                                                            frame_targets[ident][0])
                            read["attachment_method"] = "dimension_leader"
                        else:
                            require(frame_targets[ident][0]=="DIMENSION_LINE" and b.Leader.Leaders.Length==0,
                                    "One-arrow size frame must be natively stacked at the size text")
                    else:
                        require(b.Leader.Leaders.Length == 1,"Missing or extra native leaders")
                        lead = b.Leader.Leaders.FindItem(0).Leader
                        faces = _selected_parents(lead.Value,geo,part)
                        require(any(face_match(f,feature) for f in faces),"Leader attached to a different model feature")
                        if temp.get("source_edge_ids"):
                            choices = geo.candidates(feature,temp)
                            require(any(curve["obj"].Tag == lead.Value.Tag for curve in choices),
                                    "Leader lost the planned source edge")
                        read["associated_faces"] = sorted(set(persistent(f) for f in faces))
                        if kind == "datum":
                            curve = next((r for r in geo.curves if r["obj"].Tag==lead.Value.Tag),None)
                            read["datum_geometry"] = _datum_ink(part,uf,obj,"SURFACE_EDGE",curve=curve)
                        if kind == "fcf":
                            read["surface_leader_geometry"] = _orthogonal_frame_geometry(part,obj,_text_box(uf,obj))
            record = rows.setdefault(ident,{})
            record.update(read)
            box = _text_box(uf,obj)
            if "layout_shift" in record:
                _check_shift(record["layout_shift"],coordinates(obj.AnnotationOrigin),box)
            if kind == "fcf" and read.get("attachment_method") == "associative_origin":
                parent_id = read["parent_dimension"]
                parent_box = _text_box(uf,actual[parent_id][1])
                linear = rows[parent_id].get("linear_layout")
                gap = stacked_frame_gap(box,parent_box,linear)
                require(gap is not None,"Control frame must be adjacent to its parent on the {} side".format(frame_side(linear)))
                record["parent_text_gap_mm"] = round(gap,3)
                side = frame_side(linear)
                record["parent_text_side"] = "below" if side=="Bottom" else side.lower()
                present = dimension_presentation(part,actual[parent_id][1])
                start,end = present["landing_start_mm"],present["landing_end_mm"]
                lo,hi = sorted((start[0],end[0]))
                landing_gap = start[1]-box.ymax
                require(.04 < landing_gap <= 3.5 and min(box.xmax,hi)>max(box.xmin,lo),
                        "Control frame must sit immediately below the actual radial landing")
                record["radial_landing_gap_mm"] = round(landing_gap,3)
            paper = sheet.Name
            sheet_boxes = previous_boxes.setdefault(paper,{})
            overlaps = [key for key,other in sheet_boxes.items() if box.intersects(other)]
            require(not overlaps,"Native annotation text overlaps {}".format(overlaps))
            sheet_boxes[ident] = box
            drawn_lines = native_lines(part,obj)
            paper_geometry.setdefault(paper,{})[ident] = {
                "text_bbox_mm":box.to_dict(), "lines":drawn_lines, "frames":native_basic_frames(part,obj,drawn_lines),
                "parent_dimension":read.get("parent_dimension"), "attachment_method":read.get("attachment_method"),
                "is_dimension":kind == "dimension", "view_id":vid, "linear":read.get("linear_readback"),
                "radial":read.get("dimension_presentation",{}).get("type")=="radial",
                "stacked_radial_parent":(read.get("parent_dimension") if kind=="fcf" and
                                         read.get("attachment_method")=="associative_origin" else None),
                "datum_mode":read.get("datum_geometry",{}).get("mode"),
                "datum_tip":read.get("datum_geometry",{}).get("triangle_mm"),
                "datum_triangle_bbox_mm":_datum_triangle_box(obj) if kind=="datum" else None,
                "frame_station":read.get("frame_station"),
            }
            if ident in shifted_ids or read.get("parent_dimension") in shifted_ids:
                runs = text_components(part,obj)
                require(runs,"Cannot measure shifted annotation text components")
                paper_geometry[paper][ident]["text_components"] = runs
            record.update(status="verified", view_id=vid, type=type(obj).__name__,
                          position_mm=list(coordinates(obj.AnnotationOrigin)[:2]),text_bbox_mm=box.to_dict())
            for hit in self_text_hits(part,obj):
                hit.update(sheet=paper, id=ident)
                own_text_crossings.append(hit)
                reason = "{} {} enters its own rendered text by {} mm".format(
                    ident,hit["line_type"],hit["length_inside_mm"])
                record.update(status="pending_review",error=reason)
                report.setdefault("pending_review",[]).append({"id":ident, "reason":reason})
                failures.append(reason)
        except Exception as exc:
            import traceback
            rows.setdefault(ident,{}).update(status="pending_review",error=str(exc),
                                             readback_trace=traceback.format_exc())
            report.setdefault("pending_review",[]).append({"id":ident,"reason":str(exc)})
            failures.append("{}: {}".format(ident,exc))
    intersections = []
    stroke_conflicts = []
    shifted_contacts = []
    letter_boxes = {}
    section_strokes = {}
    for sheet in part.DrawingSheets:
        paper = sheet.Name
        if paper not in paper_geometry:
            continue
        sheet.Open()
        labels = section_letter_rows(part,uf,sheet.Tag)
        letter_boxes[paper] = {k:v["text_bbox_mm"] for k,v in labels.items()}
        items = dict(paper_geometry[paper])
        marks = section_stroke_rows(part,uf,sheet.Tag)
        section_strokes[paper] = {k:v["lines"] for k,v in marks.items()}
        items.update(marks)
        items.update(labels)
        for hit in line_conflicts(items):
            owner,target = hit["line_owner"],hit["text_owner"]
            hit.update(sheet=paper, first=items[owner]["lines"][hit["line_index"]],
                       second=items[target]["lines"][hit["other_line_index"]])
            stroke_conflicts.append(hit)
            reason = "{} {} and {} {}: {}".format(owner,hit["line_type"],target,hit["other_line_type"],hit["relationship"])
            ident = owner if owner in rows else target
            if ident in rows:
                rows[ident].update(status="pending_review",error=reason)
            report.setdefault("pending_review",[]).append({"id":ident,"reason":reason})
            failures.append(reason)
        for hit in shifted_text_clearances(items,shifted_ids):
            target = hit["text_owner"]
            hit["sheet"] = paper
            shifted_contacts.append(hit)
            reason = "{} shifted text lacks print clearance to {} {}: ink gap {:.3f} mm, required {:.3f} mm".format(
                target,hit["line_owner"],hit["line_type"],hit["ink_gap_mm"],hit["required_white_gap_mm"])
            rows[target].update(status="pending_review",error=reason)
            report.setdefault("pending_review",[]).append({"id":target,"reason":reason})
            failures.append(reason)
        for hit in crossings(items):
            owner, target = hit["line_owner"], hit["text_owner"]
            line = items[owner]["lines"][hit["line_index"]]
            hit.update(sheet=paper, start_mm=line["start"], end_mm=line["end"],
                       target_text_bbox_mm=items[target]["text_bbox_mm"])
            if hit.get("region") == "basic_dimension_frame":
                hit["target_frames"] = items[target]["frames"]
            if "radius" in line:
                hit.update(center_mm=line["center"], radius_mm=line["radius"],
                           start_angle_rad=line["start_angle_rad"], end_angle_rad=line["end_angle_rad"])
            intersections.append(hit)
            area = {"radial_frame_gap":"arrow-to-frame space",
                    "datum_triangle":"datum triangle",
                    "radial_text_clearance":"radial lettering clearance"}.get(hit["region"],"text")
            reason = "{} {} crosses {} {} by {} mm".format(owner,hit["line_type"],target,area,hit["length_inside_mm"])
            ident = owner if owner in rows else target
            if ident in rows:
                rows[ident].update(status="pending_review",error=reason)
            report.setdefault("pending_review",[]).append({"id":ident,"reason":reason})
            failures.append(reason)
    report["annotation_line_audit"] = {"intersections":intersections,"stroke_conflicts":stroke_conflicts,
        "shifted_text_clearance_criteria":shift_clearance_criteria(shifted_ids),
        "shifted_text_clearance_failures":shifted_contacts,
        "section_letter_boxes_mm":letter_boxes,
        "section_strokes_mm":section_strokes,
        "own_text_intersections":own_text_crossings,
        "checked_annotations":sum(len(items) for items in paper_geometry.values())}
    if failures:
        report.setdefault("errors",[]).extend(failures)
        raise VerificationError("Native annotation reconciliation failed: "+" | ".join(failures))
    return rows
