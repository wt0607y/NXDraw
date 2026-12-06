"""Run the fixture binder or native projected-edge inspection inside a batch journal."""
import os
import sys
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from BindFixturePlan import bind
from InspectFixtureBindings import main as inspect_views
from job_files import read_json

job = read_json(os.environ["NX_DRAFTING_JOB_JSON"])
if job["operation"] == "bind":
    bind(Path(job["context_path"]), Path(job["face_table"]), Path(job["output_path"]),
         Path(job["projections"]) if job.get("projections") else None)
elif job["operation"] == "inspect":
    if inspect_views() != 0:
        raise RuntimeError("Native projection inspection failed")
else:
    raise ValueError("Unknown fixture operation")
