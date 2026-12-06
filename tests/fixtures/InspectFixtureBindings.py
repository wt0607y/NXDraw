"""Inspect native drawing geometry for the generated fixture, using a new temporary PRT."""
import json
import os
import sys

scripts = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                       "skills", "nx-iso-drafting", "scripts")
sys.path.insert(0, scripts)
from job_files import read_json, write_json, sha256
from nx_views import create_drawing, create_views, close_part
from nx_title import title_cells
from nx_geom_map import ViewGeometry, persistent


def main():
    import NXOpen
    import NXOpen.UF
    job = read_json(os.environ["NX_DRAFTING_JOB_JSON"])
    plan = read_json(job["plan_path"])
    context = read_json(job["context_path"])
    session = NXOpen.Session.GetSession()
    uf = NXOpen.UF.UFSession.GetUFSession()
    part, comp, _ = create_drawing(session, job, plan, title_cells)
    try:
        views = create_views(session, part, comp, plan, context, plan["sheet_layout"])
        result = {}
        for vid, v in views.items():
            geometry = ViewGeometry(uf, v)
            curves = []
            for c in geometry.curves:
                row = {k:value for k,value in c.items() if k not in ("obj","faces","edges")}
                row["source_faces"] = [persistent(f)[1] for f in c["faces"]]
                row["source_edges"] = [persistent(e)[1] for e in c["edges"]]
                curves.append(row)
            result[vid] = curves
        write_json(job["report_path"], {"views":result, "context_sha256":sha256(job["context_path"]),
                                        "master_sha256":sha256(job["master_part_path"])})
    finally:
        close_part(part)
    return 0


if __name__ == "__main__":
    sys.exit(main())
