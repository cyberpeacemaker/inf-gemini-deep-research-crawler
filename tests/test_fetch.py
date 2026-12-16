import pytest
from playwright.sync_api import Error as PWError
from playwright.sync_api import TimeoutError as PWTimeout

from gemini_research.fetch import (
    CAPTURE_JS,
    SOURCE_PROBE_JS,
    FetchError,
    _capture,
    _wait_for_sources,
    classify_page,
    conversation_id,
    fetch,
    sources_ready,
)

REPORT = '<div id="extended-response-markdown-content" aria-busy="false"><h1>T</h1></div>'
SIGNED_OUT = '<html><body><button aria-label="Sign in">Sign in</button><h1>Meet Gemini</h1></body></html>'


def test_conversation_id():
    assert conversation_id("https://gemini.google.com/app/abcdef0123456789?utm_source=x") == "abcdef0123456789"
    assert conversation_id("https://gemini.google.com/app/abcdef0123456789/") == "abcdef0123456789"
    assert conversation_id("https://gemini.google.com/app?utm_source=x") is None
    for url in [
        "https://evil.example/app/abcdef0123456789",
        "https://gemini.google.com@evil.example/app/abcdef0123456789",
        "file:///app/abcdef0123456789",
        "http://gemini.google.com/app/abcdef0123456789",
        "https://gemini.google.com/app/abcdef0123456789/extra",
        "https://gemini.google.com:8443/app/abcdef0123456789",
    ]:
        assert conversation_id(url) is None, url


def test_ready():
    assert classify_page("https://gemini.google.com/app/abcdef0123456789", REPORT) == "ready"


def test_redirect_to_app_is_signed_out():
    assert classify_page("https://gemini.google.com/app?utm_source=x", "<html></html>") == "signed_out"


def test_sign_in_control_is_signed_out():
    assert classify_page("https://gemini.google.com/app/abcdef0123456789", SIGNED_OUT) == "signed_out"


def test_missing_report():
    assert classify_page("https://gemini.google.com/app/abcdef0123456789", "<html><body>chat</body></html>") == "missing_report"


def test_sources_ready_uses_max_index_not_chip_count():
    assert sources_ready(44, 47, False)  # network-scans: 286 chips, max 44, 47 used
    assert sources_ready(42, 42, True)  # chips covered; plain brackets do not delay
    assert sources_ready(None, 146, False)  # no chips and no brackets
    assert not sources_ready(None, 0, True)  # unbound prose brackets
    assert sources_ready(None, 0, True, True)  # report lists [n] https://… itself
    assert not sources_ready(10, 3, False)  # chips waiting on the used list


def test_id_string_is_not_ready():
    html = '<html><script>id="extended-response-markdown-content"</script><p>chat</p></html>'
    assert classify_page("https://gemini.google.com/app/abcdef0123456789", html) == "missing_report"


def test_report_node_off_conversation_is_signed_out():
    assert classify_page("https://gemini.google.com/app", REPORT) == "signed_out"


class _Clock:
    def __init__(self, *times):
        self.times = times
        self.i = 0

    def __call__(self):
        t = self.times[min(self.i, len(self.times) - 1)]
        self.i += 1
        return t


class _ProbePage:
    def __init__(self, samples):
        self.samples = samples
        self.n = 0

    def evaluate(self, js):
        sample = self.samples[min(self.n, len(self.samples) - 1)]
        self.n += 1
        return sample


def test_source_wait_debounce(capsys):
    covered = {"max_index": None, "used": 0, "plain": False}
    page = _ProbePage([covered, covered])
    _wait_for_sources(page, timeout_s=5, now=_Clock(0, 0, 0.4), sleep=lambda ms: None)
    assert page.n == 2
    assert "sources ready" in capsys.readouterr().err

    page = _ProbePage([covered])
    _wait_for_sources(page, timeout_s=1, now=_Clock(0, 10), sleep=lambda ms: None)
    assert page.n == 1
    assert "sources ready" not in capsys.readouterr().err

    bib = {"max_index": None, "used": 0, "plain": True, "bib": True}
    page = _ProbePage([bib, bib])
    _wait_for_sources(page, timeout_s=5, now=_Clock(0, 0, 0.4), sleep=lambda ms: None)
    assert "bibliography ready" in capsys.readouterr().err


class _Page:
    def __init__(self):
        self.url = "https://gemini.google.com/app/abcdef0123456789"
        self.goto_error = None
        self.settle_error = None
        self.selector_error = None
        self.html = REPORT
        self.captured = "<html>ok</html>"
        self.goto_timeout = None

    def goto(self, url, **kwargs):
        self.goto_timeout = kwargs.get("timeout")
        if self.goto_error:
            raise self.goto_error

    def wait_for_function(self, js, timeout):
        if self.settle_error:
            raise self.settle_error

    def content(self):
        return self.html

    def wait_for_selector(self, sel, timeout):
        if self.selector_error:
            raise self.selector_error

    def evaluate(self, js):
        if js == CAPTURE_JS:
            return self.captured
        assert js == SOURCE_PROBE_JS
        return {"max_index": None, "used": 0, "plain": False}

    def wait_for_timeout(self, ms):
        pass


def test_capture_navigation_errors():
    page = _Page()
    page.goto_error = PWTimeout("goto timed out")
    with pytest.raises(FetchError) as exc:
        _capture(page, "https://gemini.google.com/app/abcdef0123456789", 120)
    assert exc.value.code == 1

    page = _Page()
    page.selector_error = PWTimeout("selector timed out")
    with pytest.raises(FetchError) as exc:
        _capture(page, "https://gemini.google.com/app/abcdef0123456789", 120)
    assert exc.value.code == 1

    page = _Page()
    page.settle_error = PWTimeout("settled timed out")
    assert _capture(page, "https://gemini.google.com/app/abcdef0123456789", 120) == "<html>ok</html>"
    assert page.goto_timeout == 120000


def test_capture_rejects_wrong_landing():
    page = _Page()
    page.url = "https://accounts.google.com/signin"
    with pytest.raises(FetchError) as exc:
        _capture(page, "https://gemini.google.com/app/abcdef0123456789", 120)
    assert exc.value.code == 2

    page = _Page()
    page.url = "https://gemini.google.com/app/ffffffffffffffff"
    with pytest.raises(FetchError) as exc:
        _capture(page, "https://gemini.google.com/app/abcdef0123456789", 120)
    assert exc.value.code == 1


def test_launch_failure_is_fetch_error(monkeypatch, tmp_path):
    class Chromium:
        def launch_persistent_context(self, *args, **kwargs):
            raise PWError("profile in use")

    class PW:
        chromium = Chromium()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr("playwright.sync_api.sync_playwright", lambda: PW())
    profile = tmp_path / "profile"
    profile.mkdir()
    with pytest.raises(FetchError) as exc:
        fetch("https://gemini.google.com/app/abcdef0123456789", profile)
    assert exc.value.code == 1


def test_probe_js_does_not_decide_readiness():
    assert "used >=" not in SOURCE_PROBE_JS
    assert "bib" in SOURCE_PROBE_JS
    for piece in ("code", "pre", "code-block", ".katex", "[data-math]"):
        assert piece in SOURCE_PROBE_JS
