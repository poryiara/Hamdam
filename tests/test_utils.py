from __future__ import annotations

import json
import time

from app.formatting import md_to_html, strip_html
from app.utils import (
    chunk_markdown,
    extract_json,
    fmt_duration,
    human_delay,
    parse_when,
    split_text,
    truncate,
)


def test_bold_and_italic():
    assert md_to_html("سلام **دنیا**") == "سلام <b>دنیا</b>"
    assert md_to_html("یک *کلمه* خاص") == "یک <i>کلمه</i> خاص"
    assert md_to_html("__bold__ و _italic_") == "<b>bold</b> و <i>italic</i>"


def test_code_and_escaping():
    html = md_to_html("`<script>` را اجرا نکن")
    assert "<code>&lt;script&gt;</code>" in html
    assert "<script>" not in html


def test_fenced_code_block():
    html = md_to_html("```python\nprint('<b>')\n```")
    assert "<pre><code class=\"language-python\">" in html
    assert "&lt;b&gt;" in html


def test_links_and_heading():
    html = md_to_html("# عنوان\n[لینک](https://example.com/a?b=1)")
    assert "<b>عنوان</b>" in html
    assert '<a href="https://example.com/a?b=1">لینک</a>' in html


def test_strip_html():
    assert strip_html("<b>x</b> y") == "x y"


def test_parse_relative():
    now = time.time()
    assert abs(parse_when("in 10m") - (now + 600)) < 5
    assert abs(parse_when("30 دقیقه دیگه") - (now + 1800)) < 5
    assert abs(parse_when("2h") - (now + 7200)) < 5
    assert abs(parse_when("فردا ساعت 9:00") - (now + 86400)) < 90000


def test_parse_absolute_time_is_future():
    due = parse_when("at 18:30")
    assert due is not None and due > time.time()
    iso = parse_when("2030-01-01T10:00:00")
    assert iso is not None and iso > time.time()


def test_parse_garbage():
    assert parse_when("هر وقت شد") is None
    assert parse_when("") is None


def test_split_text_keeps_everything():
    text = "\n\n".join("پاراگراف " * 60 for _ in range(20))
    chunks = split_text(text, 1000)
    assert all(len(chunk) <= 1001 for chunk in chunks)
    assert "".join(chunks).replace("\n", "").replace(" ", "") == text.replace("\n", "").replace(" ", "")


def test_chunk_markdown_respects_fence():
    text = "```python\n" + "\n".join(f"print({i})" for i in range(400)) + "\n```"
    chunks = chunk_markdown(text, 800)
    assert len(chunks) > 1
    for chunk in chunks:
        assert chunk.count("```") % 2 == 0


def test_extract_json_variants():
    assert extract_json('{"a": 1}') == {"a": 1}
    assert extract_json('```json\n{"a": 2,}\n```') == {"a": 2}
    assert extract_json("no json here") == {}


def test_misc():
    assert fmt_duration(3661) == "1h 1m"
    assert truncate("x" * 100, 10).endswith("…")
    assert 0 < human_delay(1, 2, 100) < 10
    assert json.loads(json.dumps({"ok": True}))["ok"]
