"""HTTP and read-only test observations; no imports from a backend implementation."""

import base64
import gzip
import hashlib
import http.client
import json
import re
import sqlite3
import threading
import xml.etree.ElementTree as ET
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
REFERENCE = HERE / "reference"


def need(condition, message):
    if not condition:
        raise AssertionError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def local_url(value):
    url = urlsplit(value)
    if (
        url.scheme != "http"
        or url.hostname not in {"127.0.0.1", "localhost", "::1"}
        or url.username
        or url.password
        or url.path not in {"", "/"}
        or url.query
        or url.fragment
    ):
        raise ValueError(
            "BASE_URL must be a plain HTTP loopback origin, for example http://127.0.0.1:8000"
        )
    return url


@dataclass
class Response:
    status: int
    headers: list
    wire: bytes
    body: bytes

    def header(self, name, default=""):
        return next(
            (value for key, value in self.headers if key.lower() == name.lower()),
            default,
        )

    def record(self):
        return {
            "status": self.status,
            "headers": self.headers,
            "wire_bytes": len(self.wire),
            "body_bytes": len(self.body),
            "body_sha256": sha(self.body),
        }


def _connection(url):
    return http.client.HTTPConnection(url.hostname, url.port or 80, timeout=15)


def _request(connection, case):
    headers = {
        "Host": "meebible.org",
        "Accept-Encoding": "identity",
        **case.get("headers", {}),
    }
    body = case.get("body")
    if body is not None:
        body = body.encode("ascii")
        headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
    connection.request(case.get("method", "GET"), case["path"], body, headers)
    result = connection.getresponse()
    wire = result.read(16 * 1024 * 1024 + 1)
    need(len(wire) <= 16 * 1024 * 1024, "Response exceeds test size limit")
    response = Response(result.status, result.getheaders(), wire, wire)
    if case.get("method") != "HEAD":
        length = response.header("Content-Length")
        need(
            not length or int(length) == len(wire),
            "Content-Length does not match the entity bytes",
        )
        if response.header("Content-Encoding").lower() == "gzip":
            response.body = gzip.decompress(wire)
    else:
        need(not wire, "HEAD returned a body")
    return response


def request(base_url, case):
    with closing(_connection(local_url(base_url))) as connection:
        return _request(connection, case)


class HTTPConnectionPool:
    """One persistent connection per worker thread. Failed requests are not retried."""

    def __init__(self, base_url):
        self.url = local_url(base_url)
        self._local = threading.local()
        self._connections = []
        self._lock = threading.Lock()
        self._closed = False

    def __enter__(self):
        return self

    def __exit__(self, *exception):
        self._closed = True
        for connection in self._connections:
            connection.close()

    def request(self, case):
        need(not self._closed, "HTTP connection pool is closed")
        connection = getattr(self._local, "connection", None)
        if connection is None:
            connection = self._local.connection = _connection(self.url)
            with self._lock:
                self._connections.append(connection)
        try:
            return _request(connection, case)
        except BaseException:
            connection.close()
            raise


def xml_value(body):
    return xml_tree_value(ET.fromstring(body))


def xml_tree_value(element):
    return (
        element.tag,
        sorted(element.attrib.items()),
        (element.text or "").strip(),
        [xml_tree_value(child) for child in element],
    )


def compare_catalog(body, reference):
    actual = ET.fromstring(body)
    expected = ET.fromstring(reference)

    def keep_reference_entries(parent, baseline, tag, attributes, children=False):
        codes = set()
        reference_codes = {node.attrib["code"] for node in baseline}
        for node in list(parent):
            need(
                node.tag == tag
                and node.attrib.keys() == attributes
                and bool(node.attrib["code"])
                and (children or not len(node))
                and not (node.text or "").strip(),
                f"Invalid catalog {tag} entry",
            )
            code = node.attrib["code"]
            need(code not in codes, f"Duplicate catalog {tag} code {code}")
            codes.add(code)
            if code not in reference_codes:
                parent.remove(node)
        return codes

    languages = actual.find("languages")
    translations = actual.find("translations")
    need(languages is not None and translations is not None, "Missing catalog section")
    language_codes = keep_reference_entries(
        languages, expected.find("languages"), "language", {"code", "name", "selfname"}
    )
    expected_translations = {
        node.attrib["code"]: node for node in expected.find("translations")
    }
    for translation in translations:
        baseline = expected_translations.get(translation.get("code"), ())
        codes = keep_reference_entries(translation, baseline, "transLang", {"code", "name"})
        need(codes <= language_codes, "Translation refers to an unknown language")
    keep_reference_entries(
        translations, expected.find("translations"), "trans",
        {"code", "sourceUrl", "copyright", "rtl"}, children=True,
    )
    need(
        xml_tree_value(actual) == xml_tree_value(expected),
        "Reference catalog values, attributes, or element order differ",
    )


def words(text):
    return " ".join(text.split())


class Page(HTMLParser):
    """Extract visible content and passage features without executing scripts."""

    def __init__(self, body):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.text = []
        self.links = []
        self.images = []
        self.forms = []
        self.meta = {}
        self.titles = []
        self.verses = []
        self.superscripts = []
        self.holes = []
        self.language_groups = []
        self.language_text = set()
        self.feed(body.decode("utf-8"))

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        node = {"tag": tag, "attrs": attrs, "text": []}
        if tag == "meta" and attrs.get("property", "").startswith("og:"):
            self.meta[attrs["property"]] = attrs.get("content", "")
        if tag in {"a", "link"} and "href" in attrs:
            self.links.append(attrs["href"])
        if tag == "img" and "src" in attrs:
            self.images.append(attrs["src"])
        if tag == "form":
            self.forms.append({"attrs": sorted(attrs.items()), "inputs": []})
        if tag == "input" and self.forms:
            self.forms[-1]["inputs"].append(sorted(attrs.items()))
        if "verse" in attrs:
            self.verses.append(node)
        if attrs.get("class") == "superscript":
            self.superscripts.append(node)
        if attrs.get("class") == "hole":
            self.holes.append(node)
        if tag in {"title", "h2"}:
            self.titles.append(node)
        classes = attrs.get("class", "").split()
        if tag == "div" and "language" in classes:
            node["publications"] = []
            node["label"] = []
            self.language_groups.append(node)
        if tag == "div" and "translation" in classes:
            for parent in reversed(self.stack):
                if "publications" in parent:
                    parent["publications"].append(node)
                    node["publication"] = True
                    break
        if tag not in {
            "area",
            "base",
            "br",
            "col",
            "embed",
            "hr",
            "img",
            "input",
            "link",
            "meta",
            "param",
            "source",
            "track",
            "wbr",
        }:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if self.stack and self.stack[-1]["tag"] == tag:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index]["tag"] == tag:
                del self.stack[index:]
                break

    def handle_data(self, data):
        if any(node["tag"] in {"script", "style"} for node in self.stack):
            return
        for node in reversed(self.stack):
            if "publications" in node:
                self.language_text.add(len(self.text))
                if not any(parent.get("publication") for parent in self.stack):
                    node["label"].append(data)
                break
        self.text.append(data)
        for node in self.stack:
            node["text"].append(data)

    def value(self, passage=False):
        result = {
            "text": words(" ".join(self.text)),
            "links": sorted(self.links),
            "images": sorted(self.images),
            "forms": self.forms,
            "titles": [words("".join(n["text"])) for n in self.titles],
        }
        if passage:
            result.update(
                meta={key: words(value) for key, value in self.meta.items()},
                verses=[
                    (n["attrs"]["verse"], words("".join(n["text"])))
                    for n in self.verses
                ],
                superscripts=[words("".join(n["text"])) for n in self.superscripts],
                holes=[words("".join(n["text"])) for n in self.holes],
            )
        return result

    def home_value(self):
        result = self.value()
        # Compare each language's publications separately from the surrounding text.
        result["text"] = words(
            " ".join(
                text
                for index, text in enumerate(self.text)
                if index not in self.language_text
            )
        )
        # The saved PHP page has a fixed 2013 copyright end year.
        result["text"] = re.sub(
            r"(© 2011[–-])\d{4}(?= Ilya Skriblovsky)", r"\1YEAR", result["text"]
        )
        publications = {}
        for language in self.language_groups:
            label = words(" ".join(language["label"]))
            need(label and label not in publications, "Missing or duplicate home language label")
            names = [words("".join(node["text"])) for node in language["publications"]]
            need(names and all(names), f"Empty publication list or name for {label}")
            publications[label] = names
        return result, publications


def compare_home(body, reference):
    actual, publications = Page(body).home_value()
    expected, baseline = Page(reference).home_value()
    counter = re.compile(r"(MeeBible supports )([0-9]+)( Bible translations in )([0-9]+)( languages\.)")
    if counter.search(expected["text"]):
        match = counter.search(actual["text"])
        need(match is not None, "Missing home catalog totals")
        need(
            (int(match[2]), int(match[4])) == (sum(map(len, publications.values())), len(publications)),
            "Home catalog totals do not match the listed publications",
        )
        for page in (actual, expected):
            page["text"] = counter.sub(r"\g<1>COUNT\g<3>COUNT\g<5>", page["text"], count=1)
    need(actual == expected, "Home content outside the translation list differs")
    need(
        [label for label in publications if label in baseline] == list(baseline),
        "Reference languages are missing or out of order on the home page",
    )
    for label, names in publications.items():
        old_counts = Counter(baseline.get(label, []))
        counts = Counter(names)
        need(names == sorted(names), f"Publications are not sorted for {label}")
        need(not old_counts - counts, f"Reference publications are missing for {label}")
        need(
            all(amount <= max(1, old_counts[name]) for name, amount in counts.items()),
            f"Duplicate publication names for {label}",
        )


def database_value(value):
    try:
        return value.decode("utf-8")
    except UnicodeDecodeError:
        return {"invalid_utf8_base64": base64.b64encode(value).decode("ascii")}


def user_data(directory=None):
    need(
        directory is not None,
        "POST checks need USER_DATA_DIR / --user-data",
    )
    result = {}
    for table in ("startup", "feedback"):
        result[table] = {"rows": [], "columns": []}
        path = Path(directory).resolve() / f"{table}.sqlite"
        if not path.exists():
            continue
        with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
            db.text_factory = database_value
            db.row_factory = sqlite3.Row
            if db.execute(
                "SELECT count(*) FROM sqlite_master WHERE name=?", (table,)
            ).fetchone()[0]:
                result[table] = {
                    "rows": [
                        dict(row)
                        for row in db.execute(f"SELECT * FROM {table} ORDER BY id")
                    ],
                    "columns": [
                        dict(row) for row in db.execute(f"PRAGMA table_info({table})")
                    ],
                }
    return result


def delta(before, after):
    result = {}
    for table in ("startup", "feedback"):
        old = before[table]["rows"]
        current = after[table]["rows"]
        need(
            current[: len(old)] == old, f"{table}: existing rows changed or disappeared"
        )
        result[table] = [
            {key: value for key, value in row.items() if key not in {"id", "time"}}
            for row in current[len(old) :]
        ]
    return result


def load_reference():
    manifest = json.loads((REFERENCE / "manifest.json").read_text())
    for name, expected in manifest["files"].items():
        need(
            sha((REFERENCE / name).read_bytes()) == expected,
            f"Reference file changed: {name}",
        )
    return manifest
