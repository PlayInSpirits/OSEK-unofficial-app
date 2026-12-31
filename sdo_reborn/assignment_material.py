"""Scoped local extraction for Gemini assignment drafts; documents are data, not commands."""
import io
import re
from pathlib import PurePosixPath
from urllib.parse import parse_qs, unquote, urljoin, urlsplit

import pypdfium2
from bs4 import BeautifulSoup
from requests import RequestException

from .client import SDOError, safe_url
from .document_check import DocumentError, docx_body_text
from .platforms import content_cache
from .sections import NoBookPages, project_content

MAX_TEXT = 60_000
MAX_FILES = 4
MAX_BYTES = 12 * 1024 * 1024
MAX_PDF = 35 * 1024 * 1024
MAX_HTML = 2 * 1024 * 1024
MODULE = re.compile(r"/mod/(?:resource|nwresource|page|book|gbooks)/view\.php")
FILE = re.compile(r"/pluginfile\.php/\d+/(?:mod_(?:resource|nwresource|page|book|gbooks)/(?:content|intro|chapter|files?)/|resources/)")
SUFFIXES = {".pdf", ".docx", ".txt", ".htm", ".html", ".doc"}
EMPTY = "В выбранной теме нет доступного учебного текста, PDF или DOCX. Черновик не создан."
LIMIT = "Материал слишком большой: до 4 вложений, 12 МБ суммарно и 60 000 знаков текста. Выберите более короткую тему."


def school_url(value):
    url = urlsplit(safe_url(value))
    path = unquote(url.path)
    if ("\\" in path or "%" in path or any(p in (".", "..") for p in path.split("/")) or
            not (MODULE.fullmatch(path) or path == "/report/studybook/getpdf.php" or
                 FILE.match(path) and PurePosixPath(path).suffix.lower() in SUFFIXES)):
        raise SDOError("Для черновика доступен только учебный материал из текущего курса.")
    for key, values in parse_qs(url.query, keep_blank_values=True).items():
        if key == "lang" and len(values) == 1 and re.fullmatch(r"[a-z]{2}(?:_[a-z]{2})?", values[0], re.I):
            continue
        if key not in {"id", "cmid", "pid", "chapterid", "bookid", "pdf", "forceview", "forcedownload", "rev"} or len(values) != 1 or not re.fullmatch(r"[0-9]+", values[0]):
            raise SDOError("Ссылка на учебный материал содержит неподдерживаемые параметры.")
    return url._replace(fragment="").geturl()


def plain_node(node):
    if isinstance(node, str):
        return node
    if not isinstance(node, dict) or node.get("tag") in {"img", "video", "audio", "source"}:
        return ""
    tag = node.get("tag")
    body = "".join(plain_node(child) for child in node.get("children", []))
    if tag in {"td", "th"}:
        return body + "\t"
    return body + ("\n" if tag in {"br", "p", "div", "section", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"} else "")


def checked_text(text):
    text = "\n".join(line.strip() for line in text.splitlines() if line.strip())
    if not text or not any(c.isalnum() for c in text) or "\x00" in text:
        raise SDOError(EMPTY)
    if len(text) > MAX_TEXT:
        raise SDOError(LIMIT)
    return text


def assignment_instructions(soup, url):
    scope = soup.select_one("#region-main")
    if not scope:
        return ""
    intro = scope.select_one("#intro, .activity-description, [data-region=activity-description], .assignment-description, .task-description")
    if intro:
        return plain_node(project_content(intro, url)).strip()
    body = BeautifulSoup(str(scope.select_one("[role=main]") or scope), "html.parser")
    for private in body.select("form, nav, aside, footer, header, .gradingtable, .userprofile, [data-region*=submission], "
                               "[class*=submission], [class*=feedback], table.quizattemptsummary, button, input, textarea, .btn"):
        private.decompose()
    for anchor in body.select("a"):
        anchor.unwrap()
    lines = []
    active = False
    stopped = False
    block_tags = {"h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "table", "div", "section", "ul", "ol"}
    homoglyphs = str.maketrans("aceopxykmtbhACEOPXYKMTBH", "асеорхукмтвнАСЕОРХУКМТВН")
    stop_pattern = re.compile(
        r"состояние ответа|статус ответа|комментари[ий]|последнее изменение|отзыв преподавателя|"
        r"ответ на задание|попытк[аи]|submission status|grading status|feedback|предыдущий ответ", re.I)
    start_pattern = re.compile(
        r"^(?:(?:задани[ея]|упражнени[ея]|вопрос|условие|exercise|assignment|task|question)\b"
        r"|(?:заполните|напишите|составьте|выполните|выберите|опишите|переведите|решите|ответьте|прочитайте|"
        r"choose|translate|complete|write|read|fill|answer|match|select|describe)\b)", re.I)

    def push(text):
        nonlocal active, stopped
        text = text.strip()
        if stopped or not text:
            return
        normalized = text.translate(homoglyphs)
        if stop_pattern.search(text) or stop_pattern.search(normalized):
            stopped = True
            return
        if start_pattern.match(text) or start_pattern.match(normalized):
            active = True
        if active:
            lines.append(text)

    def walk(container):
        inline = []
        for child in container.children:
            if stopped:
                return
            name = getattr(child, "name", None)
            if name in block_tags:
                if inline:
                    push("".join(inline))
                    inline = []
                if name in {"h2", "h3", "h4", "p", "li", "table"}:
                    push(plain_node(project_content(child, url)))
                else:
                    walk(child)
            else:
                inline.append(plain_node(project_content(child, url)))
        if inline:
            push("".join(inline))

    walk(body)
    return "\n".join(lines)


def _parse(address, mime, raw, allow_files):
    suffix = PurePosixPath(unquote(urlsplit(address).path)).suffix.lower()
    if mime == "application/pdf" or raw.startswith(b"%PDF-") or suffix == ".pdf":
        try:
            with pypdfium2.PdfDocument(raw) as document:
                if not raw.startswith(b"%PDF-") or not len(document):
                    raise ValueError()
        except (ValueError, pypdfium2.PdfiumError):
            raise SDOError("Не удалось прочитать PDF темы.") from None
        return [raw], []
    if mime == "application/msword" or suffix == ".doc" or raw.startswith(b"\xd0\xcf\x11\xe0"):
        raise SDOError("Старый Word (.doc) не поддерживается. Нужен DOCX, PDF или текст.")
    if suffix == ".docx" or mime == "application/vnd.openxmlformats-officedocument.wordprocessingml.document" or raw.startswith(b"PK\x03\x04"):
        try:
            return [checked_text(docx_body_text(io.BytesIO(raw), 4_000_000))], []
        except DocumentError as exc:
            raise SDOError(str(exc)) from None
    if mime == "text/plain" or suffix == ".txt" and mime in {"", "application/octet-stream"}:
        try:
            try:
                text = raw.decode("utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig")
            except UnicodeDecodeError:
                text = raw.decode("cp1251")
            return [checked_text(text)], []
        except UnicodeDecodeError:
            raise SDOError("Не удалось прочитать кодировку текстового материала.") from None
    if mime not in {"text/html", "application/xhtml+xml"} and suffix not in {".htm", ".html"}:
        raise SDOError("Формат материала не поддерживается. Нужен учебный текст, DOCX или PDF.")
    soup = BeautifulSoup(raw, "html.parser")
    if FILE.match(unquote(urlsplit(address).path)):
        body = soup.body or soup
    else:
        body = soup.select_one("#region-main [role=main], main#region-main, #region-main")
        if body is None or not soup.select_one('a[href*="/login/logout.php"]'):
            raise SDOError("Не удалось открыть учебную страницу в СДО. Проверьте вход и доступ к теме.")
        body = body.select_one(".book_content, .generalbox.mod_page_content, [data-region=page-content]") or body
    for ignore in body.select("nav, header, footer, aside, form, [role=navigation], .activity-navigation, .completion-info, "
                              ".usermenu, .breadcrumb, .activity-header, .userpicture, .previousnext"):
        ignore.decompose()
    links = []
    for node in body.select("a[href], iframe[src], object[data], embed[src]"):
        href = node.get("href") or node.get("src") or node.get("data") or ""
        try:
            link = school_url(urljoin(address, href))
        except (SDOError, ValueError):
            link = None
        path = urlsplit(link).path if link else ""
        if link and (FILE.match(unquote(path)) or path == "/report/studybook/getpdf.php" or
                     path == "/mod/gbooks/view.php" and "pdf" in parse_qs(urlsplit(link).query)):
            if link not in links:
                links.append(link)
            node.decompose()
        elif node.name == "a" and node.find_parent(["p", "li", "td"]) and not node.get_text(strip=True).lower().startswith(("http", "www.", "скачать", "открыть", "download")):
            node.unwrap()
        else:
            node.decompose()
    for head in body.select("h1, h2, h3, h4, h5, h6"):
        if body.get_text(" ", strip=True) == head.get_text(" ", strip=True):
            head.decompose()
    if not allow_files and links:
        raise SDOError("Вложенный материал ссылается на другие файлы. Откройте самостоятельную тему.")
    value = plain_node(project_content(body, address)).strip()
    return ([checked_text(value)] if value else []), links


def lesson_parts(sections, url):
    url = school_url(url)
    route = urlsplit(url)
    if not sections.client.username:
        raise SDOError("Войдите в СДО, чтобы открыть учебный материал.")
    if route.path in {"/mod/gbooks/view.php", "/report/studybook/getpdf.php"} or FILE.match(route.path) and route.path.lower().endswith(".pdf"):
        try:
            pdf = sections.lesson_pdf(url)
        except NoBookPages:
            if route.path != "/mod/gbooks/view.php" or "pdf" in parse_qs(route.query):
                raise
        else:
            if len(pdf) > MAX_PDF:
                raise SDOError("PDF превышает предел 35 МБ.")
            return [pdf]

    def read(address, remaining, standalone=False):
        try:
            with sections.client._request("GET", school_url(address), stream=True) as response:
                if urlsplit(response.url).path == "/login/index.php":
                    raise SDOError("Сессия СДО истекла. Войдите снова и откройте тему.")
                final = school_url(response.url)
                mime = response.headers.get("Content-Type", "").partition(";")[0].strip().lower()
                ceiling = min(remaining, MAX_HTML) if mime in {"text/html", "application/xhtml+xml"} else remaining
                if standalone and (mime == "application/pdf" or urlsplit(final).path.lower().endswith(".pdf")):
                    ceiling = MAX_PDF
                raw = bytearray()
                for chunk in response.iter_content(64 * 1024):
                    if len(chunk) > ceiling - len(raw):
                        raise SDOError("PDF превышает предел 35 МБ." if ceiling == MAX_PDF else LIMIT)
                    raw.extend(chunk)
                return final, mime, bytes(raw)
        except RequestException:
            raise SDOError("Загрузка учебного материала прервалась. Проверьте соединение и повторите.") from None

    cacheable = sections.files and route.path == "/mod/resource/view.php"
    if cacheable and (pdf := sections.files.cached_lesson_pdf(url)):
        return [pdf]
    actual, mime, raw = read(url, MAX_BYTES, standalone=True)
    parts, links = _parse(actual, mime, raw, True)
    if len(links) > MAX_FILES:
        raise SDOError(LIMIT)
    remaining = MAX_BYTES - len(raw)
    for link in links:
        final, mime, content = read(link, remaining, standalone=not parts and len(links) == 1)
        remaining -= len(content)
        extra, _ = _parse(final, mime, content, False)
        parts.extend(extra)
    if not parts:
        raise SDOError(EMPTY)
    if sum(len(p) for p in parts if isinstance(p, str)) > MAX_TEXT:
        raise SDOError(LIMIT)
    if cacheable and len(parts) == 1 and isinstance(parts[0], bytes):
        content_cache.store(sections.files._lesson_cache_path(url), parts[0])
    return parts
