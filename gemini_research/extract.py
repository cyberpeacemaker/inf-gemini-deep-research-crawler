"""Convert a captured Gemini Deep Research DOM into lossless markdown."""

import json
import logging
import re
from dataclasses import dataclass
from urllib.parse import unquote, urlparse

from bs4 import BeautifulSoup, Comment, NavigableString, Tag

log = logging.getLogger(__name__)

REPORT_SELECTOR = "#extended-response-markdown-content"
SKIP_TAGS = {"button", "mat-icon", "gem-icon", "gem-icon-button", "gem-popover", "sources-carousel-inline",
             "sources-carousel", "script", "style", "img", "svg"}
SKIP_CLASSES = {"cdk-visually-hidden", "code-block-decoration", "katex"}
BLOCK_TAGS = {"p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "table", "blockquote", "hr",
              "pre", "code-block", "section"}
TRANSPARENT_TAGS = {"span", "response-element", "link-block", "sup", "source-footnote", "div", "section",
                    "code-block", "thead", "tbody", "tr", "td", "th", "sub", "u", "mark", "table-block"}
FENCE_LANG = {"Splunk SPL": "spl", "YAML": "yaml"}
TEXT_ESCAPE = re.compile(r"([\\*$`<~_])")
INLINE_MATH_RE = re.compile(r"((?<!\\)\$(?:\\.|[^$\\])+?(?<!\\)\$)")
CITE_RE = re.compile(r"\[\^\d+\]")
# Private-use separator. render() turns it into <br> after MarkdownIt, which has html disabled.
BR = "\uE000"
PLAIN_CITE_RE = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")
_CITE_SKIP_TAGS = {"code", "pre", "code-block"}


@dataclass
class Source:
    title: str
    url: str
    domain: str
    note: str = ""


# [n] https://host/path: note   repeated in one Sources block. Note stops before the next entry.
_BIB_ENTRY_RE = re.compile(
    r"\[(\d+)\]\s+(https?://[^\s]+?):\s+(\S.*?)(?=\s+\[\d+\]\s+https?://|$)"
)
_BIB_HEADING_RE = re.compile(r"#{1,6} Sources")
_BIB_BLOCK_RE = re.compile(r"(?:[-*]\s+)?\[\d+\] https?://")
_CITE_SPLIT_RE = re.compile(r"(`+[^`]*`+|\$\$(?:\\.|[^$])+?\$\$|\$(?:\\.|[^$\\])+?\$)")


def extract(html: str) -> str:
    soup = BeautifulSoup(html, "lxml")
    report = soup.select_one(REPORT_SELECTOR)
    if report is None:
        raise ValueError(f"{REPORT_SELECTOR} not found")
    for comment in report.find_all(string=lambda s: isinstance(s, Comment)):
        comment.extract()
    chips = report.select("source-footnote, sup[data-turn-source-index]")
    lists = soup.select_one("deep-research-source-lists")
    used = _sources(lists, "used-sources", keep_linkless=True) if lists is not None else []
    # Chips and the used-sources list are Gemini's binding. The prose Sources list is a fallback.
    bib = {} if chips or used else prose_bibliography(report)
    if not chips and not used and not bib and has_plain_brackets(report):
        log.warning("prose has bracket citations but Gemini attached no source chips; leaving them unlinked")

    blocks = _blocks(report, footnote=bool(used))
    if bib:
        blocks = _apply_bibliography(blocks, bib)
    parts = [_front_matter(soup, report), *blocks]

    if lists is not None:
        unused = _sources(lists, "unused-sources")
        if unused:
            parts.append("## Sources consulted (not cited)")
            parts.append("\n".join(f"- {_source_line(s)}" for s in unused))
        if used:
            parts.append("## Sources")
            parts.append("\n".join(f"[^{i}]: {_source_line(s)}" for i, s in enumerate(used, 1)))
    if bib:
        parts.append("## Sources")
        parts.append(_bib_definitions(bib))
    return "\n\n".join(p for p in parts if p) + "\n"


# --- front matter and sources ---

def _front_matter(soup: BeautifulSoup, report: Tag) -> str:
    def meta(name: str) -> str | None:
        tag = soup.find("meta", attrs={"name": name})
        return tag["content"] if tag and tag.get("content") else None

    h1 = report.find("h1")
    fields = {
        "source_url": meta("gemini-source-url"),
        "title": _collapse(h1.get_text(" ")) if h1 else meta("gemini-page-title"),
        "page_title": meta("gemini-page-title"),
        "captured_at": meta("gemini-captured-at"),
    }
    lines = [f"{k}: {json.dumps(v, ensure_ascii=False)}" for k, v in fields.items() if v]
    return "---\n" + "\n".join(lines) + "\n---" if lines else ""


def _sources(lists: Tag, cls: str, keep_linkless: bool = False) -> list[Source]:
    container = lists.select_one(f".source-list.{cls}")
    if container is None:
        return []
    out = []
    for item in container.select("browse-web-item"):
        a = item.select_one("a[href]")
        domain = item.select_one("[data-test-id=domain-name]")
        title = item.select_one("[data-test-id=sub-title]")
        domain_text = _collapse(domain.get_text(" ")) if domain else ""
        title_text = _collapse(title.get_text(" ")) if title else ""
        if a is None:
            log.warning("source item without link: %s", _collapse(item.get_text(" "))[:80])
            if keep_linkless:
                out.append(Source(title=title_text or domain_text or "source", url="", domain=domain_text))
            continue
        out.append(Source(title=title_text or domain_text or a["href"], url=a["href"], domain=domain_text))
    return out


def http_href(url: str) -> str | None:
    """Return url when its scheme is http or https and it can be an href."""
    if not isinstance(url, str):
        return None
    candidate = url.strip()
    if not candidate or re.search(r"[\s<>]", candidate):
        return None
    parsed = urlparse(candidate)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return None
    return candidate


def prose_bibliography(report: Tag) -> dict[int, Source]:
    """Map `[n] https://…: note` entries under a heading whose text is exactly Sources."""
    found: dict[int, Source] = {}
    for heading in report.find_all(["h1", "h2", "h3", "h4", "h5", "h6"]):
        if _collapse(heading.get_text(" ")) != "Sources":
            continue
        chunks = []
        sib = heading.find_next_sibling()
        while isinstance(sib, Tag) and not re.fullmatch(r"h[1-6]", sib.name or ""):
            chunks.append(sib.get_text(" "))
            sib = sib.find_next_sibling()
        found = _parse_bib(_collapse(" ".join(chunks)))
        if found:
            return found
    return found


def _parse_bib(text: str) -> dict[int, Source]:
    out: dict[int, Source] = {}
    for num, url, note in _BIB_ENTRY_RE.findall(text):
        n = int(num)
        href = http_href(url)
        if href is None or n in out:
            continue
        domain = urlparse(href).netloc.removeprefix("www.")
        name = unquote(urlparse(href).path.rstrip("/").rsplit("/", 1)[-1])
        out[n] = Source(title=name or domain or href, url=href, domain=domain, note=_collapse(note))
    return out


def _apply_bibliography(blocks: list[str], bib: dict[int, Source]) -> list[str]:
    keys = set(bib)
    out = []
    i = 0
    while i < len(blocks):
        nxt = blocks[i + 1] if i + 1 < len(blocks) else ""
        if _BIB_HEADING_RE.fullmatch(blocks[i]) and _BIB_BLOCK_RE.match(nxt):
            i += 1
            while i < len(blocks) and not blocks[i].startswith("#"):
                i += 1
            continue
        out.append(_link_cites(blocks[i], keys))
        i += 1
    return out


def _link_cites(text: str, keys: set[int]) -> str:
    if text.startswith("```") or text.startswith("$$"):
        return text
    parts = _CITE_SPLIT_RE.split(text)

    def repl(m: re.Match) -> str:
        nums = [int(n) for n in re.split(r"\s*,\s*", m.group(1))]
        if any(n not in keys for n in nums):
            return m.group(0)
        return "".join(f"[^{n}]" for n in nums)

    return "".join(part if i % 2 else PLAIN_CITE_RE.sub(repl, part) for i, part in enumerate(parts))


def _bib_label(text: str) -> str:
    escaped = TEXT_ESCAPE.sub(r"\\\1", text).replace("![", "!\\[")
    return escaped.replace("[", "\\[").replace("]", "\\]")


def _bib_definitions(bib: dict[int, Source]) -> str:
    lines = []
    for n in sorted(bib):
        s = bib[n]
        dest = _destination(s.url)
        linked = f"[{_bib_label(s.title)}]({dest})" if dest else _bib_label(s.title)
        line = f"[^{n}]: {linked} ({_md_plain(s.domain)})"
        if s.note:
            line += " " + _bib_label(s.note)
        lines.append(line)
    return "\n".join(lines)


def has_plain_brackets(node) -> bool:
    """True when prose has [1] or [1, 2] outside code and KaTeX. `node` is HTML or a tag."""
    if isinstance(node, str):
        soup = BeautifulSoup(node, "lxml")
        node = soup.select_one(REPORT_SELECTOR) or soup.body or soup
    for text in node.find_all(string=True):
        if not PLAIN_CITE_RE.search(str(text)) or _cite_text_excluded(text):
            continue
        return True
    return False


def _cite_text_excluded(text: NavigableString) -> bool:
    for parent in text.parents:
        if not isinstance(parent, Tag):
            continue
        if parent.name in _CITE_SKIP_TAGS:
            return True
        if "katex" in (parent.get("class") or []) or parent.has_attr("data-math"):
            return True
    return False


def _destination(url: str) -> str | None:
    href = http_href(url)
    if href is None:
        return None
    if re.search(r"[()]", href):
        return f"<{href}>"
    return href


def _link_label(text: str) -> str:
    """Escape a raw label. Prose keeps literal [n]; labels must not close the link or open HTML."""
    return text.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]").replace("<", "\\<")


def _md_plain(text: str) -> str:
    return text.replace("\\", "\\\\").replace("<", "\\<")


def _guard_link_text(text: str) -> str:
    """Escape ] in pre-rendered link text, leaving [^n] closers in place."""
    cites: list[str] = []

    def hold(m: re.Match) -> str:
        cites.append(m.group(0))
        return f"\uE001{len(cites) - 1}\uE001"

    protected = CITE_RE.sub(hold, text).replace("]", "\\]")
    for i, cite in enumerate(cites):
        protected = protected.replace(f"\uE001{i}\uE001", cite)
    return protected


def _link(s: Source) -> str:
    text = _link_label(s.title)
    dest = _destination(s.url)
    if dest is None:
        return text
    return f"[{text}]({dest})"


def _source_line(s: Source) -> str:
    return f"{_link(s)} ({_md_plain(s.domain)})"


# --- block rendering ---

def _is_skipped(node: Tag) -> bool:
    if node.name in SKIP_TAGS:
        return True
    classes = set(node.get("class") or [])
    return bool(classes & SKIP_CLASSES) and "math-inline" not in classes and "math-block" not in classes


def _is_block(node: Tag) -> bool:
    if "math-block" in (node.get("class") or []):
        return True
    if node.name in BLOCK_TAGS:
        return True
    return node.find(BLOCK_TAGS) is not None


def _blocks(node: Tag, footnote: bool) -> list[str]:
    out: list[str] = []
    buf: list[str] = []

    def flush():
        text = _collapse("".join(buf))
        buf.clear()
        if text:
            out.append(text)

    for child in node.children:
        if isinstance(child, NavigableString):
            buf.append(_text(child))
        elif isinstance(child, Tag) and not _is_skipped(child) and _is_block(child):
            flush()
            out.extend(_block(child, footnote))
        elif isinstance(child, Tag):
            buf.append(_inline(child, footnote))
    flush()
    return out


def _tex(raw: str) -> str:
    """Escape a bare $ so data-math cannot close the delimiter around it."""
    return re.sub(r"(?<!\\)\$", r"\\$", raw.strip())


def _block(node: Tag, footnote: bool) -> list[str]:
    name = node.name
    classes = node.get("class") or []
    if "math-block" in classes:
        return [f"$$\n{_tex(node['data-math'])}\n$$"]
    if re.fullmatch(r"h[1-6]", name):
        return [f"{'#' * int(name[1])} {_collapse(_inline_children(node, footnote))}"]
    if name == "p":
        return _blocks(node, footnote)
    if name in ("ul", "ol"):
        return [_list(node, footnote)]
    if name == "table":
        return [_table(node, footnote)]
    if name == "code-block":
        return [_code_block(node)]
    if name == "pre":
        return [_fence(node.get_text(), "")]
    if name == "hr":
        return ["---"]
    if name == "blockquote":
        inner = "\n\n".join(_blocks(node, footnote))
        return ["\n".join("> " + l if l else ">" for l in inner.splitlines())]
    if name not in TRANSPARENT_TAGS:
        log.warning("unknown block tag <%s>, rendering children", name)
    return _blocks(node, footnote)


def _list(node: Tag, footnote: bool) -> str:
    ordered = node.name == "ol"
    start = int(node.get("start") or 1)
    items = []
    for i, li in enumerate(node.find_all("li", recursive=False)):
        marker = f"{start + i}. " if ordered else "- "
        pad = " " * len(marker)
        parts = _blocks(li, footnote) or [""]
        body = "\n\n".join(parts)
        lines = body.splitlines() or [""]
        items.append(marker + lines[0] + "".join("\n" + (pad + l if l else "") for l in lines[1:]))
    loose = any("\n\n" in it for it in items)
    return ("\n\n" if loose else "\n").join(items)


def _table(node: Tag, footnote: bool) -> str:
    trs = node.find_all("tr")
    rows = []
    for tr in trs:
        cells = [_cell(td, footnote) for td in tr.find_all(["th", "td"], recursive=False)]
        rows.append(cells)
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    if trs[0].find("th", recursive=False):
        header, body = rows[0], rows[1:]
    else:
        header, body = [""] * width, rows
    lines = ["| " + " | ".join(header) + " |", "|" + " --- |" * width]
    lines += ["| " + " | ".join(r) + " |" for r in body]
    return "\n".join(lines)


def _cell(td: Tag, footnote: bool) -> str:
    parts = []
    for block in _blocks(td, footnote):
        block = re.sub(r"\$\$\n(.*?)\n\$\$", lambda m: f"${m.group(1)}$", block, flags=re.S)
        parts.append(_collapse(block.replace("\n", " ")))
    pieces = INLINE_MATH_RE.split(BR.join(parts))
    return "".join(p.replace("|", "\\vert{}") if i % 2 else p.replace("|", "\\|") for i, p in enumerate(pieces))


def _code_block(node: Tag) -> str:
    label_el = node.select_one(".code-block-decoration span")
    label = _collapse(label_el.get_text()) if label_el else ""
    code = node.select_one("code[data-test-id=code-content]") or node.select_one("pre code") or node.select_one("pre")
    return _fence(code.get_text() if code else "", FENCE_LANG.get(label, ""))


def _fence(code: str, lang: str) -> str:
    code = code.rstrip("\n")
    longest = max((len(m) for m in re.findall(r"`+", code)), default=0)
    ticks = "`" * max(3, longest + 1)
    return f"{ticks}{lang}\n{code}\n{ticks}"


# --- inline rendering ---

def _cite(raw: str, footnote: bool) -> str:
    if not re.fullmatch(r"\d+", raw):
        return ""
    return f"[^{raw}]" if footnote else f"[{raw}]"


def _inline_children(node: Tag, footnote: bool) -> str:
    out = []
    for child in node.children:
        if isinstance(child, NavigableString):
            out.append(_text(child))
        elif isinstance(child, Tag):
            out.append(_inline(child, footnote))
    return "".join(out)


def _inline(node: Tag, footnote: bool) -> str:
    if _is_skipped(node):
        return ""
    name = node.name
    classes = node.get("class") or []
    if "math-inline" in classes or "math-block" in classes:
        return f"${_tex(node['data-math'])}$"
    if name == "source-footnote":
        sup = node.find("sup", attrs={"data-turn-source-index": True})
        return _cite(str(sup["data-turn-source-index"]), footnote) if sup else ""
    if name == "sup" and node.get("data-turn-source-index"):
        return _cite(str(node["data-turn-source-index"]), footnote)
    if name in ("b", "strong"):
        return _wrap("**", _inline_children(node, footnote))
    if name in ("i", "em"):
        return _wrap("*", _inline_children(node, footnote))
    if name == "code":
        return _code_span(node.get_text())
    if name == "a" and node.get("href"):
        inner = _collapse(_inline_children(node, footnote))
        text = _guard_link_text(inner) if inner else _link_label(node["href"])
        dest = _destination(node["href"])
        return f"[{text}]({dest})" if dest else text
    if name == "br":
        return BR
    if name not in TRANSPARENT_TAGS:
        log.warning("unknown inline tag <%s>, rendering children", name)
    return _inline_children(node, footnote)


def _wrap(marker: str, s: str) -> str:
    core = s.strip()
    if not core:
        return s
    lead = s[: len(s) - len(s.lstrip())]
    trail = s[len(s.rstrip()):]
    return f"{' ' if lead else ''}{marker}{_collapse(core)}{marker}{' ' if trail else ''}"


def _code_span(text: str) -> str:
    text = re.sub(r"\s+", " ", text)
    longest = max((len(m) for m in re.findall(r"`+", text)), default=0)
    ticks = "`" * (longest + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{ticks}{pad}{text}{pad}{ticks}"


def _text(s: NavigableString) -> str:
    text = TEXT_ESCAPE.sub(r"\\\1", re.sub(r"\s+", " ", str(s)))
    return text.replace("![", "!\\[")


def _collapse(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()
