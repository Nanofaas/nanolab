"""What the page's own files may contain; its look is checked in a browser."""

import re
from pathlib import Path

STATIC = Path(__file__).parents[2] / "src/edgelab/web/static"
APP_JS, INDEX, CSS = (STATIC / n for n in ("app.js", "index.html", "style.css"))


def test_the_page_never_builds_html_from_data():
    source = APP_JS.read_text()
    assert len(source) > 1000
    assert not re.search(
        r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|eval\(", source
    )


def test_the_page_needs_no_other_host():
    sources = INDEX.read_text() + APP_JS.read_text() + CSS.read_text()
    assert not re.search(r"https?://(?!www\.w3\.org)", sources)


def test_the_page_runs_under_its_own_policy():
    page = INDEX.read_text()
    assert '<script type="module" src="/static/app.js"></script>' in page
    assert not re.search(r"<script(?![^>]*src=)|\son\w+=", page)
