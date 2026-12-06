import json
import os
import subprocess
import sys
import tempfile
import unittest
import uuid
from unittest.mock import patch

SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "skills", "nx-iso-drafting", "scripts")
sys.path.insert(0, SCRIPTS)
import job_files
import nx_export
from nx_build_drawing import missing_items, patches_by_item
from nx_compat import VerificationError
from nx_geom_map import ViewGeometry
from nx_views import measured_orientation
from types import SimpleNamespace


class BuildProtection(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        self.run_id = uuid.uuid4().hex
        self.control = os.path.join(self.root, "receipt.json")
        self.job = {}
        for key, rel in (("master_part_path", "source/a.prt"), ("template_file", "template/a.prt"),
                         ("plan_path", "input/plan.json"), ("context_path", "input/context.json")):
            path = os.path.join(self.root, *rel.split("/"))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as stream:
                stream.write(b"fixture")
            self.job[key] = path
        for key, name in zip(job_files.OUTPUTS, ("result.prt", "result.pdf", "result.png", "build_report.json")):
            self.job[key] = os.path.join(self.root, "delivery", name)
        self.env = patch.dict(os.environ, {"NXDRAW_RUN_ID": self.run_id, "NXDRAW_RECEIPT": self.control,
                              "NXDRAW_TEMPLATE": self.job["template_file"]})
        self.env.start()
        self.addCleanup(self.env.stop)

    def prepare(self, job):
        return job_files.prepare_build(job, self.job["template_file"], self.run_id, self.control)

    def test_aliases_never_write_inputs(self):
        expected = {k: job_files.sha256(self.job[k]) for k in job_files.INPUTS[:4]}
        for output in job_files.OUTPUTS:
            for protected in expected:
                j = dict(self.job)
                j.update({output: j[protected], "overwrite": True})
                with self.subTest(output=output, protected=protected), self.assertRaises(ValueError):
                    self.prepare(j)
        self.assertFalse(os.path.exists(self.control))
        self.assertEqual(expected, {k: job_files.sha256(self.job[k]) for k in expected})

    def test_hardlink_and_template_directory(self):
        other = os.path.join(self.root, "alias.prt")
        os.link(self.job["master_part_path"], other)
        for target in (other, os.path.join(self.root, "template", "new.prt")):
            with self.assertRaises(ValueError):
                self.prepare(dict(self.job, output_dwg_path=target))

    def test_generation_preserves_prior_results(self):
        receipt = self.prepare(self.job)
        self.assertEqual(receipt["release"], os.path.dirname(self.job["output_dwg_path"]))
        os.makedirs(receipt["release"])
        with open(self.job["output_dwg_path"], "wb") as stream:
            stream.write(b"previous")
        new_receipt = self.prepare(self.job)
        self.assertNotEqual(receipt["release"], new_receipt["release"])
        staged = job_files.open_stage(self.job, new_receipt, self.control)
        self.assertNotEqual(staged["output_dwg_path"], self.job["output_dwg_path"])
        self.assertFalse(os.path.exists(staged["output_dwg_path"]))

    def test_probe_and_job_must_identify_the_same_template(self):
        other = os.path.join(self.root, "other_template", "another.prt")
        os.mkdir(os.path.dirname(other))
        with open(other, "wb") as stream:
            stream.write(b"fixture")
        original = job_files.sha256(self.job["template_file"])
        with self.assertRaisesRegex(ValueError, "differs from the template selected"):
            self.prepare(dict(self.job, template_file=other))
        self.assertEqual(original, job_files.sha256(self.job["template_file"]))
        self.assertFalse(os.path.lexists(self.control))

    def test_missing_model_old_pdf(self):
        os.makedirs(os.path.dirname(self.job["output_pdf_path"]))
        with open(self.job["output_pdf_path"], "wb") as stream:
            stream.write(b"%PDF-old")
        old_hash = job_files.sha256(self.job["output_pdf_path"])
        job = dict(self.job, master_part_path=os.path.join(self.root, "missing.prt"))
        path = os.path.join(self.root, "job.json")
        job_files.write_json(path, job)
        env = dict(os.environ, NX_DRAFTING_JOB_JSON=path)
        result = subprocess.run([sys.executable, os.path.join(SCRIPTS, "nx_build_drawing.py")],
                                env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.assertNotEqual(0, result.returncode)
        self.assertIn(b"missing", result.stdout)
        self.assertEqual(old_hash, job_files.sha256(self.job["output_pdf_path"]))
        self.assertFalse(os.path.exists(self.job["output_png_path"]))
        self.assertFalse(os.path.exists(self.control))

    def test_empty_view_cannot_pass_as_zero_fallback_success(self):
        empty = SimpleNamespace(Name="Empty", DraftingBodies=[], AskVisibleObjects=lambda: [])
        with self.assertRaisesRegex(VerificationError, "No measurable projected geometry"):
            ViewGeometry(None, empty)
        plan = {"views": [{"view_id":"FRONT"}], "dimensions":[{"dim_id":"D1"}]}
        self.assertEqual(missing_items(plan, {}), ["FRONT", "D1"])
        self.assertTrue(missing_items({}, {}))

    def test_detail_measures_the_scale_of_its_own_projection(self):
        factors = {1:0.5, 2:2.0}
        def projection(tag, p):
            return (17 + factors[tag]*p[0], 29 - factors[tag]*p[2])
        uf = SimpleNamespace(View=SimpleNamespace(MapModelToDrawing=projection))
        for tag, expected in factors.items():
            scale, outward = measured_orientation(uf, SimpleNamespace(Tag=tag))
            self.assertEqual(scale, expected)
            self.assertEqual(outward, [0,1,0])

    def test_surface_review_alias_is_resolved_before_sheet_partition(self):
        plan = {"surface_finish":[{"sf_id":"SF1", "feat_id":"F1"}]}
        patch = {"target_id":"SF_F1", "action":"FLIP_QUADRANT", "new_quadrant":"Top"}
        edits = patches_by_item(plan, {"layout_patches":[patch]})
        self.assertEqual(edits["SF1"]["requested_id"], "SF_F1")
        plan["surface_finish"].append({"sf_id":"SF2","feat_id":"F1"})
        with self.assertRaisesRegex(ValueError, "several possible targets"):
            patches_by_item(plan, {"layout_patches":[patch]})

    def test_unresolved_engineering_review_blocks_build(self):
        plan = {"dimensions": [{"dim_id": "D1"}]}
        patch = {"target_id": "D1", "action": "FLIP_QUADRANT", "new_quadrant": "Top"}
        review = {"overall_passed": False, "layout_patches": [patch]}
        self.assertIn("D1", patches_by_item(plan, review))
        review["engineering_defects"] = [{"severity": "ERROR", "target_id": "D1", "description": "Missing datum"}]
        with self.assertRaisesRegex(ValueError, "D1 Missing datum"):
            patches_by_item(plan, review)
        with self.assertRaisesRegex(ValueError, "no correction"):
            patches_by_item(plan, {"overall_passed": False})

    def test_unicode_pdf_uses_private_ascii_spool_and_preserves_old_file(self):
        destination = os.path.join(self.root, "制图.pdf")
        sheets = [SimpleNamespace(Name="页一"), SimpleNamespace(Name="页二")]
        def fake_plot(part, selected, path):
            self.assertTrue(all(ord(c) < 128 for c in os.path.basename(path)))
            self.assertNotEqual(destination, path)
            with open(path, "xb") as stream:
                stream.write(b"%PDF-test")
        with patch.dict(os.environ, {"UGII_TMP_DIR":self.root}), patch.object(nx_export, "_plot", fake_plot):
            self.assertEqual(nx_export.export_pdf(SimpleNamespace(DrawingSheets=sheets), destination), ["页一","页二"])
            with self.assertRaises(ValueError):
                nx_export.export_pdf(SimpleNamespace(DrawingSheets=sheets), destination)
        with open(destination, "rb") as stream:
            self.assertEqual(stream.read(), b"%PDF-test")
