import sys

from sdo_reborn.app import main, resource_path

if __name__ == "__main__":
    if sys.argv[1:] == ["--packaging-check"]:
        from tempfile import TemporaryDirectory

        from sdo_reborn.platforms.media import configure_media

        configure_media()

        import pypdfium2
        from webview.platforms import gtk

        from sdo_reborn.platforms import native
        from sdo_reborn.summary_pdf import summary_pdf

        assert gtk.webkit_ver[0] == 2
        assert resource_path("web/index.html").is_file()
        assert resource_path("assets/icon.png").is_file()
        with pypdfium2.PdfDocument(summary_pdf("Проверка", "Кириллица")) as document:
            assert len(document) == 1
            page = document[0]
            bitmap = page.render(scale=1)
            try:
                with bitmap.to_pil() as image:
                    assert image.width > 0 and image.height > 0
                text = page.get_textpage()
                try:
                    assert "Кириллица" in text.get_text_range()
                finally:
                    text.close()
            finally:
                bitmap.close()
                page.close()
        with TemporaryDirectory() as directory:
            assert native.run("read-pdf", directory, "a" * 64) == b""
    else:
        main()
