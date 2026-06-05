from __future__ import annotations

import sys
import zipfile
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree as ET


W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def read_xml(zf: zipfile.ZipFile, name: str) -> ET.Element:
    return ET.fromstring(zf.read(name))


def text_of(paragraph: ET.Element) -> str:
    parts = []
    for elem in paragraph.iter():
        if local_name(elem.tag) == "t" and elem.text:
            parts.append(elem.text)
    return "".join(parts).strip()


def paragraph_style(paragraph: ET.Element) -> str:
    for elem in paragraph.iter():
        if local_name(elem.tag) == "pStyle":
            return elem.attrib.get(W + "val", "")
    return ""


def paragraph_outline(paragraph: ET.Element) -> str:
    for elem in paragraph.iter():
        if local_name(elem.tag) == "outlineLvl":
            return elem.attrib.get(W + "val", "")
    return ""


def style_outline_map(zf: zipfile.ZipFile) -> dict[str, str]:
    if "word/styles.xml" not in zf.namelist():
        return {}
    root = read_xml(zf, "word/styles.xml")
    result = {}
    for style in root.iter(W + "style"):
        style_id = style.attrib.get(W + "styleId", "")
        outline = ""
        for elem in style.iter(W + "outlineLvl"):
            outline = elem.attrib.get(W + "val", "")
            break
        if style_id and outline:
            result[style_id] = outline
    return result


def main() -> None:
    path = Path(sys.argv[1])
    with zipfile.ZipFile(path) as zf:
        styles = style_outline_map(zf)
        root = read_xml(zf, "word/document.xml")
        counters = Counter()
        shown = 0
        for paragraph in root.iter(W + "p"):
            text = text_of(paragraph)
            if not text:
                continue
            style = paragraph_style(paragraph)
            direct_outline = paragraph_outline(paragraph)
            style_outline = styles.get(style, "")
            counters[(style, direct_outline, style_outline)] += 1
            if shown < 40:
                preview = text[:80].replace("\n", " ")
                print(f"style={style or '-'} direct={direct_outline or '-'} styleOutline={style_outline or '-'} text={preview}")
                shown += 1
        print("COUNTS")
        for (style, direct_outline, style_outline), count in counters.most_common(30):
            print(f"{count}\tstyle={style or '-'}\tdirect={direct_outline or '-'}\tstyleOutline={style_outline or '-'}")


if __name__ == "__main__":
    main()

