from __future__ import annotations

import html
import json
import os
import posixpath
import re
import shutil
import sqlite3
import sys
import time
import traceback
import uuid
import zipfile
from dataclasses import dataclass
from html.parser import HTMLParser
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, unquote, urlparse
from urllib.request import Request, urlopen
from xml.etree import ElementTree as ET


ROOT = Path(__file__).resolve().parent
WEB_DIR = ROOT / "web"
DATA_DIR = ROOT / "data"
BOOKS_DIR = DATA_DIR / "books"
DB_PATH = DATA_DIR / "app.sqlite"
PROMPTS_DIR = ROOT / "prompts"
TRANSLATION_STYLE = "fluent_reading"
DEFAULT_TARGET_LANGUAGE = "en"
DEFAULT_TARGET_LANGUAGE_NAME = "English"
LANGUAGE_CODE_PATTERN = re.compile(r"[^a-zA-Z0-9_-]+")
SPLIT_MODES = {"auto", "novel", "outline2"}
PROMPT_ID_PATTERN = re.compile(r"[^a-zA-Z0-9_-]+")
CANCELLED_TRANSLATIONS: set[str] = set()


def load_env() -> None:
    for env_path in (ROOT / ".env", ROOT / ".env.example"):
        if not env_path.exists():
            continue
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            os.environ.setdefault(key, value)


def now_ms() -> int:
    return int(time.time() * 1000)


def json_dumps(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db() -> None:
    DATA_DIR.mkdir(exist_ok=True)
    BOOKS_DIR.mkdir(parents=True, exist_ok=True)
    with connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS books (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                author TEXT,
                source_path TEXT NOT NULL,
                cover_path TEXT,
                created_at INTEGER NOT NULL,
                last_opened_chapter_id TEXT
            );

            CREATE TABLE IF NOT EXISTS chapters (
                id TEXT PRIMARY KEY,
                book_id TEXT NOT NULL REFERENCES books(id) ON DELETE CASCADE,
                chapter_index INTEGER NOT NULL,
                title TEXT NOT NULL,
                raw_text TEXT NOT NULL,
                word_count INTEGER NOT NULL,
                token_estimate INTEGER NOT NULL,
                content_hash TEXT NOT NULL,
                UNIQUE(book_id, chapter_index)
            );

            CREATE TABLE IF NOT EXISTS translations (
                id TEXT PRIMARY KEY,
                chapter_id TEXT NOT NULL REFERENCES chapters(id) ON DELETE CASCADE,
                model TEXT NOT NULL,
                base_url TEXT NOT NULL,
                target_language TEXT NOT NULL,
                style TEXT NOT NULL,
                prompt_version TEXT NOT NULL,
                content_hash TEXT NOT NULL,
                translated_text TEXT,
                status TEXT NOT NULL,
                error_message TEXT,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS translation_segments (
                id TEXT PRIMARY KEY,
                translation_id TEXT NOT NULL REFERENCES translations(id) ON DELETE CASCADE,
                segment_index INTEGER NOT NULL,
                source_text TEXT NOT NULL,
                translated_text TEXT,
                status TEXT NOT NULL,
                error_message TEXT,
                UNIQUE(translation_id, segment_index)
            );

            CREATE TABLE IF NOT EXISTS glossary_terms (
                id TEXT PRIMARY KEY,
                book_id TEXT NOT NULL REFERENCES books(id) ON DELETE CASCADE,
                source_term TEXT NOT NULL,
                target_term TEXT NOT NULL,
                note TEXT,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL,
                UNIQUE(book_id, source_term)
            );
            """
        )


def content_hash(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def collapse_spaces(text: str) -> str:
    lines = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        cleaned = re.sub(r"[ \t\f\v]+", " ", line).strip()
        if cleaned:
            lines.append(cleaned)
    return "\n\n".join(lines)


class XHTMLTextParser(HTMLParser):
    BLOCK_TAGS = {
        "address",
        "article",
        "aside",
        "blockquote",
        "br",
        "dd",
        "div",
        "dl",
        "dt",
        "figcaption",
        "figure",
        "footer",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "li",
        "main",
        "nav",
        "ol",
        "p",
        "pre",
        "section",
        "table",
        "title",
        "tr",
        "ul",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.title_candidates: list[str] = []
        self.current_title_parts: list[str] = []
        self.capture_title = False
        self.skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in {"script", "style"}:
            self.skip_depth += 1
            return
        if tag in {"h1", "h2", "title"}:
            self.capture_title = True
            self.current_title_parts = []
        if tag in self.BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in {"script", "style"} and self.skip_depth:
            self.skip_depth -= 1
            return
        if tag in {"h1", "h2", "title"}:
            title = re.sub(r"\s+", " ", " ".join(self.current_title_parts)).strip()
            if title:
                self.title_candidates.append(title)
            self.capture_title = False
            self.current_title_parts = []
        if tag in self.BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self.skip_depth:
            return
        text = html.unescape(data)
        if text.strip():
            self.parts.append(text)
            if self.capture_title:
                self.current_title_parts.append(text)

    @property
    def text(self) -> str:
        return collapse_spaces(" ".join(self.parts))

    @property
    def title(self) -> str:
        return self.title_candidates[0] if self.title_candidates else ""


@dataclass
class ParsedChapter:
    title: str
    text: str


@dataclass
class ParsedBook:
    title: str
    author: str
    chapters: list[ParsedChapter]


def decode_zip_text(zf: zipfile.ZipFile, name: str) -> str:
    raw = zf.read(name)
    match = re.search(br"<\?xml[^>]*encoding=['\"]([^'\"]+)['\"]", raw[:200])
    encoding = match.group(1).decode("ascii", "ignore") if match else "utf-8"
    try:
        return raw.decode(encoding)
    except UnicodeDecodeError:
        return raw.decode("utf-8", "replace")


def local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def find_metadata_value(root: ET.Element, wanted: str) -> str:
    for elem in root.iter():
        if local_name(elem.tag).lower() == wanted.lower() and elem.text:
            return re.sub(r"\s+", " ", elem.text).strip()
    return ""


def parse_epub(path: Path) -> ParsedBook:
    with zipfile.ZipFile(path) as zf:
        container_xml = decode_zip_text(zf, "META-INF/container.xml")
        container = ET.fromstring(container_xml)
        rootfile = None
        for elem in container.iter():
            if local_name(elem.tag) == "rootfile":
                rootfile = elem.attrib.get("full-path")
                break
        if not rootfile:
            raise ValueError("EPUB container does not declare an OPF rootfile.")

        opf_xml = decode_zip_text(zf, rootfile)
        opf = ET.fromstring(opf_xml)
        opf_dir = posixpath.dirname(rootfile)
        title = find_metadata_value(opf, "title") or path.stem
        author = find_metadata_value(opf, "creator")

        manifest: dict[str, dict[str, str]] = {}
        spine_ids: list[str] = []
        for elem in opf.iter():
            name = local_name(elem.tag)
            if name == "item" and "id" in elem.attrib:
                manifest[elem.attrib["id"]] = elem.attrib
            elif name == "itemref":
                idref = elem.attrib.get("idref")
                if idref:
                    spine_ids.append(idref)

        chapters: list[ParsedChapter] = []
        for idref in spine_ids:
            item = manifest.get(idref)
            if not item:
                continue
            href = item.get("href", "")
            media_type = item.get("media-type", "")
            if not href or "html" not in media_type:
                continue
            name = posixpath.normpath(posixpath.join(opf_dir, href))
            if name not in zf.namelist():
                continue
            parser = XHTMLTextParser()
            parser.feed(decode_zip_text(zf, name))
            text = parser.text
            if len(text) < 80:
                continue
            chapter_title = parser.title or f"Chapter {len(chapters) + 1}"
            chapters.append(ParsedChapter(title=chapter_title, text=text))

        if not chapters:
            raise ValueError("No readable XHTML chapters were found in the EPUB spine.")

        return ParsedBook(title=title, author=author, chapters=chapters)


def docx_text_from_paragraph(paragraph: ET.Element) -> str:
    parts: list[str] = []
    for elem in paragraph.iter():
        name = local_name(elem.tag)
        if name == "t" and elem.text:
            parts.append(elem.text)
        elif name == "tab":
            parts.append("\t")
        elif name in {"br", "cr"}:
            parts.append("\n")
    return re.sub(r"[ \t]+", " ", "".join(parts)).strip()


def docx_paragraph_style(paragraph: ET.Element) -> str:
    for elem in paragraph.iter():
        if local_name(elem.tag) == "pStyle":
            return elem.attrib.get("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}val", "") or elem.attrib.get("val", "")
    return ""


def docx_heading_level(paragraph: ET.Element) -> int | None:
    for elem in paragraph.iter():
        if local_name(elem.tag) == "outlineLvl":
            raw_value = elem.attrib.get("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}val", "") or elem.attrib.get("val", "")
            if raw_value.isdigit():
                return int(raw_value) + 1

    style = docx_paragraph_style(paragraph).lower().replace(" ", "")
    match = re.fullmatch(r"heading(\d+)", style)
    if match:
        return int(match.group(1))
    if style == "title":
        return 1
    if style == "subtitle":
        return 2
    return None


def parse_docx(path: Path, split_mode: str = "auto") -> ParsedBook:
    with zipfile.ZipFile(path) as zf:
        if "word/document.xml" not in zf.namelist():
            raise ValueError("DOCX file does not contain word/document.xml.")

        title = path.stem
        author = ""
        if "docProps/core.xml" in zf.namelist():
            core = ET.fromstring(decode_zip_text(zf, "docProps/core.xml"))
            title = find_metadata_value(core, "title") or title
            author = find_metadata_value(core, "creator")

        document = ET.fromstring(decode_zip_text(zf, "word/document.xml"))
        chapters: list[ParsedChapter] = []
        current_title = ""
        current_paragraphs: list[str] = []

        def flush_chapter() -> None:
            nonlocal current_title, current_paragraphs
            text = collapse_spaces("\n\n".join(current_paragraphs))
            if text:
                chapters.append(
                    ParsedChapter(
                        title=current_title or f"Chapter {len(chapters) + 1}",
                        text=text,
                    )
                )
            current_paragraphs = []

        paragraph_items: list[tuple[str, str, int | None]] = []
        for paragraph in document.iter():
            if local_name(paragraph.tag) != "p":
                continue
            text = docx_text_from_paragraph(paragraph)
            if not text:
                continue
            style = docx_paragraph_style(paragraph).lower().replace(" ", "")
            level = docx_heading_level(paragraph)
            paragraph_items.append((text, style, level))

        outline_levels = sorted(
            {
                level
                for _text, style, level in paragraph_items
                if level is not None and style not in {"title", "subtitle"}
            }
        )
        allowed_outline_levels = set(outline_levels[:2])
        top_outline_level = outline_levels[0] if outline_levels else None
        second_outline_level = outline_levels[1] if len(outline_levels) > 1 else None
        current_parent_title = ""

        for text, style, level in paragraph_items:
            if split_mode == "outline2":
                is_heading = level in allowed_outline_levels and style not in {"title", "subtitle"}
            else:
                is_heading = level is not None or style in {"title", "subtitle"}
            if is_heading:
                flush_chapter()
                if split_mode == "outline2" and level == top_outline_level:
                    current_parent_title = text
                    current_title = text
                elif split_mode == "outline2" and level == second_outline_level and current_parent_title:
                    current_title = f"{current_parent_title} / {text}"
                else:
                    current_title = text
            elif split_mode == "outline2" and level and level > 2:
                if not current_title:
                    current_title = "Document"
                current_paragraphs.append(text)
            else:
                if not current_title:
                    current_title = "Document"
                current_paragraphs.append(text)

        flush_chapter()

        if not chapters:
            raise ValueError("No readable paragraphs were found in the DOCX file.")

        if title == path.stem and chapters:
            title = chapters[0].title if chapters[0].title != "Document" else path.stem

        return ParsedBook(title=title, author=author, chapters=chapters)


def parse_pdf(path: Path, split_mode: str = "auto", pages_per_chapter: int = 5) -> ParsedBook:
    try:
        import fitz
    except ImportError as exc:
        raise RuntimeError(
            "PDF support requires PyMuPDF. Run this app inside the lingua-reader conda environment."
        ) from exc

    doc = fitz.open(str(path))
    try:
        metadata = doc.metadata or {}
        title = (metadata.get("title") or "").strip() or path.stem
        author = (metadata.get("author") or "").strip()
        page_texts: list[str] = []
        for page in doc:
            text = collapse_spaces(page.get_text("text"))
            page_texts.append(text)

        if sum(len(text) for text in page_texts) < 80:
            raise ValueError("No selectable text was found in this PDF. Scanned PDFs need OCR and are not supported yet.")

        chapters: list[ParsedChapter] = []
        toc = doc.get_toc(simple=True)
        if toc:
            toc_items = [(level, item_title.strip(), page_number) for level, item_title, page_number in toc if item_title.strip()]
            if split_mode == "outline2":
                toc_levels = sorted({item[0] for item in toc_items})
                allowed_toc_levels = set(toc_levels[:2])
                toc_items = [item for item in toc_items if item[0] in allowed_toc_levels]
            for index, (_level, item_title, page_number) in enumerate(toc_items):
                start = max(0, page_number - 1)
                next_page = toc_items[index + 1][2] - 1 if index + 1 < len(toc_items) else len(page_texts)
                end = max(start + 1, min(next_page, len(page_texts)))
                text = collapse_spaces("\n\n".join(page_texts[start:end]))
                if text:
                    chapters.append(ParsedChapter(title=item_title, text=text))

        if not chapters:
            for start in range(0, len(page_texts), pages_per_chapter):
                end = min(start + pages_per_chapter, len(page_texts))
                text = collapse_spaces("\n\n".join(page_texts[start:end]))
                if text:
                    title_text = f"Pages {start + 1}-{end}"
                    chapters.append(ParsedChapter(title=title_text, text=text))

        if not chapters:
            raise ValueError("No readable text chapters were found in the PDF.")

        return ParsedBook(title=title, author=author, chapters=chapters)
    finally:
        doc.close()


def parse_source_file(path: Path, split_mode: str) -> ParsedBook:
    suffix = path.suffix.lower()
    if suffix == ".epub":
        return parse_epub(path)
    if suffix == ".docx":
        docx_mode = "outline2" if split_mode == "outline2" else "novel"
        return parse_docx(path, split_mode=docx_mode)
    if suffix == ".pdf":
        pdf_mode = "outline2" if split_mode == "outline2" else "novel"
        return parse_pdf(path, split_mode=pdf_mode)
    raise ValueError("Unsupported file type.")


def ensure_under(path: Path, parent: Path) -> Path:
    resolved = path.resolve()
    parent_resolved = parent.resolve()
    if not str(resolved).startswith(str(parent_resolved)):
        raise ValueError("Refusing to operate outside the app data directory.")
    return resolved


def estimate_tokens(text: str) -> int:
    words = max(1, len(re.findall(r"\S+", text)))
    return int(words * 1.35)


def target_language() -> str:
    return os.environ.get("TARGET_LANGUAGE", DEFAULT_TARGET_LANGUAGE).strip() or DEFAULT_TARGET_LANGUAGE


def target_language_name() -> str:
    value = os.environ.get("TARGET_LANGUAGE_NAME", DEFAULT_TARGET_LANGUAGE_NAME).strip()
    return value or DEFAULT_TARGET_LANGUAGE_NAME


def clean_language_code(value: str) -> str:
    cleaned = LANGUAGE_CODE_PATTERN.sub("-", value.strip()).strip("-").lower()
    return cleaned or DEFAULT_TARGET_LANGUAGE


def request_target(query: dict[str, list[str]]) -> tuple[str, str]:
    language = query.get("target_language", [target_language()])[0]
    name = query.get("target_language_name", [target_language_name()])[0]
    language = clean_language_code(language)
    name = name.strip() or language
    return language, name


def clean_prompt_id(value: str) -> str:
    cleaned = PROMPT_ID_PATTERN.sub("-", value.strip()).strip("-").lower()
    return cleaned or "novel"


def prompt_profile_ids() -> list[str]:
    if not PROMPTS_DIR.exists():
        return ["novel"]
    ids = []
    for path in sorted(PROMPTS_DIR.glob("*.json")):
        ids.append(clean_prompt_id(path.stem))
    return ids or ["novel"]


def request_prompt_id(query: dict[str, list[str]]) -> str:
    prompt_id = clean_prompt_id(query.get("prompt_id", ["novel"])[0])
    return prompt_id if prompt_id in set(prompt_profile_ids()) else "novel"


def translation_style(prompt_id: str) -> str:
    return f"{TRANSLATION_STYLE}_{clean_prompt_id(prompt_id)}"


def load_prompt_profile(prompt_id: str) -> dict[str, Any]:
    prompt_id = clean_prompt_id(prompt_id)
    path = PROMPTS_DIR / f"{prompt_id}.json"
    if not path.exists():
        path = PROMPTS_DIR / "novel.json"
    profile = json.loads(path.read_text(encoding="utf-8"))
    profile.setdefault("id", prompt_id)
    profile.setdefault("label", prompt_id)
    profile.setdefault("temperature", 0.3)
    if "system_prompt" not in profile or "user_prompt_template" not in profile:
        raise ValueError(f"Prompt profile {path.name} is missing required fields.")
    return profile


def glossary_text(conn: sqlite3.Connection, book_id: str) -> str:
    rows = conn.execute(
        """
        SELECT source_term, target_term, note
        FROM glossary_terms
        WHERE book_id = ?
        ORDER BY source_term ASC
        """,
        (book_id,),
    ).fetchall()
    if not rows:
        return ""
    lines = ["Use this glossary consistently:"]
    for row in rows:
        note = f" ({row['note']})" if row["note"] else ""
        lines.append(f"- {row['source_term']} => {row['target_term']}{note}")
    return "\n".join(lines)


def split_for_translation(text: str, max_chars: int = 5000) -> list[str]:
    paragraphs = [p.strip() for p in re.split(r"\n{2,}", text) if p.strip()]
    chunks: list[str] = []
    current: list[str] = []
    current_len = 0
    for paragraph in paragraphs:
        extra = len(paragraph) + 2
        if current and current_len + extra > max_chars:
            chunks.append("\n\n".join(current))
            current = []
            current_len = 0
        if len(paragraph) > max_chars:
            sentences = re.split(r"(?<=[.!?。！？])\s+", paragraph)
            for sentence in sentences:
                if current and current_len + len(sentence) + 1 > max_chars:
                    chunks.append("\n\n".join(current))
                    current = []
                    current_len = 0
                current.append(sentence)
                current_len += len(sentence) + 1
        else:
            current.append(paragraph)
            current_len += extra
    if current:
        chunks.append("\n\n".join(current))
    return chunks or [text]


def split_paragraphs_for_translation(text: str, max_chars: int = 2800) -> list[str]:
    paragraphs = [p.strip() for p in re.split(r"\n{2,}", text) if p.strip()]
    chunks: list[str] = []
    for paragraph in paragraphs:
        if len(paragraph) <= max_chars:
            chunks.append(paragraph)
            continue

        current: list[str] = []
        current_len = 0
        sentences = re.split(r"(?<=[.!?。！？])\s+", paragraph)
        for sentence in sentences:
            sentence = sentence.strip()
            if not sentence:
                continue
            if current and current_len + len(sentence) + 1 > max_chars:
                chunks.append(" ".join(current))
                current = []
                current_len = 0
            current.append(sentence)
            current_len += len(sentence) + 1
        if current:
            chunks.append(" ".join(current))
    return chunks or [text]


def split_paragraph_groups_for_translation(
    text: str,
    paragraphs_per_chunk: int = 5,
    max_chars: int = 6000,
) -> list[str]:
    paragraphs = [p.strip() for p in re.split(r"\n{2,}", text) if p.strip()]
    chunks: list[str] = []
    current: list[str] = []
    current_len = 0

    def flush_current() -> None:
        nonlocal current, current_len
        if current:
            chunks.append("\n\n".join(current))
            current = []
            current_len = 0

    for paragraph in paragraphs:
        if len(paragraph) > max_chars:
            flush_current()
            chunks.extend(split_paragraphs_for_translation(paragraph, max_chars=max_chars))
            continue

        would_exceed_count = len(current) >= paragraphs_per_chunk
        would_exceed_size = current and current_len + len(paragraph) + 2 > max_chars
        if would_exceed_count or would_exceed_size:
            flush_current()

        current.append(paragraph)
        current_len += len(paragraph) + 2

    flush_current()
    return chunks or [text]


def translate_segment(
    source_text: str,
    chapter_title: str,
    target_name: str,
    prompt_id: str,
    glossary: str = "",
) -> str:
    api_key = os.environ.get("MIMO_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("MIMO_API_KEY is missing. Copy .env.example to .env and fill it in.")

    base_url = os.environ.get("MIMO_BASE_URL", "https://token-plan-cn.xiaomimimo.com/v1").rstrip("/")
    model = os.environ.get("MIMO_MODEL", "mimo-v2.5-pro")
    endpoint = f"{base_url}/chat/completions"
    profile = load_prompt_profile(prompt_id)

    system_prompt = profile["system_prompt"].format(
        target_language=target_name,
    )
    if glossary:
        system_prompt = f"{system_prompt}\n\n{glossary}"
    user_prompt = profile["user_prompt_template"].format(
        target_language=target_name,
        chapter_title=chapter_title,
        source_text=source_text,
    )
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": float(profile.get("temperature", 0.3)),
    }
    request = Request(
        endpoint,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=120) as response:
            data = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        raise RuntimeError(f"Model API returned HTTP {exc.code}: {detail}") from exc
    except URLError as exc:
        raise RuntimeError(f"Could not reach model API: {exc.reason}") from exc

    try:
        return data["choices"][0]["message"]["content"].strip()
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError(f"Unexpected model API response: {data}") from exc


def xml_text(text: str) -> str:
    return html.escape(text, quote=False)


def word_paragraph(text: str, style: str | None = None) -> str:
    style_xml = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
    runs = []
    lines = text.split("\n")
    for index, line in enumerate(lines):
        if index:
            runs.append("<w:r><w:br/></w:r>")
        runs.append(f'<w:r><w:t xml:space="preserve">{xml_text(line)}</w:t></w:r>')
    return f"<w:p>{style_xml}{''.join(runs)}</w:p>"


def word_styles_xml() -> str:
    return """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:style w:type="paragraph" w:default="1" w:styleId="Normal">
    <w:name w:val="Normal"/>
    <w:qFormat/>
    <w:pPr><w:spacing w:after="160" w:line="276" w:lineRule="auto"/></w:pPr>
    <w:rPr><w:rFonts w:ascii="Aptos" w:hAnsi="Aptos" w:eastAsia="Microsoft YaHei"/><w:sz w:val="22"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Title">
    <w:name w:val="Title"/>
    <w:basedOn w:val="Normal"/>
    <w:qFormat/>
    <w:pPr><w:spacing w:after="200"/></w:pPr>
    <w:rPr><w:b/><w:rFonts w:ascii="Aptos Display" w:hAnsi="Aptos Display" w:eastAsia="Microsoft YaHei"/><w:sz w:val="38"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Subtitle">
    <w:name w:val="Subtitle"/>
    <w:basedOn w:val="Normal"/>
    <w:qFormat/>
    <w:pPr><w:spacing w:after="360"/></w:pPr>
    <w:rPr><w:color w:val="666666"/><w:sz w:val="22"/></w:rPr>
  </w:style>
  <w:style w:type="paragraph" w:styleId="Heading1">
    <w:name w:val="heading 1"/>
    <w:basedOn w:val="Normal"/>
    <w:qFormat/>
    <w:pPr><w:keepNext/><w:spacing w:before="360" w:after="180"/></w:pPr>
    <w:rPr><w:b/><w:color w:val="174F49"/><w:sz w:val="28"/></w:rPr>
  </w:style>
</w:styles>
"""


def build_docx(title: str, subtitle: str, sections: list[tuple[str, str]]) -> bytes:
    paragraphs = [word_paragraph(title, "Title"), word_paragraph(subtitle, "Subtitle")]
    for heading, body in sections:
        paragraphs.append(word_paragraph(heading, "Heading1"))
        for paragraph in re.split(r"\n{2,}", body):
            paragraph = paragraph.strip()
            if paragraph:
                paragraphs.append(word_paragraph(paragraph))

    document_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:body>
    {''.join(paragraphs)}
    <w:sectPr>
      <w:pgSz w:w="12240" w:h="15840"/>
      <w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="720" w:footer="720" w:gutter="0"/>
    </w:sectPr>
  </w:body>
</w:document>
"""
    content_types = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
</Types>
"""
    root_rels = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>
"""
    doc_rels = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>
"""
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("word/document.xml", document_xml)
        zf.writestr("word/styles.xml", word_styles_xml())
        zf.writestr("word/_rels/document.xml.rels", doc_rels)
    return buffer.getvalue()


class Handler(SimpleHTTPRequestHandler):
    server_version = "EPUBFlowReader/0.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stdout.write("[%s] %s\n" % (self.log_date_time_string(), fmt % args))

    def send_json(self, value: Any, status: int = 200) -> None:
        body = json_dumps(value)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_error_json(self, message: str, status: int = 400) -> None:
        self.send_json({"error": message}, status)

    def send_download(self, filename: str, text: str) -> None:
        body = text.encode("utf-8")
        safe_filename = re.sub(r"[^a-zA-Z0-9_.-]+", "-", filename).strip("-") or "translation.md"
        self.send_response(200)
        self.send_header("Content-Type", "text/markdown; charset=utf-8")
        self.send_header("Content-Disposition", f'attachment; filename="{safe_filename}"')
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_docx_download(self, filename: str, body: bytes) -> None:
        safe_filename = re.sub(r"[^a-zA-Z0-9_.-]+", "-", filename).strip("-") or "translation.docx"
        self.send_response(200)
        self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        self.send_header("Content-Disposition", f'attachment; filename="{safe_filename}"')
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def start_sse(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()

    def send_sse(self, event: str, data: Any) -> None:
        payload = json.dumps(data, ensure_ascii=False)
        self.wfile.write(f"event: {event}\n".encode("utf-8"))
        self.wfile.write(f"data: {payload}\n\n".encode("utf-8"))
        self.wfile.flush()

    def read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def do_GET(self) -> None:
        try:
            parsed = urlparse(self.path)
            path = parsed.path
            if path == "/":
                self.serve_file(WEB_DIR / "index.html", "text/html; charset=utf-8")
            elif path.startswith("/web/"):
                self.serve_static(path)
            elif path == "/api/books":
                self.list_books()
            elif path == "/api/prompts":
                self.list_prompts()
            else:
                match = re.fullmatch(r"/api/prompts/([^/]+)", path)
                if match:
                    self.get_prompt(match.group(1))
                    return
                match = re.fullmatch(r"/api/books/([^/]+)/chapters", path)
                if match:
                    query = parse_qs(parsed.query)
                    language, _ = request_target(query)
                    prompt_id = request_prompt_id(query)
                    self.list_chapters(match.group(1), language, prompt_id)
                    return
                match = re.fullmatch(r"/api/books/([^/]+)/download", path)
                if match:
                    query = parse_qs(parsed.query)
                    language, language_name = request_target(query)
                    prompt_id = request_prompt_id(query)
                    self.download_book(match.group(1), language, language_name, prompt_id)
                    return
                match = re.fullmatch(r"/api/books/([^/]+)/glossary", path)
                if match:
                    self.get_glossary(match.group(1))
                    return
                match = re.fullmatch(r"/api/chapters/([^/]+)/translate-stream", path)
                if match:
                    query = parse_qs(parsed.query)
                    force = query.get("force", ["0"])[0] == "1"
                    language, language_name = request_target(query)
                    prompt_id = request_prompt_id(query)
                    self.translate_chapter_stream(match.group(1), force, language, language_name, prompt_id)
                    return
                match = re.fullmatch(r"/api/chapters/([^/]+)/download", path)
                if match:
                    query = parse_qs(parsed.query)
                    language, language_name = request_target(query)
                    prompt_id = request_prompt_id(query)
                    self.download_chapter(match.group(1), language, language_name, prompt_id)
                    return
                match = re.fullmatch(r"/api/chapters/([^/]+)", path)
                if match:
                    query = parse_qs(parsed.query)
                    language, _ = request_target(query)
                    prompt_id = request_prompt_id(query)
                    self.get_chapter(match.group(1), language, prompt_id)
                    return
                self.send_error_json("Not found", HTTPStatus.NOT_FOUND)
                return
        except Exception as exc:
            traceback.print_exc()
            self.send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_POST(self) -> None:
        try:
            parsed = urlparse(self.path)
            path = parsed.path
            if path == "/api/books/import":
                self.import_book()
            elif path == "/api/prompts":
                self.create_prompt()
            else:
                match = re.fullmatch(r"/api/books/([^/]+)/reparse", path)
                if match:
                    self.reparse_book(match.group(1))
                    return
                match = re.fullmatch(r"/api/translations/([^/]+)/cancel", path)
                if match:
                    self.cancel_translation(match.group(1))
                    return
                match = re.fullmatch(r"/api/chapters/([^/]+)/translate", path)
                if match:
                    query = parse_qs(parsed.query)
                    force = query.get("force", ["0"])[0] == "1"
                    language, language_name = request_target(query)
                    prompt_id = request_prompt_id(query)
                    self.translate_chapter(match.group(1), force=force, language=language, language_name=language_name, prompt_id=prompt_id)
                    return
                self.send_error_json("Not found", HTTPStatus.NOT_FOUND)
                return
        except Exception as exc:
            traceback.print_exc()
            self.send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_DELETE(self) -> None:
        try:
            parsed = urlparse(self.path)
            path = parsed.path
            match = re.fullmatch(r"/api/books/([^/]+)", path)
            if match:
                self.delete_book(match.group(1))
                return
            self.send_error_json("Not found", HTTPStatus.NOT_FOUND)
        except Exception as exc:
            traceback.print_exc()
            self.send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_PUT(self) -> None:
        try:
            parsed = urlparse(self.path)
            path = parsed.path
            match = re.fullmatch(r"/api/prompts/([^/]+)", path)
            if match:
                self.save_prompt(match.group(1))
                return
            match = re.fullmatch(r"/api/books/([^/]+)/glossary", path)
            if match:
                self.save_glossary(match.group(1))
                return
            self.send_error_json("Not found", HTTPStatus.NOT_FOUND)
        except Exception as exc:
            traceback.print_exc()
            self.send_error_json(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)

    def serve_file(self, path: Path, content_type: str) -> None:
        if not path.exists():
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        body = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def serve_static(self, path: str) -> None:
        requested = (WEB_DIR / path[len("/web/") :]).resolve()
        if not str(requested).startswith(str(WEB_DIR.resolve())):
            self.send_error(HTTPStatus.FORBIDDEN)
            return
        suffix = requested.suffix.lower()
        content_type = {
            ".css": "text/css; charset=utf-8",
            ".js": "text/javascript; charset=utf-8",
            ".html": "text/html; charset=utf-8",
        }.get(suffix, "application/octet-stream")
        self.serve_file(requested, content_type)

    def list_books(self) -> None:
        with connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    b.*,
                    COUNT(DISTINCT c.id) AS chapter_count,
                    COALESCE(SUM(c.word_count), 0) AS total_words,
                    COUNT(DISTINCT CASE WHEN t.status = 'done' THEN t.id END) AS done_translation_count
                FROM books b
                LEFT JOIN chapters c ON c.book_id = b.id
                LEFT JOIN translations t ON t.chapter_id = c.id
                GROUP BY b.id
                ORDER BY b.created_at DESC
                """
            ).fetchall()
        books = []
        for row in rows:
            book = dict(row)
            source_path = Path(book["source_path"])
            book["file_type"] = source_path.suffix.lower().lstrip(".")
            book["source_size"] = source_path.stat().st_size if source_path.exists() else 0
            books.append(book)
        self.send_json({"books": books})

    def list_prompts(self) -> None:
        prompts = []
        for prompt_id in prompt_profile_ids():
            profile = load_prompt_profile(prompt_id)
            prompts.append(
                {
                    "id": profile.get("id", prompt_id),
                    "label": profile.get("label", prompt_id),
                    "description": profile.get("description", ""),
                }
            )
        self.send_json({"prompts": prompts})

    def get_prompt(self, prompt_id: str) -> None:
        prompt_id = clean_prompt_id(prompt_id)
        if prompt_id not in set(prompt_profile_ids()):
            self.send_error_json("Prompt not found", HTTPStatus.NOT_FOUND)
            return
        self.send_json({"prompt": load_prompt_profile(prompt_id)})

    def normalize_prompt_payload(self, data: dict[str, Any], fallback_id: str = "") -> dict[str, Any]:
        prompt_id = clean_prompt_id(str(data.get("id") or fallback_id))
        if not prompt_id:
            raise ValueError("Prompt id is required.")
        label = str(data.get("label") or prompt_id).strip()
        description = str(data.get("description") or "").strip()
        system_prompt = str(data.get("system_prompt") or "").strip()
        user_prompt_template = str(data.get("user_prompt_template") or "").strip()
        if not system_prompt or not user_prompt_template:
            raise ValueError("System prompt and user prompt template are required.")
        try:
            temperature = float(data.get("temperature", 0.3))
        except (TypeError, ValueError):
            temperature = 0.3
        temperature = max(0.0, min(2.0, temperature))
        return {
            "id": prompt_id,
            "label": label,
            "description": description,
            "temperature": temperature,
            "system_prompt": system_prompt,
            "user_prompt_template": user_prompt_template,
        }

    def write_prompt_profile(self, prompt: dict[str, Any]) -> None:
        PROMPTS_DIR.mkdir(exist_ok=True)
        prompt_id = clean_prompt_id(prompt["id"])
        path = ensure_under(PROMPTS_DIR / f"{prompt_id}.json", PROMPTS_DIR)
        path.write_text(json.dumps(prompt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def create_prompt(self) -> None:
        prompt = self.normalize_prompt_payload(self.read_json())
        path = PROMPTS_DIR / f"{prompt['id']}.json"
        if path.exists():
            self.send_error_json("Prompt already exists.", HTTPStatus.CONFLICT)
            return
        self.write_prompt_profile(prompt)
        self.send_json({"saved": True, "prompt": prompt})

    def save_prompt(self, prompt_id: str) -> None:
        prompt = self.normalize_prompt_payload(self.read_json(), fallback_id=prompt_id)
        prompt["id"] = clean_prompt_id(prompt_id)
        self.write_prompt_profile(prompt)
        self.send_json({"saved": True, "prompt": prompt})

    def get_glossary(self, book_id: str) -> None:
        with connect() as conn:
            rows = conn.execute(
                """
                SELECT source_term, target_term, note
                FROM glossary_terms
                WHERE book_id = ?
                ORDER BY source_term ASC
                """,
                (book_id,),
            ).fetchall()
        lines = []
        for row in rows:
            note = f" # {row['note']}" if row["note"] else ""
            lines.append(f"{row['source_term']} = {row['target_term']}{note}")
        self.send_json({"text": "\n".join(lines), "terms": [dict(row) for row in rows]})

    def save_glossary(self, book_id: str) -> None:
        data = self.read_json()
        text = str(data.get("text", ""))
        terms = []
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            note = ""
            if " #" in line:
                line, note = line.split(" #", 1)
                note = note.strip()
            if "=>" in line:
                source, target = line.split("=>", 1)
            elif "=" in line:
                source, target = line.split("=", 1)
            elif "\t" in line:
                source, target = line.split("\t", 1)
            else:
                continue
            source = source.strip()
            target = target.strip()
            if source and target:
                terms.append((source, target, note))

        with connect() as conn:
            if not conn.execute("SELECT 1 FROM books WHERE id = ?", (book_id,)).fetchone():
                self.send_error_json("Book not found", HTTPStatus.NOT_FOUND)
                return
            conn.execute("DELETE FROM glossary_terms WHERE book_id = ?", (book_id,))
            for source, target, note in terms:
                conn.execute(
                    """
                    INSERT INTO glossary_terms
                        (id, book_id, source_term, target_term, note, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (str(uuid.uuid4()), book_id, source, target, note, now_ms(), now_ms()),
                )
        self.send_json({"saved": True, "count": len(terms)})

    def list_chapters(self, book_id: str, language: str, prompt_id: str) -> None:
        with connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    c.id,
                    c.book_id,
                    c.chapter_index,
                    c.title,
                    c.word_count,
                    c.token_estimate,
                    CASE WHEN t.id IS NULL THEN 'not_translated' ELSE t.status END AS translation_status,
                    t.updated_at AS translated_at
                FROM chapters c
                LEFT JOIN translations t
                    ON t.chapter_id = c.id
                    AND t.content_hash = c.content_hash
                    AND t.style = ?
                    AND t.target_language = ?
                WHERE c.book_id = ?
                ORDER BY c.chapter_index ASC
                """,
                (translation_style(prompt_id), language, book_id),
            ).fetchall()
        self.send_json({"chapters": [dict(row) for row in rows]})

    def get_chapter(self, chapter_id: str, language: str, prompt_id: str) -> None:
        with connect() as conn:
            chapter = conn.execute(
                """
                SELECT c.*, b.title AS book_title
                FROM chapters c
                JOIN books b ON b.id = c.book_id
                WHERE c.id = ?
                """,
                (chapter_id,),
            ).fetchone()
            if not chapter:
                self.send_error_json("Chapter not found", HTTPStatus.NOT_FOUND)
                return
            translation = conn.execute(
                """
                SELECT *
                FROM translations
                WHERE chapter_id = ?
                    AND content_hash = ?
                    AND style = ?
                    AND target_language = ?
                ORDER BY updated_at DESC
                LIMIT 1
                """,
                (chapter_id, chapter["content_hash"], translation_style(prompt_id), language),
            ).fetchone()
            segment_rows: list[sqlite3.Row] = []
            if translation:
                segment_rows = conn.execute(
                    """
                    SELECT segment_index, source_text, translated_text, status
                    FROM translation_segments
                    WHERE translation_id = ?
                    ORDER BY segment_index ASC
                    """,
                    (translation["id"],),
                ).fetchall()
        payload = dict(chapter)
        payload["translation"] = dict(translation) if translation else None
        if segment_rows:
            payload["source_segments"] = [row["source_text"] for row in segment_rows]
            payload["translation_segments"] = [dict(row) for row in segment_rows]
        else:
            payload["source_segments"] = split_paragraph_groups_for_translation(chapter["raw_text"])
            payload["translation_segments"] = []
        self.send_json({"chapter": payload})

    def latest_done_translation(
        self,
        conn: sqlite3.Connection,
        chapter_id: str,
        content_hash_value: str,
        language: str,
        prompt_id: str,
    ) -> sqlite3.Row | None:
        return conn.execute(
            """
            SELECT *
            FROM translations
            WHERE chapter_id = ?
                AND content_hash = ?
                AND style = ?
                AND target_language = ?
                AND status = 'done'
            ORDER BY updated_at DESC
            LIMIT 1
            """,
            (chapter_id, content_hash_value, translation_style(prompt_id), language),
        ).fetchone()

    def download_chapter(self, chapter_id: str, language: str, language_name: str, prompt_id: str) -> None:
        with connect() as conn:
            chapter = conn.execute(
                """
                SELECT c.*, b.title AS book_title
                FROM chapters c
                JOIN books b ON b.id = c.book_id
                WHERE c.id = ?
                """,
                (chapter_id,),
            ).fetchone()
            if not chapter:
                self.send_error_json("Chapter not found", HTTPStatus.NOT_FOUND)
                return
            translation = self.latest_done_translation(conn, chapter_id, chapter["content_hash"], language, prompt_id)
            if not translation or not translation["translated_text"]:
                self.send_error_json("This chapter has no completed translation for the selected language.", HTTPStatus.NOT_FOUND)
                return

        docx = build_docx(
            title=chapter["book_title"],
            subtitle=f"Target language: {language_name}",
            sections=[(chapter["title"], translation["translated_text"].strip())],
        )
        self.send_docx_download(f"{chapter['book_title']}-{chapter['title']}-{language}.docx", docx)

    def download_book(self, book_id: str, language: str, language_name: str, prompt_id: str) -> None:
        sections: list[str] = []
        with connect() as conn:
            book = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
            if not book:
                self.send_error_json("Book not found", HTTPStatus.NOT_FOUND)
                return
            chapters = conn.execute(
                """
                SELECT *
                FROM chapters
                WHERE book_id = ?
                ORDER BY chapter_index ASC
                """,
                (book_id,),
            ).fetchall()
            for chapter in chapters:
                translation = self.latest_done_translation(conn, chapter["id"], chapter["content_hash"], language, prompt_id)
                if translation and translation["translated_text"]:
                    sections.append(f"## {chapter['chapter_index']}. {chapter['title']}\n\n{translation['translated_text'].strip()}")

        if not sections:
            self.send_error_json("No completed translations were found for the selected language.", HTTPStatus.NOT_FOUND)
            return

        docx_sections: list[tuple[str, str]] = []
        for section in sections:
            heading, _, body = section.partition("\n\n")
            if heading.startswith("## "):
                heading = heading[3:]
            docx_sections.append((heading.strip(), body.strip()))

        docx = build_docx(
            title=book["title"],
            subtitle=f"Target language: {language_name}",
            sections=docx_sections,
        )
        self.send_docx_download(f"{book['title']}-{language}-translated.docx", docx)

    def import_book(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            self.send_error_json("No file was uploaded.")
            return
        filename = unquote(self.headers.get("X-Filename", "book.epub"))
        split_mode = self.headers.get("X-Split-Mode", "auto").strip()
        if split_mode not in SPLIT_MODES:
            split_mode = "auto"
        suffix = Path(filename).suffix.lower()
        if suffix not in {".epub", ".docx", ".pdf"}:
            self.send_error_json("Only .epub, .docx, and text-based .pdf files are supported in this version.")
            return

        book_id = str(uuid.uuid4())
        book_dir = BOOKS_DIR / book_id
        book_dir.mkdir(parents=True, exist_ok=True)
        source_path = book_dir / f"original{suffix}"
        source_path.write_bytes(self.rfile.read(length))

        parsed = parse_source_file(source_path, split_mode)
        created_at = now_ms()
        with connect() as conn:
            conn.execute(
                """
                INSERT INTO books (id, title, author, source_path, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (book_id, parsed.title, parsed.author, str(source_path), created_at),
            )
            for index, chapter in enumerate(parsed.chapters, start=1):
                chapter_id = str(uuid.uuid4())
                conn.execute(
                    """
                    INSERT INTO chapters
                        (id, book_id, chapter_index, title, raw_text, word_count, token_estimate, content_hash)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        chapter_id,
                        book_id,
                        index,
                        chapter.title,
                        chapter.text,
                        len(re.findall(r"\S+", chapter.text)),
                        estimate_tokens(chapter.text),
                        content_hash(chapter.text),
                    ),
                )
        self.send_json(
            {
                "book": {
                    "id": book_id,
                    "title": parsed.title,
                    "author": parsed.author,
                    "chapter_count": len(parsed.chapters),
                }
            }
        )

    def delete_book(self, book_id: str) -> None:
        with connect() as conn:
            book = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
            if not book:
                self.send_error_json("Book not found", HTTPStatus.NOT_FOUND)
                return
            conn.execute("DELETE FROM books WHERE id = ?", (book_id,))

        book_dir = ensure_under(BOOKS_DIR / book_id, BOOKS_DIR)
        if book_dir.exists():
            shutil.rmtree(book_dir)
        self.send_json({"deleted": True})

    def reparse_book(self, book_id: str) -> None:
        query = parse_qs(urlparse(self.path).query)
        split_mode = query.get("split_mode", ["auto"])[0]
        if split_mode not in SPLIT_MODES:
            split_mode = "auto"

        with connect() as conn:
            book = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
            if not book:
                self.send_error_json("Book not found", HTTPStatus.NOT_FOUND)
                return
            source_path = Path(book["source_path"])

        source_path = ensure_under(source_path, BOOKS_DIR)
        if not source_path.exists():
            self.send_error_json("Original source file is missing.", HTTPStatus.NOT_FOUND)
            return

        parsed = parse_source_file(source_path, split_mode)
        with connect() as conn:
            conn.execute("DELETE FROM chapters WHERE book_id = ?", (book_id,))
            conn.execute(
                """
                UPDATE books
                SET title = ?, author = ?
                WHERE id = ?
                """,
                (parsed.title, parsed.author, book_id),
            )
            for index, chapter in enumerate(parsed.chapters, start=1):
                chapter_id = str(uuid.uuid4())
                conn.execute(
                    """
                    INSERT INTO chapters
                        (id, book_id, chapter_index, title, raw_text, word_count, token_estimate, content_hash)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        chapter_id,
                        book_id,
                        index,
                        chapter.title,
                        chapter.text,
                        len(re.findall(r"\S+", chapter.text)),
                        estimate_tokens(chapter.text),
                        content_hash(chapter.text),
                    ),
                )
        self.send_json({"reparsed": True, "chapter_count": len(parsed.chapters), "title": parsed.title})

    def cancel_translation(self, translation_id: str) -> None:
        CANCELLED_TRANSLATIONS.add(translation_id)
        self.send_json({"canceled": True, "translation_id": translation_id})

    def translate_chapter(self, chapter_id: str, force: bool, language: str, language_name: str, prompt_id: str) -> None:
        base_url = os.environ.get("MIMO_BASE_URL", "https://token-plan-cn.xiaomimimo.com/v1").rstrip("/")
        model = os.environ.get("MIMO_MODEL", "mimo-v2.5-pro")
        style = translation_style(prompt_id)
        prompt_version = f"{style}_{language}_v1"

        with connect() as conn:
            chapter = conn.execute("SELECT * FROM chapters WHERE id = ?", (chapter_id,)).fetchone()
            if not chapter:
                self.send_error_json("Chapter not found", HTTPStatus.NOT_FOUND)
                return
            glossary = glossary_text(conn, chapter["book_id"])

            existing = conn.execute(
                """
                SELECT *
                FROM translations
                WHERE chapter_id = ?
                    AND content_hash = ?
                    AND style = ?
                    AND target_language = ?
                    AND status = 'done'
                ORDER BY updated_at DESC
                LIMIT 1
                """,
                (chapter_id, chapter["content_hash"], style, language),
            ).fetchone()
            if existing and not force:
                self.send_json({"translation": dict(existing), "cached": True})
                return

            translation_id = str(uuid.uuid4())
            conn.execute(
                """
                INSERT INTO translations
                    (id, chapter_id, model, base_url, target_language, style, prompt_version,
                     content_hash, translated_text, status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    translation_id,
                    chapter_id,
                    model,
                    base_url,
                    language,
                    style,
                    prompt_version,
                    chapter["content_hash"],
                    "",
                    "running",
                    now_ms(),
                    now_ms(),
                ),
            )

        chunks = split_for_translation(chapter["raw_text"])
        translated_chunks: list[str] = []
        try:
            for index, chunk in enumerate(chunks):
                segment_id = str(uuid.uuid4())
                with connect() as conn:
                    conn.execute(
                        """
                        INSERT INTO translation_segments
                            (id, translation_id, segment_index, source_text, status)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (segment_id, translation_id, index, chunk, "running"),
                    )

                translated = translate_segment(chunk, chapter["title"], language_name, prompt_id, glossary)
                translated_chunks.append(translated)
                with connect() as conn:
                    conn.execute(
                        """
                        UPDATE translation_segments
                        SET translated_text = ?, status = ?
                        WHERE id = ?
                        """,
                        (translated, "done", segment_id),
                    )
                    conn.execute(
                        """
                        UPDATE translations
                        SET translated_text = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        ("\n\n".join(translated_chunks), now_ms(), translation_id),
                    )

            translated_text = "\n\n".join(translated_chunks)
            with connect() as conn:
                conn.execute(
                    """
                    UPDATE translations
                    SET translated_text = ?, status = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (translated_text, "done", now_ms(), translation_id),
                )
                row = conn.execute("SELECT * FROM translations WHERE id = ?", (translation_id,)).fetchone()
            self.send_json({"translation": dict(row), "cached": False})
        except Exception as exc:
            with connect() as conn:
                conn.execute(
                    """
                    UPDATE translations
                    SET status = ?, error_message = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    ("failed", str(exc), now_ms(), translation_id),
                )
            raise

    def translate_chapter_stream(self, chapter_id: str, force: bool, language: str, language_name: str, prompt_id: str) -> None:
        self.start_sse()

        base_url = os.environ.get("MIMO_BASE_URL", "https://token-plan-cn.xiaomimimo.com/v1").rstrip("/")
        model = os.environ.get("MIMO_MODEL", "mimo-v2.5-pro")
        style = translation_style(prompt_id)
        prompt_version = f"{style}_{language}_v1"

        with connect() as conn:
            chapter = conn.execute("SELECT * FROM chapters WHERE id = ?", (chapter_id,)).fetchone()
            if not chapter:
                self.send_sse("error", {"message": "Chapter not found"})
                return
            glossary = glossary_text(conn, chapter["book_id"])

            existing = conn.execute(
                """
                SELECT *
                FROM translations
                WHERE chapter_id = ?
                    AND content_hash = ?
                    AND style = ?
                    AND target_language = ?
                    AND status = 'done'
                ORDER BY updated_at DESC
                LIMIT 1
                """,
                (chapter_id, chapter["content_hash"], style, language),
            ).fetchone()
            if existing and not force:
                self.send_sse("cached", {"translation": dict(existing)})
                self.send_sse("done", {"translation": dict(existing), "cached": True})
                return

            translation_id = str(uuid.uuid4())
            conn.execute(
                """
                INSERT INTO translations
                    (id, chapter_id, model, base_url, target_language, style, prompt_version,
                     content_hash, translated_text, status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    translation_id,
                    chapter_id,
                    model,
                    base_url,
                    language,
                    style,
                    prompt_version,
                    chapter["content_hash"],
                    "",
                    "running",
                    now_ms(),
                    now_ms(),
                ),
            )

        chunks = split_paragraph_groups_for_translation(chapter["raw_text"])
        translated_chunks: list[str] = []
        self.send_sse(
            "start",
            {
                "translation_id": translation_id,
                "total_segments": len(chunks),
                "target_language": language,
                "target_language_name": language_name,
                "prompt_id": prompt_id,
            },
        )

        try:
            for index, chunk in enumerate(chunks):
                if translation_id in CANCELLED_TRANSLATIONS:
                    with connect() as conn:
                        conn.execute(
                            """
                            UPDATE translations
                            SET status = ?, error_message = ?, updated_at = ?
                            WHERE id = ?
                            """,
                            ("canceled", "Canceled by user.", now_ms(), translation_id),
                        )
                    CANCELLED_TRANSLATIONS.discard(translation_id)
                    self.send_sse("canceled", {"translation_id": translation_id})
                    return

                segment_id = str(uuid.uuid4())
                with connect() as conn:
                    conn.execute(
                        """
                        INSERT INTO translation_segments
                            (id, translation_id, segment_index, source_text, status)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (segment_id, translation_id, index, chunk, "running"),
                    )

                self.send_sse("segment_start", {"index": index, "total_segments": len(chunks)})
                translated = translate_segment(chunk, chapter["title"], language_name, prompt_id, glossary)
                translated_chunks.append(translated)
                current_text = "\n\n".join(translated_chunks)

                with connect() as conn:
                    conn.execute(
                        """
                        UPDATE translation_segments
                        SET translated_text = ?, status = ?
                        WHERE id = ?
                        """,
                        (translated, "done", segment_id),
                    )
                    conn.execute(
                        """
                        UPDATE translations
                        SET translated_text = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (current_text, now_ms(), translation_id),
                    )

                self.send_sse(
                    "segment",
                    {
                        "index": index,
                        "total_segments": len(chunks),
                        "text": translated,
                    },
                )

            translated_text = "\n\n".join(translated_chunks)
            with connect() as conn:
                conn.execute(
                    """
                    UPDATE translations
                    SET translated_text = ?, status = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (translated_text, "done", now_ms(), translation_id),
                )
                row = conn.execute("SELECT * FROM translations WHERE id = ?", (translation_id,)).fetchone()
            self.send_sse("done", {"translation": dict(row), "cached": False})
        except Exception as exc:
            with connect() as conn:
                conn.execute(
                    """
                    UPDATE translations
                    SET status = ?, error_message = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    ("failed", str(exc), now_ms(), translation_id),
                )
            self.send_sse("error", {"message": str(exc)})


def main() -> None:
    load_env()
    init_db()
    host = os.environ.get("APP_HOST", "127.0.0.1")
    port = int(os.environ.get("APP_PORT", "8765"))
    server = ThreadingHTTPServer((host, port), Handler)
    print(f"EPUB Flow Reader running at http://{host}:{port}")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
