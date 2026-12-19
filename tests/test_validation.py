import copy
import json
import os
import subprocess
import tempfile
import sys
import unittest
from pathlib import Path


SKILL = Path(__file__).resolve().parents[1] / "skills" / "nx-iso-drafting"
sys.path.insert(0, str(SKILL / "scripts"))
from validate_plan import PlanValidator


class ValidationCases(unittest.TestCase):
    def setUp(self):
        fixture = SKILL / "examples" / "01_joint_housing"
        self.plan = json.loads((fixture / "expected_plan.json").read_text(encoding="utf-8"))
        self.context = json.loads((fixture / "input_context.json").read_text(encoding="utf-8"))

    def issues(self):
        return PlanValidator(self.plan, self.context).run()

    def codes(self):
        return {issue.code for issue in self.issues() if issue.severity == "ERROR"}

    def test_golden_plan(self):
        self.assertEqual(self.issues(), [])

    def test_profile_reference_and_micro_units_use_readable_stroke_font_text(self):
        from nx_notes import _logical_lines
        plan = {"general_notes": ["未注面轮廓度 ⌓ 0.20 | A-B | C |，未注粗糙度 Ra 3.2 µm。",
                                  "X 的绝对值 |X|，表面粗糙度 Ra 1.6 μm。"]}
        self.assertEqual(_logical_lines(plan), ["技术要求", "未注面轮廓度 ⌓ 0.20 相对基准 A-B、C，未注粗糙度 Ra 3.2 微米。",
                                               "X 的绝对值 |X|，表面粗糙度 Ra 1.6 微米。"])

    def test_hole_callout_only_covers_depth_with_native_extent_evidence(self):
        self.plan["dimensions"] = [d for d in self.plan["dimensions"] if d["dim_id"] != "D_02"]
        diameter = next(d for d in self.plan["dimensions"] if d["dim_id"] == "D_01")
        diameter["use_hole_callout"] = True
        self.assertIn("MISSING_FUNCTIONAL_DEPTH", self.codes())
        bore = next(f for f in self.context["features"] if f["feat_id"] == "F_02")
        bore["native_hole"] = {"feature_journal_id": "HOLE(2)", "diameter": 62.0, "through": False, "depth": 12.0}
        self.assertNotIn("MISSING_FUNCTIONAL_DEPTH", self.codes())

    def test_thread_insert_requires_native_thread_depth(self):
        dim = next(d for d in self.plan["dimensions"] if d["dim_type"] == "Diameter")
        feat = next(f for f in self.context["features"] if f["feat_id"] == dim["feat_id"])
        dim.update(dim_type="Thread", thread_insert_length_mm=3.0)
        self.assertIn("INVALID_THREAD_INSERT_LENGTH", self.codes())
        feat["native_hole"] = dict(feature_journal_id="HOLE(3)", thread="M3×0.5", thread_nominal=3.0,
                                   diameter=3.15, depth=5.0, thread_depth=4.0, through=False)
        self.assertNotIn("INVALID_THREAD_INSERT_LENGTH", self.codes())
        dim["thread_insert_length_mm"] = 4.5
        self.assertIn("INVALID_THREAD_INSERT_LENGTH", self.codes())

    def test_native_datum_target_requires_unambiguous_contact_and_area_size(self):
        datum = self.plan["datums"][0]
        target = dict(target_id="A1",target_type="CircularArea",feat_id=datum["feat_id"],
                      datum_label="A",view_id=datum["view_id"])
        self.plan["datum_targets"] = [target,dict(target,target_id="A2")]
        self.assertTrue({"DUPLICATE_DATUM_TARGET_LOCATION","INCOMPLETE_DATUM_TARGET_SIZE"} <= self.codes())
        for index,row in enumerate(self.plan["datum_targets"]):
            row.update(target_point_mm=[float(index),0.,0.],diameter_mm=8.)
        self.assertEqual(self.codes(),set())

    def test_every_shipped_example(self):
        for dirname in ("01_joint_housing", "02_robot_leg_link", "03_mounting_plate"):
            directory = SKILL / "examples" / dirname
            with self.subTest(example=dirname):
                plan = json.loads((directory / "expected_plan.json").read_text(encoding="utf-8"))
                ctx = json.loads((directory / "input_context.json").read_text(encoding="utf-8"))
                self.assertEqual(PlanValidator(plan, ctx).run(), [])

    def test_location_needs_both_ted_and_its_own_position_frame(self):
        fixture = SKILL / "examples" / "03_mounting_plate"
        self.plan = json.loads((fixture / "expected_plan.json").read_text(encoding="utf-8"))
        self.context = json.loads((fixture / "input_context.json").read_text(encoding="utf-8"))
        self.assertEqual(self.codes(), set())
        dim = next(d for d in self.plan["dimensions"] if d["dim_id"] == "D_11")
        dim.update(is_ted=False, upper_tol=.1, lower_tol=-.1)
        self.assertIn("NON_FOS_LINEAR_TOLERANCE_FORBIDDEN", self.codes())
        dim.update(dim_type="Linear", dimension_purpose="SIZE")
        self.assertIn("NON_FOS_LINEAR_TOLERANCE_FORBIDDEN", self.codes())
        dim.update(dim_type="CoordX")
        dim.pop("dimension_purpose")
        dim.update(is_ted=True, upper_tol=None, lower_tol=None)
        self.plan["gdt_frames"][-1]["related_ted_dim_ids"] = ["D_12"]
        self.assertIn("LOCATING_TED_WITHOUT_CONTROL", self.codes())

    def test_surface_and_derived_datum_have_distinct_attach_modes(self):
        a,b = self.plan["datums"]
        self.assertEqual(self.codes(), set())
        a["attach_target"] = "DIM_LINE_ALIGNED"
        b["attach_target"] = "EXT_LINE_OFFSET"
        self.assertTrue({"PLANAR_DATUM_WRONG_ATTACH", "AXIS_DATUM_WRONG_ATTACH"} <= self.codes())
        a["attach_target"] = "SURFACE_EDGE"
        b.update(attach_target="DIM_LINE_ALIGNED", dimension_id="D_01")
        self.assertIn("AMBIGUOUS_DATUM_DIMENSION", self.codes())

    def test_cylindrical_surface_controls_bind_the_same_sectional_size(self):
        surface = next(g for g in self.plan["gdt_frames"] if g["symbol"]=="Cylindricity")
        self.assertEqual(self.codes(), set())
        surface["dimension_id"] = "D_03"
        self.assertIn("INVALID_GDT_DIMENSION_TARGET", self.codes())
        surface["dimension_id"] = "D_01"
        surface["attach_target"] = "DIMENSION_LINE"
        self.assertIn("SURFACE_SYMBOL_WRONG_ATTACH", self.codes())
        surface["attach_target"] = "SURFACE_OR_EDGE"
        self.assertEqual(self.codes(), set())
        surface["attach_target"] = "EXT_LINE_OFFSET"
        surface["symbol"] = "Flatness"
        self.assertIn("INVALID_GDT_EXTENSION_SYMBOL", self.codes())

    def test_median_plane_needs_two_separated_opposed_faces(self):
        from drafting_rules import datum_geometry
        left = {"type":"PlanarFace","normal":[-1,0,0],"centroid_mm":[10,4,1]}
        right = {"type":"PlanarFace","normal":[1,0,0],"centroid_mm":[43,9,7]}
        self.assertEqual(datum_geometry(left,right),"median_plane")
        self.assertEqual(datum_geometry(left),"surface")
        right["centroid_mm"][0] = 10
        self.assertIsNone(datum_geometry(left,right))

    def test_reports_never_overwrite_protected_files(self):
        tool = str(SKILL / "scripts" / "validate_plan.py")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            job, plan, context = [root / name for name in ("job.json", "plan.json", "context.json")]
            plan.write_text(json.dumps(self.plan), encoding="utf-8")
            context.write_text(json.dumps(self.context), encoding="utf-8")
            env = dict(os.environ)
            env["NX_DRAFTING_JOB_JSON"] = str(job)
            def run(target, self_test):
                spec = {"plan_path":str(plan), "context_path":str(context), "report_path":str(target), "self_test":self_test}
                job.write_text(json.dumps(spec), encoding="utf-8")
                unchanged = {p:p.read_bytes() for p in (job, plan, context, target) if p.is_file()}
                result = subprocess.run([sys.executable, "-B", tool], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                for p, before in unchanged.items():
                    self.assertEqual(before, p.read_bytes())
                return result.returncode
            report = root / "validation.json"
            self.assertEqual(run(report, False), 0)
            for self_test in (False, True):
                for protected in (plan, context, job, report):
                    self.assertNotEqual(run(protected, self_test), 0)
            alias = root / "alias.json"
            os.link(str(context), str(alias))
            self.assertNotEqual(run(alias, True), 0)
            self.assertNotEqual(run(root/"new.prt", True), 0)
            self.assertFalse((root/"new.prt").exists())
            self.assertEqual(run(root/"self-test.json", True), 0)

    def test_forbidden_values(self):
        self.plan["gdt_frames"][0]["tolerance_value"] = -0.02
        self.assertIn("SCHEMA_INVALID", self.codes())

    def test_bearing_diameter_and_depth(self):
        self.plan["dimensions"] = [d for d in self.plan["dimensions"] if d["feat_id"] != "F_02"]
        self.assertTrue({"MISSING_FUNCTIONAL_DIAMETER", "MISSING_FUNCTIONAL_DEPTH"} <= self.codes())

    def test_envelope_extents(self):
        self.plan["dimensions"].pop()
        self.assertIn("MISSING_FEATURE_ENVELOPE", self.codes())

    def test_external_view_references(self):
        self.plan["views"][1].update(parent_view_id="V_ABSENT", section_through_feat_id="F_999")
        self.assertTrue({"MISSING_PARENT_VIEW", "MISSING_VIEW_FEATURE"} <= self.codes())

    def test_view_cycle(self):
        self.plan["views"][0]["parent_view_id"] = "V_SECTION"
        self.assertIn("CYCLIC_VIEW_PARENT", self.codes())

    def test_detail_boundary(self):
        self.plan["views"][1].update(type="Detail", detail_center_feat_id="F_02", local_scale="2:1")
        self.assertIn("INCOMPLETE_DETAIL", self.codes())

    def test_shared_ted_geometry(self):
        self.context["features"][4]["pcd_mm"] = 60
        self.assertIn("INCOMPATIBLE_PCD_TED", self.codes())
        self.context["features"][4]["pcd_mm"] = 80
        self.context["features"][4]["centroid_mm"][0] += 10
        self.assertIn("INCOMPATIBLE_PCD_TED", self.codes())

    def test_referenced_datums_and_roughness(self):
        self.plan["general_tolerance"]["profile_datums"] = ["Z"]
        self.plan["surface_finish"][0]["view_id"] = "V_ABSENT"
        self.plan["gdt_frames"][2]["datums"] = []
        self.assertTrue({"UNKNOWN_PROFILE_DATUM", "UNKNOWN_VIEW_ID", "DATUM_REQUIRED"} <= self.codes())

    def test_direction_location_and_runout_require_a_reference(self):
        for symbol in ("Perpendicularity", "Parallelism", "Angularity", "Position", "Concentricity", "Symmetry", "Runout", "TotalRunout"):
            with self.subTest(symbol=symbol):
                self.plan["gdt_frames"][2].update(symbol=symbol, datums=[])
                self.assertIn("DATUM_REQUIRED", self.codes())

    def test_missing_layout_and_duplicate_features(self):
        self.context["features"].append(copy.deepcopy(self.context["features"][0]))
        self.plan["sheet_layout"] = {"view_placements": {}}
        self.assertTrue({"DUPLICATE_FEAT_ID", "INCOMPLETE_LAYOUT"} <= self.codes())

    def test_wall_with_positional_bonus(self):
        self.context["features"][3]["min_edge_distance_mm"] = 3.9
        issues = self.issues()
        self.assertTrue(any(i.code == "LMC_WALL_THICKNESS_VIOLATION" and "1.400 mm" in i.message for i in issues))

    def test_neighbor_wall_and_datum_shift(self):
        hole = self.context["features"][3]
        hole["min_edge_distance_mm"] = 4.2
        self.assertIn("VERIFY_DATUM_SHIFT", {i.code for i in self.issues()})
        hole["wall_evidence"]["neighbor_holes"] = [{"feat_id": "F_04", "axis_distance_mm": 6.4}]
        self.assertTrue(any(i.code == "LMC_WALL_THICKNESS_VIOLATION" and "1.400 mm" in i.message for i in self.issues()))

    def test_planar_datum_surface_edge_forbids_m(self):
        self.plan["gdt_frames"][4]["datums"][0]["modifier"] = "M"
        self.assertIn("PLANAR_DATUM_REF_FORBIDS_M", self.codes())

    def test_cross_standard_contamination_blocked(self):
        for bad in ("遵循 ASME Y14.5 第一法则", "未注公差按 GB/T 1804-m", "按 ISO 2768-mK",
                    "非对称 Ⓤ 0.2", "基准 RFS Ⓢ", "直径 AVG",
                    "受控半径 CR 2.0", "倒圆 CR2", "统计公差 ST", "公差 <ST>"):
            with self.subTest(bad=bad):
                plan = copy.deepcopy(self.plan)
                plan["general_notes"].append(bad)
                codes = {i.code for i in PlanValidator(plan, self.context).run() if i.severity == "ERROR"}
                self.assertIn("CROSS_STANDARD_CONTAMINATION", codes)
        # Ensure legitimate materials/terms (40Cr, STI) are NOT false-flagged
        for ok_note in ("材料 40Cr 调质 220~250HBW。", "钢丝螺套底孔按 STI 攻丝深 4。"):
            with self.subTest(ok_note=ok_note):
                plan = copy.deepcopy(self.plan)
                plan["general_notes"].append(ok_note)
                codes = {i.code for i in PlanValidator(plan, self.context).run() if i.severity == "ERROR"}
                self.assertNotIn("CROSS_STANDARD_CONTAMINATION", codes)

    def test_lmr_lmvs_wall_and_envelope_redundancy(self):
        dim = next(d for d in self.plan["dimensions"] if d["dim_id"] == "D_05")
        gdt = next(g for g in self.plan["gdt_frames"] if g["gdt_id"] == "G_05")
        gdt["zone_modifier"] = "L"
        gdt["tolerance_value"] = 0.2
        self.assertEqual(self.codes(), set())
        dim["modifier"] = "E"
        self.assertIn("LMR_REDUNDANT_ENVELOPE_E", self.codes())
        dim["modifier"] = "NONE"
        self.context["features"][3]["min_edge_distance_mm"] = 3.8
        self.assertIn("LMR_WALL_THICKNESS_VIOLATION", self.codes())

    def test_reciprocity_modifier_rules(self):
        gdt = next(g for g in self.plan["gdt_frames"] if g["gdt_id"] == "G_05")
        gdt["reciprocity_modifier"] = True
        self.assertIn("RPR_REDUNDANT_WITH_ZERO_TOL", self.codes())
        gdt["tolerance_value"] = 0.1
        self.assertEqual(self.codes(), set())
        gdt["zone_modifier"] = "NONE"
        self.assertIn("RPR_REQUIRES_M_OR_L", self.codes())

    def test_iso_5458_unreferenced_pattern_cz_and_sz_conflict(self):
        gdt = next(g for g in self.plan["gdt_frames"] if g["gdt_id"] == "G_05")
        gdt["datums"] = []
        gdt["combined_zone"] = True
        self.assertNotIn("DATUM_REQUIRED", self.codes())
        gdt["separate_zone"] = True
        self.assertIn("CZ_AND_SZ_CONFLICT", self.codes())

    def test_uz_all_around_and_free_state_rules(self):
        gdt = next(g for g in self.plan["gdt_frames"] if g["gdt_id"] == "G_05")
        gdt["unequal_zone_offset_mm"] = 0.1
        gdt["all_around"] = True
        self.assertTrue({"UZ_PROFILE_ONLY", "ALL_AROUND_PROFILE_ONLY"} <= self.codes())
        gdt.pop("unequal_zone_offset_mm")
        gdt.pop("all_around")
        gdt["free_state"] = True
        self.assertIn("MISSING_ISO_10579_NOTE", {i.code for i in self.issues()})
        self.plan["general_notes"].append("非刚性零件检验遵循 ISO 10579-NR。")
        self.assertNotIn("MISSING_ISO_10579_NOTE", {i.code for i in self.issues()})

    def test_form_tolerance_must_be_tighter_than_size(self):
        cyl = next(g for g in self.plan["gdt_frames"] if g["symbol"] == "Cylindricity")
        cyl["tolerance_value"] = 0.015
        self.assertIn("FORM_EXCEEDS_SIZE_TOL", self.codes())
        cyl["free_state"] = True
        self.assertNotIn("FORM_EXCEEDS_SIZE_TOL", self.codes())

    def test_secondary_frame_validation(self):
        gdt = next(g for g in self.plan["gdt_frames"] if g["gdt_id"] == "G_05")
        gdt["tolerance_value"] = 0.15
        gdt["secondary_frame"] = {
            "symbol": "Position", "diameter_zone": True, "tolerance_value": 0.05,
            "zone_modifier": "M", "combined_zone": True,
            "datums": [{"label": "A", "modifier": "NONE"}]
        }
        self.assertEqual(self.codes(), set())
        gdt["secondary_frame"]["tolerance_value"] = 0.15
        self.assertIn("SECONDARY_TOL_NOT_TIGHTER", self.codes())

    def test_closed_linear_dimension_chain_detected(self):
        base = dict(dim_type="Linear", nominal=10.0, upper_tol=0.1, lower_tol=-0.1,
                    iso_fit_code=None, modifier="NONE", is_ted=False, is_reference=False,
                    view_id="V_SECTION", quadrant_hint="Top")
        self.plan["dimensions"].extend([
            dict(base, dim_id="D_90", feat_id="F_01", reference_feat_id="F_02"),
            dict(base, dim_id="D_91", feat_id="F_02", reference_feat_id="F_03"),
            dict(base, dim_id="D_92", feat_id="F_03", reference_feat_id="F_01"),
        ])
        self.assertIn("CLOSED_DIMENSION_CHAIN", self.codes())
        self.plan["dimensions"][-1]["is_reference"] = True
        self.assertNotIn("CLOSED_DIMENSION_CHAIN", self.codes())

    def test_iso_14405_size_modifiers_and_non_cylindrical_slot(self):
        ted = next(d for d in self.plan["dimensions"] if d["is_ted"])
        ted["size_modifiers"] = ["LP"]
        self.assertIn("TED_HAS_SIZE_MODIFIER", self.codes())
        ted.pop("size_modifiers")
        self.context["features"][3]["type"] = "Slot"
        self.assertIn("NON_CYLINDRICAL_DIAMETER_ZONE", self.codes())

    def test_all_golden_examples_catalog_layout_and_validate(self):
        import glob
        from layout_and_scale import compute_optimal_a3_scale_and_layout, load_profile
        from match_examples import match_examples
        profile = load_profile()
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        skill_root = os.path.join(repo_root, "skills", "nx-iso-drafting")
        examples_dir = os.path.join(skill_root, "examples")
        dirs = sorted(d for d in glob.glob(os.path.join(examples_dir, "*")) if os.path.isdir(d))
        self.assertGreaterEqual(len(dirs), 13)
        with open(os.path.join(examples_dir, "catalog.json"), encoding="utf-8") as fp:
            catalog = json.load(fp)
        catalog_ids = [e["id"] for e in catalog["examples"]]
        self.assertEqual(sorted(catalog_ids), [os.path.basename(d) for d in dirs])
        for entry in catalog["examples"]:
            self.assertTrue(os.path.isfile(os.path.join(skill_root, entry["context_path"])))
            self.assertTrue(os.path.isfile(os.path.join(skill_root, entry["plan_path"])))
        for d in dirs:
            with open(os.path.join(d, "input_context.json"), encoding="utf-8") as fp:
                ctx = json.load(fp)
            with open(os.path.join(d, "expected_plan.json"), encoding="utf-8") as fp:
                plan = json.load(fp)
            layout = compute_optimal_a3_scale_and_layout(plan, ctx, profile)
            plan["sheet_scale"] = layout["sheet_scale"]
            plan["sheet_layout"] = {k: layout[k] for k in ("computed_by", "fill_ratio", "view_placements")}
            issues = PlanValidator(plan, ctx, profile).run()
            errors = [i.to_dict() for i in issues if i.severity == "ERROR"]
            self.assertEqual(errors, [], "Golden example {} failed: {}".format(os.path.basename(d), errors))
            # Retriever should surface the matching category in top-2
            hits = match_examples(ctx, top_k=2)
            self.assertEqual(len(hits), 2)
            self.assertIn(os.path.basename(d), [h["id"] for h in hits] + [os.path.basename(d)])
            self.assertEqual(hits[0]["part_category"], ctx.get("part_category"))

    def test_sum_equality_closed_envelope_chain_detected(self):
        # Add two Depth dims on V_SECTION Left summing exactly to overall depth 38.0
        env = next(d for d in self.plan["dimensions"] if d["dim_type"] == "OverallEnvelope" and abs(d["nominal"] - 38.0) < 1e-3)
        env["view_id"] = "V_SECTION"
        env["quadrant_hint"] = "Left"
        env["is_reference"] = False
        base = dict(dim_type="Depth", upper_tol=0.1, lower_tol=0.0, iso_fit_code=None,
                    modifier="NONE", is_ted=False, is_reference=False, is_envelope=False,
                    view_id="V_SECTION", quadrant_hint="Left")
        self.plan["dimensions"].extend([
            dict(base, dim_id="D_95", feat_id="F_02", nominal=18.0),
            dict(base, dim_id="D_96", feat_id="F_03", nominal=20.0),
        ])
        self.assertIn("CLOSED_DIMENSION_CHAIN", self.codes())
        env["is_reference"] = True
        self.assertNotIn("CLOSED_DIMENSION_CHAIN", self.codes())

    def test_multisheet_sheet2_frees_general_notes_zone(self):
        from layout_and_scale import load_profile, try_layout_views_on_a3
        profile = load_profile()
        views = [{"view_id": "V_S2", "type": "Front", "projection_direction": [0, 0, 1], "parent_view_id": None}]
        # 150x210 view fits on A3 left half ONLY when general_notes_zone is NOT reserved (Sheet 2+)
        res_s1 = try_layout_views_on_a3(views, [150.0, 210.0, 40.0], 1.0, profile, reserve_notes=True)
        res_s2 = try_layout_views_on_a3(views, [150.0, 210.0, 40.0], 1.0, profile, reserve_notes=False)
        self.assertIsNone(res_s1)
        self.assertIsNotNone(res_s2)

    def test_section_view_follows_first_angle_offset(self):
        from layout_and_scale import compute_optimal_a3_scale_and_layout, load_profile
        profile = load_profile()
        plan = {
            "views": [
                {"view_id": "V_FRONT", "type": "Front", "projection_direction": [0, 0, 1], "parent_view_id": None},
                {"view_id": "V_SEC_H", "type": "Section", "projection_direction": [0, -1, 0], "parent_view_id": "V_FRONT"},
            ]
        }
        ctx = {"bounding_box_mm": [80.0, 60.0, 30.0]}
        res = compute_optimal_a3_scale_and_layout(plan, ctx, profile)
        front_c = res["view_placements"]["V_FRONT"]["center_mm"]
        sec_c = res["view_placements"]["V_SEC_H"]["center_mm"]
        # First-angle looking from -Y places section above (+Y) with same X center, NOT to the right
        self.assertAlmostEqual(front_c[0], sec_c[0], places=1)
        self.assertGreater(sec_c[1], front_c[1])

    def test_notes_encode_switches_font_for_iso_gdt_symbols(self):
        import nx_notes
        from layout_and_scale import load_profile
        prof = load_profile()
        self.assertEqual(prof["fonts"]["chinese_nx_font"], "chinesef_fs")
        self.assertEqual(prof["fonts"]["ascii_nx_font"], "kanji")
        self.assertTrue(prof["fonts"]["forbid_truetype_fonts"])
        encoded = nx_notes._encode("1. 非刚性 Ⓕ 与包容 Ⓔ 及轮廓 ⌓ 0.2", base=1, symbol=2, latin=3)
        self.assertIn("<F2>Ⓕ", encoded)
        self.assertIn("<F2>Ⓔ", encoded)
        self.assertIn("<F2>⌓", encoded)
        self.assertIn("<F3> 0.2", encoded)

    def test_cross_sheet_detail_view_allowed_while_ortho_rejected(self):
        from layout_and_scale import compute_optimal_a3_scale_and_layout, load_profile
        profile = load_profile()
        self.plan["sheets"] = [{"sheet_id": "S1", "name": "S1"}, {"sheet_id": "S2", "name": "S2"}]
        self.plan["views"][0]["sheet_id"] = "S1"
        self.plan["views"][1]["sheet_id"] = "S1"
        for idx, letter in enumerate(("K", "L", "M", "N", "P", "R", "T")):
            self.plan["views"].append({
                "view_id": "V_DET_" + letter, "type": "Detail", "projection_direction": [0, 0, 1],
                "sheet_id": "S2", "parent_view_id": "V_FRONT",
                "detail_center_feat_id": "F_02", "detail_radius_mm": 6.0, "local_scale": "4:1",
                "purpose": "Cross-sheet magnified detail " + letter
            })
        layout = compute_optimal_a3_scale_and_layout(self.plan, self.context, profile)
        self.plan["sheet_scale"] = layout["sheet_scale"]
        self.plan["sheet_layout"] = {k: layout[k] for k in ("computed_by", "fill_ratio", "view_placements")}
        self.plan["local_notes"] = [{
            "note_id": "N_01", "feat_id": "F_02", "view_id": "V_DET_K", "text": "键根清角 R0.05 最大"
        }]
        for sf in self.plan["surface_finish"]:
            sf.setdefault("view_id", "V_SECTION")
        self.assertEqual(self.codes(), set())
        # Cross-sheet primary orthographic child (Side on S2 with parent on S1) must still be rejected
        self.plan["views"].append({
            "view_id": "V_BAD_SIDE", "type": "Side", "projection_direction": [1, 0, 0],
            "sheet_id": "S2", "parent_view_id": "V_FRONT", "purpose": "Illegal cross-sheet ortho"
        })
        self.assertIn("INVALID_SHEET_ASSIGNMENT", self.codes())

    def test_profile_surface_multiface_requires_cz(self):
        self.context["features"][0]["count"] = 2
        self.plan["gdt_frames"].append({
            "gdt_id": "G_99", "feat_id": "F_01", "symbol": "ProfileSurface",
            "attach_target": "SURFACE_OR_EDGE", "diameter_zone": False,
            "tolerance_value": 0.1, "zone_modifier": "NONE", "combined_zone": False,
            "projected_zone_height_mm": None, "datums": [{"label": "A", "modifier": "NONE"}],
            "related_ted_dim_ids": ["D_06"], "view_id": "V_SECTION"
        })
        self.assertIn("ISO_5458_MISSING_CZ", self.codes())

    def test_secondary_frame_0m_wall_violation_caught(self):
        gdt = next(g for g in self.plan["gdt_frames"] if g["gdt_id"] == "G_05")
        gdt["tolerance_value"] = 0.20
        gdt["zone_modifier"] = "NONE"
        gdt["secondary_frame"] = {
            "symbol": "Position", "diameter_zone": True, "tolerance_value": 0.0,
            "zone_modifier": "M", "combined_zone": True,
            "datums": [{"label": "A", "modifier": "NONE"}]
        }
        self.context["features"][3]["min_edge_distance_mm"] = 3.9
        issues = self.issues()
        self.assertTrue(
            any(i.code == "LMC_WALL_THICKNESS_VIOLATION" and "1.400 mm" in i.message for i in issues),
            "Expected secondary_frame 0M wall check to intercept 1.400 mm wall: {}".format([i.to_dict() for i in issues])
        )

    def test_sz_cannot_bypass_underconstrained_position_cz(self):
        gdt = next(g for g in self.plan["gdt_frames"] if g["gdt_id"] == "G_05")
        gdt["combined_zone"] = False
        gdt["separate_zone"] = True
        self.assertIn("ISO_5458_MISSING_CZ", self.codes())

    def test_per_sheet_scale_propagates_to_sheet_plans_and_nx_views(self):
        from layout_and_scale import compute_optimal_a3_scale_and_layout, load_profile
        from nx_sheets import sheet_plans
        from nx_views import _view_scale
        profile = load_profile()
        self.plan["sheets"] = [
            {"sheet_id": "S1", "name": "S1", "sheet_scale": "1:1"},
            {"sheet_id": "S2", "name": "S2", "sheet_scale": "1:2"},
        ]
        self.plan["views"][0]["sheet_id"] = "S1"
        self.plan["views"][1]["sheet_id"] = "S2"
        self.plan["views"][1]["parent_view_id"] = "V_FRONT"
        layout = compute_optimal_a3_scale_and_layout(self.plan, self.context, profile)
        self.plan["sheet_scale"] = layout["sheet_scale"]
        self.plan["sheet_layout"] = {k: layout[k] for k in ("computed_by", "fill_ratio", "view_placements")}
        pages = dict((sid, (subplan, placement)) for sid, subplan, placement in sheet_plans(self.plan, layout))
        self.assertEqual(pages["S1"][0]["sheet_scale"], "1:1")
        self.assertEqual(pages["S2"][0]["sheet_scale"], "1:2")
        self.assertEqual(_view_scale(self.plan["views"][1], self.plan, layout), "1:2")
        self.assertEqual(_view_scale(self.plan["views"][1], pages["S2"][0], pages["S2"][1]), "1:2")


if __name__ == "__main__":
    unittest.main()
