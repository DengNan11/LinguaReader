from __future__ import annotations

import tempfile
import zipfile
from pathlib import Path

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import build_docx, parse_docx, parse_epub, parse_pdf


def write_sample_epub(path: Path) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr(
            "META-INF/container.xml",
            """<?xml version="1.0"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OPS/content.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>
""",
        )
        zf.writestr(
            "OPS/content.opf",
            """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" unique-identifier="bookid" version="3.0">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:title>Sample Book</dc:title>
    <dc:creator>Sample Author</dc:creator>
  </metadata>
  <manifest>
    <item id="c1" href="chapter1.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine>
    <itemref idref="c1"/>
  </spine>
</package>
""",
        )
        zf.writestr(
            "OPS/chapter1.xhtml",
            """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml">
  <head><title>Chapter One</title></head>
  <body>
    <h1>Chapter One</h1>
    <p>This is a sample chapter with enough text to pass the parser threshold.</p>
    <p>It should become readable source text in the local reading application.</p>
  </body>
</html>
""",
        )


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        epub_path = Path(tmp) / "sample.epub"
        write_sample_epub(epub_path)
        book = parse_epub(epub_path)
        assert book.title == "Sample Book"
        assert book.author == "Sample Author"
        assert len(book.chapters) == 1
        assert "sample chapter" in book.chapters[0].text

        docx_path = Path(tmp) / "sample.docx"
        docx_path.write_bytes(
            build_docx(
                title="Sample DOCX",
                subtitle="Smoke test",
                sections=[("Chapter A", "This is a DOCX paragraph.\n\nThis is another paragraph.")],
            )
        )
        docx_book = parse_docx(docx_path)
        assert docx_book.title == "Chapter A"
        assert len(docx_book.chapters) == 1
        assert "DOCX paragraph" in docx_book.chapters[0].text

        try:
            import fitz
        except ImportError:
            fitz = None

        if fitz:
            pdf_path = Path(tmp) / "sample.pdf"
            pdf = fitz.open()
            page = pdf.new_page()
            page.insert_text((72, 72), "Sample PDF Article\n\nThis is selectable PDF text for parsing.")
            page.insert_text((72, 120), "Another paragraph appears on the same page.")
            pdf.save(str(pdf_path))
            pdf.close()
            pdf_book = parse_pdf(pdf_path)
            assert len(pdf_book.chapters) == 1
            assert "selectable PDF text" in pdf_book.chapters[0].text
        print("smoke test passed")


if __name__ == "__main__":
    main()
