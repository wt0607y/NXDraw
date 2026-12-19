"""Master model drawing creation and verification of persisted NX drafting views."""
import math
import os

from job_files import same_file
from layout_and_scale import parse_scale

VIEW_ID = "NXDRAW_VIEW_ID"


def update(session, label):
    import NXOpen
    mark = session.SetUndoMark(NXOpen.Session.MarkVisibility.Invisible, label)
    count = session.UpdateManager.DoUpdate(mark)
    if count:
        raise RuntimeError("{}: NX update returned {} errors".format(label, count))


def open_part(session, path):
    import NXOpen
    options = session.Parts.LoadOptions
    options.ComponentLoadMethod = NXOpen.LoadOptions.LoadMethod.AsSaved
    options.UsePartialLoading = False
    part, status = session.Parts.OpenBaseDisplay(os.path.abspath(path))
    try:
        if status.NumberUnloadedParts:
            raise RuntimeError("Unloaded references in {}: {}".format(path, [
                (status.GetPartName(i), status.GetStatusDescription(i))
                for i in range(status.NumberUnloadedParts)]))
    finally:
        status.Dispose()
    return part


def save_part(part):
    import NXOpen
    status = part.Save(NXOpen.BasePart.SaveComponents.FalseValue, NXOpen.BasePart.CloseAfterSave.FalseValue)
    if status is not None:
        try:
            if status.NumberUnsavedParts:
                raise RuntimeError("NX did not save the drawing")
        finally:
            status.Dispose()


def close_part(part):
    import NXOpen
    part.Close(NXOpen.BasePart.CloseWholeTree.TrueValue, NXOpen.BasePart.CloseModified.CloseModified, None)


def check_master(part, path):
    children = list(part.ComponentAssembly.RootComponent.GetChildren())
    if len(children) != 1:
        raise RuntimeError("The drawing must contain exactly one master component")
    master = children[0]
    if (not master.Prototype or not same_file(master.Prototype.FullPath, path) or
            master.ReferenceSet.upper() != "MODEL"):
        raise RuntimeError("The drawing must reference the specified master using its MODEL reference set")
    return {"path": master.Prototype.FullPath, "reference_set": master.ReferenceSet}


def create_drawing(session, job, plan, title_reader):
    import NXOpen
    import NXOpen.Drawings
    destination = job["output_dwg_path"]
    if os.path.lexists(destination):
        raise FileExistsError(destination)
    template = open_part(session, job["template_file"])
    template_cells = title_reader(template)
    # SaveAs creates a new native part identity. Never save the source or template.
    status = template.SaveAs(destination)
    if status is not None:
        try:
            if status.NumberUnsavedParts:
                raise RuntimeError("NX SaveAs failed")
        finally:
            status.Dispose()
    part = session.Parts.Work
    if not same_file(part.FullPath, destination):
        raise RuntimeError("SaveAs left a protected part active")
    orientation = NXOpen.Matrix3x3()
    orientation.Xx = orientation.Yy = orientation.Zz = 1.0
    master = job["master_part_path"]
    comp, load = part.ComponentAssembly.AddComponent(master, "MODEL", os.path.splitext(os.path.basename(master))[0],
                         NXOpen.Point3d(0.0, 0.0, 0.0), orientation, -1)
    try:
        if load.NumberUnloadedParts:
            raise RuntimeError("Could not load the master component using its MODEL reference set")
    finally:
        load.Dispose()
    check_master(part, master)
    sheets = list(part.DrawingSheets)
    if not sheets:
        raise ValueError("The 58 A3 template has no drawing sheet")
    first_sheet_scale = (plan.get("sheets") or [{}])[0].get("sheet_scale") or plan["sheet_scale"]
    numerator, denominator, _ = parse_scale(first_sheet_scale)
    for sheet in sheets:
        sheet.Open()
        if abs(sheet.Length - 420.0) > 0.1 or abs(sheet.Height - 297.0) > 0.1:
            raise ValueError("Expected a landscape 58 A3 sheet")
        sheet.SetParameters(sheet.Height, sheet.Length, numerator, denominator,
                            NXOpen.Drawings.DrawingSheet.Unit.Millimeters,
                            NXOpen.Drawings.DrawingSheet.ProjectionAngleType.FirstAngle)
    sheets[0].Open()
    return part, comp, template_cells


def _point(part, xyz):
    import NXOpen
    return part.Points.CreatePoint(NXOpen.Point3d(*map(float, xyz)))


def _place(part, builder, xy):
    import NXOpen
    builder.Placement.SetValue(NXOpen.NXObject.Null, part.Views.WorkView, NXOpen.Point3d(float(xy[0]), float(xy[1]), 0.0))


def _unit(vector):
    length = math.sqrt(sum(v * v for v in vector))
    if length < 1e-9:
        raise ValueError("Zero direction for drawing view")
    return [v / length for v in vector]


def _feature(context, key):
    found = [f for f in context["features"] if f["feat_id"] == key]
    if len(found) != 1 or "centroid_mm" not in found[0]:
        raise ValueError("Missing or ambiguous feature center: {}".format(key))
    return found[0]


def _base(part, component, spec, xy, scale):
    import NXOpen
    import NXOpen.Drawings as D
    direction = _unit(spec["projection_direction"])
    axes = [("RIGHT", "LEFT"), ("BACK", "FRONT"), ("TOP", "BOTTOM")]
    axis = max(range(3), key=lambda i: abs(direction[i]))
    name = "ISOMETRIC" if spec["type"] == "Isometric" else axes[axis][0 if direction[axis] > 0 else 1]
    models = {v.Name.upper(): v for v in component.Prototype.ModelingViews}
    if spec["type"] != "Isometric" and abs(direction[axis]) < 1.0 - 1e-8:
        matching = [v for v in models.values()
                    if _distance(direction, [v.Matrix.Zx, v.Matrix.Zy, v.Matrix.Zz]) < 0.001]
        if len(matching) != 1:
            raise ValueError("No unique saved model view for direction {}".format(direction))
        name = matching[0].Name.upper()
    b = part.DraftingViews.CreateBaseViewBuilder(D.BaseView.Null)
    try:
        if name not in models:
            raise RuntimeError("Requested model view unavailable: " + name)
        b.SelectModelView.SelectedView = models[name]
        b.Scale.Numerator, b.Scale.Denominator = scale[:2]
        _place(part, b.Placement, xy)
        _clean(b.Style)
        return b.Commit()
    finally:
        b.Destroy()


def _clean(style):
    import NXOpen.Preferences

    hidden = style.ViewStyleHiddenLines
    # HiddenLine enables hidden-line removal. With removal off NX plots the
    # wireframe, including all occluded edges, in the visible line style.
    hidden.HiddenLine = True
    hidden.Font = NXOpen.Preferences.Font.Invisible
    hidden.SelfHidden = True
    hidden.EdgesHiddenByEdges = True
    style.ViewStyleSmoothEdges.SmoothEdge = False
    visible = getattr(style, "ViewStyleVisibleLines", None)
    width = getattr(NXOpen.Preferences.Width, "Three", None)
    if visible is None or not hasattr(visible, "VisibleWidth") or width is None:
        raise RuntimeError("NX cannot set the 0.25 mm visible drawing-line width")
    visible.VisibleWidth = width


def _parent(builder, view):
    builder.View.Value = view


def _set_scale(builder, scale):
    import NXOpen.Drawings as D
    builder.ScaleType = D.ViewScaleBuilder.Type.Ratio
    builder.Numerator, builder.Denominator = map(float, scale[:2])


def _projected(part, parent, xy, scale):
    import NXOpen.Drawings as D
    b = part.DraftingViews.CreateProjectedViewBuilder(D.ProjectedView.Null)
    try:
        _parent(b.Parent, parent)
        _place(part, b.Placement, xy)
        _clean(b.Style)
        _set_scale(b.Style.ViewStyleGeneral.Scale, scale)
        return b.Commit()
    finally:
        b.Destroy()


def _section(part, parent, spec, context, xy, scale):
    import NXOpen
    import NXOpen.Drawings as D
    import NXOpen.UF
    kind = spec["type"]
    feat_ids = list(spec.get("section_through_feat_ids") or [])
    if not feat_ids and spec.get("section_through_feat_id"):
        feat_ids = [spec["section_through_feat_id"]]
    if not feat_ids:
        raise ValueError("Section view {} requires section_through_feat_id(s)".format(spec["view_id"]))
    feats = [_feature(context, fid) for fid in feat_ids]
    xyz = feats[0]["centroid_mm"]
    b = part.DraftingViews.CreateSectionViewBuilder(D.SectionView.Null)
    try:
        _parent(b.ParentView, parent)
        half = kind == "HalfSection"
        revolved = kind == "RevolvedSection"
        if half:
            b.SectionViewType = D.SectionViewBuilder.SectionLineType.Half
        elif revolved:
            b.SectionViewType = D.SectionViewBuilder.SectionLineType.Revolved
        else:
            b.SectionViewType = D.SectionViewBuilder.SectionLineType.SimpleStepped
        _place(part, b.ViewPlacement, xy)
        direction = _unit(spec["projection_direction"])
        # The hinge is the trace of the cutting plane in the parent view.
        n = parent.Matrix
        z = [n.Zx, n.Zy, n.Zz]
        hinge = _unit([direction[1]*z[2]-direction[2]*z[1],
                       direction[2]*z[0]-direction[0]*z[2], direction[0]*z[1]-direction[1]*z[0]])
        hb = b.ViewStyle.ViewStyleOrientation.HingeLine
        hb.VectorOption = D.HingeLineBuilder.Hingeline.Defined
        hb.SpecifyVector = part.Directions.CreateDirection(NXOpen.Point3d(*map(float, xyz)),
                                 NXOpen.Vector3d(*hinge), NXOpen.SmartObject.UpdateOption.WithinModeling)
        cut = _point(part, xyz)
        b.SectionLineSegments.SegmentLocation.AddCutSegment(cut)
        for extra_feat in feats[1:]:
            b.SectionLineSegments.SegmentLocation.AddCutSegment(_point(part, extra_feat["centroid_mm"]))
        if half:
            b.SectionLineSegments.RotationPoint = cut
            b.SectionLineSegments.SingleLeg = False
            # Both perpendicular legs intersect the actual feature axis. NX uses
            # the second pick to locate the bend, even when RotationPoint is set.
            b.SectionLineSegments.SegmentLocationForSecondLeg.AddCutSegment(cut)
        elif revolved:
            b.SectionLineSegments.RotationPoint = cut
            b.SectionLineSegments.SingleLeg = False
            second_xyz = feats[1]["centroid_mm"] if len(feats) > 1 else xyz
            b.SectionLineSegments.SegmentLocationForSecondLeg.AddCutSegment(_point(part, second_xyz))
        if spec.get("section_letter"):
            b.ViewStyle.ViewCommonViewLabel.Letter = spec["section_letter"]
        _clean(b.ViewStyle)
        _set_scale(b.ViewStyle.ViewStyleGeneral.Scale, scale)
        view = b.Commit()
    finally:
        b.Destroy()
    uf = NXOpen.UF.UFSession.GetUFSession()
    _, actual = measured_orientation(uf, view)
    if _distance(actual, direction) > 0.001:
        if _distance(actual, [-value for value in direction]) > 0.001:
            raise RuntimeError("Section {} was created on a different cutting plane".format(spec["view_id"]))
        editor = part.DraftingViews.CreateSectionViewBuilder(view)
        try:
            hinge = editor.ViewStyle.ViewStyleOrientation.HingeLine
            if not hasattr(hinge, "ReverseDirection"):
                raise RuntimeError("NX cannot reverse the section orientation of " + spec["view_id"])
            hinge.ReverseDirection = not hinge.ReverseDirection
            editor.Commit()
        finally:
            editor.Destroy()
        update(NXOpen.Session.GetSession(), "Refresh reversed section orientation")
        _, actual = measured_orientation(uf, view)
        if _distance(actual, direction) > 0.001:
            raise RuntimeError("NX kept section {} facing {} after reversal; expected {}".format(
                spec["view_id"], actual, direction))
    return view


def _detail(part, parent, spec, context, xy):
    import NXOpen.Drawings as D
    import NXOpen.UF
    feat = _feature(context, spec["detail_center_feat_id"])
    radius = float(spec["detail_radius_mm"])
    if radius <= 0:
        raise ValueError("Detail radius must be positive")
    uf = NXOpen.UF.UFSession.GetUFSession()
    origin = list(uf.View.MapModelToDrawing(parent.Tag, feat["centroid_mm"])) + [0.0]
    parent_scale, _ = measured_orientation(uf, parent)
    b = part.DraftingViews.CreateDetailViewBuilder(D.DetailView.Null)
    try:
        _parent(b.Parent, parent)
        b.Type = D.DetailViewBuilder.Types.Circular
        b.BoundaryPoint1 = _point(part, origin)
        b.BoundaryPoint2 = _point(part, [origin[0] + radius*parent_scale, origin[1], 0.0])
        if hasattr(D.DetailViewBuilder.LabelOnParentType, "LabelOnBoundary"):
            b.LabelOnParent = D.DetailViewBuilder.LabelOnParentType.LabelOnBoundary
        b.Associative = True
        b.Scale.Numerator, b.Scale.Denominator = parse_scale(spec["local_scale"])[:2]
        _place(part, b.Origin, xy)
        _clean(b.Style)
        return b.Commit()
    finally:
        b.Destroy()


def _detail_on_sheet(part, parent, spec, context, xy):
    destination = part.DrawingSheets.CurrentDrawingSheet
    source = next(sheet for sheet in part.DrawingSheets
                  if any(view.Tag == parent.Tag for view in sheet.GetDraftingViews()))
    if source.Tag == destination.Tag:
        return _detail(part, parent, spec, context, xy)
    # NX requires the parent to be on the active sheet during Detail creation.
    # Transfer the native detail before adding any dependent annotations.
    source.Open()
    try:
        detail = _detail(part, parent, spec, context, xy)
        if hasattr(part.DraftingViews, "MoveViewsToDrawing"):
            part.DraftingViews.MoveViewsToDrawing([detail], destination)
        else:
            import NXOpen.UF
            NXOpen.UF.UFSession.GetUFSession().Draw.MoveViewToDrawing(detail.Tag, destination.Tag)
    finally:
        destination.Open()
    if not any(view.Tag == detail.Tag for view in destination.GetDraftingViews()):
        raise RuntimeError("Cross-sheet detail was not transferred to " + destination.Name)
    return detail


def _view_scale(spec, plan, layout=None):
    """Resolve effective scale string for a view (local_scale > placement scale > per-sheet > global)."""
    if spec.get("local_scale"):
        return spec["local_scale"]
    if layout and spec["view_id"] in layout.get("view_placements", {}):
        placed_scale = layout["view_placements"][spec["view_id"]].get("scale")
        if placed_scale:
            return placed_scale
    sid = spec.get("sheet_id")
    if sid:
        for sheet_spec in (plan.get("sheets") or []):
            if isinstance(sheet_spec, dict) and sheet_spec.get("sheet_id") == sid and sheet_spec.get("sheet_scale"):
                return sheet_spec["sheet_scale"]
    return plan["sheet_scale"]


def create_views(session, part, comp, plan, context, layout, report=None, existing_views=None):
    import NXOpen
    views = dict(existing_views or {})
    created_here = {}
    todo = list(plan["views"])
    while todo:
        candidates = [v for v in todo if not v.get("parent_view_id") or v["parent_view_id"] in views]
        if not candidates:
            raise ValueError("Unresolved parent views")
        for spec in candidates:
            vid = spec["view_id"]
            xy = layout["view_placements"][vid]["center_mm"]
            parent = views.get(spec.get("parent_view_id"))
            kind = spec["type"]
            eff_scale = parse_scale(_view_scale(spec, plan, layout))
            if kind in ("Section", "HalfSection", "SteppedSection", "RevolvedSection"):
                view = _section(part, parent, spec, context, xy, eff_scale)
            elif kind == "Detail":
                view = _detail_on_sheet(part, parent, spec, context, xy)
            elif kind in ("Top", "Side", "Auxiliary") and parent is not None:
                view = _projected(part, parent, xy, eff_scale)
            else:
                view = _base(part, comp, spec, xy, eff_scale)
            if view is None:
                raise RuntimeError("NX did not create view " + vid)
            view.SetUserAttribute(VIEW_ID, -1, vid, NXOpen.Update.Option.Now)
            views[vid] = view
            created_here[vid] = view
            todo.remove(spec)
    update(session, "Refresh native drawing views")
    if report is not None:
        import NXOpen.UF
        uf = NXOpen.UF.UFSession.GetUFSession()
        anchors = report.setdefault("model_origin_on_sheet_before_annotations", {})
        for vid, view in created_here.items():
            anchors[vid] = list(uf.View.MapModelToDrawing(view.Tag, [0.0, 0.0, 0.0]))
    return created_here


def _selected(builder):
    return builder.View.Value


def _distance(a, b):
    return math.sqrt(sum((x-y)**2 for x,y in zip(a,b)))


def measured_orientation(uf, view):
    origin = uf.View.MapModelToDrawing(view.Tag, [0.0, 0.0, 0.0])
    columns = []
    for i in range(3):
        basis = [0.0, 0.0, 0.0]
        basis[i] = 1.0
        pt = uf.View.MapModelToDrawing(view.Tag, basis)
        columns.append([pt[j]-origin[j] for j in range(2)])
    x, y = zip(*columns)
    normal = _unit([x[1]*y[2]-x[2]*y[1], x[2]*y[0]-x[0]*y[2], x[0]*y[1]-x[1]*y[0]])
    return math.sqrt(sum(t*t for t in x)), normal


def visible_cut_strokes(a, b, end_length):
    """Return the two visible ends of a native shortened cutting-plane line."""
    length = _distance(a,b)
    if end_length is None or length<=2.*end_length:
        return [(a,b)]
    direction = [(v-u)/length for u,v in zip(a,b)]
    return [(a,[x+end_length*d for x,d in zip(a,direction)]),
            ([x-end_length*d for x,d in zip(b,direction)],b)]


def section_line_strokes(part, uf, section):
    """Read the parent-view markings drawn by the native section-line style."""
    draw = uf.Draw
    tag = draw.AskSxlineOfSxview(section.Tag)
    read = draw.AskHalfSxline if str(draw.AskSxlineType(tag))=="4" else draw.AskSimpleSxline
    editor = part.DraftingViews.CreateSectionViewBuilder(section)
    try:
        style = editor.ViewStyle.ViewSectionLineStyleBuilder
        extent = float(style.LineLength) if style.UseLineLength else None
    finally:
        editor.Destroy()
    result = []
    for segment in read(tag)[6]:
        definition,curve,_ = draw.AskSxlineSxseg(segment)
        kind = str(definition.SxsegType)
        if kind not in ("1","2","3"):
            continue
        native = uf.Curve.AskLineData(curve)
        a,b = list(native.StartPoint[:2]),list(native.EndPoint[:2])
        segments = [(a,b)] if kind=="1" else visible_cut_strokes(a,b,extent)
        result.extend({"type":"SectionArrow" if kind=="1" else "CuttingPlane","start":x,"end":y}
                      for x,y in segments if _distance(x,y)>.05)
    if not result:
        raise ValueError("No measurable native section line or arrows: " + section.Name)
    return result


def reconcile_views(part, plan, context, layout, report):
    import NXOpen
    import NXOpen.UF
    import NXOpen.Drawings as D
    uf = NXOpen.UF.UFSession.GetUFSession()
    views = {}
    view_sheets = {}
    sheet_scales = {spec["name"]: spec.get("sheet_scale") or plan["sheet_scale"]
                    for spec in plan.get("sheets", [])}
    report["sheet_scales_readback"] = []
    for sheet in part.DrawingSheets:
        sheet.Open()
        if sheet.ProjectionAngle != D.DrawingSheet.ProjectionAngleType.FirstAngle:
            raise RuntimeError("Reopened sheet does not use first-angle projection: " + sheet.Name)
        num, den = sheet.GetScale()
        if abs(num / den - parse_scale(sheet_scales.get(sheet.Name, plan["sheet_scale"]))[2]) > 1e-5:
            raise RuntimeError("Reopened sheet has an incorrect scale: " + sheet.Name)
        report["sheet_scales_readback"].append({"sheet": sheet.Name, "scale": [num, den]})
        for v in sheet.GetDraftingViews():
            if v.HasUserAttribute(VIEW_ID, NXOpen.NXObject.AttributeType.String, -1):
                key = v.GetStringUserAttribute(VIEW_ID, -1)
                if key in views:
                    raise ValueError("Duplicate native view ID " + key)
                views[key] = v
                view_sheets[key] = sheet.Tag
    report["views_readback"] = []
    for spec in plan["views"]:
        vid, kind = spec["view_id"], spec["type"]
        v = views[vid]
        required = (D.SectionView if kind in ("Section", "HalfSection", "SteppedSection", "RevolvedSection")
                    else D.DetailView if kind == "Detail" else (
                        D.ProjectedView if kind in ("Side", "Top", "Auxiliary") and spec.get("parent_view_id") else D.BaseView))
        if not isinstance(v, required) or v.IsOutOfDate:
            raise RuntimeError("Wrong native type or out-of-date view " + vid)
        parent = views.get(spec.get("parent_view_id"))
        actual_scale, normal = measured_orientation(uf, v)
        target_scale = parse_scale(_view_scale(spec, plan, layout))[2]
        if abs(actual_scale-target_scale) > 1e-5:
            raise RuntimeError("{} actual scale {} expected {}".format(vid, actual_scale, target_scale))
        if hasattr(v, "GetDrawingReferencePoint"):
            origin = v.GetDrawingReferencePoint()
            xy = [origin.X, origin.Y]
        else:
            xy = list(uf.Draw.AskDrawingRefPt(v.Tag))
        expected_xy = layout["view_placements"][vid]["center_mm"]
        projected_origin = list(uf.View.MapModelToDrawing(v.Tag, [0.0, 0.0, 0.0]))
        before = report.get("model_origin_on_sheet_before_annotations", {}).get(vid)
        if before is not None and _distance(before, projected_origin) > 0.05:
            raise RuntimeError("Projected model geometry moved during annotation/save: " + vid)
        if parent is not None and view_sheets[vid] == view_sheets[spec["parent_view_id"]] and kind != "Detail":
            parent_xy = layout["view_placements"][spec["parent_view_id"]]["center_mm"]
            planned_delta = [x-y for x,y in zip(expected_xy, parent_xy)]
            axis = max(range(2), key=lambda i: abs(planned_delta[i]))
            if hasattr(parent, "GetDrawingReferencePoint"):
                ref = parent.GetDrawingReferencePoint()
                parent_ref = [ref.X, ref.Y]
            else:
                parent_ref = uf.Draw.AskDrawingRefPt(parent.Tag)
            if planned_delta[axis] * (xy[axis] - parent_ref[axis]) <= 0.0:
                raise RuntimeError("Reopened view on wrong side of parent: " + vid)
        row = {"id": vid, "type": type(v).__name__, "scale": actual_scale, "view_normal": normal,
               "native_reference_point_mm": xy, "placement_mm": expected_xy,
               "model_origin_on_sheet_mm": projected_origin}
        if kind in ("Front", "Top", "Side", "Isometric") and _distance(normal, _unit(spec["projection_direction"])) > 0.001:
            raise RuntimeError("{} has wrong viewing direction {} for {}".format(vid, normal, spec["projection_direction"]))
        if kind in ("Section", "HalfSection"):
            line = uf.Draw.AskSxlineOfSxview(v.Tag)
            read = uf.Draw.AskHalfSxline if kind == "HalfSection" else uf.Draw.AskSimpleSxline
            step, arrow, pt, _, children, count, segments, status = read(line)
            if pt != parent.Tag or v.Tag not in children or str(status) != "1" or count < 2:
                raise RuntimeError("Invalid section line or parent for " + vid)
            expected = _feature(context, spec["section_through_feat_id"])["centroid_mm"]
            model_center = uf.View.MapModelToDrawing(parent.Tag, expected)
            direction = _unit(spec["projection_direction"])
            ray = uf.View.MapModelToDrawing(parent.Tag, [p+d for p,d in zip(expected, direction)])
            projected = _unit([p-q for p,q in zip(model_center,ray)])
            if _distance(normal, direction) > 0.001 or _distance(arrow[:2], projected) > 0.001:
                raise RuntimeError("Section {} has viewing direction {} and arrows {}; expected {} and {}".format(
                    vid, normal, list(arrow[:2]), direction, projected))
            distances = []
            legs = []
            for seg in segments:
                data, curve, _ = uf.Draw.AskSxlineSxseg(seg)
                segment_type = str(data.SxsegType)
                if segment_type in ("2", "3"):  # cut, bend
                    geom = uf.Curve.AskLineData(curve)
                    a, z = geom.StartPoint, geom.EndPoint
                    dx, dy = z[0]-a[0], z[1]-a[1]
                    if math.hypot(dx,dy) > 1e-6:
                        legs.append({"kind": "cut" if segment_type == "2" else "bend",
                                     "start": list(a[:2]), "end": list(z[:2])})
                        distances.append(abs(dx*(a[1]-model_center[1])-dy*(a[0]-model_center[0]))/math.hypot(dx,dy))
            if not distances or max(distances) > 0.1:
                raise RuntimeError("Section line misses target feature " + vid)
            if kind == "HalfSection":
                cut = [l for l in legs if l["kind"] == "cut"]
                bend = [l for l in legs if l["kind"] == "bend"]
                if len(cut) != 1 or len(bend) != 1:
                    raise RuntimeError("Half section lacks its perpendicular second leg: " + vid)
                for leg in (cut[0], bend[0]):
                    if min(_distance(leg[key], model_center) for key in ("start","end")) > 0.1:
                        raise RuntimeError("Half-section legs do not meet at the feature center: " + vid)
                directions = [_unit([q-p for p,q in zip(l["start"], l["end"])]) for l in (cut[0], bend[0])]
                if abs(sum(x*y for x,y in zip(*directions))) > 0.001:
                    raise RuntimeError("Half-section legs are not perpendicular: " + vid)
            editor = part.DraftingViews.CreateSectionViewBuilder(v)
            try:
                letter = editor.ViewStyle.ViewCommonViewLabel.Letter
                if not letter or (spec.get("section_letter") and letter != spec["section_letter"]):
                    raise RuntimeError("Section label missing or differs from plan: " + vid)
            finally:
                editor.Destroy()
            row.update({"parent": parent.Name, "arrow_direction": list(arrow), "cut_offset_mm": max(distances),
                        "section_letter": letter, "legs_on_parent_sheet_mm": legs})
        elif kind == "Detail":
            b = part.DraftingViews.CreateDetailViewBuilder(v)
            try:
                a, z = b.BoundaryPoint1.Coordinates, b.BoundaryPoint2.Coordinates
                p, q = [a.X,a.Y,a.Z], [z.X,z.Y,z.Z]
                center = uf.View.MapModelToDrawing(parent.Tag, _feature(context,spec["detail_center_feat_id"])["centroid_mm"])
                radius = _distance(p,q) / measured_orientation(uf,parent)[0]
                if (_selected(b.Parent).Tag != parent.Tag or _distance(p[:2], center) > 0.05
                        or abs(radius-spec["detail_radius_mm"]) > 0.05):
                    raise RuntimeError("Incorrect detail parent, center, or boundary " + vid)
                row.update({"parent":parent.Name, "center_on_parent_sheet_mm":p[:2], "radius_mm":radius})
            finally:
                b.Destroy()
        elif parent is not None:
            b = part.DraftingViews.CreateProjectedViewBuilder(v)
            try:
                if _selected(b.Parent).Tag != parent.Tag:
                    raise RuntimeError("Wrong projected view parent " + vid)
            finally:
                b.Destroy()
        report["views_readback"].append(row)
    return views
