"""Explicit drawing-sheet assignments and native 58-template sheets (NX 12+)."""


def page_views(plan):
    sheets = plan.get("sheets") or []
    if not sheets:
        return [(None, list(plan["views"]))]
    ids = [s["sheet_id"] for s in sheets]
    names = [s["name"].casefold() for s in sheets]
    if len(ids) != len(set(ids)) or len(names) != len(set(names)):
        raise ValueError("Sheet IDs and NX sheet names must be unique.")
    by_id = {key: [] for key in ids}
    owners = {}
    for view in plan["views"]:
        sid = view.get("sheet_id") or (ids[0] if len(ids) == 1 else None)
        if sid not in by_id:
            raise ValueError("Missing or unknown sheet for view " + view["view_id"])
        by_id[sid].append(view)
        owners[view["view_id"]] = sid
    cross_sheet_allowed = ("Detail", "Section", "HalfSection", "SteppedSection", "RevolvedSection")
    order = {sid: idx for idx, sid in enumerate(ids)}
    for view in plan["views"]:
        parent = view.get("parent_view_id")
        if parent and owners.get(parent) != owners[view["view_id"]]:
            if view.get("type") in cross_sheet_allowed and parent in owners and order[owners[parent]] < order[owners[view["view_id"]]]:
                continue
            raise ValueError("Projected parents and children must occupy the same sheet: " + view["view_id"])
    if any(not group for group in by_id.values()):
        raise ValueError("Each drawing sheet must have at least one planned view.")
    return [(sid, by_id[sid]) for sid in ids]


def sheet_plans(plan, layout):
    """Yield (sheet_id, per-sheet plan, per-sheet layout), preserving global entity IDs."""
    sheet_scales = {
        s["sheet_id"]: s["sheet_scale"]
        for s in (plan.get("sheets") or [])
        if isinstance(s, dict) and s.get("sheet_id") and s.get("sheet_scale")
    }
    for index,(sid, views) in enumerate(page_views(plan)):
        selected = {v["view_id"] for v in views}
        local = dict(plan)
        local.pop("sheets", None)
        if sid in sheet_scales:
            local["sheet_scale"] = sheet_scales[sid]
        local["views"] = views
        if index:
            local.pop("parts_list",None)
        for group in ("datums", "dimensions", "gdt_frames", "surface_finish", "local_notes"):
            local[group] = [item for item in plan.get(group, []) if item.get("view_id") in selected
                            or (len(plan.get("sheets", [])) <= 1 and not item.get("view_id"))]
        placement = dict(layout)
        placement["view_placements"] = {vid:layout["view_placements"][vid] for vid in selected}
        local["sheet_layout"] = placement
        yield sid, local, placement


def create_sheets(part, plan, template_path):
    """Create sheets before placing any views so no geometry is copied between sheets."""
    import NXOpen.Drawings
    import NXOpen.UF
    from layout_and_scale import parse_scale
    specs = plan.get("sheets") or []
    existing = list(part.DrawingSheets)
    if not specs:
        return [(None, existing[0])]
    page_views(plan)
    if len(existing) != 1:
        raise ValueError("Multi-sheet generation requires a one-sheet 58 master template.")
    from nx_title import title_cells, _shape as _formulas
    original_cells = _formulas(title_cells(part))
    created = []
    uf = NXOpen.UF.UFSession.GetUFSession()
    for index, spec in enumerate(specs):
        page_scale = spec.get("sheet_scale") or plan["sheet_scale"]
        numerator, denominator, _ = parse_scale(page_scale)
        if index == 0:
            sheet = existing[0]
        else:
            before = {s.Tag for s in part.DrawingSheets}
            before_cells = _formulas(title_cells(part))
            part.DrawingSheets.SheetTemplates.Create(template_path)
            added = [s for s in part.DrawingSheets if s.Tag not in before]
            if len(added) != 1:
                raise ValueError("58 sheet template produced {} new sheets.".format(len(added)))
            sheet = added[0]
            delta = _formulas(title_cells(part)) - before_cells
            if any(delta[key] < count for key, count in original_cells.items()):
                raise ValueError("Added sheet is missing linked 58 title-block cells.")
        sheet.Open()
        if sheet.Name != spec["name"]:
            uf.Draw.RenameDrawing(sheet.Tag, spec["name"])
        if sheet.Name != spec["name"]:
            raise ValueError("NX sheet name was not applied.")
        if abs(sheet.Length-420) > 0.1 or abs(sheet.Height-297) > 0.1:
            raise ValueError("Expected a landscape A3 sheet in the 58 template.")
        sheet.SetParameters(sheet.Height, sheet.Length, numerator, denominator, sheet.Units,
                            NXOpen.Drawings.DrawingSheet.ProjectionAngleType.FirstAngle)
        created.append((spec["sheet_id"], sheet))
    created[0][1].Open()
    return created


def check_sheet_membership(part, plan, view_objects):
    """Read actual per-sheet drafting-view ownership after reopening the PRT."""
    if not plan.get("sheets"):
        return [s.Name for s in part.DrawingSheets]
    expected = [s["name"] for s in plan["sheets"]]
    actual = list(part.DrawingSheets)
    if [s.Name for s in actual] != expected:
        raise ValueError("Reopened sheet names or order differ from plan.")
    for sheet, (_, specs) in zip(actual, page_views(plan)):
        sheet.Open()
        on_sheet = {v.Tag for v in sheet.GetDraftingViews()}
        for spec in specs:
            obj = view_objects.get(spec["view_id"])
            if obj is None or obj.Tag not in on_sheet:
                raise ValueError("Wrong sheet for {} ({})".format(spec["view_id"], sheet.Name))
    actual[0].Open()
    return expected


def section_letter_rows(part, uf, sheet_tag):
    """Read native section letters and detail markers on the requested sheet."""
    import NXOpen
    from nx_annotations import _text_box
    from nx_line_audit import native_lines

    sheet_view = NXOpen.TaggedObjectManager.GetTaggedObject(uf.Draw.AskViewOfDrawing(sheet_tag))
    sheet = NXOpen.TaggedObjectManager.GetTaggedObject(sheet_tag)
    view_labels = {uf.Draw.AskViewLabel(v.Tag) for v in sheet.GetDraftingViews()}
    rows = {}
    for note in part.Notes:
        if note.Tag in view_labels or not any("@VWLETTER_DISP>" in line for line in note.GetText()):
            continue
        dependent, view_name = uf.View.AskViewDependentStatus(note.Tag)
        if dependent and view_name == sheet_view.Name:
            rows["Section letter " + note.JournalIdentifier] = {
                "text_bbox_mm": _text_box(uf, note).to_dict(), "lines": []
            }
    tag = 0
    # UF_drafting_entity_type and UF_draft_label_on_parent_subtype. NX omits
    # these internally generated detail labels from the public Labels collection.
    while True:
        tag = uf.Obj.CycleObjsInPart(part.Tag, 25, tag)
        if not tag:
            break
        if tuple(uf.Obj.AskTypeAndSubtype(tag)) == (25, 22):
            dependent, view_name = uf.View.AskViewDependentStatus(tag)
            if dependent and view_name == sheet_view.Name:
                label = NXOpen.TaggedObjectManager.GetTaggedObject(tag)
                rows["Detail marker " + label.JournalIdentifier] = {
                    "text_bbox_mm": _text_box(uf, label).to_dict(), "lines": native_lines(part, label)
                }
    return rows


def section_stroke_rows(part, uf, sheet_tag):
    import NXOpen
    import NXOpen.Drawings as drawings
    from nx_views import section_line_strokes

    sheet = NXOpen.TaggedObjectManager.GetTaggedObject(sheet_tag)
    return {"Section strokes " + view.Name:{"lines":section_line_strokes(part,uf,view)}
            for view in sheet.GetDraftingViews() if isinstance(view,drawings.SectionView)}


def native_view_mark_obstacles(geometry):
    """Reserve native labels, section arrows and cutting lines in sheet millimetres."""
    import math
    import NXOpen.Drawings
    from layout_and_scale import Rect2D
    boxes = []
    for item in geometry.values():
        tag = item.uf.Draw.AskViewLabel(item.view.Tag)
        if tag:
            corner, width, height = item.uf.Drf.AskAnnotationTextBox(tag)
            if width <= 0 or height <= 0:
                raise ValueError("NX returned an empty drawing-view label: " + item.view.Name)
            x, y = corner[:2]
            boxes.append(Rect2D(x, y-height, x+width, y).inflated(1.5))
        if not isinstance(item.view, NXOpen.Drawings.SectionView):
            continue
        drawing = item.uf.Draw
        line = drawing.AskSxlineOfSxview(item.view.Tag)
        read = drawing.AskHalfSxline if str(drawing.AskSxlineType(line)) == "4" else drawing.AskSimpleSxline
        segments = read(line)[6]
        arrow, _ = drawing.AskSxlineDisplay(line)
        for segment in segments:
            definition, curve, _ = drawing.AskSxlineSxseg(segment)
            kind = str(definition.SxsegType)
            if kind not in ("1", "2"):
                continue
            mark = item.uf.Curve.AskLineData(curve)
            start, end = mark.StartPoint, mark.EndPoint
            if kind == "2":  # Cutting plane: avoid a broad rectangle around diagonal cuts.
                dx, dy = end[0]-start[0], end[1]-start[1]
                count = max(1, int(math.ceil(min(abs(dx), abs(dy)))))
                for i in range(count):
                    x0, y0 = start[0]+dx*i/count, start[1]+dy*i/count
                    x1, y1 = start[0]+dx*(i+1)/count, start[1]+dy*(i+1)/count
                    boxes.append(Rect2D(min(x0,x1), min(y0,y1),
                                        max(x0,x1), max(y0,y1)).inflated(.5))
                continue
            # The 58 template puts the parent-view letter behind the arrow shaft.
            # Reserve the shaft plus its continuation and the label's font height.
            rear = [2 * end[i] - start[i] for i in (0, 1)]
            pad = max(arrow.Size, height if tag else 0.) + 1.5
            boxes.append(Rect2D(min(start[0], rear[0]), min(start[1], rear[1]),
                                max(start[0], rear[0]), max(start[1], rear[1])).inflated(pad))
    return boxes


def pitch_circle_members(geometry, plan, features):
    """Include only real members in this view, including an explicitly shared pitch circle."""
    from itertools import combinations
    from nx_compat import require
    from nx_geom_map import distinct_circles, norm

    result = {}
    for dim in plan["dimensions"]:
        if dim["dim_type"] != "PCD":
            continue
        vid, ident, fid = dim["view_id"], dim["dim_id"], dim["feat_id"]
        geo = geometry[vid]
        members = distinct_circles(geo.candidates(features[fid], dim))
        require(len(members) == features[fid].get("count") and all(c["full"] for c in members),
                "PCD is missing full projected hole members: " + ident)
        points = [c["center"] for c in members]
        if len(points) == 2:
            center = ((points[0][0] + points[1][0]) / 2.0, (points[0][1] + points[1][1]) / 2.0)
            radius = norm(points[0], center)
            require(radius > 0.05, "Two-hole PCD members coincide: " + ident)
        else:
            triples = []
            a = points[0] if points else None
            for b,c in combinations(points[1:],2):
                u,v = [b[i]-a[i] for i in (0,1)], [c[i]-a[i] for i in (0,1)]
                det = 2.*(u[0]*v[1]-u[1]*v[0])
                triples.append((abs(det),det,u,v))
            require(triples and max(t[0] for t in triples)>.01, "PCD needs three non-collinear projected holes: " + ident)
            _,det,u,v = max(triples,key=lambda t:t[0])
            uu,vv = sum(x*x for x in u),sum(x*x for x in v)
            center = a[0]+(uu*v[1]-vv*u[1])/det, a[1]+(vv*u[0]-uu*v[0])/det
            radius = norm(points[0],center)
        shared = {g["feat_id"] for g in plan["gdt_frames"] if g["view_id"]==vid and
                  ident in g.get("related_ted_dim_ids",[]) and g["feat_id"]!=fid}
        for other in sorted(shared):
            related = distinct_circles(geo.candidates(features[other],{}))
            require(len(related) == features[other].get("count") and all(c["full"] for c in related),
                    "Shared PCD is missing full projected members: " + other)
            members.extend(related)
        unique = {c["obj"].Tag:c for c in members}
        require(all(abs(norm(c["center"],center)-radius)<.01 for c in unique.values()),
                "Projected hole axes do not share one pitch circle: " + ident)
        result[ident] = vid, list(unique.values())
    return result


def verify_pitch_circles(part, expected):
    import NXOpen.Annotations as ann
    from nx_compat import editing, require

    observed = []
    marks = part.Annotations.Centerlines
    for obj in marks:
        if isinstance(obj,ann.BoltCircleCenterline):
            with editing(marks.CreateBoltCircleCenterlineBuilder(obj)) as builder:
                observed.append((obj, bool(builder.FullCircle), {c.Tag for c in builder.Locations.GetArray()}))
    result = {}
    for ident,(vid,curves) in expected.items():
        tags = {c["obj"].Tag for c in curves}
        hits = [(obj,full,actual) for obj,full,actual in observed if tags.intersection(actual)]
        require(len(hits)==1 and hits[0][1] and hits[0][2]==tags,
                "Expected one native bolt circle on the exact projected members: " + ident)
        result[ident] = {"view_id":vid,"type":type(hits[0][0]).__name__,"full_circle":True,
                         "member_centers_mm":[list(c["center"][:2]) for c in curves]}
    return result


def hole_center_marks(part, geometry, plan, features, create, pitch_circles):
    """Mark a visible complete circular hole once in each planned hole view."""
    import NXOpen
    from nx_compat import editing, native_commit, require
    key_attribute = "NXDRAW_HOLE_CENTER"
    groups = {}
    excluded = set()
    # The native bolt-circle annotation supplies its own radial marks.
    # Reserve only the projected member circles it actually represents.
    for vid,curves in pitch_circles.values():
        excluded.update((vid, round(c["center"][0],4), round(c["center"][1],4)) for c in curves)
    excluded_tags = {c["obj"].Tag for vid,geo in geometry.items() for c in geo.curves if c["type"]=="arc" and
                     (vid, round(c["center"][0],4), round(c["center"][1],4)) in excluded}
    for dim in plan["dimensions"]:
        feature = features[dim["feat_id"]]
        is_circular_feat = bool(feature.get("is_internal")) or (
            feature.get("type") == "CylindricalFace" and dim["dim_type"] == "Diameter"
        )
        if not is_circular_feat or dim["dim_type"] not in ("Diameter", "PCD", "Thread", "Angle"):
            continue
        vid = dim["view_id"]
        geo = geometry[vid]
        for curve in geo.candidates(feature, {"view_id":vid}):
            if curve["type"] == "arc" and curve["full"]:
                key = (vid, round(curve["center"][0],4), round(curve["center"][1],4))
                if key not in excluded:
                    groups.setdefault(key, []).append(curve)
    result = {}
    marks = part.Annotations.Centerlines
    by_key = {}
    for mark in marks:
        if isinstance(mark,NXOpen.Annotations.CenterMark):
            with editing(marks.CreateCenterMarkBuilder(mark)) as builder:
                require(not any(c.Tag in excluded_tags for c in builder.Locations.GetArray()),
                        "Native orthogonal center mark overlaps a pitch-circle member")
        if mark.HasUserAttribute(key_attribute, NXOpen.NXObject.AttributeType.String, -1):
            key = mark.GetStringUserAttribute(key_attribute, -1)
            require(key not in by_key, "Duplicate drawing hole center mark: " + key)
            by_key[key] = mark
    for vid, x, y in excluded:
        label = "{}/{:.4f}/{:.4f}".format(vid,x,y)
        require(label not in by_key, "PCD member has a redundant orthogonal center mark: " + label)
    for key, curves in sorted(groups.items()):
        vid, x, y = key
        label = "{}/{:.4f}/{:.4f}".format(vid,x,y)
        if create:
            require(label not in by_key, "Center mark already exists: " + label)
            # Concentric outlines share their center mark. Use the outside ring
            # so that the cross extends past the complete hole projection.
            curve = max(curves,key=lambda c:c["radius"])
            with editing(marks.CreateCenterMarkBuilder(NXOpen.Annotations.CenterMark.Null)) as builder:
                point = NXOpen.Point3d(*curve["model"])
                require(builder.Locations.Add(NXOpen.InferSnapType.SnapType.Center,curve["obj"],geometry[vid].view,
                                              point,NXOpen.NXObject.Null,NXOpen.View.Null,NXOpen.Point3d(0.,0.,0.)),
                        "NX rejected a projected hole center: " + label)
                mark = native_commit(builder)
            mark.SetUserAttribute(key_attribute,-1,label,NXOpen.Update.Option.Now)
        else:
            mark = by_key.get(label)
            require(isinstance(mark,NXOpen.Annotations.CenterMark), "Missing native hole center mark: " + label)
            with editing(marks.CreateCenterMarkBuilder(mark)) as builder:
                targets = builder.Locations.GetArray()
                require(len(targets)==1 and targets[0].Tag in {c["obj"].Tag for c in curves},
                        "Center mark lost the projected hole edge: " + label)
        result[label] = {"view_id":vid, "center_mm":[x,y], "type":type(mark).__name__,
                         "status":"created" if create else "verified"}
    return result
