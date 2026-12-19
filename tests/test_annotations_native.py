import os
import math
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "skills", "nx-iso-drafting", "scripts"))
from nx_compat import VerificationError, fit_parts, fit_enum, limits_at_measurement
from nx_geom_map import (ViewGeometry, arc_support_extent, matrix_point, choose_one, collapse_pairs, parallel_pairs,
                         stable_instance_chain)
from nx_annotations import (_check_shift, _extension_clearance, _frame_slot, _oriented_box,
                            _records, _resolve_datum_member_modifiers, _size_modifier_tokens, _target_dimension)
from nx_annotations import _check_annotation_curves, _native_hole_callout, curve_inventory
from nx_hole_callouts import check_target, insert_text, supplementary_text
from nx_annotation_text import self_text_hits
from nx_annotation_layout import (_frame_offsets, _group_trials, _on_requested_side, frame_leader_side,
                                  frame_station_valid, size_stations, stacked_frame_gap)
from layout_and_scale import QuadrantLayoutPlanner, Rect2D
from nx_sheets import pitch_circle_members
from nx_views import check_master


class AnnotationContracts(unittest.TestCase):
    def test_master_reference_requires_model_and_a_single_root_component(self):
        path = os.path.abspath("master.prt")
        component = SimpleNamespace(Prototype=SimpleNamespace(FullPath=path), ReferenceSet="MODEL")
        children = [component]
        root = SimpleNamespace(GetChildren=lambda: children)
        part = SimpleNamespace(ComponentAssembly=SimpleNamespace(RootComponent=root))
        self.assertEqual(check_master(part, path), {"path": path, "reference_set": "MODEL"})
        component.ReferenceSet = "Entire Part"
        with self.assertRaisesRegex(RuntimeError, "MODEL reference set"):
            check_master(part, path)
        component.ReferenceSet = "MODEL"
        children.append(SimpleNamespace(Prototype=SimpleNamespace(FullPath="extra.prt"), ReferenceSet="MODEL"))
        with self.assertRaisesRegex(RuntimeError, "exactly one"):
            check_master(part, path)

    def test_projection_index_preserves_occurrence_and_projection_order(self):
        part = SimpleNamespace(FullPath=r"C:\fixture\housing.prt")
        model = SimpleNamespace(OwningPart=part, JournalIdentifier="face")
        root = SimpleNamespace(Parent=None, JournalIdentifier="root")
        left = SimpleNamespace(Parent=root, JournalIdentifier="left")
        right = SimpleNamespace(Parent=root, JournalIdentifier="right")
        a = SimpleNamespace(Tag=1, IsOccurrence=True, Prototype=model, SolidFaceType=22, OwningComponent=left)
        b = SimpleNamespace(Tag=2, IsOccurrence=True, Prototype=model, SolidFaceType=22, OwningComponent=right)
        objects = [SimpleNamespace(Tag=i, face=f) for i, f in enumerate((a, b, a), 3)]
        body = SimpleNamespace(DraftingCurves=objects)
        view = SimpleNamespace(Name="front", DraftingBodies=[body])
        src = dict(part_path=part.FullPath, face_journal_id="face", occurrence_path="/source/left")
        feat = dict(feat_id="F_01", coordinate_space="assembly", source_faces=[src, src])
        with patch("nx_geom_map.parents", side_effect=lambda obj: [obj.face]), \
                patch("nx_geom_map._curve_geometry", side_effect=lambda *args: {"type": "line"}):
            geometry = ViewGeometry(None, view)
            self.assertEqual([c["obj"].Tag for c in geometry.candidates(feat, {})], [3, 5])
            feat["coordinate_space"] = "prototype"
            self.assertEqual([c["obj"].Tag for c in geometry.candidates(feat, {})], [3, 4, 5])

    def test_hole_package_depth_and_identity_must_agree_with_extraction(self):
        plan = {"dim_type": "Diameter", "nominal": 6.0}
        values = {"diameter": 6.0, "depth": 12.0, "through": False}
        feature = {"native_hole": dict(values, feature_journal_id="HOLE(1)")}
        package = SimpleNamespace(JournalIdentifier="HOLE(1)")
        check_target(plan, values, feature, package)
        with self.assertRaisesRegex(VerificationError, "depth from extraction"):
            check_target(plan, dict(values, depth=9.0), feature, package)
        with self.assertRaisesRegex(VerificationError, "different native Hole Package"):
            check_target(plan, values, feature, SimpleNamespace(JournalIdentifier="HOLE(2)"))

    def test_insert_length_is_separate_from_sti_and_pilot_depth(self):
        values = dict(thread="M3×0.5", thread_nominal=3.0, depth=5.0, thread_depth=4.0)
        item = dict(dim_type="Thread", nominal=3.0, thread_insert_length_mm=3.0)
        check_target(item, values)
        self.assertEqual(insert_text(item), "螺套装入长 3 mm")
        self.assertEqual(supplementary_text(values, "6H", True), " <#D>5 / M3×0.5-6H STI <#D>4")
        item["thread_insert_length_mm"] = 4.5
        with self.assertRaisesRegex(VerificationError, "effective depth"):
            check_target(item, values)

    def test_envelope_scans_all_visible_geometry_once_per_support_normal(self):
        def line(x, y, height):
            return {"type": "line", "start": (x, y), "end": (x, y + height), "center": (x, y + height / 2)}

        class Visible(list):
            scans = 0

            def __iter__(self):
                self.scans += 1
                return super(Visible, self).__iter__()

        a, b = line(0.0, 0.0, 10.0), line(50.0, 0.0, 10.0)
        candidates = [(line(0.0, i, 2.0), b) for i in range(100)] + [(a, b)]
        candidates.append((line(1.0, 0.0, 10.0), b))
        visible = Visible([a, b])
        self.assertEqual(collapse_pairs(candidates, envelope=True, visible=visible), [(a, b)])
        self.assertEqual(visible.scans, 1)

    def test_envelope_disregards_the_untrimmed_portion_of_a_section_arc(self):
        def point(degrees):
            angle = math.radians(degrees)
            return 57.0 + 10.0 * math.cos(angle), 18.0 + 10.0 * math.sin(angle)
        arc = dict(type="arc", center=(57.0, 18.0), r_sheet=10.0, full=False,
                   start=point(220), end=point(140), mid=point(180))
        left = dict(type="line", start=(0., 0.), end=(0., 50.), center=(0., 25.))
        right = dict(type="line", start=(50., 0.), end=(50., 50.), center=(50., 25.))
        self.assertAlmostEqual(arc_support_extent(arc, (1., 0.))[0], 47.)
        self.assertEqual(collapse_pairs([(left,right)], True, [left,right,arc]), [(left,right)])
        arc["mid"] = point(0)
        self.assertEqual(arc_support_extent(arc, (1., 0.))[1], 67.)
        self.assertEqual(collapse_pairs([(left,right)], True, [left,right,arc]), [])
    def test_nested_drawing_occurrence_keeps_its_saved_instance_identity(self):
        root = SimpleNamespace(Tag=1,Parent=None,Name="root")
        master = SimpleNamespace(Tag=2,Parent=root,Name="master")
        extracted = SimpleNamespace(Tag=3,Parent=root,Name="same")
        shown = SimpleNamespace(Tag=4,Parent=master,Name="same")
        sibling = SimpleNamespace(Tag=5,Parent=master,Name="same")
        handles = {2:("drawing", 8, 1),3:("assembly", 4, 1),4:("ASSEMBLY", 4, 99),5:("assembly", 5, 1)}
        uf = SimpleNamespace(Assem=SimpleNamespace(AskInstOfPartOcc=lambda tag:tag),
                             Tag=SimpleNamespace(AskHandleFromTag=lambda tag:tag,DecomposeHandle=handles.get))
        expected = stable_instance_chain(uf,extracted)
        self.assertEqual(stable_instance_chain(uf,shown)[-1:],expected)
        self.assertNotEqual(stable_instance_chain(uf,sibling)[-1:],expected)

    def test_native_hole_factory_requires_api_and_preserves_toleranced_size(self):
        plan = dict(dim_type="Diameter", use_hole_callout=True)
        collection = SimpleNamespace(CreateHoleCalloutDimensionBuilder=lambda _: None)
        self.assertFalse(_native_hole_callout(SimpleNamespace(),plan))
        self.assertTrue(_native_hole_callout(collection,plan))
        self.assertFalse(_native_hole_callout(collection,dict(plan, upper_tol=.05, lower_tol=0.)))
        self.assertEqual(supplementary_text(dict(through=True,counterbore_diameter=10.,counterbore_depth=3.)),
                         "通孔 <#B><o>10 <#D>3")

    def test_template_lines_can_change_handles_but_forged_angle_ray_is_rejected(self):
        line_type = type("Line",(SimpleNamespace,),{})
        old = line_type(StartPoint=(0.,0.,0.), EndPoint=(1.,0.,0.), Layer=1, JournalIdentifier="old")
        new = line_type(StartPoint=(1.,0.,0.), EndPoint=(0.,0.,0.), Layer=1, JournalIdentifier="new")
        part = SimpleNamespace(Curves=[old])
        baseline = curve_inventory(part)
        part.Curves = [new]
        _check_annotation_curves(part, {}, {"dimensions":[]}, {}, baseline)
        part.Curves.append(new)
        with patch("nx_annotations.item_id",return_value="D_99_R1"):
            with self.assertRaisesRegex(VerificationError,"Illegal raw 2D curve"):
                _check_annotation_curves(part, {}, {"dimensions":[]}, {}, baseline)

    def test_frame_attaches_to_an_arrow_or_to_a_separate_extension_station(self):
        arrows = [(28.,65.), (28.,98.)]
        lines = [dict(type="Extension",start=(28.,y),end=(56.,y)) for y in (65.,98.)]
        station = ((34.,65.),"Bottom")
        self.assertIn(station, size_stations(arrows,lines,True))
        self.assertEqual(size_stations(arrows,lines,False),[((28.,65.),"Bottom"),((28.,98.),"Top")])
        self.assertTrue(frame_station_valid(arrows,lines,*station,True))
        self.assertFalse(frame_station_valid(arrows,lines,*station,False))
        self.assertFalse(frame_station_valid(arrows,lines,(30.,65.),"Bottom",True))
        self.assertFalse(frame_station_valid(arrows,lines,(58.,65.),"Bottom",True))
        self.assertEqual(frame_leader_side(Rect2D(30.5,14.,37.5,59.),(34.,59.),station[0]),"Bottom")
        self.assertIsNone(frame_leader_side(Rect2D(30.5,14.,37.5,59.),(33.,59.),station[0]))
        self.assertIsNone(frame_leader_side(Rect2D(30.5,14.,37.5,59.),(33.,59.),(33.,65.)))

    def test_extensions_start_beyond_the_coincident_outline(self):
        curves = [dict(type="line",start=(10.,14.),end=(10.,27.)),
                  dict(type="line",start=(25.,14.),end=(26.,27.))]
        self.assertEqual(_extension_clearance(curves, ((10.,14.),(25.,14.)), 0,"Top"),(14.,1.))
        self.assertEqual(_extension_clearance(curves, ((10.,14.),(25.,14.)), 0,"Bottom"),(1.,1.))

    def test_shared_pitch_circle_includes_only_native_members_of_its_own_view(self):
        def arc(tag,x,y):
            return dict(obj=SimpleNamespace(Tag=tag),type="arc",full=True,center=(x,y),radius=1.,faces=[])
        groups = {"bolts":[arc(1,10.,18.),arc(2,18.,26.),arc(3,26.,18.),arc(4,18.,10.)],
                  "pins":[arc(5,18.+8./math.sqrt(2.),18.+8./math.sqrt(2.)),
                          arc(6,18.-8./math.sqrt(2.),18.-8./math.sqrt(2.))]}
        pcd = dict(dim_id="pitch",feat_id="bolts",dim_type="PCD",view_id="face")
        owner = dict(feat_id="pins",view_id="face",related_ted_dim_ids=["pitch"])
        plan = {"dimensions":[pcd],"gdt_frames":[owner]}
        geo = {"face":SimpleNamespace(candidates=lambda f,item:groups[f["feat_id"]])}
        features = {k:dict(feat_id=k,count=len(v)) for k,v in groups.items()}
        self.assertEqual([c["obj"].Tag for c in pitch_circle_members(geo,plan,features)["pitch"][1]],[1,4,2,3,6,5])
        owner["view_id"] = "other"
        self.assertEqual(len(pitch_circle_members(geo,plan,features)["pitch"][1]),4)
        owner["view_id"] = "face"
        groups["pins"][0]["center"] = (29.,20.)
        with self.assertRaisesRegex(VerificationError, "do not share"):
            pitch_circle_members(geo,plan,features)
    def test_linear_extension_entering_a_tolerance_and_the_gap_between_text_runs(self):
        dim = type("HorizontalDimension",(),{"ToleranceType":"one"})()
        ann = SimpleNamespace(ToleranceType=SimpleNamespace(BilateralOneLine="one",BilateralTwoLines="two"))
        modules = {"NXOpen":SimpleNamespace(Annotations=ann),"NXOpen.Annotations":ann}
        components = [{"text":[s],"origin":[x,171.9],"angle":0.,
                       "box":{"xmin":0.,"xmax":width,"ymin":0.,"ymax":3.5}}
                      for s,x,width in (("70",72.2735,5.327),("<$t>0.1",79.3505,12.0155))]
        line = {"type":"Extension","start":[84.,211.9],"end":[84.,158.15]}
        with patch.dict(sys.modules,modules),patch("nx_annotation_text.native_lines",return_value=[line]), \
                patch("nx_annotation_text.text_components",return_value=components):
            hit, = self_text_hits(None,dim)
            self.assertEqual((hit["text"],hit["length_inside_mm"]),(["<$t>0.1"],3.2))
            line["start"][0] = line["end"][0] = 78.
            self.assertEqual(self_text_hits(None,dim),[])

    def test_section_diameter_extension_cannot_cross_its_own_fit(self):
        dim = type("CylindricalDimension",(),{"ToleranceType":"fit"})()
        ann = SimpleNamespace(ToleranceType=SimpleNamespace(Basic="basic"))
        modules = {"NXOpen":SimpleNamespace(Annotations=ann),"NXOpen.Annotations":ann}
        fit = {"text":["H7"],"origin":[246.205,226.1005],"angle":math.pi/2,
               "box":{"xmin":0.,"xmax":5.327,"ymin":0.,"ymax":3.5}}
        extension = {"type":"Extension","start":[268.833,226.917],"end":[236.83,226.917]}
        with patch.dict(sys.modules,modules), patch("nx_annotation_text.native_lines",return_value=[extension]), \
                patch("nx_annotation_text.text_components",return_value=[fit]):
            self.assertEqual(self_text_hits(None,dim)[0]["length_inside_mm"],3.2)
            fit["origin"][1] = 209.2931
            self.assertEqual(self_text_hits(None,dim),[])

    def test_patch_rejects_native_text_that_snaps_back_to_old_height(self):
        shift = dict(requested_mm=[0,-12],baseline_origin_mm=[320,178],
                     baseline_text_center_mm=[320,178])
        _check_shift(shift,[320,166],Rect2D(317,163,323,169))
        with self.assertRaisesRegex(VerificationError,"text_center"):
            _check_shift(shift,[320,166],Rect2D(317,175,323,181))
        with self.assertRaisesRegex(VerificationError,"origin"):
            _check_shift(shift,[320,178],Rect2D(317,163,323,169))

    def test_rotated_native_bounds_follow_the_drawing_axes(self):
        box = _oriented_box(30,40,20,5,math.pi/2)
        self.assertAlmostEqual(box.xmin,30)
        self.assertAlmostEqual(box.xmax,35)
        self.assertAlmostEqual(box.ymin,40)
        self.assertAlmostEqual(box.ymax,60)

    def test_frame_remains_next_to_parent_when_one_end_is_blocked(self):
        parent = Rect2D(50,50,65,55)
        planner = QuadrantLayoutPlanner(Rect2D(7,7,20,20),Rect2D(0,0,100,100),
                                        [Rect2D(67,30,98,46)])
        frame,side = _frame_slot(planner,parent,35,7)
        self.assertEqual(side,"Bottom")
        self.assertAlmostEqual(parent.ymin-frame.ymax,3)
        self.assertGreater(min(parent.xmax,frame.xmax)-max(parent.xmin,frame.xmin),0)

    def test_stacked_frame_requires_clearance_below_the_parent(self):
        parent = Rect2D(50,50,65,55)
        above = Rect2D(50,58,85,65)
        self.assertIsNone(stacked_frame_gap(above,parent))
        self.assertIsNone(stacked_frame_gap(Rect2D(50,25,85,32),parent))
        for dx,dy in _frame_offsets(above,parent):
            moved = Rect2D(above.xmin+dx,above.ymin+dy,above.xmax+dx,above.ymax+dy)
            self.assertEqual(stacked_frame_gap(moved,parent),3.)
        planner = QuadrantLayoutPlanner(Rect2D(7,7,20,20),Rect2D(0,0,100,100),
                                        [Rect2D(0,30,100,47)])
        self.assertIsNone(_frame_slot(planner,parent,35,7))

    def test_size_and_frame_can_move_together_without_losing_requested_side(self):
        trials = set(_group_trials())
        self.assertIn((14.,4.,0.),trials)
        self.assertIn((14.,4.,1.),trials)
        self.assertIn((0.,0.,.5),trials)
        view = Rect2D(40,40,100,100)
        self.assertTrue(_on_requested_side(Rect2D(80,113,105,118),view,"Top"))
        self.assertFalse(_on_requested_side(Rect2D(80,83,105,88),view,"Top"))

    def test_fit_names_and_real_nx_enum(self):
        for code, result in (("H7",("H",7)),("JS7",("JS",7)),("js6",("js",6)),
                             ("g6",("g",6)),("cd7",("cd",7))):
            self.assertEqual(fit_parts(code),result)
        self.assertEqual(fit_enum(SimpleNamespace(LimitsAndFits=5,LimitAndFit=9)),5)

    def test_associative_size_limits_survive_changed_nominal(self):
        dim = dict(nominal=4.2,lower_tol=0,upper_tol=.4)
        lo,hi = limits_at_measurement(dim,4.4)
        self.assertAlmostEqual(lo,-.2)
        self.assertAlmostEqual(hi,.2)
        with self.assertRaises(VerificationError):
            limits_at_measurement(dim,4.9)

    def test_lower_or_upper_only_is_rejected(self):
        with self.assertRaises(VerificationError):
            limits_at_measurement(dict(nominal=4.2,lower_tol=None,upper_tol=1),4.2)

    def test_arc_matrix_is_not_an_axis_aligned_bbox_center(self):
        self.assertEqual(matrix_point((4,2,0),(0,1,0,-1,0,0,0,0,1)),(-2,4,0))

    def test_size_dimension_target_excludes_pcd(self):
        rn=lambda did,t:dict(dim_id=did,dim_type=t,feat_id="hole",view_id="top")
        self.assertEqual(_target_dimension(rn("g","unused"),[rn("d","Diameter"),rn("p","PCD")]),"d")
        with self.assertRaises(VerificationError):
            _target_dimension(rn("g","unused"),[rn("d","Diameter"),rn("d2","Width")])

    def test_projected_parallel_lines_measure_separation(self):
        a=dict(type="line",start=(3,1),end=(3,10),center=(3,5),obj=SimpleNamespace(Tag=1))
        b=dict(type="line",start=(8,2),end=(8,13),center=(8,7),obj=SimpleNamespace(Tag=2))
        self.assertEqual(parallel_pairs([a,b],10,.5),[(a,b)])
        self.assertEqual(parallel_pairs([a,b],11,.5),[])

    def test_ambiguous_reference_never_guesses_an_anchor(self):
        with self.assertRaises(VerificationError):
            choose_one([1,2],"same size in different positions")

    def test_patches_have_stable_datum_and_surface_targets(self):
        plan={"datums":[{"datum_label":"A"}],"surface_finish":[{"feat_id":"f"},{"feat_id":"g","sf_id":"SF_01"}]}
        self.assertEqual([k for _,k,_ in _records(plan)],["DATUM_A","SF_f","SF_01"])

    def test_iso_size_modifier_tokens_and_compound_datum_member_modifiers(self):
        self.assertEqual(_size_modifier_tokens({"modifier": "E", "size_modifiers": ["E", "SA", "UF", "F"]}),
                         ["Ⓔ", "(SA)", "UF", "Ⓕ"])
        self.assertEqual(_resolve_datum_member_modifiers({"label": "A-B", "modifier": "M"}), ["M", "M"])
        self.assertEqual(_resolve_datum_member_modifiers(
            {"label": "A-B", "modifier": "NONE", "member_modifiers": ["M", "NONE"]}), ["M", "NONE"])
        with self.assertRaises(VerificationError):
            _resolve_datum_member_modifiers({"label": "A-B", "modifier": "NONE", "member_modifiers": ["M"]})


if __name__ == "__main__":
    unittest.main()
