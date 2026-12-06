"""Engineering intent shared by plan validation and native drawing creation."""

DATUM_ATTACH = frozenset(("SURFACE_EDGE", "EXT_LINE_OFFSET", "DIM_LINE_ALIGNED"))
_LEGACY_ATTACH = {"SURFACE_OR_EDGE": "SURFACE_EDGE", "DIMENSION_LINE": "DIM_LINE_ALIGNED"}
_HOLES = frozenset(("HolePattern", "CounterborePattern", "ThreadedHolePattern"))
CYLINDRICAL_SURFACE_CONTROLS = frozenset(("Circularity", "Cylindricity", "Runout", "TotalRunout"))


def frame_attachment(item, feature, dimensions, view_type):
    """Resolve the displayed ISO attachment, including legacy surface plans."""
    mode = item.get("attach_target")
    explicit = item.get("dimension_id")
    compatible = [d for d in dimensions
                  if d.get("feat_id") == item.get("feat_id") and d.get("view_id") == item.get("view_id")
                  and not d.get("is_ted") and not d.get("is_reference")]
    if mode == "DIMENSION_LINE":
        candidates = [d for d in compatible if d.get("dim_type") in ("Diameter", "Thread", "Width", "Linear")
                      and d.get("dimension_purpose") != "LOCATION"]
    elif (item.get("symbol") in CYLINDRICAL_SURFACE_CONTROLS and feature.get("diameter_mm")
          and view_type in ("Section", "HalfSection")):
        candidates = [d for d in compatible if d.get("dim_type") == "Diameter"]
        if mode == "SURFACE_OR_EDGE" and candidates:
            mode = "EXT_LINE_OFFSET"
    else:
        candidates = []
    if explicit:
        candidates = [d for d in candidates if d.get("dim_id") == explicit]
    return mode, candidates


def datum_attach(item):
    value = item.get("attach_target")
    return _LEGACY_ATTACH.get(value, value)


def datum_geometry(feature, opposed=None):
    """Classify a real surface or the derived axis/median plane of a size feature."""
    kind = feature.get("type")
    if opposed is not None:
        n, m = feature.get("normal"), opposed.get("normal")
        if kind == opposed.get("type") == "PlanarFace" and n and m:
            dot = sum(a * b for a, b in zip(n, m))
            p, q = feature.get("centroid_mm"), opposed.get("centroid_mm")
            if dot < -.999 and p and q and abs(sum((b - a) * c for a, b, c in zip(p, q, n))) > .001:
                return "median_plane"
        return None
    if kind == "PlanarFace":
        return "surface"
    if kind == "CylindricalFace" and feature.get("diameter_mm"):
        return "axis"
    if kind in ("Slot", "Groove") and feature.get("width_mm") and len(feature.get("source_faces", [])) == 2:
        return "median_plane"
    return None


def datum_dimension_candidates(datum, dimensions, geometry):
    explicit = datum.get("dimension_id")
    source = datum["feat_id"]
    mode = datum_attach(datum)
    for dim in dimensions:
        if dim.get("view_id") != datum["view_id"] or (explicit and explicit != dim.get("dim_id")):
            continue
        if dim.get("is_reference"):
            continue
        kind, feat = dim.get("dim_type"), dim.get("feat_id")
        if mode == "EXT_LINE_OFFSET":
            if explicit and (source in (feat, dim.get("reference_feat_id")) or kind == "OverallEnvelope"):
                yield dim
        elif geometry == "axis" and feat == source and kind == "Diameter":
            yield dim
        elif geometry == "median_plane" and ((feat == source and kind in ("Width", "Linear")) or
                                               (explicit and datum.get("opposed_feat_id") and kind == "OverallEnvelope")):
            yield dim


def is_locating(dimension, feature, reference=None):
    kind = dimension.get("dim_type")
    purpose = dimension.get("dimension_purpose")
    if kind in ("CoordX", "CoordY", "PCD", "Angle") or purpose == "LOCATION":
        return True
    if kind != "Linear":
        return False
    if any(f.get("type") in _HOLES or f.get("type")=="CylindricalFace" for f in (feature, reference or {})):
        return True
    # The two opposed faces need to delimit one size. Calling a distance
    # "SIZE" cannot convert an offset between parallel seats into their width.
    if (reference and feature.get("type")==reference.get("type")=="PlanarFace" and
            any(dimension.get(k) is not None for k in ("upper_tol","lower_tol","iso_fit_code"))):
        return datum_geometry(feature,reference) != "median_plane"
    return False
