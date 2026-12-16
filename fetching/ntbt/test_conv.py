"""Run with: python3 -m unittest discover -s fetching/ntbt -p 'test_*.py'."""

import unittest
from xml.etree import ElementTree as ET

from conv import convert_chapter, insert_sql


def verse(number, text, **fields):
    return {
        "versiculo": number,
        "texto": text,
        "encabezado": None,
        "titulo": None,
        "subtitulo": None,
        "referencias": None,
        **fields,
    }


class ConversionTests(unittest.TestCase):
    def test_unicode_poetry_keeps_text_and_labels(self):
        text = "[¡Él 😀 canta! & escucha <la voz>.]"
        offset = text.index(" &")
        root = ET.fromstring(
            convert_chapter(
                [verse(1, text)], {"v": 1, "p": [[1, 0, 1], [1, offset, 2]]}
            )
        )
        lines = root.findall("./body/div")
        self.assertEqual([line.get("class") for line in lines], ["par", "z"])
        fragments = root.findall(".//div[@class='verse']")
        self.assertEqual([v.get("verse") for v in fragments], ["1", "1"])
        label = fragments[0].find("div")
        self.assertEqual(label.text, "1")
        self.assertIsNone(fragments[1].find("div"))
        self.assertEqual(label.tail + fragments[1].text, text)

    def test_prose_shares_paragraph_and_has_separating_space(self):
        root = ET.fromstring(
            convert_chapter(
                [verse(1, "Uno."), verse(2, "Dos.")], {"v": 1, "p": [[1, 0, 0]]}
            )
        )
        self.assertEqual(len(root.findall("./body/div")), 1)
        nodes = root.findall(".//div[@class='verse']")
        self.assertEqual(nodes[0].tail, " ")
        self.assertEqual([v.find("div").tail for v in nodes], ["Uno.", "Dos."])

    def test_headings_stanzas_and_ignored_references(self):
        root = ET.fromstring(
            convert_chapter(
                [
                    verse(
                        1,
                        "Uno",
                        encabezado="LIBRO I",
                        titulo="Oración",
                        subtitulo="Salmo de David",
                        referencias='<a href="/ignored">Other text</a>',
                    ),
                    verse(2, "Dos", subtitulo="Alef"),
                ],
                {"v": 1, "p": [[1, 0, 1], [2, 0, 1]], "d": [1], "s": [2]},
            )
        )
        self.assertEqual(
            [n.text for n in root.findall(".//div[@class='heading']")],
            ["LIBRO I", "Oración", "Alef"],
        )
        self.assertEqual(
            root.find(".//div[@class='superscript']").text, "Salmo de David"
        )
        self.assertIsNone(root.find(".//a"))
        self.assertNotIn("Other text", "".join(root.itertext()))
        self.assertEqual(
            root.findall("./body/div")[-1].get("style"), "margin-top: 1.6em"
        )

    def test_invalid_offsets_and_numbering_are_rejected(self):
        for points in (
            [[1, 0, 0], [1, 2, 2]],
            [[1, 0, 0], [1, 99, 2]],
            [[1, 0, 0], [1, 0, 1]],
            [[1, 0, 4]],
        ):
            with self.subTest(points=points), self.assertRaises(ValueError):
                convert_chapter([verse(1, "Uno dos")], {"v": 1, "p": points})
        with self.assertRaises(ValueError):
            convert_chapter([verse(2, "Dos")], {"v": 1, "p": [[2, 0, 0]]})

    def test_catalog_escapes_apostrophes(self):
        self.assertEqual(
            insert_sql("example", [("L'écriture", 1)]),
            "INSERT INTO example VALUES\n    ('L''écriture', 1);\n",
        )


if __name__ == "__main__":
    unittest.main()
