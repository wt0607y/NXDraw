"""Lay out editable NX general notes and check every logical line after reopen."""

import json
import math
import re
import unicodedata


_FONT = re.compile(r"<F\d+>", re.I)
_TOKENS = re.compile(
    r"⌓\s*\d+(?:\.\d+)?(?:\s*\|\s*[A-Z](?=\s*\|))*\s*\|?"
    r"|(?:ISO|GB/T)\s*\d+(?:[-:]\d+)*"
    r"|[±Ø∅⌀]?\d+(?:\.\d+)?(?:\s*(?:mm|µm|um)|°)?"
    r"|[A-Za-z]+|.",
    re.S,
)
_SYMBOLS = {"±": "<$t>", "°": "<$s>", "Ø": "<o>", "∅": "<o>", "⌀": "<o>"}
_SYMBOL_FONT_CHARS = frozenset("⌓ⒻⒺⓂⓁⓅⓇ⌖⊥∥⏥○⌭⌮⌒↗⌰∠◎⌯")
_PROFILE_DATUMS = re.compile(
    r"(⌓\s*\d+(?:\.\d+)?)\s*\|\s*([A-Z](?:-[A-Z])?(?:\s*\|\s*[A-Z](?:-[A-Z])?)*)\s*\|"
)


def _logical_lines(plan):
    def profile_reference(match):
        datums = "、".join(field.strip() for field in match.group(2).split("|"))
        return "{} 相对基准 {}".format(match.group(1), datums)

    return ["技术要求"] + [
        _PROFILE_DATUMS.sub(profile_reference, text).replace("µm", "微米").replace("μm", "微米")
        for text in plan["general_notes"]
    ]


def _plain(text):
    text = _FONT.sub("", text)
    for control, symbol in (("<$t>", "±"), ("<$s>", "°"), ("<o>", "Ø")):
        text = re.sub(re.escape(control), lambda _: symbol, text, flags=re.I)
    return text.replace("∅", "Ø").replace("⌀", "Ø")


def _encode(text, base, symbol, latin, chinese=None):
    runs = []
    current = base
    for c in text:
        font = symbol if c in _SYMBOL_FONT_CHARS else latin if ord(c) < 128 or c in "±°Ø∅⌀×" else (chinese or base)
        if font != current:
            runs.append("<F{}>".format(font))
            current = font
        runs.append(_SYMBOLS.get(c, c))
    if current != base:
        runs.append("<F{}>".format(base))
    return "".join(runs)


def _width(text):
    return sum(
        1.0 if unicodedata.east_asian_width(c) in ("W", "F") or c in _SYMBOL_FONT_CHARS else 0.38 if c.isspace() else 0.70
        for c in text
    )


def _wrap(text, budget):
    result, line, used = [], [], 0.0
    for token in _TOKENS.findall(text):
        width = _width(token)
        if used + width > budget and line:
            cut = len(line)
            # Prefer a clause boundary near the right margin, avoiding broken
            # technical terms when a comma/semicolon gives a natural break.
            for idx in range(len(line) - 1, -1, -1):
                if _width("".join(line[idx + 1 :])) > budget * 0.32:
                    break
                if line[idx] in ("，", "；", "。", "：", ",", ";"):
                    cut = idx + 1
                    break
            result.append("".join(line[:cut]))
            line = line[cut:]
            used = _width("".join(line))
        line.append(token)
        used += width
    if line or not result:
        result.append("".join(line))
    return result


def _box(note):
    import NXOpen.UF

    p, w, h = NXOpen.UF.UFSession.GetUFSession().Drf.AskAnnotationTextBox(note.Tag)
    return [float(p[0]), float(p[1] - h), float(p[0] + w), float(p[1])]


def _inside(box, zone):
    return (
        box[0] >= zone[0] - 0.05
        and box[1] >= zone[1] - 0.05
        and box[2] <= zone[2] + 0.05
        and box[3] <= zone[3] + 0.05
    )


def _template_notes(part):
    import NXOpen
    import NXOpen.Annotations
    from nx_views import update

    session = NXOpen.Session.GetSession()
    changed = False
    for note in list(part.Notes):
        lines = list(note.GetText())
        matched = lambda line: "GB/T 1804" in line or "GB/T 1184" in line
        if not any(matched(line) for line in lines):
            continue
        residual = [line for line in lines if not matched(line)]
        template_requirements = lines[0].strip().rstrip(":：") in ("技术要求", "技术条件") and all(
            any(k in line for line in lines) for k in ("GB/T 1804", "GB/T 1184")
        )
        if template_requirements or not any(
            re.search(r"[A-Za-z\u3400-\u9fff]", line.replace("技术要求", "")) for line in residual
        ):
            session.UpdateManager.AddToDeleteList(note)
        else:
            builder = part.Annotations.CreateDraftingNoteBuilder(note)
            try:
                builder.Text.TextBlock.SetText(residual)
                builder.Commit()
            finally:
                builder.Destroy()
        changed = True
    if changed:
        update(session, "Update superseded general tolerances")


def _commit(part, old, lines, font, size, zone):
    import NXOpen
    import NXOpen.Annotations

    origin = NXOpen.Point3d(zone[0] + 1.0, zone[3] - 1.0, 0.0)
    target = old if old is not None else NXOpen.Annotations.SimpleDraftingAid.Null
    b = part.Annotations.CreateDraftingNoteBuilder(target)
    try:
        b.Origin.SetInferRelativeToGeometry(False)
        b.Origin.Anchor = NXOpen.Annotations.OriginBuilder.AlignmentPosition.TopLeft
        b.Origin.Origin.SetValue(NXOpen.NXObject.Null, part.Views.WorkView, origin)
        b.Style.LetteringStyle.GeneralTextFont = font
        b.Style.LetteringStyle.HorizontalTextJustification = NXOpen.Annotations.TextJustification.Left
        b.Style.LetteringStyle.GeneralTextSize = size
        b.Style.LetteringStyle.GeneralTextAspectRatio = 1.0
        b.Text.TextBlock.SetText(lines)
        return b.Commit()
    finally:
        b.Destroy()


def resolve_58_fonts(part, profile=None):
    """Return (chinese_font_id, symbol_font_id, ascii_font_id) strictly using 58-template NX stroke fonts
    (Chinese = chinesef_fs, English/ASCII = kanji). Windows TrueType prose fonts (Microsoft YaHei / SimHei)
    are strictly forbidden to keep uniform stroke weight across dimensions, FCFs, datums, and notes."""
    import NXOpen

    fonts_cfg = (profile or {}).get("fonts") or {}
    cn_name = fonts_cfg.get("chinese_nx_font", "chinesef_fs")
    en_name = fonts_cfg.get("ascii_nx_font", "kanji")
    sym_name = fonts_cfg.get("symbol_fallback_font", "Segoe UI Symbol")

    font = part.Fonts.AddFont(cn_name, NXOpen.FontCollection.Type.Nx)
    latin = part.Fonts.AddFont(en_name, NXOpen.FontCollection.Type.Nx)
    try:
        sym = part.Fonts.AddFont(sym_name, NXOpen.FontCollection.Type.Standard)
    except NXOpen.NXException:
        sym = latin
    return font, sym, latin


def place_notes(part, plan, profile):
    import NXOpen

    _template_notes(part)
    font, sym, latin = resolve_58_fonts(part, profile)
    region = profile["sheet_a3_mm"]["general_notes_zone"]
    zone = [float(region[k]) for k in ("xmin", "ymin", "xmax", "ymax")]
    logical = _logical_lines(plan)
    note = None
    available = zone[2] - zone[0] - 2.0
    heights = tuple((profile.get("fonts") or {}).get("compact_notes_heights_mm") or (3.5, 3.0, 2.5))
    for height in heights:
        budget = available / (height * 1.10)
        for attempt in range(4):
            groups = [_wrap(s, budget) for s in logical]
            lines = [_encode(line, font, sym, latin) for group in groups for line in group]
            note = _commit(part, note, lines, font, height, zone)
            box = _box(note)
            if _inside(box, zone):
                note.SetUserAttribute("NXDRAW_NOTES", -1, "general", NXOpen.Update.Option.Now)
                note.SetUserAttribute(
                    "NXDRAW_NOTES_GROUPS", -1, json.dumps([len(g) for g in groups]), NXOpen.Update.Option.Now
                )
                note.SetUserAttribute("NXDRAW_NOTES_ZONE", -1, json.dumps(zone), NXOpen.Update.Option.Now)
                return note
            width = box[2] - box[0]
            if width <= available or not math.isfinite(width):
                break
            budget *= available / width * 0.96
    raise ValueError("General notes do not fit their reserved region: {}".format(box))


def reconcile_notes(part, plan):
    import NXOpen

    key = NXOpen.NXObject.AttributeType.String
    notes = [n for n in part.Notes if n.HasUserAttribute("NXDRAW_NOTES", key, -1)]
    if len(notes) != 1:
        raise ValueError("Missing or duplicate general notes")
    note = notes[0]
    counts = json.loads(note.GetStringUserAttribute("NXDRAW_NOTES_GROUPS", -1))
    zone = json.loads(note.GetStringUserAttribute("NXDRAW_NOTES_ZONE", -1))
    rows = list(note.GetText())
    logical = _logical_lines(plan)
    if len(counts) != len(logical) or sum(counts) != len(rows) or any(n <= 0 for n in counts):
        raise ValueError("Reopened general note line count changed")
    start = 0
    for original, count in zip(logical, counts):
        remaining = _plain(original).strip()
        for row in rows[start : start + count]:
            content = _plain(row).strip()
            if not remaining.startswith(content):
                raise ValueError(
                    "Changed technical requirement: {!r}, expected {!r}".format(content, remaining)
                )
            remaining = remaining[len(content) :].lstrip()
        if remaining:
            raise ValueError("Missing technical requirement: " + remaining)
        start += count
    box = _box(note)
    if not _inside(box, zone):
        raise ValueError("Reopened general notes outside their region: {}".format(box))
    return {"logical_lines": logical, "display_lines": rows, "bbox_mm": box, "zone_mm": zone}
