from gemini_research.fetch import SOURCE_PROBE_JS, classify_page, conversation_id, sources_ready

REPORT = '<div id="extended-response-markdown-content" aria-busy="false"><h1>T</h1></div>'
SIGNED_OUT = '<html><body><button aria-label="Sign in">Sign in</button><h1>Meet Gemini</h1></body></html>'


def test_conversation_id():
    assert conversation_id("https://gemini.google.com/app/abcdef0123456789?utm_source=x") == "abcdef0123456789"
    assert conversation_id("https://gemini.google.com/app?utm_source=x") is None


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
    assert not sources_ready(10, 3, False)  # chips waiting on the used list


def test_probe_js_does_not_decide_readiness():
    assert "used >=" not in SOURCE_PROBE_JS
    for piece in ("code", "pre", "code-block", ".katex", "[data-math]"):
        assert piece in SOURCE_PROBE_JS
