"""Local PDF conversion for the application's own Word drafts only."""

import io
import os
import subprocess
import tempfile
from pathlib import Path
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape
from zipfile import ZipFile

import pypdfium2

from ..diagnostic_log import logger
from .assignment_doc import W

NS = "{" + W + "}"


def _onlyoffice():
    if os.name == "nt":
        app = Path(os.environ["ProgramFiles"]) / "ONLYOFFICE/DesktopEditors/converter/x2t.exe"
        data = Path(os.environ["LOCALAPPDATA"]) / "ONLYOFFICE/DesktopEditors"
    else:
        app = Path("/opt/onlyoffice/desktopeditors/converter/x2t")
        data = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "onlyoffice/desktopeditors"
    return app, data / "data/fonts"


def _office_pdf(docx, app, fonts):
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        source, target = folder / "draft.docx", folder / "draft.pdf"
        source.write_bytes(docx)
        params = ET.Element("TaskQueueDataConvert")
        for key, value in (("m_sFileFrom", source), ("m_sFileTo", target), ("m_nFormatTo", 513),
                           ("m_sFontDir", fonts), ("m_sAllFontsPath", fonts / "AllFonts.js")):
            ET.SubElement(params, key).text = str(value)
        config = folder / "convert.xml"
        ET.ElementTree(params).write(config, encoding="utf-8")
        env = os.environ.copy()
        env.pop("LD_LIBRARY_PATH", None)
        if env.get("LD_LIBRARY_PATH_ORIG"):
            env["LD_LIBRARY_PATH"] = env["LD_LIBRARY_PATH_ORIG"]
        subprocess.run([str(app), str(config)], cwd=folder, env=env, timeout=40, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return target.read_bytes()


def _font_pair():
    if os.name == "nt":
        folder = Path(os.environ["WINDIR"]) / "Fonts"
        yield folder / "times.ttf", folder / "timesbd.ttf", "Times"
    else:
        user = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "fonts"
        for root in (user, Path.home() / ".fonts", Path("/usr/local/share/fonts"), Path("/usr/share/fonts")):
            for name, bold in (("Times_New_Roman.ttf", "Times_New_Roman_Bold.ttf"), ("times.ttf", "timesbd.ttf")):
                for regular in root.rglob(name):
                    yield regular, regular.with_name(bold), "Times"
        for regular in Path("/usr/share/fonts").rglob("LiberationSerif-Regular.ttf"):
            yield regular, regular.with_name("LiberationSerif-Bold.ttf"), "Liberation"


def _local_pdf(docx):
    """Render the subset of Word XML written by assignment_doc when no office suite is available."""
    from reportlab.lib.enums import TA_CENTER, TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Table

    for regular, bold, family in _font_pair():
        if regular.is_file() and bold.is_file():
            break
    else:
        raise FileNotFoundError("Missing serif fonts")
    font = "Assignment" + family
    if font not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(font + "Bold", str(bold)))
        pdfmetrics.registerFont(TTFont(font, str(regular)))
        pdfmetrics.registerFontFamily(font, normal=font, bold=font + "Bold")
    with ZipFile(io.BytesIO(docx)) as archive:
        body = ET.fromstring(archive.read("word/document.xml")).find(NS + "body")
    output = io.BytesIO()
    doc = SimpleDocTemplate(output, pagesize=A4, leftMargin=79, rightMargin=37,
                            topMargin=51, bottomMargin=51, initialFontName=font)

    def paragraph(node):
        props = node.find(NS + "pPr")
        spacing = props.find(NS + "spacing")
        indent = props.find(NS + "ind")
        center = props.find(NS + "jc").get(NS + "val") == "center"
        style = ParagraphStyle("Draft", fontName=font, fontSize=14,
                               leading=16.1 * int(spacing.get(NS + "line")) / 240,
                               alignment=TA_CENTER if center else TA_LEFT,
                               leftIndent=int(indent.get(NS + "left")) / 20,
                               firstLineIndent=int(indent.get(NS + "firstLine")) / 20,
                               spaceBefore=int(spacing.get(NS + "before", 0)) / 20,
                               spaceAfter=int(spacing.get(NS + "after", 0)) / 20,
                               keepWithNext=props.find(NS + "keepNext") is not None)
        parts = []
        for run in node.findall(NS + "r"):
            part = escape(run.findtext(NS + "t") or "")
            parts.append(f"<b>{part}</b>" if run.find(f"{NS}rPr/{NS}b") is not None else part)
        return Paragraph("".join(parts), style)

    story = []
    for node in body:
        if node.tag == NS + "p":
            if node.find(f"{NS}pPr/{NS}pageBreakBefore") is not None:
                story.append(PageBreak())
            story.append(paragraph(node))
        elif node.tag == NS + "tbl":
            widths = [int(col.get(NS + "w")) / 20 for col in node.find(NS + "tblGrid")]
            rows = [[paragraph(cell.find(NS + "p")) for cell in row.findall(NS + "tc")]
                    for row in node.findall(NS + "tr")]
            story.append(Table(rows, colWidths=widths, repeatRows=1, splitInRow=1, style=[
                ("GRID", (0, 0), (-1, -1), 0.5, "black"), ("VALIGN", (0, 0), (-1, -1), "TOP")]))

    def footer(canvas, document):
        canvas.setFont(font, 14)
        canvas.drawCentredString((A4[0] + doc.leftMargin - doc.rightMargin) / 2, 29, str(document.page))

    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return output.getvalue(), family == "Times"


def _has_times(result):
    for page in result:
        try:
            fonts = {obj.get_font().get_family_name() for obj in
                     page.get_objects(filter=[pypdfium2.raw.FPDF_PAGEOBJ_TEXT])}
            if fonts != {"Times New Roman"}:
                return False
        finally:
            page.close()
    return True


def convert(docx):
    try:
        app, fonts = _onlyoffice()
        if app.is_file() and (fonts / "AllFonts.js").is_file():
            pdf = _office_pdf(docx, app, fonts)
            with pypdfium2.PdfDocument(pdf) as result:
                if len(result) >= 2 and _has_times(result):
                    return pdf, len(result), True
    except (OSError, KeyError, AttributeError, subprocess.SubprocessError, pypdfium2.PdfiumError):
        logger.warning("assignment_office_conversion_failed")
    pdf, times = _local_pdf(docx)
    with pypdfium2.PdfDocument(pdf) as result:
        return pdf, len(result), times
