"""Read authenticated files and render PDF pages without browser navigation."""

import base64
import hashlib
import io
import os
import re
import subprocess
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import pypdfium2
from PIL import Image, UnidentifiedImageError
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas
from requests import RequestException

from .client import SDOError, safe_url
from .diagnostic_log import logger
from .library import LIBRARY_HOST, public_request, public_url
from .platforms import content_cache, native


def data_url(content, mime):
    return f"data:{mime};base64," + base64.b64encode(content).decode("ascii")


class StudentFiles:
    def __init__(self, client):
        self.client = client
        self.pdf_url = ""
        self.pdf_data = b""

    def _download(self, url, limit):
        for attempt in range(2):
            try:
                with self.client._request("GET", url, stream=True) as response:
                    if urlparse(response.url).path != "/login/index.php":
                        result = bytearray()
                        policy = (getattr(self.client, "before_background_read", None)
                                  if urlparse(url).path.startswith(("/theme/", "/pluginfile.php/")) else None)
                        for part in response.iter_content(chunk_size=65536):
                            if policy:
                                policy()  # a deferred asset closes here without caching a partial image
                            if len(result) + len(part) > limit:
                                raise SDOError("Файл слишком большой для встроенного просмотра")
                            result.extend(part)
                        return bytes(result)
            except RequestException:
                raise SDOError("Загрузка файла прервалась") from None
            if attempt == 0 and self.client.username and self.client._password:
                self.client.login(self.client.username, self.client._password)
        raise SDOError("Не удалось восстановить доступ к файлу СДО")

    def image(self, url):
        url = safe_url(url)
        parsed = urlparse(url)
        fallback = re.sub(r"(/pluginfile\.php/.*/user/icon/.*/)(?:f2|f3)$", r"\g<1>f1", parsed.path)
        if fallback != parsed.path:
            try:
                return self.image(parsed._replace(path=fallback).geturl())
            except SDOError:
                pass
        if not parsed.path.startswith(("/pluginfile.php/", "/theme/")):
            raise SDOError("Адрес изображения СДО не поддерживается")
        path = urlparse(url).path
        reusable = "/user/icon/" in path or "/mod_gbooks/pages/" in path
        cached = content_cache.entry(self.client.username, "image", url) if reusable and self.client.username else None
        raw = content_cache.read(cached, 17 * 1024 * 1024) if cached else b""
        if raw.startswith(b"data:image/"):
            return raw.decode("ascii")
        raw = self._download(url, 12 * 1024 * 1024)
        try:
            with Image.open(io.BytesIO(raw)) as picture:
                if picture.width * picture.height > 24_000_000:
                    raise SDOError("Разрешение изображения превышает предел просмотра")
                mime = Image.MIME.get(picture.format)
                if mime not in {"image/png", "image/jpeg", "image/webp", "image/gif", "image/bmp"}:
                    raise SDOError("Формат изображения не поддерживается")
                picture.verify()
        except (UnidentifiedImageError, Image.DecompressionBombError, OSError):
            raise SDOError("СДО не вернула читаемое изображение") from None
        result = data_url(raw, mime)
        if cached:
            content_cache.store(cached, result.encode("ascii"))
        return result

    def _load_pdf(self, url):
        parsed = urlparse(url)
        is_public = parsed.hostname == LIBRARY_HOST
        url = (public_url(url) if is_public else safe_url(url)).split("#", 1)[0]
        parsed = urlparse(url)
        if is_public and not (parsed.path.startswith("/pluginfile.php/") and parsed.path.lower().endswith(".pdf")):
            raise SDOError("Ссылка не является презентацией библиотеки")
        if parsed.path not in {"/report/studybook/getpdf.php", "/mod/gbooks/view.php", "/mod/resource/view.php"} and not (
            parsed.path.startswith("/pluginfile.php/") and parsed.path.lower().endswith(".pdf")
        ):
            raise SDOError("Адрес PDF не поддерживается")
        if parsed.path == "/mod/gbooks/view.php" and "pdf" not in parse_qs(parsed.query):
            raise SDOError("СДО не указала PDF книги")
        account = "library" if is_public else self.client.username
        if not account:
            raise SDOError("Войдите в СДО, чтобы открыть PDF")
        cache_key = hashlib.sha256(f"{is_public}\0{account}\0{url}".encode()).hexdigest()
        if self.pdf_url == cache_key:
            return

        cache = ((Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "OSEK" / "pdf") if os.name == "nt"
                 else Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "osek-linux" / "pdf")
        try:
            content = native.run("read-pdf", cache, cache_key)
        except (OSError, subprocess.SubprocessError) as error:
            logger.warning("pdf_cache_read_failed type=%s", type(error).__name__)
            content = b""
        logger.info("pdf_cache hit=%d", bool(content))
        if not content:
            content = self._download_pdf(url, is_public)
            if not content.startswith(b"%PDF-"):
                raise SDOError("СДО вернула ответ без PDF")
            try:
                with pypdfium2.PdfDocument(content) as document:
                    if not len(document):
                        raise SDOError("PDF не содержит страниц")
            except pypdfium2.PdfiumError:
                raise SDOError("Не удалось прочитать PDF СДО") from None
            try:
                native.run("store-pdf", cache, cache_key, data=content)
                logger.info("pdf_cache_stored bytes=%d", len(content))
            except (OSError, subprocess.SubprocessError) as error:
                logger.warning("pdf_cache_write_failed type=%s", type(error).__name__)
        self.pdf_url, self.pdf_data = cache_key, content

    def _download_pdf(self, url, is_public):
        limit = 35 * 1024 * 1024
        if not is_public:
            return self._download(url, limit)
        with public_request("GET", url, stream=True) as response:
            buffer = bytearray()
            try:
                for part in response.iter_content(chunk_size=65536):
                    if len(buffer) + len(part) > limit:
                        raise SDOError("PDF библиотеки превышает предел просмотра")
                    buffer.extend(part)
            except RequestException:
                raise SDOError("Загрузка презентации прервалась") from None
        return bytes(buffer)

    def _lesson_cache_path(self, url):
        parsed = urlparse(safe_url(url))
        query = parse_qs(parsed.query)
        query.pop("forceview", None)
        key = parsed._replace(query=urlencode(sorted(query.items()), doseq=True), fragment="").geturl()
        return content_cache.entry(self.client.username, "lesson-pdf", key)

    def cached_lesson_pdf(self, url):
        if not self.client.username:
            return b""
        saved = content_cache.read(self._lesson_cache_path(url), 35 * 1024 * 1024)
        if saved.startswith(b"%PDF-"):
            try:
                with pypdfium2.PdfDocument(saved) as document:
                    if len(document):
                        logger.info("lesson_pdf_cache hit=1 pages=%d", len(document))
                        return saved
            except pypdfium2.PdfiumError:
                logger.warning("lesson_pdf_cache_invalid")
        logger.info("lesson_pdf_cache hit=0")
        return b""

    def lesson_pdf(self, url, describe):
        if urlparse(url).hostname == LIBRARY_HOST:
            return self.pdf_document(url)
        url = safe_url(url)
        parsed = urlparse(url)
        if parsed.path.lower().endswith(".pdf") or parsed.path == "/report/studybook/getpdf.php" or "pdf" in parse_qs(parsed.query):
            return self.pdf_document(url)
        if not self.client.username:
            raise SDOError("Войдите в СДО, чтобы открыть материал")
        cache = self._lesson_cache_path(url)
        saved = self.cached_lesson_pdf(url)
        if saved:
            return saved
        links, pages = [], []
        if parsed.path == "/mod/resource/view.php":
            try:
                pdf = self.pdf_document(url)
            except SDOError:
                pass
            else:
                content_cache.store(cache, pdf)
                return pdf

        def collect(block):
            if not isinstance(block, dict):
                return
            attrs = block.get("attrs", {})
            href = block.get("embeddedPdf") or attrs.get("href")
            if href and href not in links:
                source = urlparse(href)
                if (block.get("embeddedPdf") or source.path.lower().endswith(".pdf")
                        or source.path == "/report/studybook/getpdf.php" or "pdf" in parse_qs(source.query)):
                    links.append(href)
            if block["tag"] == "img" and "/mod_gbooks/pages/" in attrs.get("src", ""):
                pages.append(attrs["src"])
            for child in block.get("children", []):
                collect(child)

        for block in describe().get("blocks", []):
            collect(block)
        for link in links:
            try:
                pdf = self.pdf_document(link)
            except SDOError:
                if not pages:
                    raise
            else:
                # The topic alias avoids looking up the HTML on subsequent opens.
                content_cache.store(cache, pdf)
                return pdf
        logger.info("lesson_pdf_fallback links=%d pages=%d", len(links), len(pages))
        if not pages or len(pages) > 400:
            raise SDOError("СДО не предоставила доступный PDF или страницы этой темы")
        output = io.BytesIO()
        document = Canvas(output, pageCompression=1)
        for address in pages:
            raw = base64.b64decode(self.image(address).split(",", 1)[1])
            with Image.open(io.BytesIO(raw)) as image:
                size = tuple(dimension * 0.6 for dimension in image.size)
                document.setPageSize(size)
                document.drawImage(ImageReader(image), 0, 0, *size, preserveAspectRatio=True)
                document.showPage()
        document.save()
        pdf = output.getvalue()
        if len(pdf) > 35 * 1024 * 1024:
            raise SDOError("PDF из страниц книги превышает 35 МиБ")
        content_cache.store(cache, pdf)
        return pdf

    def pdf_document(self, url):
        self._load_pdf(url)
        return self.pdf_data

    def pdf_page(self, url, index):
        return render_pdf_page(self.pdf_document(url), index)


def render_pdf_page(pdf, index):
    if not isinstance(index, int) or isinstance(index, bool) or index < 0:
        raise SDOError("Неверный номер страницы")
    try:
        with pypdfium2.PdfDocument(pdf) as document:
            total = len(document)
            if index >= total:
                raise SDOError("Такой страницы в PDF нет")
            page = document[index]
            try:
                scale = min(2, 2400 / max(page.get_width(), page.get_height()))
                bitmap = page.render(scale=scale)
                try:
                    png = io.BytesIO()
                    bitmap.to_pil().save(png, format="PNG")
                finally:
                    bitmap.close()
            finally:
                page.close()
    except pypdfium2.PdfiumError:
        raise SDOError("Не удалось прочитать PDF СДО") from None
    return {"image": data_url(png.getvalue(), "image/png"), "total": total}
