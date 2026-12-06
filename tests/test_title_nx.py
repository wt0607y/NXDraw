"""NX journal. Test 58 title persistence using a disposable master and drawing."""

import json
import os
import shutil
import sys
import traceback


def run():
    import NXOpen

    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "skills", "nx-iso-drafting", "scripts"))
    from nx_title import bind_title, check_title, title_cells
    from nx_views import close_part, create_drawing, open_part, save_part
    from job_files import sha256

    folder = os.environ["NX_TITLE_OUTPUT"]
    source = os.environ["NX_TITLE_MODEL"]
    if os.path.exists(folder):
        raise FileExistsError(folder)
    os.makedirs(folder)
    result = {"passed": False}
    try:
        template = os.path.join(
            os.environ["UGII_BASE_DIR"], "ZNX_Template", "NX_Template File", "58A3-noviews-template.prt"
        )
        protected = {p: sha256(p) for p in (source, template)}
        result["protected_sha256"] = protected
        model = os.path.join(folder, "master.prt")
        drawing = os.path.join(folder, "drawing.prt")
        shutil.copyfile(source, model)
        s = NXOpen.Session.GetSession()
        s.Parts.LoadOptions.UsePartialLoading = False
        s.Parts.LoadOptions.ComponentsToLoad = NXOpen.LoadOptions.LoadComponents.All

        def attributes(number):
            master = open_part(s, model)
            try:
                for key, value in (
                    ("DB_PART_NAME", "主模型名称 {}".format(number)),
                    ("DB_PART_NO", "TITLE-{}".format(number)),
                    ("MATERIALS", "Al-{}".format(number)),
                    ("WEIGHT", "{}.250".format(number)),
                ):
                    master.SetUserAttribute(key, -1, value, NXOpen.Update.Option.Now)
                save_part(master)
            finally:
                close_part(master)

        attributes(1)
        ctx = {"part_path": model}
        plan = {"sheet_scale": "1:2"}
        part, component, baseline = create_drawing(
            s,
            {"template_file": template, "master_part_path": model, "output_dwg_path": drawing},
            plan,
            title_cells,
        )
        bind_title(part, component, baseline, ctx)
        save_part(part)
        close_part(part)
        for number in (1, 2):
            if number == 2:
                attributes(number)
            part = open_part(s, drawing)
            try:
                result["reopen_{}".format(number)] = check_title(part, baseline, ctx, plan)
            finally:
                close_part(part)
        actual = result["reopen_2"]["evaluated"]
        if (
            actual["DB_PART_NO"] != "TITLE-2"
            or actual["DB_PART_NAME"] != "主模型名称 2"
            or actual["MATERIALS"] != "Al-2"
        ):
            raise AssertionError("The title did not follow an independently saved master")
        if any(sha256(p) != v for p, v in protected.items()):
            raise AssertionError("The source fixture or 58 template changed")
        result["passed"] = True
    except Exception:
        result["error"] = traceback.format_exc()
        raise
    finally:
        with open(os.path.join(folder, "report.json"), "w", encoding="utf-8") as fp:
            json.dump(result, fp, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    run()
