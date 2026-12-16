"""Convert the publisher's NTBT.sqlite using only the Python standard library.

Run from any directory: python3 /path/to/fetching/ntbt/conv.py
Writes ntbt-meebible.sqlite and ntbt.sql beside this script. The latter contains
catalog INSERTs for backend/content/trans.sql; it does not edit the live catalog.
The output name deliberately differs from NTBT.sqlite beyond letter case.
"""

import json
import sqlite3
import tempfile
from collections import defaultdict
from contextlib import closing
from itertools import pairwise
from pathlib import Path
from xml.etree import ElementTree as ET

DIRECTORY = Path(__file__).resolve().parent
SOURCE = DIRECTORY / "NTBT.sqlite"
OUTPUT = DIRECTORY / "ntbt-meebible.sqlite"
CATALOG = DIRECTORY / "ntbt.sql"
NAME = "Nueva Traducción BibliaTodo (NTBT)"
URL = "https://www.bibliatodo.org/es/ntbt/"
COPYRIGHT = "© 2026 BibliaTodo LLC. Publicado por BibliaTodo Bible Society."

# Explicit USFM mapping: order alone must never determine a book's identity.
BOOK_CODES = dict(
    pair.split(":")
    for pair in [
        "GEN:ge",
        "EXO:ex",
        "LEV:le",
        "NUM:nu",
        "DEU:de",
        "JOS:jos",
        "JDG:jg",
        "RUT:ru",
        "1SA:1sa",
        "2SA:2sa",
        "1KI:1ki",
        "2KI:2ki",
        "1CH:1ch",
        "2CH:2ch",
        "EZR:ezr",
        "NEH:ne",
        "EST:es",
        "JOB:job",
        "PSA:ps",
        "PRO:pr",
        "ECC:ec",
        "SNG:ca",
        "ISA:isa",
        "JER:jer",
        "LAM:la",
        "EZK:eze",
        "DAN:da",
        "HOS:ho",
        "JOL:joe",
        "AMO:am",
        "OBA:ob",
        "JON:jon",
        "MIC:mic",
        "NAM:na",
        "HAB:hab",
        "ZEP:zep",
        "HAG:hag",
        "ZEC:zec",
        "MAL:mal",
        "MAT:mt",
        "MRK:mr",
        "LUK:lu",
        "JHN:joh",
        "ACT:ac",
        "ROM:ro",
        "1CO:1co",
        "2CO:2co",
        "GAL:ga",
        "EPH:eph",
        "PHP:php",
        "COL:col",
        "1TH:1th",
        "2TH:2th",
        "1TI:1ti",
        "2TI:2ti",
        "TIT:tit",
        "PHM:phm",
        "HEB:heb",
        "JAS:jas",
        "1PE:1pe",
        "2PE:2pe",
        "1JN:1jo",
        "2JN:2jo",
        "3JN:3jo",
        "JUD:jude",
        "REV:re",
    ]
)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def convert_chapter(verses, formatting):
    """Keep exact verse text, splitting at Unicode offsets before XML escaping."""
    texts = {v["versiculo"]: v["texto"] for v in verses}
    numbers = list(range(1, len(verses) + 1))
    require([v["versiculo"] for v in verses] == numbers, "Nonconsecutive verses")
    require(all(t and t.strip() for t in texts.values()), "Empty verse text")
    require(formatting.get("v") == 1, "Unsupported chapter format version")
    require(
        not set(formatting) - {"v", "p", "d", "s", "equivalencias"},
        "Unknown chapter format fields",
    )
    starts = {}
    offsets = defaultdict(list)
    for number, offset, style in formatting["p"]:
        require(number in texts, "Paragraph references a missing verse")
        require(style in (0, 1, 2, 3), "Unknown paragraph style")
        require(0 <= offset < len(texts[number]), "Paragraph offset out of bounds")
        require(
            not offset or texts[number][offset] == " ", "Offset is not before a space"
        )
        require((number, offset) not in starts, "Duplicate paragraph start")
        starts[number, offset] = style
        offsets[number].append(offset)
    require(list(starts) == sorted(starts), "Unordered paragraph starts")
    require((1, 0) in starts, "Missing initial paragraph")
    ancient_headings = set(formatting.get("d", []))
    stanzas = set(formatting.get("s", []))
    require(ancient_headings <= texts.keys(), "Heading references a missing verse")
    require(all((n, 0) in starts for n in stanzas), "Stanza lacks a paragraph start")

    root = ET.Element("html")
    head = ET.SubElement(root, "head")
    ET.SubElement(
        head,
        "meta",
        {"http-equiv": "Content-Type", "content": "text/html; charset=utf-8"},
    )
    body = ET.SubElement(root, "body")
    paragraph = None
    for verse in verses:
        number, text = verse["versiculo"], verse["texto"]
        if number in ancient_headings:
            require(bool(verse["subtitulo"]), "Ancient heading lacks its subtitle")
        for field in ("encabezado", "titulo", "subtitulo"):
            if verse[field]:
                require(
                    (number, 0) in starts, "Heading interrupts an unbroken paragraph"
                )
                css = (
                    "superscript"
                    if field == "subtitulo" and number in ancient_headings
                    else "heading"
                )
                ET.SubElement(body, "div", {"class": css}).text = verse[field]

        # referencias is deliberately omitted: the application has no cross-references.
        # equivalencias describes alternative numbering; keep the publisher's numbers.
        cuts = sorted({0, len(text), *offsets[number]})
        for start, end in pairwise(cuts):
            if (number, start) in starts:
                style = starts[number, start]
                attrs = {"class": "z" if style >= 2 else "par"}
                styles = []
                if style == 3:
                    styles.append("margin-left: 100px")
                if start == 0 and number in stanzas:
                    styles.append("margin-top: 1.6em")
                if styles:
                    attrs["style"] = "; ".join(styles)
                paragraph = ET.SubElement(body, "div", attrs)
            node = ET.SubElement(
                paragraph, "div", {"class": "verse", "verse": str(number)}
            )
            fragment = text[start:end]
            if start == 0:
                label = ET.SubElement(node, "div", {"class": "verse-label"})
                label.text = str(number)
                label.tail = fragment
            else:
                node.text = fragment
            # Separate consecutive verses inside one prose paragraph without changing
            # either verse's text. Never indent inside mixed-content verse elements.
            node.tail = " "

    html = ET.tostring(root, encoding="unicode")
    recovered = defaultdict(str)
    labels = []
    for node in ET.fromstring(html).iter("div"):
        if node.get("class") != "verse":
            continue
        number = int(node.get("verse"))
        label = node.find("./div[@class='verse-label']")
        if label is not None:
            labels.append(int(label.text))
            recovered[number] += label.tail or ""
        else:
            recovered[number] += node.text or ""
    require(dict(recovered) == texts, "Verse text changed during XML serialization")
    require(labels == numbers, "Missing or repeated verse labels")
    return html


def sql_value(value):
    if isinstance(value, int):
        return str(value)
    return "'" + value.replace("'", "''") + "'"


def insert_sql(table, rows):
    return (
        f"INSERT INTO {table} VALUES\n"
        + ",\n".join(
            "    (" + ", ".join(sql_value(v) for v in row) + ")" for row in rows
        )
        + ";\n"
    )


def convert():
    with closing(sqlite3.connect(SOURCE.as_uri() + "?mode=ro", uri=True)) as source:
        require(
            source.execute("PRAGMA integrity_check").fetchall() == [("ok",)],
            "Corrupt source database",
        )
        require(
            not source.execute("PRAGMA foreign_key_check").fetchall(),
            "Broken source foreign keys",
        )
        metadata = dict(source.execute("SELECT clave, valor FROM metadatos"))
        require(
            all(
                metadata.get(k) == v
                for k, v in {
                    "schema": "3",
                    "version": "NTBT",
                    "idioma": "es",
                    "edicion": "texto",
                }.items()
            ),
            "Unsupported source edition",
        )
        books = source.execute(
            "SELECT codigo, orden, nombre FROM libros ORDER BY orden"
        ).fetchall()
        require({b[0] for b in books} == BOOK_CODES.keys(), "Unexpected book list")
        require([b[1] for b in books] == list(range(1, 67)), "Unexpected book order")
        formats = {
            (b, ch): json.loads(f)
            for b, ch, f in source.execute("SELECT * FROM formato_capitulos")
        }
        source.row_factory = sqlite3.Row
        chapters = defaultdict(list)
        for row in source.execute(
            "SELECT * FROM versiculos ORDER BY libro, capitulo, versiculo"
        ):
            chapters[row["libro"], row["capitulo"]].append(row)
        require(
            chapters.keys() == formats.keys(),
            "Chapter formatting does not match verse data",
        )

    html_rows, book_rows, chapter_rows = [], [], []
    for code, order, name in books:
        book = BOOK_CODES[code]
        book_rows.append(("ntbt", "s", book, order, name))
        chapter_numbers = sorted(ch for b, ch in chapters if b == code)
        require(
            chapter_numbers
            and chapter_numbers == list(range(1, len(chapter_numbers) + 1)),
            f"Missing chapters in {code}",
        )
        for chapter in chapter_numbers:
            verses = chapters[code, chapter]
            try:
                html = convert_chapter(verses, formats[code, chapter])
            except ValueError as error:
                raise ValueError(f"{code} {chapter}: {error}") from error
            html_rows.append(("s", book, chapter, html))
            chapter_rows.append(("ntbt", book, chapter, len(verses)))

    # Build separately, so a failed run leaves the previous output intact.
    with tempfile.NamedTemporaryFile(
        dir=DIRECTORY, suffix=".sqlite", delete=False
    ) as file:
        temporary = Path(file.name)
    try:
        with closing(sqlite3.connect(temporary)) as output:
            output.execute(
                "CREATE TABLE html (langCode, bookCode, chapterNo, html, PRIMARY KEY (langCode, bookCode, chapterNo))"
            )
            output.executemany("INSERT INTO html VALUES (?, ?, ?, ?)", html_rows)
            output.commit()
        temporary.replace(OUTPUT)
    finally:
        temporary.unlink(missing_ok=True)

    sql = f"-- NTBT: generated by fetching/ntbt/conv.py from {metadata['identificacion']}\n"
    sql += insert_sql("translations", [("ntbt", "", NAME, URL, COPYRIGHT, 0)]) + "\n"
    sql += insert_sql("translationLangs", [("ntbt", "s", NAME)]) + "\n"
    sql += insert_sql("books", book_rows) + "\n"
    sql += insert_sql("chapterSize", chapter_rows)
    CATALOG.write_text(sql, encoding="utf-8")
    print(
        f"Converted {len(books)} books, {len(html_rows)} chapters, {sum(r[3] for r in chapter_rows)} verses."
    )
    print(
        f"Text and XML validated for every chapter.\nDatabase: {OUTPUT}\nCatalog SQL: {CATALOG}"
    )


if __name__ == "__main__":
    convert()
