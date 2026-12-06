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


if __name__ == "__main__":
    unittest.main()
