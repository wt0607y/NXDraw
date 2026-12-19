"""Native datum targets and 58 assembly parts-list callouts."""

from nx_compat import editing, item_id, native_commit, near, require, tag_item, updated
from nx_geom_map import ViewGeometry, component_chain, coordinates, face_match, norm, point_on_segment


def supplemental_ids(plan):
    ids = ["DATUM_TARGET_" + item["target_id"] for item in plan.get("datum_targets", [])]
    ids.extend("BALLOON_{}".format(item["item_no"]) for item in plan.get("balloons", []))
    if (plan.get("parts_list") or {}).get("enabled"):
        ids.append("PARTS_LIST")
    return ids


def _master_leaves(part):
    master, = part.ComponentAssembly.RootComponent.GetChildren()
    pending = list(master.GetChildren())
    leaves = []
    while pending:
        component = pending.pop()
        if not component.IsSuppressed:
            children = component.GetChildren()
            if children:
                pending.extend(children)
            else:
                leaves.append(component)
    return leaves


def _balloon_component(parts, item):
    key = item["component_name"].casefold()
    candidates = [comp for comp in parts if key in (comp.Name.casefold(), comp.DisplayName.casefold())]
    path = item.get("occurrence_path")
    if path:
        candidates = [comp for comp in candidates if component_chain(comp)[-len(path):] == path]
    require(len(candidates) == 1, "Balloon {} needs a unique component occurrence".format(item["item_no"]))
    return candidates[0]


def _parts_list_sections(uf, sheet):
    import NXOpen

    owner = NXOpen.TaggedObjectManager.GetTaggedObject(uf.Draw.AskViewOfDrawing(sheet.Tag))
    matches = []
    for tag in uf.Plist.AskTags()[0]:
        for index in range(uf.Tabnot.AskNmSections(tag)):
            section = uf.Tabnot.AskNthSection(tag,index)
            dependent, view_name = uf.View.AskViewDependentStatus(section)
            if dependent and view_name == owner.Name:
                matches.append((tag,section))
    return matches


def check_parts_list_scope(part, enabled, remove_extra=False):
    import NXOpen.UF

    uf = NXOpen.UF.UFSession.GetUFSession()
    sheets = list(part.DrawingSheets)
    current = part.DrawingSheets.CurrentDrawingSheet
    try:
        for index, sheet in enumerate(sheets):
            matches = _parts_list_sections(uf, sheet)
            expected = int(enabled and index == 0)
            if remove_extra and not expected and matches:
                sheet.Open()
                for table, section in matches:
                    require(uf.Tabnot.AskNmSections(table) == 1,
                            "An extra parts-list section shares a native table with another sheet")
                    uf.Obj.DeleteObject(table)
                matches = _parts_list_sections(uf, sheet)
            require(len(matches) == expected,
                    "Sheet {} must own {} native parts-list sections, found {}".format(
                        sheet.Name, expected, len(matches)))
    finally:
        current.Open()


def _read_table(part, uf, sheet, plan, profile, configure=False):
    from layout_and_scale import Rect2D
    from nx_title import _value, _values

    matches = _parts_list_sections(uf, sheet)
    require(len(matches) == 1, "The 58 assembly sheet must own one native parts-list section")
    table, section = matches[0]
    if configure:
        uf.Plist.Update(table)
    members = _master_leaves(part)
    native_members = set(uf.Plist.AskObjects(table)[1])
    require(native_members == {comp.Tag for comp in members},
            "Native parts list membership differs from the master assembly occurrences")
    tabs = uf.Tabnot
    cols = [tabs.AskNthColumn(table,i) for i in range(tabs.AskNmColumns(table))]
    header = tabs.AskNthHeaderRow(table,0)
    captions = ["".join(tabs.AskEvaluatedCellText(tabs.AskCellAtRowCol(header,col)).split()) for col in cols]
    fields = dict(item_no="序号",part_no="代号",name="名称",quantity="数量",material="材料")
    require(all(captions.count(label) == 1 for label in fields.values()),"Unexpected 58 parts-list columns")
    fields = {key:cols[captions.index(label)] for key,label in fields.items()}
    native_rows = [tabs.AskNthRow(table,i) for i in range(tabs.AskNmRows(table))]
    records = [{key:tabs.AskEvaluatedCellText(tabs.AskCellAtRowCol(row,col)).strip() for key,col in fields.items()}
               for row in native_rows]
    require(records and sum(int(row["quantity"]) for row in records) == len(members),"Incorrect native bill quantities")
    require(len({row["item_no"] for row in records}) == len(records),"Duplicate native parts-list item numbers")
    for item in plan.get("balloons", []):
        selected = _balloon_component(members,item)
        source = _values(selected.Prototype)
        actual = next((row for row in records if row["item_no"] == str(item["item_no"])), None)
        part_no = _value("DB_PART_NO",source)
        required_no = part_no[1] if part_no else None
        observed_no = actual["part_no"] if actual else None
        require(required_no and observed_no == required_no,
                "Parts-list item {} references {!r}; {} requires {!r}. Native rows: {}".format(
                    item["item_no"], observed_no, item["component_name"], required_no,
                    [(row["item_no"], row["part_no"]) for row in records]))
        for key in ("part_no","material","quantity"):
            value = item.get(key)
            require(value is None or str(value) == actual[key],"Parts-list {} differs for item {}".format(key,item["item_no"]))
    headers = [tabs.AskNthHeaderRow(table,i) for i in range(tabs.AskNmHeaderRows(table))]
    height = sum(tabs.AskRowHeight(row) for row in headers + native_rows)
    width = sum(tabs.AskColumnWidth(col) for col in cols)
    x,y,z = uf.Drf.AskOrigin(section)
    prefs = uf.Plist.AskPrefs(table)
    # UF_PLIST_grow_direction_up is explicitly 1 in uf_plist_types.h.
    grows_up = int(str(prefs.GrowDirection)) == 1
    anchor = (plan.get("parts_list") or {}).get("anchor","AboveTitleBlock")
    config = profile["sheet_a3_mm"]
    right = config["parts_list"]["right_mm"]
    if anchor == "TopRight":
        top = sheet.Height-config["margin_top"]
        anchor_y = top-height if grows_up else top
    else:
        bottom = config["parts_list"]["bottom_mm"]
        anchor_y = bottom if grows_up else bottom+height
    if configure:
        uf.Drf.SetOrigin(section,[right,anchor_y,z])
        x,y,z = uf.Drf.AskOrigin(section)
    near(y,anchor_y,"vertical parts-list anchor",.05)
    near(x,right,"horizontal parts-list anchor",.05)
    ymin,ymax = (y,y+height) if grows_up else (y-height,y)
    box = Rect2D(x-width,ymin,x,ymax)
    require(box.xmin >= 25. and box.xmax < sheet.Length and box.ymin >= 10. and box.ymax < sheet.Height,
            "Native parts list does not fit on the current sheet")
    return records,box


def _target_attachment(geo, item, feature):
    from extract_geometry import uf_method

    curves = geo.candidates(feature,item)
    point = item.get("target_point_mm") or feature.get("centroid_mm")
    require(point is not None,"Datum target needs a model point")
    if item["target_type"] == "Line" or item.get("source_edge_ids"):
        xy = geo.uf.View.MapModelToDrawing(geo.view.Tag,list(point))[:2]
        valid = [c for c in curves if c["type"] == "line" and point_on_segment(xy,c["start"],c["end"],.05)]
        require(len(valid) == 1,"Datum target point must identify a unique projected edge")
        return valid[0]["obj"],point
    contains = uf_method(geo.uf,"AskPointContainment")
    faces = {f.Tag:f for curve in curves for f in curve["faces"] if face_match(f,feature)}
    states = [(face,contains(list(point),face.Tag)) for face in faces.values()]
    matched = [face for face,state in states if state in (1,3)]
    require(len(matched) == 1,"Datum target {} at {} does not identify a unique physical face: {}".format(
        item["target_id"],point,[(face.JournalIdentifier,state,component_chain(face),
                                  uf_method(geo.uf,"AskFaceData")(face.Tag)[3]) for face,state in states]))
    return matched[0],point


def _target_kind(ann, item):
    return getattr(ann.DatumTargetBuilder.Types,{"CircularArea":"Circular","RectangularArea":"Rectangular"}
                   .get(item["target_type"],item["target_type"]))


def _balloon_attachments(geo, component, side):
    intervals = {"Left":(0,-1.),"Right":(0,1.),"Bottom":(1,-1.),"Top":(1,1.)}
    axis, sign = intervals[side]
    curves = [row for row in geo.curves if any(getattr(edge.OwningComponent,"Tag",0) == component.Tag
                                               for edge in row["edges"])
              and (row["type"] == "arc" or norm(row["start"],row["end"]) > .05)]
    require(curves,"No visible outline of balloon component " + component.Name)
    curves.sort(key=lambda c:(sign*c["center"][axis], norm(c["start"],c["end"])),reverse=True)
    for curve in curves:
        if curve["type"] == "line":
            for fraction in (.5,.3,.7,.15,.85):
                point = tuple(a + fraction*(b-a) for a,b in zip(curve["model_start"],curve["model_end"]))
                yield curve["obj"],point
        else:
            yield curve["obj"],curve["pick"]


def _other_component_boxes(geo, component):
    from layout_and_scale import Rect2D

    others = {}
    for row in geo.curves:
        if row["type"] == "arc":
            x,y = row["center"]
            radius = row["r_sheet"]
            points = [(x-radius,y-radius),(x+radius,y+radius)]
        else:
            points = [row["start"],row["end"]]
        for edge in row["edges"]:
            occurrence = edge.OwningComponent
            if occurrence is not None and occurrence.Tag != component.Tag:
                others.setdefault(occurrence.Tag,[]).extend(points)
    return [Rect2D(min(p[0] for p in points),min(p[1] for p in points),
                   max(p[0] for p in points),max(p[1] for p in points)).inflated(.75)
            for points in others.values()]


def _balloon_site(geo, component, planner, preferred, objects):
    from layout_and_scale import _draw_path_hits_box, segment_contact
    from nx_line_audit import _stroke_paths, native_lines

    obstacles = _other_component_boxes(geo,component)
    strokes = [seg for obj in objects.values() for line in native_lines(geo.view.OwningPart,obj)
               for seg in _stroke_paths(line)]
    for side in [preferred] + [s for s in ("Top","Bottom","Left","Right") if s != preferred]:
        for reference,point in _balloon_attachments(geo,component,side):
            anchor = geo.uf.View.MapModelToDrawing(geo.view.Tag,list(point))[:2]
            try:
                x,y,quadrant = planner.place(*anchor,14.,12.,side,required_quadrant=True)
            except ValueError:
                continue
            if (not any(_draw_path_hits_box(anchor,(x,y),other) for other in obstacles)
                    and not any(segment_contact(anchor,(x,y),a,b) for a,b in strokes)):
                return reference,point,(x,y,quadrant)
            planner.occupied.pop()
    raise ValueError("No clear native balloon route to " + component.Name)


def _round_balloon(ann, builder, write):
    modern = hasattr(builder,"BalloonType") and hasattr(ann,"BalloonTypes")
    prop = "BalloonType" if modern else "Type"
    circle = (ann.BalloonTypes if modern else ann.IdSymbolBuilder.SymbolTypes).Circle
    if write:
        setattr(builder,prop,circle)
    require(getattr(builder,prop) == circle,"Native assembly balloon is not circular")


def _leader(part, builder, view, reference, point, origin):
    import NXOpen as nx
    import NXOpen.Annotations as ann

    builder.Origin.OriginPoint = nx.Point3d(*origin,0.)
    leader = part.Annotations.CreateLeaderData()
    leader.Arrowhead = ann.LeaderData.ArrowheadType.FilledArrow
    leader.Leader.SetValue(reference,view,nx.Point3d(*point))
    builder.Leader.Leaders.Append(leader)


def build_sheet_supplemental(part, views, plan, context, layout, profile, report, list_plan=None, patches=()):
    targets = [item for item in plan.get("datum_targets", []) if item["view_id"] in views]
    balloons = [item for item in plan.get("balloons", []) if item["view_id"] in views]
    if not (targets or balloons or list_plan):
        return
    import NXOpen as nx
    import NXOpen.Annotations as ann
    import NXOpen.UF
    from layout_and_scale import Rect2D
    from nx_annotation_layout import resolve_line_crossings
    from nx_annotations import _features, _locators, _position_text, _records

    uf = NXOpen.UF.UFSession.GetUFSession()
    geometry = {vid:ViewGeometry(uf,view) for vid,view in views.items()}
    locate = _locators(layout,profile,geometry)
    occupied = next(iter(locate.values())).occupied
    standard = {ident:row for ident,row in report.get("annotation_items",{}).items()
                if row.get("view_id") in views and row.get("text_bbox_mm")}
    occupied.extend(Rect2D(**row["text_bbox_mm"]) for row in standard.values())
    if list_plan:
        _, box = _read_table(part,uf,part.DrawingSheets.CurrentDrawingSheet,list_plan,profile,configure=True)
        require(not any(p.view_bbox.intersects(box) for p in locate.values()),"Native parts list overlaps a drawing view")
        for planner in locate.values():
            planner.obstacles.append(box)
    objects = {ident:part.FindObject(row["journal_identifier"]) for ident,row in standard.items()}
    all_rows = dict(standard)
    planned = [row for row in _records(plan) if row[1] in standard]
    features = _features(context)
    members = _master_leaves(part) if balloons else []
    for item in targets + balloons:
        datum = "target_id" in item
        vid = item["view_id"]
        geo, planner = geometry[vid], locate[vid]
        side = item.get("quadrant_hint") or ("Left" if datum else "Right")
        if datum:
            reference,point = _target_attachment(geo,item,features[item["feat_id"]])
            placement = planner.place(*uf.View.MapModelToDrawing(geo.view.Tag,list(point))[:2],15.,15.,side)
            builder = part.Annotations.CreateDraftingDatumTargetBuilder(ann.DraftingDatumTarget.Null)
            ident = "DATUM_TARGET_" + item["target_id"]
        else:
            component = _balloon_component(members,item)
            reference,point,placement = _balloon_site(geo,component,planner,side,objects)
            builder = part.Annotations.IdSymbols.CreateIdSymbolBuilder(ann.IdSymbol.Null)
            ident = "BALLOON_{}".format(item["item_no"])
        with editing(builder) as b:
            anchor = tuple(uf.View.MapModelToDrawing(geo.view.Tag,list(point))[:2])
            x,y,quadrant = placement
            b.Origin.Anchor = ann.OriginBuilder.AlignmentPosition.MidCenter
            lettering = b.Style.LetteringStyle
            lettering.GeneralTextFont = part.Fonts.AddFont("kanji",nx.FontCollection.Type.Nx)
            lettering.GeneralTextSize = 3.5
            lettering.GeneralTextAspectRatio = 1.
            lettering.GeneralTextLineWidth = ann.LineWidth.Three
            if datum:
                b.Style.SymbolStyle.IdSymbolSize = 13.
                b.Label, b.Index = item["datum_label"],int(item["target_id"][1:])
                b.Type = _target_kind(ann,item)
                for key,field in (("diameter_mm","OuterDiameter"),("width_mm","Width"),("height_mm","Height")):
                    if item.get(key) is not None:
                        getattr(b,field).RightHandSide = "{:g}".format(item[key])
            else:
                _round_balloon(ann,b,True)
                b.UpperText = str(item["item_no"])
                b.Size = 8.
            _leader(part,b,geo.view,reference,point,(x,y))
            obj = native_commit(b)
        tag_item(obj,ident)
        updated("Refresh " + ident)
        box,_ = _position_text(part,uf,obj,"note",planner,anchor,quadrant,{})
        all_rows[ident] = {"status":"created","type":type(obj).__name__,"view_id":vid,"text_bbox_mm":box.to_dict()}
        planned.append(("datum_target" if datum else "balloon",ident,item))
        objects[ident] = obj
    if targets or balloons:
        resolve_line_crossings(part,uf,objects,all_rows,planned,locate,
                               {patch["target_id"]:patch for patch in patches},plan,report)


def reconcile_supplemental(part, plan, views, context, report, profile=None):
    if not supplemental_ids(plan):
        return {}
    import NXOpen.Annotations as ann
    import NXOpen.UF
    from nx_annotations import _features, _selected_parents, _text_box
    from nx_line_audit import native_lines
    from layout_and_scale import _draw_path_hits_box, load_profile

    uf = NXOpen.UF.UFSession.GetUFSession()
    features = _features(context)
    sheet_map = {v.Tag:sheet for sheet in part.DrawingSheets for v in sheet.GetDraftingViews()}
    paper = {}
    rows = report.setdefault("annotation_items",{})
    if (plan.get("parts_list") or {}).get("enabled"):
        first = next(iter(part.DrawingSheets))
        first.Open()
        records,box = _read_table(part,uf,first,plan,profile or load_profile())
        rows["PARTS_LIST"] = {"status":"verified","type":"PartsList","rows":records,"sheet":first.Name}
        paper[first.Name] = {"PARTS_LIST":{"text_bbox_mm":box.to_dict(),"lines":[]}}
    members = _master_leaves(part) if plan.get("balloons") else []
    targets = {item_id(obj):obj for obj in part.Annotations.DraftingDatumTargets if item_id(obj)}
    balloons = {item_id(obj):obj for obj in part.Annotations.IdSymbols if item_id(obj)}
    for item in plan.get("datum_targets",[]) + plan.get("balloons",[]):
        datum = "target_id" in item
        ident = "DATUM_TARGET_"+item["target_id"] if datum else "BALLOON_{}".format(item["item_no"])
        obj = (targets if datum else balloons).get(ident)
        require(obj is not None and not obj.IsRetained and not getattr(obj,"IsOutOfDate",False),"Missing or retained " + ident)
        view = views[item["view_id"]]
        sheet = sheet_map[view.Tag]
        sheet.Open()
        make = (part.Annotations.CreateDraftingDatumTargetBuilder if datum else part.Annotations.IdSymbols.CreateIdSymbolBuilder)
        with editing(make(obj)) as b:
            require(b.Leader.Leaders.Length==1,"Missing native leader for " + ident)
            lead = b.Leader.Leaders.FindItem(0)
            parent, parent_view, point = lead.Leader.GetValue()
            require(parent is not None and parent_view is not None and parent_view.Tag==view.Tag,
                    "Native target uses the wrong view: " + ident)
            geo = ViewGeometry(uf,view)
            if datum:
                feature = features[item["feat_id"]]
                expected, xyz = _target_attachment(geo,item,feature)
                require(parent.Tag==expected.Tag and norm(coordinates(point),xyz) < .05,"Datum target lost its planned geometry")
                require(b.Label==item["datum_label"] and b.Index==int(item["target_id"][1:]) and b.Type==_target_kind(ann,item),
                        "Datum target ID or type changed")
                read = {"target_type":item["target_type"],"model_point_mm":list(coordinates(point))}
                for key,field in (("diameter_mm","OuterDiameter"),("width_mm","Width"),("height_mm","Height")):
                    if item.get(key) is not None:
                        read[key] = float(getattr(b,field).Value)
                        near(read[key],item[key],"datum target " + key)
            else:
                _round_balloon(ann,b,False)
                require(b.UpperText==str(item["item_no"]),"Native balloon number changed")
                selected = _balloon_component(members,item)
                faces = _selected_parents(parent,geo,part)
                require(any(getattr(f.OwningComponent,"Tag",0)==selected.Tag for f in faces),
                        "Balloon lost its expected component occurrence")
                require(lead.Arrowhead==ann.LeaderData.ArrowheadType.FilledArrow,"Balloon lost its native arrowhead")
                obstacles = _other_component_boxes(geo,selected)
                require(not any(_draw_path_hits_box(line["start"],line["end"],other)
                                for line in native_lines(part,obj) if line["type"] in ("Leader","Stub")
                                for other in obstacles),"Balloon leader crosses another component")
                read = {"item_no":int(b.UpperText),"component_name":selected.Name,"occurrence_path":component_chain(selected)}
        box = _text_box(uf,obj).to_dict()
        rows[ident] = dict(read,status="verified",type=type(obj).__name__,view_id=item["view_id"],text_bbox_mm=box)
        paper.setdefault(sheet.Name,{})[ident] = {"text_bbox_mm":box,"lines":native_lines(part,obj),"view_id":item["view_id"]}
    return paper
