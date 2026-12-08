"""HTML to readable text, preferring <article>/<main>, plus link extraction. Python 3.6 compatible."""
import re
import urllib.parse
from html.parser import HTMLParser

SKIP_TAGS = {"script", "style", "noscript", "template", "svg", "nav", "footer", "header", "aside",
             "form", "iframe", "button", "select"}
MINIMAL_SKIP_TAGS = {"script", "style", "noscript", "template", "svg"}
BLOCK_TAGS = {"p", "div", "section", "article", "main", "table", "tr", "ul", "ol", "pre", "blockquote",
              "dd", "dt", "figure", "figcaption"}
HEADINGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}


class _Extractor(HTMLParser):
    def __init__(self, base_url, skip_tags):
        HTMLParser.__init__(self, convert_charrefs=True)
        self.base_url = base_url
        self.skip_tags = skip_tags
        self.skip = 0
        self.main = 0
        self.in_title = False
        self.title = []
        self.all_parts = []
        self.main_parts = []
        self.href = None
        self.link_text = []

    def _emit(self, text):
        self.all_parts.append(text)
        if self.main:
            self.main_parts.append(text)

    def handle_starttag(self, tag, attrs):
        if tag in self.skip_tags:
            self.skip += 1
            return
        if self.skip:
            return
        if tag == "title":
            self.in_title = True
        if tag in ("article", "main"):
            self.main += 1
        if tag in BLOCK_TAGS or tag == "br":
            self._emit("\n")
        elif tag in HEADINGS:
            self._emit("\n\n" + "#" * HEADINGS[tag] + " ")
        elif tag == "li":
            self._emit("\n- ")
        elif tag == "img":
            alt = dict(attrs).get("alt")
            if alt:
                self._emit("![{}]".format(alt.strip()[:80]))
        elif tag == "a":
            href = (dict(attrs).get("href") or "").strip()
            if href and not href.lower().startswith(("#", "javascript:", "mailto:", "tel:")):
                self.href = urllib.parse.urljoin(self.base_url, href)
                self.link_text = []

    def handle_startendtag(self, tag, attrs):
        if tag in ("br", "img"):
            self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag in self.skip_tags:
            self.skip = max(0, self.skip - 1)
            return
        if tag == "title":
            self.in_title = False
        if self.skip:
            return
        if tag in ("article", "main"):
            self.main = max(0, self.main - 1)
        if tag == "a" and self.href is not None:
            text = re.sub(r"\s+", " ", "".join(self.link_text)).strip()
            self._emit("[{}]({})".format(text[:80], self.href) if text else "")
            self.href = None
        elif tag in BLOCK_TAGS or tag in HEADINGS:
            self._emit("\n")

    def handle_data(self, data):
        if self.in_title:
            self.title.append(data)
        elif self.skip:
            return
        elif self.href is not None:
            self.link_text.append(data)
        else:
            self._emit(data)


def _clean(parts):
    text = "".join(parts)
    lines = [re.sub(r"[ \t\u3000\xa0]+", " ", line).strip() for line in text.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _run(html, base_url, skip_tags):
    parser = _Extractor(base_url, skip_tags)
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # noqa: BLE001 - keep whatever was parsed
        pass
    return parser


def extract(html, base_url):
    """Return dict(title, content, used_main)."""
    parser = _run(html, base_url, SKIP_TAGS)
    full = _clean(parser.all_parts)
    if len(full) < 200 and len(html) > 5000:
        parser = _run(html, base_url, MINIMAL_SKIP_TAGS)
        full = _clean(parser.all_parts)
    main = _clean(parser.main_parts)
    title = re.sub(r"\s+", " ", "".join(parser.title)).strip()
    used_main = len(main) >= 500
    return {"title": title, "content": main if used_main else full, "used_main": used_main}


class _LinkExtractor(HTMLParser):
    def __init__(self, base_url):
        HTMLParser.__init__(self, convert_charrefs=True)
        self.base_url = base_url
        self.links = []
        self.href = None
        self.text = []

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        href = (dict(attrs).get("href") or "").strip()
        self.href = None
        if not href or href.lower().startswith(("#", "javascript:", "mailto:", "tel:")):
            return
        full = urllib.parse.urljoin(self.base_url, href)
        parts = urllib.parse.urlsplit(full)
        if parts.scheme in ("http", "https") and parts.netloc:
            self.href = urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, ""))
            self.text = []

    def handle_data(self, data):
        if self.href:
            self.text.append(data)

    def handle_endtag(self, tag):
        if tag != "a" or not self.href:
            return
        text = re.sub(r"\s+", " ", "".join(self.text)).strip()
        if not text:
            parts = urllib.parse.urlsplit(self.href)
            text = parts.netloc or parts.path.rsplit("/", 1)[-1] or "link"
        self.links.append({"url": self.href, "text": text[:100]})
        self.href = None


def extract_links(html, base_url, limit):
    parser = _LinkExtractor(base_url)
    try:
        parser.feed(html)
    except Exception:  # noqa: BLE001
        pass
    seen, unique = set(), []
    for link in parser.links:
        if link["url"] not in seen:
            seen.add(link["url"])
            unique.append(link)
            if len(unique) >= limit:
                break
    return unique
