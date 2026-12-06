"""Path, provenance and immutable release handling. Pure Python 3.6."""
import hashlib
import json
import os
import re

INPUTS = ("master_part_path", "template_file", "plan_path", "context_path",
          "patches_path", "visual_review_path", "profile_path", "validation_report_path",
          "input_path")
OUTPUTS = ("output_dwg_path", "output_pdf_path", "output_png_path", "report_path")


def canonical(path):
    path = os.path.abspath(os.path.realpath(os.fspath(path)))
    # In Python 3.6 on Windows realpath alone does not resolve junctions.
    if os.name == "nt":
        import nt
        parent = path
        missing = []
        while not os.path.exists(parent):
            head, tail = os.path.split(parent)
            if head == parent:
                break
            missing.append(tail)
            parent = head
        if os.path.exists(parent):
            parent = nt._getfinalpathname(parent)
            if parent.startswith("\\\\?\\UNC\\"):
                parent = "\\\\" + parent[8:]
            elif parent.startswith("\\\\?\\"):
                parent = parent[4:]
            path = os.path.join(parent, *reversed(missing))
    return os.path.normcase(os.path.normpath(path))


def same_file(left, right):
    return (canonical(left) == canonical(right) or
            (os.path.exists(left) and os.path.exists(right) and os.path.samefile(left, right)))


def under(path, directory):
    try:
        return os.path.commonpath([canonical(path), canonical(directory)]) == canonical(directory)
    except ValueError:  # Different drive.
        return False


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def read_json(path):
    with open(path, encoding="utf-8") as stream:
        return json.load(stream)


def write_json(path, value):
    with open(path, "x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


def check_paths(inputs, outputs, forbidden_dirs=()):
    checked = []
    for key, path in outputs:
        if not path or os.path.isdir(path):
            raise ValueError("Invalid output {}: {}".format(key, path))
        for other_key, other in inputs + checked:
            if same_file(path, other):
                raise ValueError("{} aliases {}: {}".format(key, other_key, path))
        if any(under(path, directory) for directory in forbidden_dirs):
            raise ValueError("{} inside protected template directory: {}".format(key, path))
        checked.append((key, path))


def validate_extract_paths(job):
    inputs = [("input_path", job["input_path"])]
    job_path = os.environ.get("NX_DRAFTING_JOB_JSON")
    if job_path:
        inputs.append(("job", job_path))
    outputs = [(key, job[key]) for key in ("output_context_path", "report_path") if job.get(key)]
    check_paths(inputs, outputs)
    for key, path in outputs:
        if os.path.lexists(path):
            raise FileExistsError("Preserving existing {}: {}".format(key, path))


def prepare_build(job, expected_template, run_id, control_path):
    if not re.match(r"^[0-9a-f]{32}$", run_id or "") or not expected_template or not control_path:
        raise ValueError("Build requires a resolver-issued run ID, receipt and template")
    inputs = [(k, job[k]) for k in INPUTS if job.get(k)]
    for key in INPUTS[:4]:
        if not job.get(key):
            raise ValueError("Missing input " + key)
    if os.environ.get("NX_DRAFTING_JOB_JSON"):
        inputs.append(("job", os.environ["NX_DRAFTING_JOB_JSON"]))
    outputs = [(k, os.path.abspath(job[k])) for k in OUTPUTS]
    check_paths(inputs, outputs + [("receipt", control_path)], [os.path.dirname(expected_template),
                                                               os.path.dirname(job["template_file"])])
    if not same_file(expected_template, job["template_file"]):
        raise ValueError("Job template differs from the template selected by Probe")
    for key, path in inputs:
        if not os.path.isfile(path):
            raise FileNotFoundError("{} missing: {}".format(key, path))
    for (key, path), suffix in zip(outputs, (".prt", ".pdf", ".png", ".json")):
        if not path.lower().endswith(suffix):
            raise ValueError("{} must end with {}".format(key, suffix))
    parents = [os.path.dirname(path) for _, path in outputs]
    root = os.path.commonpath(parents)
    if not os.path.dirname(root) or os.path.dirname(root) == root:
        raise ValueError("Atomic publication needs a common delivery directory on one volume")
    # A new output directory can be published exactly as requested. In a shared
    # or previously published directory, publish a sibling generation within it.
    if os.path.exists(root):
        release = os.path.join(root, "nxdraw-" + run_id)
    else:
        release = root
    parent = os.path.dirname(release)
    stage = os.path.join(parent, ".nxdraw-" + run_id + ".partial")
    paths = {k: os.path.relpath(path, root) for k, path in outputs}
    receipt = {"run_id": run_id, "stage": stage, "release": release, "paths": paths}
    if any(os.path.lexists(p) for p in (stage, release)):
        raise FileExistsError("Release or staging directory already exists")
    return receipt


def open_stage(job, receipt, control_path):
    # The launcher owns cleanup from the instant staging intent is recorded.
    write_json(control_path, receipt)
    stage = receipt["stage"]
    os.makedirs(os.path.dirname(stage), exist_ok=True)
    os.mkdir(stage)
    staged = dict(job)
    for key, relative in receipt["paths"].items():
        path = os.path.join(stage, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        staged[key] = path
    staged["overwrite"] = False
    return staged


def validate_source(job, plan, context):
    from validate_plan import PlanValidator
    from layout_and_scale import load_profile
    problems = PlanValidator(plan, context, load_profile(job.get("profile_path"))).run()
    errors = [item.to_dict() for item in problems if item.severity == "ERROR"]
    if errors:
        raise ValueError("Invalid drawing plan: " + json.dumps(errors, ensure_ascii=False))
    if plan.get("part_name") != context.get("part_name"):
        raise ValueError("Context/plan part identity mismatch")
    source = context.get("part_path")
    if not source or not same_file(source, job["master_part_path"]):
        raise ValueError("Context does not describe the requested master part")
    fingerprint = context.get("source_sha256")
    if not fingerprint or sha256(job["master_part_path"]) != fingerprint:
        raise ValueError("Missing or stale master SHA-256; rerun Extract")
    for source in context.get("model_sources", []):
        if sha256(source["part_path"]) != source["sha256"]:
            raise ValueError("Changed assembly dependency: " + source["part_path"])
    dependencies = [("assembly dependency", s["part_path"]) for s in context.get("model_sources", [])]
    protected = dependencies + [(k, job[k]) for k in INPUTS if job.get(k)]
    outputs = [(k, job[k]) for k in OUTPUTS]
    png_stem = os.path.splitext(job["output_png_path"])[0]
    for page in range(2, len(plan.get("sheets", [])) + 1):
        outputs.append(("page " + str(page), "{}_p{:03d}.png".format(png_stem, page)))
    check_paths(protected, outputs, [os.path.dirname(job["template_file"])])
    return {key: sha256(job[key]) for key in INPUTS if job.get(key)}
