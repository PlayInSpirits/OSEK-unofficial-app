import io
import os
import re
from functools import lru_cache
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib.enums import TA_LEFT
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    PageBreak,
    PageTemplate,
    Paragraph,
)


def register_fonts():
    if os.name == "nt":
        fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        regular, bold = "arial.ttf", "arialbd.ttf"
    else:
        fonts = next(
            (path for path in (Path("/usr/share/fonts/liberation"), Path("/usr/share/fonts/truetype/liberation2"),
                               Path("/usr/share/fonts/truetype/liberation"))
             if (path / "LiberationSans-Regular.ttf").is_file()),
            Path("/usr/share/fonts/liberation"),
        )
        regular, bold = "LiberationSans-Regular.ttf", "LiberationSans-Bold.ttf"
    for name, filename in (("SummaryArial", regular), ("SummaryArialBold", bold)):
        if name not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont(name, str(fonts / filename)))
    pdfmetrics.registerFontFamily("SummaryArial", normal="SummaryArial", bold="SummaryArialBold")


@lru_cache(maxsize=4)
def summary_pdf(title, text, warning=""):
    register_fonts()
    body = ParagraphStyle("Summary", fontName="SummaryArial", fontSize=17, leading=22,
                          spaceAfter=7, alignment=TA_LEFT)
    heading = ParagraphStyle("SummaryHeading", parent=body, fontName="SummaryArialBold",
                             fontSize=20, leading=25, keepWithNext=True)
    story = [Paragraph(escape(title), heading)]
    if warning:
        story.append(Paragraph(escape(warning), body))
    needs_break = False
    has_content = False
    for line in text.splitlines():
        line = line.strip()
        if not line or re.fullmatch(r"[-*_]{3,}", line):
            continue
        if line == "[НОВАЯ СТРАНИЦА]":
            needs_break = has_content
            continue
        if needs_break:
            story.append(PageBreak())
            needs_break = False
        is_heading = bool(re.match(r"^#{1,6}\s", line))
        line = re.sub(r"^#{1,6}\s+", "", line)
        line = re.sub(r"^[-*+]\s+", "• ", line)
        chunks = re.split(r"\*\*(.+?)\*\*", line)
        markup = "".join(f"<b>{escape(part)}</b>" if i % 2 else escape(part) for i, part in enumerate(chunks))
        story.append(Paragraph(markup, heading if is_heading else body))
        has_content = True
    output = io.BytesIO()
    margin = 0.5 * cm
    document = BaseDocTemplate(output, title=title, rightMargin=margin, leftMargin=margin,
                               topMargin=margin, bottomMargin=margin)
    frame = Frame(margin, margin, document.width, document.height,
                  leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
    document.addPageTemplates(PageTemplate(id="Summary", frames=[frame]))
    document.build(story)
    return output.getvalue()


def assignment_pdf(course, number, title, name, group, specialty, tasks, source_title):
    """Render the same structured draft as the Word exporter, without an office suite."""
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER, TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.platypus import SimpleDocTemplate, Spacer, Table

    register_fonts()
    output = io.BytesIO()
    doc = SimpleDocTemplate(output, pagesize=A4, title=title, leftMargin=2.5 * cm,
                            rightMargin=1.5 * cm, topMargin=2 * cm, bottomMargin=2 * cm)
    body = ParagraphStyle("Body", fontName="SummaryArial", fontSize=12, leading=17, spaceAfter=7)
    heading = ParagraphStyle("Heading", parent=body, fontName="SummaryArialBold",
                             spaceBefore=8, keepWithNext=True)
    center = ParagraphStyle("Title", parent=body, fontName="SummaryArialBold",
                            fontSize=14, leading=20, alignment=TA_CENTER)
    right = ParagraphStyle("Student", parent=body, alignment=TA_RIGHT)
    cell = ParagraphStyle("Cell", parent=body, fontSize=9, leading=12, spaceAfter=0)

    def paragraph(text, style=body):
        return Paragraph(escape(text).replace("\n", "<br/>"), style)

    story = [paragraph("Открытый социально-экономический колледж (ОСЭК)", center),
             Spacer(1, 3 * cm), paragraph(f"Студент: {name}", right),
             paragraph(f"Группа: {group}", right), paragraph(f"Специальность: {specialty}", right),
             Spacer(1, 3 * cm), paragraph("Самостоятельная работа" if number else "Аттестация", center)]
    if course:
        story.append(paragraph(course, center))
    story.extend([paragraph(f"Тема {number}. {title}" if number else title, center), PageBreak()])
    for index, task in enumerate(tasks, 1):
        label = task["heading"]
        story.append(paragraph(f"Задание {index}. {label}" if number else label, heading))
        story.extend(paragraph(text) for text in task["paragraphs"])
        for table in task.get("tables", []):
            if table.get("caption"):
                story.append(paragraph(table["caption"], heading))
            rows = [[paragraph(value, cell) for value in row] for row in [table["headers"], *table["rows"]]]
            width = (doc.width - 12) / len(table["headers"])
            story.append(Table(rows, colWidths=[width] * len(table["headers"]), repeatRows=1,
                               splitInRow=1, spaceAfter=10, style=[
                                   ("GRID", (0, 0), (-1, -1), 0.5, colors.black),
                                   ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    story.extend([paragraph("Источники", heading), paragraph(f'1. "{source_title}". Учебный материал СДО ОСЭК.')])

    def page_number(canvas, document):
        canvas.setFont("SummaryArial", 10)
        canvas.drawCentredString(A4[0] / 2, cm, str(document.page))

    doc.build(story, onLaterPages=page_number)
    return output.getvalue()
