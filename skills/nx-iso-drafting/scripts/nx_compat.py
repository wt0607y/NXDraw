# -*- coding: utf-8 -*-
"""Shared NXOpen adapters. No NX license is needed to import this module."""
import math
import re
from contextlib import contextmanager

EPS = 0.0001
ITEM_ATTRIBUTE = "NXDRAW_ITEM_ID"


class VerificationError(ValueError):
    """The requested native property or association cannot be proved."""


def require(condition, message):
    if not condition:
        raise VerificationError(message)


def near(actual, expected, description, tolerance=EPS):
    require(math.isfinite(float(actual)) and abs(float(actual) - float(expected)) <= tolerance,
            "{}: NX={} expected={}".format(description, actual, expected))


def fit_parts(code):
    match = re.fullmatch(r"^([A-Za-z]+)(\d+)$", code)
    require(match, "Invalid ISO 286 fit code: {}".format(code))
    return match.group(1), int(match.group(2))


def fit_enum(tolerance_type):
    for name in ("LimitsAndFits", "LimitAndFit"):
        if hasattr(tolerance_type, name):
            return getattr(tolerance_type, name)
    raise VerificationError("This NX binding has no LimitsAndFits member")


def limits_at_measurement(dim, measured):
    nominal = float(dim["nominal"])
    lower, upper = dim.get("lower_tol"), dim.get("upper_tol")
    if lower is None or upper is None:
        require(lower is None and upper is None, "Both size deviations are required")
        near(measured, nominal, "nominal")
        return None
    lo, hi = nominal + float(lower), nominal + float(upper)
    require(lo <= hi and lo - EPS <= measured <= hi + EPS or
            lo <= hi and abs(measured - nominal) <= EPS,
            "Measured {} conflicts with nominal {} and planned limits [{}, {}]".format(measured, nominal, lo, hi))
    # A non-zero basic deviation (e.g. g6) may exclude the design nominal.
    if abs(measured - nominal) <= EPS:
        return float(lower), float(upper)
    return lo - measured, hi - measured


@contextmanager
def editing(builder):
    try:
        yield builder
    finally:
        builder.Destroy()


def native_commit(builder):
    obj = builder.Commit()
    require(obj is not None and obj.Tag, "NX Commit returned no native object")
    return obj


def tag_item(obj, item_id):
    import NXOpen
    obj.SetUserAttribute(ITEM_ATTRIBUTE, -1, item_id, NXOpen.Update.Option.Now)


def item_id(obj):
    import NXOpen
    if obj.HasUserAttribute(ITEM_ATTRIBUTE, NXOpen.NXObject.AttributeType.String, -1):
        return obj.GetStringUserAttribute(ITEM_ATTRIBUTE, -1)
    return None


def updated(label):
    import NXOpen
    session = NXOpen.Session.GetSession()
    mark = session.SetUndoMark(NXOpen.Session.MarkVisibility.Invisible, label)
    try:
        count = session.UpdateManager.DoUpdate(mark)
        require(count == 0, "NX update returned {} errors during {}".format(count, label))
    finally:
        session.DeleteUndoMark(mark, None)
