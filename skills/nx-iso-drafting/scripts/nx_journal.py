"""NX batch journal adapter (the command-line tools keep sys.exit(main())).

run_journal treats any SystemExit, including SystemExit(0), as a journal
exception. Call the same CLI main function and return normally on success.
"""
import importlib
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
entry_points = {"Extract": "nx_extract_context", "Layout": "layout_and_scale",
                "Validate": "validate_plan", "Build": "nx_build_drawing"}
tool = importlib.import_module(entry_points[os.environ["NXDRAW_ACTION"]])
rc = tool.main()
if rc != 0:
    raise RuntimeError("NXDraw {} returned {}".format(os.environ["NXDRAW_ACTION"], rc))
