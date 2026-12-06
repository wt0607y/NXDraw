"""Export all reopened drawing sheets as a monochrome vector PDF."""
import os
import shutil
import tempfile

def export_pdf(part, path):
    sheets = list(part.DrawingSheets)
    if not sheets or os.path.lexists(path):
        raise ValueError("PDF requires nonempty sheets and a fresh destination")
    if any(ord(ch) > 127 for ch in os.path.abspath(path)):
        # Older native plot binaries accept Unicode at the NXOpen boundary but
        # silently lose the file when passing its name to the CGM converter.
        scratch = os.environ.get("UGII_TMP_DIR") or tempfile.gettempdir()
        with tempfile.TemporaryDirectory(prefix="nxdraw-pdf-", dir=scratch) as spool:
            local = os.path.join(spool, "sheets.pdf")
            if any(ord(ch) > 127 for ch in local):
                raise ValueError("NX plot converter needs an ASCII spool path")
            _plot(part, sheets, local)
            with open(local, "rb") as source, open(path, "xb") as target:
                shutil.copyfileobj(source, target)
    else:
        _plot(part, sheets, path)
    return [sheet.Name for sheet in sheets]


def _plot(part, sheets, path):
    import NXOpen
    make = (getattr(part.PlotManager, "CreatePrintPdfbuilder", None)
            or getattr(part.PlotManager, "CreatePrintPDFbuilder"))
    b = make()
    try:
        b.Filename = path
        b.Units = NXOpen.PrintPDFBuilder.UnitsOption.Metric
        b.XDimension, b.YDimension = 420.0, 297.0
        b.Colors = NXOpen.PrintPDFBuilder.Color.BlackOnWhite
        b.Scale = 1.0
        b.OutputText = NXOpen.PrintPDFBuilder.OutputTextOption.Polylines
        b.SourceBuilder.SetSheets(sheets)
        b.Commit()
    finally:
        b.Destroy()
    with open(path, "rb") as f:
        if f.read(5) != b"%PDF-":
            raise RuntimeError("NX did not export a vector PDF")
