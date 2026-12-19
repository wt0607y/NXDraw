"""Read Hole Package data from the selected projected feature's native model."""

import re

from nx_compat import editing, near, require
from nx_geom_map import face_match, prototype


def source_package(faces, feature):
    import NXOpen.Features

    packages = {}
    for face in faces:
        if not face_match(face, feature):
            continue
        model_face = prototype(face)
        occurrence = face.OwningComponent
        for candidate in model_face.GetBody().GetFeatures():
            if (isinstance(candidate, NXOpen.Features.HolePackage) and not candidate.Suppressed
                    and any(f.Tag == model_face.Tag for f in candidate.GetFaces())):
                packages[(candidate.Tag, occurrence.Tag if occurrence else 0)] = candidate, occurrence
    require(len(packages) == 1, "Hole callout requires one native Hole Package on the selected feature")
    return next(iter(packages.values()))


def package_values(package):
    import NXOpen

    part = package.OwningPart
    mm = 25.4 if part.PartUnits == NXOpen.Part.Units.Inches else 1.0
    with editing(part.Features.CreateHolePackageBuilder(package)) as b:
        kind = b.Type
        types = b.Types
        depth_limit = b.HoleDepthLimitOption
        through = depth_limit == b.HoleDepthLimitOptions.ThroughBody
        valued_depth = depth_limit == b.HoleDepthLimitOptions.Value
        result = {"through": through}
        if kind == types.ThreadedHole:
            match = re.match(r"^M\s*(\d+(?:\.\d+)?)(?:\s*[xX×]\s*(\d+(?:\.\d+)?))?", b.ThreadSize)
            require(match, "The native Hole Package does not specify a metric thread size")
            result.update(thread="M" + match.group(1) + ("×" + match.group(2) if match.group(2) else ""),
                          thread_nominal=float(match.group(1)), diameter=mm*b.TapDrillDiameter.Value)
            if b.ThreadLengthOption != b.ThreadLengthOptions.Full or not through:
                result["thread_depth"] = mm*b.ThreadDepth.Value
            if valued_depth:
                result["depth"] = mm*b.ThreadedHoleDepth.Value
        elif kind == types.GeneralHole or kind == types.ScrewClearanceHole:
            general = kind == types.GeneralHole
            form = b.GeneralHoleForm if general else b.ScrewClearanceHoleForm
            stem = "General" if general else "ScrewClearance"
            if form == b.HoleForms.Counterbored:
                result.update(counterbore_diameter=mm*getattr(b,stem+"CounterboreDiameter").Value,
                              counterbore_depth=mm*getattr(b,stem+"CounterboreDepth").Value)
                series = "Counterbore"
            elif form == b.HoleForms.Countersink:
                result.update(countersink_diameter=mm*getattr(b,stem+"CountersinkDiameter").Value,
                              countersink_angle=getattr(b,stem+"CountersinkAngle").Value)
                series = "Countersink"
            else:
                require(form == b.HoleForms.Simple, "Unsupported native Hole Package form")
                series = "Simple"
            base = stem + (series if general else "") + "Hole"
            result["diameter"] = mm*getattr(b,base+"Diameter").Value
            if valued_depth:
                result["depth"] = mm*getattr(b,base+"Depth").Value
        else:
            require(kind == types.DrillSizeHole, "Unsupported native Hole Package type")
            result["diameter"] = mm*b.DrillSizeHoleDiameter.Value
            if valued_depth:
                result["depth"] = mm*b.DrillSizeHoleDepth.Value
    require(through or valued_depth, "Hole Package depth is not a through or explicit depth extent")
    return result


def check_target(item, values, feature=None, package=None):
    if item["dim_type"] == "Thread":
        require("thread" in values, "Thread callout was assigned to a non-threaded Hole Package")
        near(values["thread_nominal"], item["nominal"], "metric thread nominal")
    else:
        near(values["diameter"], item["nominal"], "Hole Package pilot diameter")
    insert = item.get("thread_insert_length_mm")
    if insert is not None:
        require(item["dim_type"] == "Thread" and 0.0 < insert <= values.get("thread_depth", 0.0) + 1.0e-4,
                "Installed insert length needs a native thread with sufficient effective depth")
    extracted = (feature or {}).get("native_hole", {})
    for key, expected in extracted.items():
        if key == "feature_journal_id":
            require(package is not None and str(package.JournalIdentifier) == expected,
                    "Hole callout was associated with a different native Hole Package")
        elif isinstance(expected, (str, bool)):
            require(values.get(key) == expected, "Hole Package {} differs from extraction".format(key))
        else:
            require(key in values, "Extracted Hole Package field is unavailable: " + key)
            near(values[key], expected, "Hole Package {} from extraction".format(key))


def insert_text(item):
    length = item.get("thread_insert_length_mm")
    return "螺套装入长 {:g} mm".format(length) if length is not None else ""


def supplementary_text(values, thread_class=None, is_insert=False):
    """NX symbol controls for auxiliary sizes on a one-arrow hole diameter."""
    fields = []
    if is_insert and "depth" in values:
        fields.append(" <#D>{:g} /".format(values["depth"]))
    if values.get("thread"):
        designation = values["thread"] + ("-" + thread_class if thread_class else "")
        if "thread_depth" in values:
            designation += " {}<#D>{:g}".format("STI " if is_insert else "", values["thread_depth"])
        fields.append(designation)
    if "depth" in values and not is_insert:
        fields.append("<#D>{:g}".format(values["depth"]))
    elif values.get("through"):
        fields.append("通孔")
    if "counterbore_diameter" in values:
        fields.append("<#B><o>{:g} <#D>{:g}".format(values["counterbore_diameter"], values["counterbore_depth"]))
    if "countersink_diameter" in values:
        fields.append("<#C><o>{:g}×{:g}<$s>".format(values["countersink_diameter"], values["countersink_angle"]))
    return " ".join(fields)


def configure_callout(part, builder, item):
    from nx_notes import _encode, resolve_58_fonts

    settings = builder.Style.HoleCalloutSettings
    settings.SetLeaderAttachment(settings.LeaderAttachment.BelowBottomExtendedToMaximum)
    chinese, symbols, latin = resolve_58_fonts(part)
    through = _encode("通孔", latin, symbols, latin, chinese)
    for family in settings.GetListOfFeatures():
        for index, parameter in enumerate(settings.GetListOfParameters(family)):
            if parameter == settings.Parametertype.LineBreak:
                settings.SetNthParameterDisplay(family, index, False)
        settings.SetThroughHoleTextOfType(family, through)
    if item["dim_type"] == "Thread" and item.get("iso_fit_code"):
        settings.SetMetricInternalThreadTolerance(settings.Featuretype.ThreadedHole, item["iso_fit_code"])
