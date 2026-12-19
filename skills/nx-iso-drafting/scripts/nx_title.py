"""Bind existing 58 title cells to the master occurrence; verify after reopening."""

import os
import re
from collections import Counter
from decimal import Decimal, InvalidOperation

from job_files import same_file
from layout_and_scale import parse_scale


TITLE_KEYS = {
    "DB_PART_NAME": ("DB_PART_NAME", "零件名称", "名称"),
    "DB_PART_NO": ("DB_PART_NO", "代号", "图号"),
    "MATERIALS": ("MATERIALS", "MATERIAL", "材料", "MATERIAL_NAME", "NX_DRAW_MATERIAL"),
    "WEIGHT": ("WEIGHT", "重量", "质量"),
}
_ALIASES = {alias.upper(): key for key, aliases in TITLE_KEYS.items() for alias in aliases}
FORMULA = re.compile(r"<W(?P<source>(?:ID\d+|Ref\d+)\*[^<>@]*|!\d+|)@(?P<key>[^<>@]+)>", re.I)


def _cells(part):
    import NXOpen.UF

    uf = NXOpen.UF.UFSession.GetUFSession()
    table = 0
    while True:
        table = uf.Obj.CycleObjsInPart(part.Tag, 165, table)
        if not table:
            return
        if uf.Obj.AskTypeAndSubtype(table)[1] != 1:
            continue
        cols = [uf.Tabnot.AskNthColumn(table, j) for j in range(uf.Tabnot.AskNmColumns(table))]
        for i in range(uf.Tabnot.AskNmRows(table)):
            row = uf.Tabnot.AskNthRow(table, i)
            for j, col in enumerate(cols):
                cell = uf.Tabnot.AskCellAtRowCol(row, col)
                if cell:
                    raw = uf.Tabnot.AskCellText(cell)
                    if raw and FORMULA.search(raw):
                        yield (
                            table,
                            cell,
                            {
                                "row": i,
                                "col": j,
                                "formula": raw,
                                "value": uf.Tabnot.AskEvaluatedCellText(cell),
                            },
                        )


def title_cells(part):
    rows = [rec for _, _, rec in _cells(part)]
    if not rows:
        raise ValueError("The 58 title block contains no readable attribute formulas")
    return rows


def _shape(rows):
    def normalize(match):
        key = match.group("key")
        if key.startswith("$"):
            return match.group(0)
        source = match.group("source")
        kind = "object" if source else "part"
        return "<{}@{}>".format(kind, _ALIASES.get(key.upper(), key))

    return Counter((r["row"], r["col"], FORMULA.sub(normalize, r["formula"])) for r in rows)


def _values(master):
    values = {}
    for attr in master.GetUserAttributes():
        if attr is None:
            continue
        title = str(attr.Title)
        text = str(attr.StringValue or "").strip()
        if not text and title.upper() in _ALIASES and hasattr(master, "GetUserAttributeAsString"):
            text = str(master.GetUserAttributeAsString(title, attr.Type, -1) or "").strip()
        if text:
            values[title.upper()] = (title, text)
    return values


def _value(key, values):
    aliases = TITLE_KEYS.get(_ALIASES.get(key.upper()), (key,))
    return next((values[k.upper()] for k in aliases if k.upper() in values), None)


def _refresh(part, tables):
    import NXOpen.UF

    tabnot = NXOpen.UF.UFSession.GetUFSession().Tabnot
    for block in part.DraftingManager.TitleBlocks:
        block.DoUpdate()
    for table in tables:
        tabnot.Update(table)


def _dispose(text):
    dispose = getattr(text, "Dispose", None)
    if dispose:
        dispose()


def bind_title(part, component, template_cells, context):
    import NXOpen.UF

    master = component.Prototype
    if context.get("part_path") and not same_file(context["part_path"], master.FullPath):
        raise ValueError("The title source is not the requested master component")
    values = _values(master)
    is_asm = bool(context.get("is_assembly_drawing"))
    required_keys = ("DB_PART_NAME", "DB_PART_NO") if is_asm else tuple(TITLE_KEYS)
    missing = [key for key in required_keys if not _value(key, values)]
    if missing:
        raise ValueError("Missing master attributes for the 58 title block: " + ", ".join(missing))
    if _shape(template_cells) != _shape(title_cells(part)):
        raise ValueError("58 template title cells changed before binding")
    uf = NXOpen.UF.UFSession.GetUFSession()
    text = part.Annotations.CreateAssociativeText()
    changed = set()
    try:

        def replace(match):
            key = match.group("key")
            if not match.group("source") or key.startswith("$"):
                return match.group(0)
            source = _value(key, values)
            if not source:
                # An optional template-only attribute (e.g. the company name).
                return match.group(0)
            return text.GetObjectAttributeText(component, source[0])

        for table, cell, record in list(_cells(part)):
            new_text = FORMULA.sub(replace, record["formula"])
            if new_text != record["formula"]:
                uf.Tabnot.SetCellText(cell, new_text)
                changed.add(table)
        _refresh(part, changed)
    finally:
        _dispose(text)
    if _shape(template_cells) != _shape(title_cells(part)):
        raise ValueError("Binding changed a 58 template field or its surrounding text")


def _same_value(key, actual, expected):
    if actual == expected:
        return True
    if key == "WEIGHT":
        try:
            return Decimal(actual) == Decimal(expected)
        except InvalidOperation:
            return False
    return False


def check_title(part, baseline, context, plan):
    rows = title_cells(part)
    if _shape(rows) != _shape(baseline):
        raise ValueError("A reopened 58 title cell lost its position, formula or text")
    children = part.ComponentAssembly.RootComponent.GetChildren()
    master_path = context.get("part_path")
    is_asm = bool(context.get("is_assembly_drawing")) or plan.get("template_kind") == "A3_ASM_58"
    allowed_refs = ("MODEL", "ENTIRE PART") if is_asm else ("MODEL",)
    sources = [
        c
        for c in children
        if c.Prototype
        and c.ReferenceSet.upper() in allowed_refs
        and (not master_path or same_file(c.Prototype.FullPath, master_path))
    ]
    if len(sources) != 1:
        raise ValueError("Cannot identify a unique {} component for the title".format("/".join(allowed_refs)))
    component = sources[0]
    values = _values(component.Prototype)
    expected_scales = [
        parse_scale(s.get("sheet_scale") or plan["sheet_scale"])[2]
        for s in (plan.get("sheets") or [])
        if isinstance(s, dict)
    ] or [parse_scale(plan["sheet_scale"])[2]]
    observed = {}
    observed_scales = []
    links = []
    text = part.Annotations.CreateAssociativeText()
    try:
        for row in rows:
            raw = row["formula"]
            value = (row["value"] or "").strip()
            for match in FORMULA.finditer(raw):
                key = match.group("key")
                if key == "$SH_SHEET_SCALE_NUMERATOR":
                    val_scale = parse_scale(value)[2]
                    if all(abs(val_scale - exp) > 1.0e-6 for exp in expected_scales):
                        raise ValueError("Incorrect reopened title scale: " + value)
                    observed_scales.append(value)
                    observed["scale"] = value
                    continue
                canonical = _ALIASES.get(key.upper())
                source = _value(key, values)
                if key.startswith("$") or (canonical is None and not source):
                    continue
                if not source:
                    raise ValueError("Missing title source: " + key)
                token = match.group(0)
                # NX may canonicalize controls across sessions. Query the stored
                # reference and also accept the exact token NX makes for this
                # verified component, never a part-local generic attribute token.
                try:
                    found, obj, title = text.GetObjectAttribute(token)
                    linked = found and obj is not None and obj.Tag == component.Tag and title == source[0]
                except Exception:
                    linked = False
                if not linked:
                    linked = token.startswith("<WRef") and token == text.GetObjectAttributeText(
                        component, source[0]
                    )
                if not linked:
                    raise ValueError("Title cell has no persistent master component link: " + token)
                if canonical:
                    expected = raw[: match.start()] + source[1] + raw[match.end() :]
                    if not _same_value(canonical, value, expected):
                        raise ValueError(
                            "58 title {}: evaluated {!r}, expected {!r}".format(key, value, expected)
                        )
                    observed[canonical] = value
                links.append({"row": row["row"], "col": row["col"], "title": source[0], "control": token})
    finally:
        _dispose(text)
    if len(expected_scales) > 1 and observed_scales:
        if sorted(round(parse_scale(v)[2], 6) for v in observed_scales) != sorted(round(e, 6) for e in expected_scales):
            raise ValueError("Per-sheet title scales {} do not match planned scales".format(observed_scales))
        observed["scales"] = observed_scales
    if set(TITLE_KEYS).difference(observed) or "scale" not in observed:
        raise ValueError("A required master or sheet field is absent from the 58 title block")
    return {
        "formulas_checked": len(rows),
        "evaluated": observed,
        "master": os.path.abspath(component.Prototype.FullPath),
        "object_links": links,
    }
