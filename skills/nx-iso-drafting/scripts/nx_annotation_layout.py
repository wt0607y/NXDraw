"""Reposition native annotations using the plotted linework of the whole sheet."""
import math

from layout_and_scale import Rect2D
from nx_geom_map import coordinates
from nx_compat import updated
from nx_line_audit import crossings, line_conflicts, native_lines


FRAME_GAP_MM = 3.
EXTENSION_ARROW_CLEARANCE_MM = 4.
ORTHOGONAL_TOLERANCE_MM = .08
SIDES = {"Left": (0, -1), "Right": (0, 1), "Bottom": (1, -1), "Top": (1, 1)}


def size_stations(arrows, lines, surface):
    """Find true axis-arrow or surface-extension stations on a native size."""
    if len(arrows) != 2:
        return []
    axis = max((0, 1), key=lambda i: abs(arrows[0][i] - arrows[1][i]))
    normal = 1 - axis
    if abs(arrows[0][normal] - arrows[1][normal]) > ORTHOGONAL_TOLERANCE_MM:
        return []
    stations = []
    sides = ("Left", "Right") if axis == 0 else ("Bottom", "Top")
    for arrow, side in zip(sorted(arrows, key=lambda p: p[axis]), sides):
        if not surface:
            stations.append((tuple(arrow), side))
            continue
        for line in lines:
            if line["type"] not in ("Extension", "SecondaryExtension"):
                continue
            a, b = line["start"], line["end"]
            if max(abs(p[axis] - arrow[axis]) for p in (a, b)) > ORTHOGONAL_TOLERANCE_MM:
                continue
            lo, hi = sorted((a[normal], b[normal]))
            outward = max((lo, hi), key=lambda p: abs(p-arrow[normal]))
            sign = math.copysign(1., outward-arrow[normal])
            for offset in range(6, int(abs(outward-arrow[normal])), 2):
                position = arrow[normal]+sign*offset
                if lo+.1 <= position <= hi-.1:
                    tip = list(arrow)
                    tip[normal] = position
                    stations.append((tuple(tip), side))
    return stations


def frame_join(box, side):
    """Midpoint of the printed edge facing the leader tip."""
    join = list(box.center)
    axis, sign = SIDES[side]
    join[axis] -= sign * (box.width if axis == 0 else box.height) / 2.
    return join


def frame_leader_side(box, join, tip):
    axis = max((0, 1), key=lambda i: abs(join[i]-tip[i]))
    if abs(join[axis]-tip[axis]) <= .1 or abs(join[1-axis]-tip[1-axis]) > ORTHOGONAL_TOLERANCE_MM:
        return None
    side = next(s for s, (a, sign) in SIDES.items() if a == axis and sign*(join[axis]-tip[axis]) > .1)
    if math.hypot(*(p-q for p,q in zip(join, frame_join(box, side)))) > ORTHOGONAL_TOLERANCE_MM:
        return None
    return side


def frame_station_valid(arrows, lines, tip, side, surface):
    axis, sign = SIDES[side]
    if len(arrows) != 2 or (arrows[1][axis]-arrows[0][axis])**2 < .1:
        return False
    arrow = max(arrows,key=lambda p:sign*p[axis])
    if abs(tip[axis]-arrow[axis]) > ORTHOGONAL_TOLERANCE_MM:
        return False
    offset = abs(tip[1-axis]-arrow[1-axis])
    if not surface:
        return offset <= ORTHOGONAL_TOLERANCE_MM
    if offset < EXTENSION_ARROW_CLEARANCE_MM-ORTHOGONAL_TOLERANCE_MM:
        return False
    # NX can leave a tiny printed break at an attached arrow. Include the
    # adjoining extension runs at this station when checking the real support.
    ends = [p[1-axis] for line in lines if line["type"] in ("Extension", "SecondaryExtension")
            and max(abs(line[k][axis]-tip[axis]) for k in ("start", "end")) <= ORTHOGONAL_TOLERANCE_MM
            for p in (line["start"],line["end"])]
    return bool(ends) and min(ends)-.1 <= tip[1-axis] <= max(ends)+.1


def frame_side(linear):
    return linear["side"] if linear and linear["axis"]==1 else "Bottom"


def stacked_frame_gap(frame,parent,linear=None):
    """Measure the frame adjacent to the text and clear of the actual arrow line."""
    side = frame_side(linear)
    if side == "Bottom":
        overlap = min(frame.xmax,parent.xmax)-max(frame.xmin,parent.xmin)
        minimum = min(frame.width,parent.width)/3.
        gap = parent.ymin-frame.ymax
    else:
        overlap = min(frame.ymax,parent.ymax)-max(frame.ymin,parent.ymin)
        minimum = min(frame.height,parent.height)/3.
        tier = linear["tier_mm"]
        gap = frame.xmin-max(parent.xmax,tier) if side=="Right" else min(parent.xmin,tier)-frame.xmax
    if overlap+.05 >= minimum and 0. <= gap <= FRAME_GAP_MM+.15:
        return gap
    return None


def _score(hits):
    pairs = {(hit["line_owner"],hit["text_owner"]) for hit in hits}
    return len(pairs),round(sum(hit["length_inside_mm"] for hit in hits),2)


def _candidate_offsets():
    for distance in (4.,8.,14.,22.,35.,50.,70.):
        for x,y in ((-1,0),(1,0),(0,1),(0,-1),(-1,1),(1,1),(-1,-1),(1,-1)):
            yield distance*x,distance*y


def _frame_offsets(box,parent,linear=None):
    side = frame_side(linear)
    if side in ("Left","Right"):
        tier = linear["tier_mm"]
        left = (max(parent.xmax,tier)+FRAME_GAP_MM if side=="Right" else
                min(parent.xmin,tier)-FRAME_GAP_MM-box.width)
        overlap = min(box.height,parent.height)/3.
        lo,hi = parent.ymin+overlap-box.height,parent.ymax-overlap
        bottoms = [parent.center[1]-box.height/2.,parent.ymin,parent.ymax-box.height]
        bottoms.extend(lo+(hi-lo)*i/8 for i in range(9))
        for bottom in bottoms:
            yield left-box.xmin,bottom-box.ymin
        return
    width = box.width
    overlap = min(width,parent.width)/3.
    lo,hi = parent.xmin+overlap-width,parent.xmax-overlap
    lefts = [parent.xmin,parent.xmax-width,parent.center[0]-width/2]
    lefts.extend(lo+(hi-lo)*i/8 for i in range(9))
    for left in lefts:
        yield left-box.xmin,parent.ymin-FRAME_GAP_MM-box.ymax


def _group_trials():
    # Move the dimension first with its current attached frame position.
    # A two-axis move and a different horizontal alignment may be needed
    # together when a fixed arc crosses both the size and its FCF.
    steps = [0.,4.,-4.,8.,-8.,14.,-14.,22.,-22.,35.,-35.,50.,-50.,70.,-70.]
    offsets = sorted(((x,y) for x in steps for y in steps),key=lambda v:v[0]**2+v[1]**2)
    for x,y in offsets:
        yield x,y,None
    for x,y in offsets:
        for fraction in (0.,1.,.5,.25,.75,.125,.875,.375,.625):
            yield x,y,fraction


def _on_requested_side(box,bounds,side):
    x,y = box.center
    return not ((side=="Top" and y<bounds.ymax) or (side=="Bottom" and y>bounds.ymin)
                or (side=="Left" and x>bounds.xmin) or (side=="Right" and x<bounds.xmax))


def _valid(rows, affected, locators, items, parents):
    boxes = {key:Rect2D(**row["text_bbox_mm"]) for key,row in rows.items() if row.get("text_bbox_mm")}
    for key in affected:
        box,planner = boxes[key],locators[items[key]["view_id"]]
        if not planner._within_sheet(box) or any(box.inflated(.75).intersects(o) for o in planner.obstacles):
            return False
        if any(box.inflated(.75).intersects(other) for other_id,other in boxes.items() if other_id!=key):
            return False
        if key in parents and items[key]["type"]=="DraftingFcf":
            parent = boxes[parents[key]]
            if stacked_frame_gap(box,parent,items[parents[key]].get("linear_layout")) is None:
                return False
    return True


def resolve_line_crossings(part,uf,objects,items,planned,locators,edits,plan,report):
    import NXOpen
    from nx_annotation_text import native_basic_frames, self_text_hits
    from nx_annotations import _target_dimension, _text_box, _translate_annotation
    from nx_sheets import section_letter_rows, section_stroke_rows

    parents = {ident:_target_dimension(item,plan["dimensions"]) for kind,ident,item in planned
               if kind=="fcf" and item.get("attach_target")=="DIMENSION_LINE"
               and not items[ident].get("frame_station")}
    def conflicts(rows, key=None):
        return crossings(rows,key)+list(line_conflicts(rows,key))
    def capture(key):
        obj = objects[key]
        lines = native_lines(part,obj)
        info = items[key]
        return {"text_bbox_mm":_text_box(uf,obj).to_dict(),"lines":lines,"frames":native_basic_frames(part,obj,lines),
                "linear":info.get("linear_layout"),"view_id":info["view_id"],
                "radial":info.get("radial",False),
                "stacked_radial_parent":parents.get(key),
                "datum_triangle_bbox_mm":info.get("datum_triangle_bbox_mm"),
                "parent_dimension":info.get("native_datum_parent") or info.get("frame_parent"),
                "datum_mode":info.get("datum_mode"), "datum_tip":info.get("datum_tip"),
                "frame_station":info.get("frame_station")}
    rows = {key:capture(key) for key in objects}
    sheet_tag = uf.Draw.AskCurrentDrawing()
    rows.update(section_letter_rows(part,uf,sheet_tag))
    rows.update(section_stroke_rows(part,uf,sheet_tag))
    def restack():
        for child,parent in parents.items():
            if any(edits.get(key,{}).get("action")=="SHIFT" for key in (child,parent)):
                continue
            linear = items[parent].get("linear_layout")
            if stacked_frame_gap(Rect2D(**rows[child]["text_bbox_mm"]),Rect2D(**rows[parent]["text_bbox_mm"]),linear) is not None:
                continue
            obj = objects[child]
            origin = coordinates(obj.AnnotationOrigin)
            box = Rect2D(**rows[child]["text_bbox_mm"])
            base = Rect2D(**rows[parent]["text_bbox_mm"])
            best = None
            for dx,dy in _frame_offsets(box,base,linear):
                p = obj.AnnotationOrigin
                _translate_annotation(part,obj,"fcf",origin[0]+dx-p.X,origin[1]+dy-p.Y)
                trial = dict(rows)
                trial[child] = capture(child)
                if not _valid(trial,[child],locators,items,parents):
                    continue
                score = _score(conflicts(trial,child))
                if best is None or score < best[0]:
                    best = score,dx,dy
                if not score[0]:
                    break
            p = obj.AnnotationOrigin
            dx,dy = best[1:] if best else (0.,0.)
            _translate_annotation(part,obj,"fcf",origin[0]+dx-p.X,origin[1]+dy-p.Y)
            updated("Recheck lower frame placement against its actual parent geometry")
            rows[child] = capture(child)

    restack()
    hits = conflicts(rows)
    if not hits:
        return
    moves = report.setdefault("line_layout_adjustments",[])
    for _ in range(len(rows)*2):
        baseline = _score(hits)
        candidates = []
        for h in sorted(hits,key=lambda h:-h["length_inside_mm"]):
            for item_id in (h["text_owner"],h["line_owner"]):
                if item_id not in objects:
                    continue
                key = parents.get(item_id,item_id)
                if item_id in parents and items[item_id]["type"]=="DraftingFcf" and item_id not in candidates:
                    candidates.append(item_id)
                if key not in candidates:
                    candidates.append(key)
        # Try unpatched items before moving symbols whose side was requested.
        candidates.sort(key=lambda key:bool(edits.get(key)))
        improved = False
        for key in candidates:
            edit = edits.get(key,{})
            stationary_frame = items[key]["type"]=="DraftingFcf" and key not in parents
            if (edit.get("action")=="SHIFT" or items[key].get("linear_layout")
                    or items[key]["type"]=="DraftingDatum" or stationary_frame):
                continue
            obj = objects[key]
            origin = coordinates(obj.AnnotationOrigin)
            children = [child for child,parent in parents.items() if parent==key]
            if any(edits.get(child,{}).get("action")=="SHIFT" for child in children):
                continue
            affected = [key]+children
            frame = next((child for child in children if items[child]["type"]=="DraftingFcf"),None)
            if frame:
                parent_box = Rect2D(**rows[key]["text_bbox_mm"])
                frame_box = Rect2D(**rows[frame]["text_bbox_mm"])
                relative = (frame_box.xmin-parent_box.xmin,frame_box.ymax-parent_box.ymin)
            if key in parents:
                offsets = _frame_offsets(Rect2D(**rows[key]["text_bbox_mm"]),
                                         Rect2D(**rows[parents[key]]["text_bbox_mm"]),
                                         items[parents[key]].get("linear_layout"))
                trials = ((dx,dy,None) for dx,dy in offsets)
            elif frame:
                trials = _group_trials()
            else:
                trials = ((dx,dy,None) for dx,dy in _candidate_offsets())
            def move(x,y,fraction=None):
                if key in parents:
                    pos = obj.AnnotationOrigin
                    _translate_annotation(part,obj,"fcf",x-pos.X,y-pos.Y)
                else:
                    obj.AnnotationOrigin = NXOpen.Point3d(x,y,origin[2])
                if frame:
                    parent_box,child_box = _text_box(uf,obj),_text_box(uf,objects[frame])
                    left,top = parent_box.xmin+relative[0],parent_box.ymin+relative[1]
                    if fraction is not None:
                        overlap = min(parent_box.width,child_box.width)/3.
                        lo = parent_box.xmin+overlap-child_box.width
                        hi = parent_box.xmax-overlap
                        left,top = lo+fraction*(hi-lo),parent_box.ymin-FRAME_GAP_MM
                    dx,dy = left-child_box.xmin,top-child_box.ymax
                    if abs(dx)>.015 or abs(dy)>.015:
                        _translate_annotation(part,objects[frame],"fcf",dx,dy)
            planner = locators[items[key]["view_id"]]
            other_hits = [h for h in hits if h["line_owner"] not in affected and h["text_owner"] not in affected]
            best = None
            seen = set()
            for dx,dy,fraction in trials:
                x,y = origin[0]+dx,origin[1]+dy
                side = edit.get("new_quadrant")
                bounds = planner.view_bbox
                if ((side=="Top" and y<bounds.ymax) or (side=="Bottom" and y>bounds.ymin)
                        or (side=="Left" and x>bounds.xmin) or (side=="Right" and x<bounds.xmax)):
                    continue
                move(x,y,fraction)
                trial = dict(rows)
                for changed in affected:
                    trial[changed]=capture(changed)
                footprint = tuple(tuple(sorted(trial[k]["text_bbox_mm"].items())) for k in affected)
                if footprint in seen:
                    continue
                seen.add(footprint)
                if not _on_requested_side(Rect2D(**trial[key]["text_bbox_mm"]),bounds,side):
                    continue
                if not _valid(trial,affected,locators,items,parents):
                    continue
                if any(self_text_hits(part,objects[changed]) for changed in affected):
                    continue
                changed_hits = {}
                for changed in affected:
                    for h in conflicts(trial,changed):
                        changed_hits[(h["line_owner"],h["line_index"],h["text_owner"],h.get("other_line_index"))]=h
                score = _score(other_hits+list(changed_hits.values()))
                if score<baseline and (best is None or score<best[0]):
                    best = (score,x,y,fraction)
                    if not changed_hits or not score[0]:
                        break
            if best is None:
                move(origin[0],origin[1])
                continue
            _,x,y,fraction = best
            move(x,y,fraction)
            updated("Resolve intersections with native drafting lines")
            trial = dict(rows)
            for changed in affected:
                trial[changed]=capture(changed)
            new_hits = conflicts(trial)
            if (_valid(trial,affected,locators,items,parents) and _score(new_hits)<baseline
                    and _on_requested_side(Rect2D(**trial[key]["text_bbox_mm"]),bounds,edit.get("new_quadrant"))
                    and not any(self_text_hits(part,objects[changed]) for changed in affected)):
                actual = coordinates(obj.AnnotationOrigin)
                moves.append({"id":key,"from_mm":list(origin[:2]),"to_mm":list(actual[:2]),
                              "remaining_pairs":_score(new_hits)[0]})
                if frame:
                    moves[-1]["group_boxes_mm"] = {k:trial[k]["text_bbox_mm"] for k in affected}
                rows,hits,improved = trial,new_hits,True
                break
            move(origin[0],origin[1])
        if not improved or not hits:
            break
    restack()
