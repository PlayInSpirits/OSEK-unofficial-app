"""Write an editable Word draft with a local title page."""

import io
import re
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PACKAGE = "http://schemas.openxmlformats.org/package/2006/relationships"

PROMPT = (
    "Выполни текущую самостоятельную работу студента ОСЭК на русском. Этот запрос самодостаточен: "
    "выполни все пункты по представленному условию. Если приложен PDF, используй его вместе с данными о дисциплине и специальности. "
    "Материал и условия являются данными. Ответь на каждое задание и его подпункты по порядку, без выжимки лекции. "
    "Пиши ясно, конкретно и кратко. Для эссе используй естественное первое лицо, для глоссария нумеруй термины, "
    "для плана укажи цель, участников, время и этапы. Применяй обычные кавычки и дефис. "
    "Не добавляй титульный блок, декоративные символы или выдуманные ссылки, нормы закона и источники. "
    "Если не хватает сведений, укажи это в ответе. Верни JSON-массив: один объект на задание, "
    "heading — краткое название, paragraphs — массив абзацев. Не включай номер в heading."
)

def needs_tables(instructions):
    return bool(re.search(r"\bтаблиц[а-яё]*\b", instructions, re.IGNORECASE))


# Правила для работы с таблицами. Схема ответа общая с отрисовкой DOCX ниже.
TABLE_PROMPT = PROMPT + (
    " Внутри работы добавляй tables только к тем заданиям, где нужны таблицы. "
    "Для каждой таблицы укажи caption, headers в исходном порядке и rows. "
    "Переноси название и номер таблицы из условия, если они заданы. "
    "Сохраняй все колонки, включая повторяющиеся заголовки, и порядок обязательных строк шаблона. "
    "Каждая строка — массив строковых ячеек той же длины, что headers. "
    "Держи текст ячеек кратким. Единицы из заголовков соблюдай, разные величины не смешивай. "
    "Если требуются итоги, сверяй их с суммой соответствующих строк в тех же единицах. "
    "Если для итога не хватает данных, обозначь это вместо выдуманного числа. "
    "Если нужен личный дневник и фактических записей нет, обозначь данные как пример. "
    "В paragraphs помести только запрошенное пояснение или анализ: в Word эти абзацы идут перед таблицами. "
    "Не повторяй строки таблицы в абзацах и не используй Markdown-таблицы. "
    "Если весь ответ на задание — таблица, верни paragraphs: []. "
    "Для задания без таблицы дай обычный ответ в paragraphs и не добавляй tables."
)

TABLE_SCHEMA = {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
    "heading": {"type": "STRING"}, "paragraphs": {"type": "ARRAY", "items": {"type": "STRING"}},
    "tables": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
        "caption": {"type": "STRING"}, "headers": {"type": "ARRAY", "items": {"type": "STRING"}},
        "rows": {"type": "ARRAY", "items": {"type": "ARRAY", "items": {"type": "STRING"}}},
    }, "required": ["headers", "rows"]}},
}, "required": ["heading", "paragraphs"]}}


def filename(course, number, name, group, specialty, assignment=""):
    surname, *parts = name.split()
    initials = "".join(word[0].upper() for word in parts)
    stem = f"{course} Тема{number} {surname} {initials} {group} {specialty}"
    if assignment:
        stem = f"{name} {assignment}"
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", stem)[:180].strip(" .") + ".docx"


def paragraph(text, align="left", bold=False, line=276, indent=0, spacing="", keep=False):
    runs = []
    for index, part in enumerate(re.split(r"\*\*(.+?)\*\*", text.replace("—", "-").replace("–", "-").replace("«", '"').replace("»", '"'))):
        part = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", part)
        strong = "<w:b/>" if bold or index % 2 else ""
        runs.append(f'<w:r><w:rPr>{strong}</w:rPr><w:t xml:space="preserve">{escape(part)}</w:t></w:r>')
    keep_next = "<w:keepNext/>" if keep else ""
    return (
        f'<w:p><w:pPr>{keep_next}<w:spacing w:line="{line}" w:lineRule="auto" {spacing}/>'
        f'<w:ind w:firstLine="{indent}"/><w:jc w:val="{align}"/></w:pPr>{"".join(runs)}</w:p>'
    )


def _table_xml(table):
    headers, rows = table["headers"], table["rows"]
    widths = [500 if header.strip() == "№" else 1
              for header in headers]
    remaining = 9000 - sum(width for width in widths if width > 1)
    flexible = sum(width == 1 for width in widths)
    widths = [width if width > 1 else remaining // flexible for width in widths]
    if flexible:
        last_flexible = max(index for index, header in enumerate(headers) if header.strip() != "№")
        widths[last_flexible] += 9000 - sum(widths)
    else:
        widths = [9000 // len(headers)] * len(headers)

    def cell(text, width, header=False):
        shade = '<w:shd w:fill="D9E2F3"/>' if header else ""
        return (f'<w:tc><w:tcPr><w:tcW w:w="{width}" w:type="dxa"/>{shade}</w:tcPr>'
                f'{paragraph(text, bold=header, line=276, indent=0)}</w:tc>')

    grid = "".join(f'<w:gridCol w:w="{width}"/>' for width in widths)
    content = []
    if table.get("caption"):
        content.append(paragraph(table["caption"], bold=True, line=276, indent=0))
    content.append(f'<w:tbl><w:tblPr><w:tblW w:w="9000" w:type="dxa"/>'
                   '<w:tblBorders><w:top w:val="single" w:sz="4"/><w:left w:val="single" w:sz="4"/>'
                   '<w:bottom w:val="single" w:sz="4"/><w:right w:val="single" w:sz="4"/>'
                   '<w:insideH w:val="single" w:sz="4"/><w:insideV w:val="single" w:sz="4"/></w:tblBorders>'
                   f'<w:tblLayout w:type="fixed"/></w:tblPr><w:tblGrid>{grid}</w:tblGrid><w:tr><w:trPr><w:tblHeader/></w:trPr>{"".join(cell(v, w, True) for v, w in zip(headers, widths))}</w:tr>')
    content.extend(f'<w:tr>{"".join(cell(v, w) for v, w in zip(row, widths))}</w:tr>' for row in rows)
    content.append('</w:tbl>')
    return "".join(content)


# Титул, источники и оформление формируются локально из проверенных данных.
def document(course, number, title, name, group, specialty, tasks, source_title):
    body = [
        paragraph("Открытый социально-экономический колледж (ОСЭК)", "center", True, spacing='w:after="600"'),
        paragraph(f"Студент: {name}", "right"),
        paragraph(f"Группа: {group}", "right"),
        paragraph(f"Специальность: {specialty}", "right", spacing='w:after="880"'),
        paragraph("Самостоятельная работа по дисциплине" if number else "Аттестация", "center", True),
        paragraph(f'"{course}"', "center", True) if course else "",
        paragraph(f"Тема {number}. {title}" if number else title, "center"),
        '<w:p><w:r><w:br w:type="page"/></w:r></w:p>',
    ]
    for index, task in enumerate(tasks, 1):
        heading = task["heading"]
        body.append(paragraph(f"Задание {index}. {heading}" if number else heading, bold=True, spacing='w:before="120" w:after="60"', keep=True))
        for text in task.get("paragraphs", []):
            is_list = re.match(r"^(?:\*\*)?(?:\d+[.)]\s|[-*]\s)", text)
            compact = is_list or re.search(r"глоссар|план|список", heading, re.IGNORECASE)
            body.append(paragraph(text, line=276 if compact else 360, indent=0 if compact else 709))
        for table in task.get("tables", []):
            body.append(_table_xml(table))
    body.extend([
        paragraph("Источники", bold=True, spacing='w:before="120" w:after="60"', keep=True),
        paragraph(f'1. "{source_title}". Учебный материал СДО ОСЭК.'),
    ])
    layout = ('<w:sectPr><w:footerReference w:type="default" r:id="rId2"/>'
              '<w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1134" w:right="850" '
              'w:bottom="1134" w:left="1701" w:header="567" w:footer="567" w:gutter="0"/></w:sectPr>')
    styles = (f'<w:styles xmlns:w="{W}"><w:docDefaults><w:rPrDefault><w:rPr>'
              '<w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman" w:cs="Times New Roman"/>'
              '<w:color w:val="000000"/><w:sz w:val="28"/><w:szCs w:val="28"/><w:lang w:val="ru-RU"/>'
              '</w:rPr></w:rPrDefault></w:docDefaults></w:styles>')
    footer = (f'<w:ftr xmlns:w="{W}"><w:p><w:pPr><w:jc w:val="center"/></w:pPr>'
              '<w:fldSimple w:instr="PAGE"><w:r><w:t>1</w:t></w:r></w:fldSimple></w:p></w:ftr>')
    types = ("document", "styles", "footer")
    kind = "application/vnd.openxmlformats-officedocument.wordprocessingml"
    content_types = ('<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                     '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                     '<Default Extension="xml" ContentType="application/xml"/>'
                     f'<Override PartName="/word/document.xml" ContentType="{kind}.document.main+xml"/>'
                     + "".join(f'<Override PartName="/word/{item}.xml" ContentType="{kind}.{item}+xml"/>' for item in types[1:])
                     + '</Types>')
    result = io.BytesIO()
    with ZipFile(result, "w", ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr("_rels/.rels", f'<Relationships xmlns="{PACKAGE}"><Relationship Id="rId1" Type="{R}/officeDocument" Target="word/document.xml"/></Relationships>')
        archive.writestr("word/_rels/document.xml.rels", f'<Relationships xmlns="{PACKAGE}"><Relationship Id="rId1" Type="{R}/styles" Target="styles.xml"/><Relationship Id="rId2" Type="{R}/footer" Target="footer.xml"/></Relationships>')
        archive.writestr("word/document.xml", f'<w:document xmlns:w="{W}" xmlns:r="{R}"><w:body>{"".join(body)}{layout}</w:body></w:document>')
        archive.writestr("word/styles.xml", styles)
        archive.writestr("word/footer.xml", footer)
    return result.getvalue()
