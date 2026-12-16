import re
from collections import Counter

from bs4 import BeautifulSoup

from gemini_research.extract import extract, has_plain_brackets
from gemini_research.render import render

UI_STRINGS = ["Learn More", "Code snippet", "Download code", "Copy code", "Opens in a new window"]
LEAKS = ["katex", "hljs", "source-footnote", "sources-carousel", "<!--", "&lt;", "&gt;", "&amp;", "Learn More",
         "Download code", "Copy code", "mat-icon", "data-path-to-node"]
LIVE_H1 = ("Passive Network Detection of Port Scans and Host Sweeps: An Analytical Review of Telemetry, "
           "Statistical Scoring, and Operational Trade-Offs")


def outside_fences(md: str) -> list[str]:
    lines, fence = [], None
    for line in md.splitlines():
        m = re.match(r"^(`{3,}|\$\$)", line)
        if fence is None and m:
            fence = m.group(1)
            continue
        if fence is not None:
            if line.strip() == fence:
                fence = None
            continue
        lines.append(line)
    return lines


def ref_count(md: str) -> int:
    return len(re.findall(r"\[\^\d+\]", md)) - len(re.findall(r"^\[\^\d+\]: ", md, re.M))


def body(md: str) -> str:
    """Markdown without front matter."""
    return md.split("\n---\n", 1)[1] if md.startswith("---\n") else md


def heading_counts(md: str) -> Counter:
    return Counter(len(m.group(1)) for line in outside_fences(body(md)) if (m := re.match(r"^(#{1,6}) ", line)))


def expected_words(html: str) -> Counter:
    soup = BeautifulSoup(html, "lxml")
    node = soup.select_one("#extended-response-markdown-content")
    for m in node.select("[data-math]"):
        m.clear()
        m.append(m["data-math"])
    for junk in node.select("button, mat-icon, sources-carousel-inline, .code-block-decoration, .cdk-visually-hidden"):
        junk.decompose()
    text = node.get_text(" ")
    for ui in UI_STRINGS:
        text = text.replace(ui, " ")
    return Counter(re.findall(r"\w+", text))


# --- live fixture (signed-in capture; conversation URL is a placeholder) ---

def test_front_matter(live_md):
    head = live_md.split("\n---\n", 1)[0]
    assert live_md.startswith("---\n")
    assert "source_url: \"https://gemini.google.com/app/example" in head
    assert f"title: \"{LIVE_H1}\"" in head
    assert "captured_at: " in head


def test_live_headings(live_md):
    assert f"\n# {LIVE_H1}\n" in live_md
    counts = heading_counts(live_md)
    assert (counts[1], counts[2], counts[3], counts[4]) == (1, 8 + 2, 19, 3)


def test_live_tables(live_md):
    separators = [l for l in live_md.splitlines() if re.fullmatch(r"\|( --- \|)+", l)]
    assert len(separators) == 9
    assert "<p>" not in live_md


def test_live_math(live_html, live_md):
    soup = BeautifulSoup(live_html, "lxml")
    inline = [m["data-math"] for m in soup.select("#extended-response-markdown-content .math-inline")]
    display = [m["data-math"] for m in soup.select("#extended-response-markdown-content .math-block")]
    assert (len(inline), len(display)) == (104, 12)
    for tex in inline:
        assert f"${tex}$" in live_md, tex
    dedented = re.sub(r"^ +", "", live_md, flags=re.M)
    for tex in display:
        assert f"$$\n{tex}\n$$" in dedented, tex


def test_live_code_fence(live_md):
    fences = [l for l in live_md.splitlines() if re.match(r"^`{3,}\S*$", l)]
    assert len(fences) == 2
    assert "alert tcp $EXTERNAL_NET any -> $HOME_NET 3127" in live_md


def test_live_citations(live_md):
    assert ref_count(live_md) == 286
    defs = re.findall(r"^\[\^(\d+)\]: ", live_md, re.M)
    assert defs == [str(i) for i in range(1, 48)]
    line = next(l for l in live_md.splitlines() if l.startswith("[^2]: "))
    assert "(https://www.icir.org/vern/papers/portscan-oak04.pdf)" in line
    assert "Fast Portscan Detection Using Sequential Hypothesis Testing" in line
    assert "(icir.org)" in line


def test_live_unused_sources(live_md):
    section = live_md.split("## Sources consulted (not cited)\n", 1)[1].split("\n## ", 1)[0]
    items = [l for l in section.splitlines() if l.startswith("- [")]
    assert len(items) == 58


def test_live_sources_last(live_md):
    assert live_md.index("## Sources consulted (not cited)") < live_md.index("\n## Sources\n")
    assert live_md.rstrip().splitlines()[-1].startswith("[^47]: ")


def test_live_link_blocks(live_md):
    for url in ["https://www.unb.ca/cic/datasets/ids-2017.html", "https://www.unb.ca/cic/datasets/ids-2018.html",
                "https://wiki.wireshark.org/SampleCaptures", "https://mawi.wide.ad.jp/mawi/"]:
        assert f"]({url})" in live_md


def test_live_lists(live_md):
    assert "1. **Packet Sampling Asymmetry in Flow Records:** High-throughput" in live_md
    assert re.search(r"^- If \$S_N \\ge \\ln\(B\)\$", live_md, re.M)
    assert re.search(r"^ {2,}- ", live_md, re.M), "nested list lost"


def test_live_no_word_loss(live_html, live_md):
    missing = expected_words(live_html) - Counter(re.findall(r"\w+", live_md))
    assert not missing, dict(list(missing.items())[:20])


def prose(md: str) -> str:
    """Report prose only: no fences, no source sections."""
    text = "\n".join(outside_fences(body(md)))
    return re.split(r"^## Sources", text, flags=re.M)[0]


def test_live_no_ui_leak(live_md):
    for leak in LEAKS:
        assert leak not in prose(live_md), leak


def test_live_citation_indexes_resolve(live_html, live_md):
    soup = BeautifulSoup(live_html, "lxml")
    used = soup.select("deep-research-source-lists .used-sources browse-web-item")
    idx = {int(s["data-turn-source-index"]) for s in soup.select("#extended-response-markdown-content sup[data-turn-source-index]")}
    assert min(idx) >= 1 and max(idx) <= len(used)
    defined = {int(n) for n in re.findall(r"^\[\^(\d+)\]: ", live_md, re.M)}
    assert idx <= defined


def test_live_source_urls_are_direct(live_md):
    defs = re.findall(r"^\[\^\d+\]: .*$", live_md, re.M)
    assert defs and not any("google.com/url" in d for d in defs)


def test_no_warnings_on_fixtures(live_html, nosources_html, caplog):
    with caplog.at_level("WARNING", logger="gemini_research.extract"):
        extract(live_html)
        extract(nosources_html)
    assert not caplog.records, [r.getMessage() for r in caplog.records]


def test_prose_escaping():
    html = ('<div id="extended-response-markdown-content"><p>costs $5 and $10 * 2 via `x` &lt;tag&gt;</p>'
            '<table><tr><th>a</th></tr><tr><td>x | y <span class="math-inline" data-math="|x|"></span></td></tr>'
            '</table></div>')
    md = extract(html)
    assert "costs \\$5 and \\$10 \\* 2 via \\`x\\` \\<tag>" in md
    assert "| x \\| y $\\vert{}x\\vert{}$ |" in md


# --- synthetic fixture (report node only, no source list) ---

def test_no_source_list_uses_plain_markers(nosources_md):
    assert "Field notes[1]. More notes[2]." in nosources_md
    assert "[^" not in nosources_md
    assert "## Sources" not in nosources_md
    assert "http://" not in nosources_md and "https://" not in nosources_md


def test_wrapper_document_same_output(nosources_html, nosources_md):
    wrapped = f"<html><body><nav>Sign in</nav>{nosources_html}<footer>x</footer></body></html>"
    assert extract(wrapped) == nosources_md


def test_table_block_renders_without_warning(caplog):
    html = """<div id="extended-response-markdown-content">
      <table-block class="enable-luminous-table-block">
        <div class="table-footer"><gem-popover class="ng-star-inserted"></gem-popover></div>
        <table><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr></table>
      </table-block>
    </div>"""
    with caplog.at_level("WARNING", logger="gemini_research.extract"):
        md = extract(html)
    assert "| A | B |" in md and "| 1 | 2 |" in md
    assert not caplog.records, [r.getMessage() for r in caplog.records]


def test_unbound_brackets_stay_unlinked(caplog):
    html = """<div id="extended-response-markdown-content"><p>Claim [1, 2] and [3].</p></div>
    <deep-research-source-lists><div class="source-list unused-sources">
      <browse-web-item><a href="https://example.com/a"></a>
        <span data-test-id="sub-title">Other page</span>
        <span data-test-id="domain-name">example.com</span>
      </browse-web-item>
    </div></deep-research-source-lists>"""
    with caplog.at_level("WARNING", logger="gemini_research.extract"):
        md = extract(html)
    assert "Claim [1, 2] and [3]." in md
    assert "[^" not in md
    assert "https://example.com/a" in md
    assert any("no source chips" in r.getMessage() for r in caplog.records)

    chipped = """<div id="extended-response-markdown-content">
      <p>Claim [9]<sup data-turn-source-index="1"></sup></p></div>"""
    caplog.clear()
    with caplog.at_level("WARNING", logger="gemini_research.extract"):
        extract(chipped)
    assert not caplog.records, [r.getMessage() for r in caplog.records]


def test_prose_bibliography_links_matching_brackets(caplog):
    html = """<div id="extended-response-markdown-content">
      <p>Claim [1, 2] and <code>[1]</code> and [1, 9].</p>
      <p><span class="math-inline" data-math="[1]"></span></p>
      <pre><code>[1] keep</code></pre>
      <h2>Consulted</h2>
      <ul><li><p>https://example.com/note (mirror)</p></li></ul>
      <h2>Sources</h2>
      <p>[1] https://example.com/a: Alpha &lt;img src=x onerror=alert(1)&gt;.
         [2] https://example.com/b_c: Beta [9] mention.
         [3] https://example.com/&lt;x&gt;: dropped.</p>
    </div>"""
    with caplog.at_level("WARNING", logger="gemini_research.extract"):
        md = extract(html)
    assert not caplog.records, [r.getMessage() for r in caplog.records]
    assert "Claim [^1][^2] and `[1]` and [1, 9]." in md
    assert "$[1]$" in md
    assert "```\n[1] keep\n```" in md
    assert "https://example.com/note" in md
    assert "example.com/<x>" not in md and "example.com/&lt;x&gt;" not in md
    assert md.count("https://example.com/a") == 1
    assert "](https://example.com/b_c)" in md
    assert "[^1]: " in md and "[^2]: " in md
    assert "[^3]" not in md and "[^9]" not in md
    assert "\\<img src=x onerror=alert(1)>" in md
    page = render(md)
    assert '<sup class="cite"><a href="#src-1">1</a></sup>' in page
    assert '<sup class="cite"><a href="#src-2">2</a></sup>' in page
    sources = page.split('<ol class="sources">', 1)[1].split("</ol>", 1)[0]
    assert "<img" not in sources
    assert "onerror=alert(1)" in sources


def test_sources_heading_without_urls_stays_plain(caplog):
    html = """<div id="extended-response-markdown-content">
      <p>Claim [1].</p>
      <h2>Sources</h2>
      <p>No numbered urls here.</p>
    </div>"""
    with caplog.at_level("WARNING", logger="gemini_research.extract"):
        md = extract(html)
    assert "Claim [1]." in md
    assert "[^" not in md
    assert "No numbered urls here." in md
    assert any("no source chips" in r.getMessage() for r in caplog.records)


def test_used_sources_win_over_prose_bibliography():
    html = """<div id="extended-response-markdown-content">
      <p>Claim [1].</p>
      <h2>Sources</h2>
      <p>[1] https://example.com/prose: From the paragraph.</p>
    </div>
    <deep-research-source-lists><div class="source-list used-sources">
      <browse-web-item><a href="https://example.com/used"></a>
        <span data-test-id="sub-title">Used page</span>
        <span data-test-id="domain-name">example.com</span>
      </browse-web-item>
    </div></deep-research-source-lists>"""
    md = extract(html)
    assert "https://example.com/used" in md
    assert "https://example.com/prose" in md
    assert "Claim [1]." in md
    assert "[^1]: " in md


def test_hostile_source_text_is_escaped():
    html = """<div id="extended-response-markdown-content"><p>See
      <a href="javascript:alert(1)">click</a>
      <a href="https://safe.example/a">x](https://evil.test/z)</a>
      <a href="JavaScript:alert(1)">js</a></p></div>
    <deep-research-source-lists><div class="source-list used-sources">
      <browse-web-item><a href="https://ex.com/a"></a>
        <span data-test-id="sub-title">&lt;img src=x onerror=alert(1)&gt;</span>
        <span data-test-id="domain-name">&lt;svg/onload=alert(1)&gt;</span>
      </browse-web-item>
    </div></deep-research-source-lists>"""
    md = extract(html)
    assert "](javascript:" not in md.lower()
    assert r"[\<img src=x onerror=alert(1)>]" in md
    assert r"(\<svg/onload=alert(1)>)" in md
    assert "<img" not in md.replace("\\<", "")
    assert r"\](https://evil.test/z)" in md
    assert "](https://safe.example/a)" in md
    assert "onerror" not in md.split("## Sources", 1)[0]


def test_math_dollars_cannot_close():
    html = """<div id="extended-response-markdown-content"><p>
      <span class="math-inline" data-math="x$![](https://evil.test/p.png)"></span>
      <span class="math-inline" data-math="x$[t](javascript:alert(1))"></span>
    </p></div>"""
    md = extract(html)
    assert r"$x\$![](https://evil.test/p.png)$" in md
    assert r"$x\$[t](javascript:alert(1))$" in md
    cell = """<div id="extended-response-markdown-content"><table>
      <tr><th>h</th></tr><tr><td><span class="math-inline" data-math="a$|b|"></span></td></tr>
    </table></div>"""
    assert r"$a\$\vert{}b\vert{}$" in extract(cell)


def test_non_digit_citation_omitted():
    html = """<div id="extended-response-markdown-content"><p>Hi
      <sup data-turn-source-index="1&gt;&lt;img src=x onerror=alert(1)&gt;"></sup>
    </p></div>
    <deep-research-source-lists><div class="source-list used-sources">
      <browse-web-item><a href="https://ex.com/a"></a>
        <span data-test-id="sub-title">T</span>
        <span data-test-id="domain-name">ex.com</span>
      </browse-web-item>
    </div></deep-research-source-lists>"""
    md = extract(html)
    assert "<img" not in md and "onerror" not in md
    assert "[^1><" not in md


def test_linkless_used_source_keeps_slot():
    html = """<div id="extended-response-markdown-content"><p>A
      <sup data-turn-source-index="1"></sup> B<sup data-turn-source-index="2"></sup></p></div>
    <deep-research-source-lists><div class="source-list used-sources">
      <browse-web-item><span data-test-id="sub-title">First</span></browse-web-item>
      <browse-web-item><a href="https://second.example/p"></a>
        <span data-test-id="sub-title">Second</span>
        <span data-test-id="domain-name">second.example</span>
      </browse-web-item>
    </div></deep-research-source-lists>"""
    md = extract(html)
    line1 = next(l for l in md.splitlines() if l.startswith("[^1]: "))
    line2 = next(l for l in md.splitlines() if l.startswith("[^2]: "))
    assert line1.startswith("[^1]: First")
    assert "](" not in line1
    assert "https://second.example/p" in line2
    assert "https://second.example/p" not in line1


def test_code_fence_keeps_footnote_without_sources():
    html = """<div id="extended-response-markdown-content">
      <code-block><pre><code data-test-id="code-content">keep [^7] literal</code></pre></code-block>
      <p>Note<sup data-turn-source-index="3"></sup></p>
    </div>"""
    md = extract(html)
    assert "keep [^7] literal" in md
    assert "Note[3]" in md
    assert "Note[^3]" not in md


def test_table_without_th_keeps_all_rows():
    html = """<div id="extended-response-markdown-content"><table>
      <tr><td>r1</td><td>r2</td></tr>
      <tr><td>r3</td><td>r4</td></tr>
    </table></div>"""
    md = extract(html)
    lines = [l for l in md.splitlines() if l.startswith("|")]
    assert lines[1].startswith("| ---")
    assert "r1" not in lines[0]
    assert "r1" in lines[2] and "r3" in lines[3]


def test_plain_brackets_skip_code_and_katex():
    assert not has_plain_brackets('<p>see <code>[200]</code> and <pre>[3]</pre></p>')
    katex = ('<span class="math-inline" data-math="[0,1]">'
             '<span class="katex"><span class="katex-mathml">[0,1]</span></span></span>')
    assert not has_plain_brackets(katex)
    assert has_plain_brackets("<p>Claim [1, 2] and [3].</p>")
