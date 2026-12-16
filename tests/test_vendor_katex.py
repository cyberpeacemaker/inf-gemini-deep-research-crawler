import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("vendor_katex", ROOT / "scripts" / "vendor_katex.py")
vendor_katex = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vendor_katex)


def test_font_member_cannot_escape_dest(tmp_path):
    assert vendor_katex.font_destination("fonts/../../outside.woff2", tmp_path) is None
    ok = vendor_katex.font_destination("fonts/KaTeX_Main-Regular.woff2", tmp_path)
    assert ok is not None
    assert ok.is_relative_to(tmp_path.resolve())
    assert ok.name == "KaTeX_Main-Regular.woff2"
