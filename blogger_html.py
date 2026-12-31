"""Locate active Pastebin scripts without reserializing Blogger's HTML."""

import re
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit


_SCRIPT_END = re.compile(r"\s*</script\s*>", re.I)


def _paste_id(src):
    url = urlsplit(src.strip())
    if url.hostname not in {"pastebin.com", "www.pastebin.com"}:
        return None
    if url.scheme in {"", "http", "https"} and url.netloc.lower() == url.hostname:
        match = re.fullmatch(r"/embed_js/([A-Za-z0-9]{8})", url.path)
        if match:
            return match[1]
        if url.path == "/embed_js.php":
            ids = parse_qs(url.query, keep_blank_values=True).get("i", [])
            if len(ids) == 1 and re.fullmatch(r"[A-Za-z0-9]{8}", ids[0]):
                return ids[0]
    raise ValueError("Unrecognized Pastebin script URL")


class _EmbedParser(HTMLParser):
    # Script-shaped text inside these elements is not active markup.
    CDATA_CONTENT_ELEMENTS = HTMLParser.CDATA_CONTENT_ELEMENTS + (
        "textarea", "title", "xmp", "noembed", "iframe", "noframes", "noscript",
    )

    def __init__(self, content):
        super().__init__()
        self.content = content
        self.line_offsets = [0] + [m.end() for m in re.finditer("\n", content)]
        self.spans = []
        self.template_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag == "template":
            self.template_depth += 1
        if tag != "script" or self.template_depth:
            return
        script_type = (dict(attrs).get("type") or "").partition(";")[0].strip().lower()
        if script_type in {"application/json", "application/ld+json", "text/plain", "text/template"}:
            return
        sources = [value or "" for attr, value in attrs if attr == "src"]
        for src in sources:
            key = _paste_id(src)
            if key is None:
                continue
            line, column = self.getpos()
            start = self.line_offsets[line - 1] + column
            body = start + len(self.get_starttag_text())
            end = _SCRIPT_END.match(self.content, body)
            if len(sources) != 1 or not end:
                raise ValueError(f"Ambiguous, nonempty or unclosed Pastebin script for {key}")
            self.spans.append((start, end.end(), key))

    def handle_endtag(self, tag):
        if tag == "template" and self.template_depth:
            self.template_depth -= 1


def replace_embeds(content: str, mapping: dict[str, str]) -> tuple[str, list[str], list[str]]:
    """Return the new HTML, replaced IDs and missing IDs, preserving occurrence order."""
    parser = _EmbedParser(content)
    parser.feed(content)
    parser.close()
    pieces, replaced, missing = [], [], []
    cursor = 0
    for start, end, key in parser.spans:
        if key not in mapping:
            missing.append(key)
            continue
        pieces.extend((content[cursor:start], mapping[key]))
        replaced.append(key)
        cursor = end
    pieces.append(content[cursor:])
    return "".join(pieces), replaced, missing
