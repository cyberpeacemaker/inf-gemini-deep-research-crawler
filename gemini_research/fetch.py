"""Capture a Gemini Deep Research report from a signed-in browser profile."""

import json
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from bs4 import BeautifulSoup

REPORT_SELECTOR = "#extended-response-markdown-content"
DEFAULT_PROFILE = Path.home() / ".gemini-research" / "profile"
CONVERSATION_RE = re.compile(r"^/app/([0-9a-f]{8,128})/?$")

CAPTURE_JS = """() => {
  const report = document.querySelector('#extended-response-markdown-content');
  if (!report) return null;
  const sources = document.querySelector('deep-research-source-lists');
  const esc = s => s.replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;');
  return '<!DOCTYPE html>\\n<html><head><meta charset="utf-8">'
    + '<meta name="gemini-source-url" content="' + esc(location.href) + '">'
    + '<meta name="gemini-page-title" content="' + esc(document.title) + '">'
    + '<meta name="gemini-captured-at" content="' + new Date().toISOString() + '">'
    + '</head><body>\\n' + report.outerHTML + '\\n'
    + (sources ? sources.outerHTML : '') + '\\n</body></html>\\n';
}"""


class FetchError(Exception):
    def __init__(self, message: str, code: int = 1):
        super().__init__(message)
        self.code = code


@dataclass
class Capture:
    url: str
    html: str


def conversation_id(url: str) -> str | None:
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.username or parsed.password:
        return None
    if parsed.hostname != "gemini.google.com" or parsed.port not in (None, 443):
        return None
    match = CONVERSATION_RE.match(parsed.path)
    return match.group(1) if match else None


def classify_page(final_url: str, html: str) -> str:
    """Return 'ready', 'signed_out', or 'missing_report'."""
    if conversation_id(final_url) is None:
        return "signed_out"
    if BeautifulSoup(html, "lxml").select_one(REPORT_SELECTOR):
        return "ready"
    if re.search(r'aria-label="Sign in"|>\s*Sign in\s*<', html):
        return "signed_out"
    return "missing_report"


# Counts only. Readiness is sources_ready(); do not compare used and max_index here.
SOURCE_PROBE_JS = r"""() => {
  const report = document.querySelector('#extended-response-markdown-content');
  const used = document.querySelectorAll('deep-research-source-lists .used-sources browse-web-item a[href]').length;
  if (!report) return {max_index: null, used, plain: false, bib: false};
  const idx = [...report.querySelectorAll('sup[data-turn-source-index]')]
    .map(s => +s.getAttribute('data-turn-source-index'))
    .filter(n => Number.isFinite(n));
  const excluded = node => {
    for (let el = node.parentElement; el; el = el.parentElement) {
      if (el.matches('code, pre, code-block, .katex, [data-math]')) return true;
    }
    return false;
  };
  const re = /\[\d+(?:\s*,\s*\d+)*\]/;
  let plain = false;
  const walker = document.createTreeWalker(report, NodeFilter.SHOW_TEXT);
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    if (!excluded(n) && re.test(n.nodeValue)) { plain = true; break; }
  }
  let bib = false;
  for (const h of report.querySelectorAll('h1,h2,h3,h4,h5,h6')) {
    if ((h.textContent || '').replace(/\s+/g, ' ').trim() !== 'Sources') continue;
    let text = '';
    for (let el = h.nextElementSibling; el && !/^H[1-6]$/.test(el.tagName); el = el.nextElementSibling) {
      text += ' ' + (el.textContent || '');
    }
    if (/\[\d+\]\s+https?:\/\/\S+:\s+\S/.test(text)) { bib = true; break; }
  }
  return {max_index: idx.length ? Math.max(...idx) : null, used, plain, bib};
}"""
SOURCE_WAIT_S = 30


def sources_ready(max_index: int | None, used: int, plain: bool, bib: bool = False) -> bool:
    """Ready when chips are covered, the report lists `[n] https://…` itself, or nothing needs binding."""
    if max_index is None:
        return (not plain) or bib
    return used >= max_index


def _probe_signature(last: dict) -> tuple:
    max_index = last.get("max_index")
    return (
        None if max_index is None else int(max_index),
        int(last.get("used") or 0),
        bool(last.get("plain")),
        bool(last.get("bib")),
    )


def _wait_for_sources(page, timeout_s: float = SOURCE_WAIT_S, now=None, sleep=None) -> None:
    """Poll until two identical covered samples, or the timeout. Capture continues either way."""
    now = now or time.monotonic
    pause = sleep or (lambda ms: page.wait_for_timeout(ms))
    started = now()
    deadline = started + timeout_s
    last = {"max_index": None, "used": 0, "plain": False}
    previous = None
    ready = False
    while True:
        last = page.evaluate(SOURCE_PROBE_JS)
        signature = _probe_signature(last)
        covered = sources_ready(*signature)
        if covered and previous == signature:
            ready = True
            break
        previous = signature if covered else None
        if now() >= deadline:
            break
        pause(200)
    elapsed = now() - started
    if ready:
        label = "bibliography" if signature[0] is None and signature[3] else "sources"
        print(f"{label} ready in {elapsed:.1f}s", file=sys.stderr)
        return
    if last.get("max_index") is None and last.get("plain"):
        print("warning: prose has bracket citations but Gemini attached no source chips; "
              f"capturing anyway ({elapsed:.1f}s)", file=sys.stderr)
    else:
        print("warning: source list does not cover every citation index; "
              f"capturing anyway ({elapsed:.1f}s)", file=sys.stderr)


SETTLED_JS = """() => {
  if (!/^\\/app\\/[0-9a-f]{8,}/.test(location.pathname)) return true;
  const r = document.querySelector('#extended-response-markdown-content');
  return !!r && r.getAttribute('aria-busy') === 'false';
}"""
CHROME_PATHS = [
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
    Path.home() / r"AppData\Local\Google\Chrome\Application\chrome.exe",
    Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
    Path("/usr/bin/google-chrome"),
]


def find_chrome() -> Path:
    for path in CHROME_PATHS:
        if path.exists():
            return path
    raise FetchError("Google Chrome not found. Install Chrome or pass --chrome PATH")


def login(profile: Path = DEFAULT_PROFILE, chrome: Path | None = None) -> None:
    """Open plain Chrome (no automation flags, so Google allows sign-in) on the dedicated profile."""
    import subprocess

    profile.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen([str(chrome or find_chrome()), f"--user-data-dir={profile}", "--no-first-run",
                             "https://gemini.google.com/app"])
    print("Sign in to Google in the Chrome window, then close that window.")
    code = proc.wait()
    if code:
        raise FetchError(f"Chrome exited with status {code}")


def _require_conversation(final_url: str, requested: str) -> None:
    found = conversation_id(final_url)
    if found is None:
        raise FetchError("Not signed in. Run: python -m gemini_research login", 2)
    if found != requested:
        raise FetchError(f"Landed on a different conversation at {final_url}")


def _capture(page, url: str, timeout_s: int) -> str:
    """Drive an already-open page. Settle timeout still falls through to classify_page."""
    from playwright.sync_api import Error as PWError
    from playwright.sync_api import TimeoutError as PWTimeout

    requested = conversation_id(url)
    if requested is None:
        raise FetchError(f"Not a Gemini conversation URL: {url}")
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=timeout_s * 1000)
    except PWError as e:
        raise FetchError(f"Navigation failed: {e}") from e
    _require_conversation(page.url, requested)
    try:
        page.wait_for_function(SETTLED_JS, timeout=timeout_s * 1000)
    except PWTimeout:
        pass
    state = classify_page(page.url, page.content())
    if state == "signed_out":
        raise FetchError("Not signed in. Run: python -m gemini_research login", 2)
    if state != "ready":
        raise FetchError(f"Report node not found at {page.url} (state: {state})")
    try:
        page.wait_for_selector(REPORT_SELECTOR + '[aria-busy="false"]', timeout=timeout_s * 1000)
    except PWError as e:
        raise FetchError(f"Report did not finish loading: {e}") from e
    _wait_for_sources(page)
    _require_conversation(page.url, requested)
    html = page.evaluate(CAPTURE_JS)
    if not html:
        raise FetchError("Report node disappeared before capture")
    return html


def fetch(url: str, profile: Path = DEFAULT_PROFILE, headless: bool = False, timeout_s: int = 120) -> Capture:
    if conversation_id(url) is None:
        raise FetchError(f"Not a Gemini conversation URL: {url}")
    from playwright.sync_api import Error as PWError
    from playwright.sync_api import sync_playwright

    if not profile.exists():
        raise FetchError(f"Profile {profile} does not exist. Run: python -m gemini_research login", 2)
    with sync_playwright() as p:
        try:
            ctx = p.chromium.launch_persistent_context(str(profile), channel="chrome", headless=headless,
                                                       ignore_default_args=["--enable-automation"])
        except PWError as e:
            raise FetchError(f"Could not launch Chrome: {e}") from e
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            html = _capture(page, url, timeout_s)
        finally:
            ctx.close()
    return Capture(url=url, html=html)


def write_raw(capture: Capture, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "raw.html"
    path.write_text(capture.html, encoding="utf-8")
    return path


def write_meta(out_dir: Path, meta: dict) -> Path:
    path = out_dir / "meta.json"
    meta = {"written_at": datetime.now(timezone.utc).isoformat(), **meta}
    path.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path
