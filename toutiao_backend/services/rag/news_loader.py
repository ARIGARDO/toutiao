"""Pure news projection and HTML cleaning with source character offsets."""
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from html import unescape
from html.parser import HTMLParser
import json
from zoneinfo import ZoneInfo

SHANGHAI = ZoneInfo("Asia/Shanghai")
BLOCK_TAGS = {"p", "div", "br", "li", "tr", "td", "th", "table", "section",
              "article", "header", "footer", "blockquote", "pre", "hr",
              "h1", "h2", "h3", "h4", "h5", "h6"}


@dataclass(frozen=True)
class CleanText:
    text: str
    spans: tuple[tuple[int, int], ...]
    paragraph_breaks: tuple[int, ...] = ()


class _Cleaner(HTMLParser):
    def __init__(self, source):
        super().__init__(convert_charrefs=False)
        self.source = source
        self.starts = [0]
        for index, char in enumerate(source):
            if char == "\n":
                self.starts.append(index + 1)
        self.characters = []
        self.spans = []
        self.hidden = 0
        self.breaks = set()

    def source_offset(self):
        line, column = self.getpos()
        return self.starts[line - 1] + column

    def emit(self, text, start, end):
        if self.hidden:
            return
        for char in text:
            if char.isspace():
                char = " "
                if not self.characters or self.characters[-1] == " ":
                    continue
            self.characters.append(char)
            self.spans.append((start, end))

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.hidden += 1
        elif tag in BLOCK_TAGS:
            self.emit(" ", self.source_offset(), self.source_offset() + len(self.get_starttag_text()))
            if self.characters and not self.hidden:
                self.breaks.add(len(self.characters))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag in {"script", "style"}:
            self.hidden -= 1

    def handle_endtag(self, tag):
        if tag in {"script", "style"}:
            self.hidden = max(0, self.hidden - 1)
        elif tag in BLOCK_TAGS:
            self.emit(" ", self.source_offset(), self.source_offset() + len(tag) + 3)
            if self.characters and not self.hidden:
                self.breaks.add(len(self.characters))

    def handle_data(self, data):
        start = self.source_offset()
        for index, char in enumerate(data):
            self.emit(char, start + index, start + index + 1)
            if char == "\n" and self.characters and not self.hidden:
                self.breaks.add(len(self.characters))

    def entity(self, name, prefix):
        start = self.source_offset()
        # HTMLParser also accepts missing semicolons.
        length = len(prefix) + len(name)
        if self.source[start + length:start + length + 1] == ";":
            length += 1
        self.emit(unescape(self.source[start:start + length]), start, start + length)

    def handle_entityref(self, name):
        self.entity(name, "&")

    def handle_charref(self, name):
        self.entity(name, "&#")


def clean_html(source: str) -> CleanText:
    if not isinstance(source, str):
        raise ValueError("News content must be a string")
    parser = _Cleaner(source)
    parser.feed(source)
    parser.close()
    if parser.characters and parser.characters[-1] == " ":
        parser.characters.pop()
        parser.spans.pop()
    return CleanText("".join(parser.characters), tuple(parser.spans),
                     tuple(sorted(x for x in parser.breaks if x < len(parser.characters))))


def publication_time(value, policy="database_instant"):
    if policy not in {"database_instant", "legacy_source_wall"}:
        raise ValueError("Unknown timestamp policy")
    if value is None:
        return None
    if not isinstance(value, datetime):
        raise ValueError("Publication time must be datetime or None")
    if value.tzinfo is not None:
        return value.astimezone(timezone.utc)
    origin = timezone.utc if policy == "database_instant" else SHANGHAI
    return value.replace(tzinfo=origin).astimezone(timezone.utc)


@dataclass(frozen=True)
class Document:
    news_id: int
    title: str
    raw: str
    clean: CleanText
    category_id: int
    publish_time: datetime | None
    author: str | None
    revision: str


def project_news(row, *, timestamp_policy="database_instant"):
    if type(row.id) is not int or row.id <= 0:
        raise ValueError("Invalid news id")
    if not isinstance(row.title, str) or not row.title.strip():
        raise ValueError("Missing news title")
    if type(row.category_id) is not int or row.category_id <= 0:
        raise ValueError("Invalid category id")
    if row.author is not None and not isinstance(row.author, str):
        raise ValueError("Invalid author")
    cleaned = clean_html(row.content)
    if not cleaned.text:
        return None
    date = publication_time(row.publish_time, timestamp_policy)
    fields = [row.id, row.title, row.content, row.category_id,
              date.isoformat() if date else None, row.author]
    revision = sha256(json.dumps(fields, ensure_ascii=False).encode()).hexdigest()
    return Document(row.id, row.title, row.content, cleaned, row.category_id,
                    date, row.author, revision)
