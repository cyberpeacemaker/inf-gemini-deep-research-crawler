import re

import pytest
from bs4 import BeautifulSoup

from gemini_research.extract import extract
from gemini_research.render import render


@pytest.fixture(scope="module")
def live_page(live_md):
    return render(live_md)


@pytest.fixture(scope="module")
def nosources_page(nosources_md):
    return render(nosources_md)


def _href_scheme(href: str) -> str:
    return href.split(":", 1)[0].lower() if ":" in href else ""


def assert_inert(page: str) -> None:
    soup = BeautifulSoup(page, "lxml")
    assert not soup.select("[onerror], [onload]")
    assert not soup.select("img[src^='http'], img[src^='https']")
    for tag in soup.select("[href]"):
        scheme = _href_scheme(tag["href"])
        assert scheme not in {"javascript", "data"}, tag["href"]


def test_offline(live_page):
    soup = BeautifulSoup(live_page, "lxml")
    assert not soup.select("link[href], script[src]")
    for style in soup.find_all("style"):
        assert not re.search(r"url\((?!data:)", style.get_text()), "external url() in CSS"
    assert_inert(live_page)


def test_katex_inlined(live_page):
    assert ".katex{" in live_page or ".katex {" in live_page
    assert "data:font/woff2;base64," in live_page
    assert "katex.render(" in live_page


def test_math_nodes(live_page):
    soup = BeautifulSoup(live_page, "lxml")
    assert len(soup.select(".math.inline")) == 104
    assert len(soup.select(".math.block")) == 12


def test_title_and_meta(live_page):
    soup = BeautifulSoup(live_page, "lxml")
    assert soup.title.get_text().startswith("Passive Network Detection of Port Scans")
    assert soup.select_one('a[href^="https://gemini.google.com/app/example"]')


def test_toc(live_page):
    soup = BeautifulSoup(live_page, "lxml")
    toc = soup.select("nav.toc a[href^='#']")
    assert len(toc) >= 8 + 19
    for a in toc:
        assert soup.find(id=a["href"][1:]), a["href"]


def test_citations_link_to_sources(live_page):
    soup = BeautifulSoup(live_page, "lxml")
    cites = soup.select("sup.cite a")
    assert len(cites) == 286
    for a in cites:
        assert soup.find(id=a["href"][1:]), a["href"]
    src = soup.find(id="src-2")
    assert src.select_one('a[href="https://www.icir.org/vern/papers/portscan-oak04.pdf"]')
    assert len(soup.select("ol.sources > li")) == 47


def test_tables_and_code(live_page):
    soup = BeautifulSoup(live_page, "lxml")
    assert len(soup.select("table")) == 9
    assert "alert tcp $EXTERNAL_NET" in soup.select_one("pre code").get_text()


def test_external_links_new_tab(live_page):
    soup = BeautifulSoup(live_page, "lxml")
    for a in soup.select("main a[href^='http']"):
        assert a.get("target") == "_blank", a["href"]


def test_toc_strips_citations():
    md = "# T\n\n## Heading one[^1]\n\n## Rate $\\lambda$\n\ntext\n\n[^1]: [s](https://x.y)\n"
    soup = BeautifulSoup(render(md), "lxml")
    links = soup.select("nav.toc a")
    assert [a.get_text() for a in links] == ["Heading one", "Rate \\lambda"]
    assert links[0]["href"] == "#heading-one"
    assert soup.find(id="heading-one").select_one("sup.cite a[href='#src-1']")


def test_hostile_report_is_inert():
    html = """<html><head>
      <meta name="gemini-source-url" content="JavaScript:alert(1)">
      <meta name="gemini-page-title" content="T">
      </head><body>
      <div id="extended-response-markdown-content"><p>See
        <span class="math-inline" data-math="x$![](https://evil.test/p.png)"></span>
        <span class="math-inline" data-math="x$[t](javascript:alert(1))"></span>
        <a href="https://safe.example/a">x](https://evil.test/z)</a></p></div>
      <deep-research-source-lists><div class="source-list used-sources">
        <browse-web-item><a href="https://ex.com/a"></a>
          <span data-test-id="sub-title">&lt;img src=x onerror=alert(1)&gt;</span>
          <span data-test-id="domain-name">ex.com</span>
        </browse-web-item>
      </div></deep-research-source-lists>
    </body></html>"""
    page = render(extract(html))
    assert_inert(page)
    soup = BeautifulSoup(page, "lxml")
    assert soup.find("img") is None
    assert soup.select_one('a[href="https://safe.example/a"]')
    assert not soup.select_one('a[href^="JavaScript:"], a[href^="javascript:"]')
    data = render('---\nsource_url: "data:text/html,<script>alert(1)</script>"\n---\n\n# T\n')
    assert_inert(data)
    assert 'href="data:' not in data.lower()


def test_equation_label_is_not_markup():
    page = render('$$\nx\n$$ ("><svg/onload=alert(1)>)\n')
    soup = BeautifulSoup(page, "lxml")
    assert soup.find("svg") is None
    assert not soup.select("[onload]")
    assert 'id=""><svg' not in page


def test_two_block_cell_has_br():
    html = """<div id="extended-response-markdown-content"><table>
      <tr><td><p>one</p><p>two</p></td></tr>
    </table></div>"""
    soup = BeautifulSoup(render(extract(html)), "lxml")
    assert soup.select_one("td br")


def test_citations_without_sources(nosources_page):
    soup = BeautifulSoup(nosources_page, "lxml")
    assert "Field notes[1]" in soup.get_text()
    assert not soup.select("sup.cite")
    assert not soup.select("ol.sources")
