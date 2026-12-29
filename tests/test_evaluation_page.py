"""The "AI Evaluation" admin page: access, the shared theme, navigation, and text-only rendering."""

import re
import time
from pathlib import Path

import pytest

import app.main
from app.core import admin_session
from test_theme import HEX_COLOR, Resources

ADMIN_TOKEN = "evaluation-page-token"
PAGE = Path(__file__).resolve().parent.parent / "static" / "admin-evaluation.html"


@pytest.fixture
def seed_token(monkeypatch):
    monkeypatch.setattr(app.main.settings, "seed_token", ADMIN_TOKEN)


def session_cookie():
    return {"Cookie": f"{admin_session.COOKIE_NAME}={admin_session.issue(ADMIN_TOKEN, time.time() - 60)}"}


def test_signed_out_visitor_is_sent_to_sign_in(client, seed_token):
    response = client.get("/admin/evaluation", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/admin/login"
    assert response.headers["cache-control"] == "no-store"


def test_signed_in_admin_gets_the_page_uncached(client, seed_token):
    response = client.get("/admin/evaluation", headers=session_cookie(), follow_redirects=False)

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert "<h1>AI Evaluation</h1>" in response.text


def test_page_uses_the_theme_and_no_colors_of_its_own():
    html = PAGE.read_text(encoding="utf-8")
    page = Resources(html)

    assert "/static/theme.css" in page.stylesheets
    for css in page.style_blocks + page.style_attributes:
        assert not HEX_COLOR.search(css), f"defines its own color: {HEX_COLOR.search(css).group()}"
    assert {"name": "color-scheme", "content": "light"} in [
        {"name": m.get("name"), "content": m.get("content")} for m in page.metas
    ]


def test_page_loads_nothing_from_other_sites():
    html = PAGE.read_text(encoding="utf-8")

    assert not re.search(r"""(?:src|href)=["']https?://""", html)
    assert "@import" not in html and "@font-face" not in html


def test_page_never_uses_inner_html():
    html = PAGE.read_text(encoding="utf-8")

    assert "innerHTML" not in html
    assert "outerHTML" not in html and "insertAdjacentHTML" not in html and "document.write" not in html


def test_both_admin_pages_link_to_each_other():
    evaluation = PAGE.read_text(encoding="utf-8")
    editor = (PAGE.parent / "admin.html").read_text(encoding="utf-8")

    assert re.search(r'<a href="/admin">\s*<svg[^>]*>.*?</svg>\s*<span[^>]*>Knowledge base</span>', evaluation, re.S)
    assert re.search(r'<a href="/admin/evaluation">\s*<svg[^>]*>.*?</svg>\s*<span[^>]*>AI Evaluation</span>', editor, re.S)


def test_page_has_the_sections_of_the_design():
    html = PAGE.read_text(encoding="utf-8")

    for element_id in ("runForm", "runsOff", "budgetLine", "progressBlock", "summary", "comparison",
                       "baseline", "history", "cases", "caseFilter", "confirmDialog"):
        assert f'id="{element_id}"' in html, element_id
    assert "python -m app.evaluation" in html
    assert "Keep this page open" in html


def test_a_run_shows_the_model_that_answered_and_old_runs_their_configured_one():
    html = PAGE.read_text(encoding="utf-8")

    assert "return (config.answer_model || {}).model || config.chat_model || null;" in html
    assert "if (!m) return config.chat_model || '—';" in html
    assert "'Chat ' + answerSettings(config)" in html
    assert "config.judge_model === answerModel(config)" in html
    assert "el('td', { text: answerModel(config) || '—' })" in html


def test_the_confirmation_names_the_model_that_would_answer():
    html = PAGE.read_text(encoding="utf-8")

    assert "' case(s), answered by ' + estimate.answered_by" in html
    assert "quota.startsWith('openrouter:')" in html  # then they aren't only Gemini requests


def test_pass_and_fail_are_never_color_alone():
    html = PAGE.read_text(encoding="utf-8")

    # Every status mark pairs an icon with a word, and score cells carry hidden text.
    for label in ("'Pass'", "'Fail'", "'Not evaluated'", "'Meets threshold'", "'Below threshold'"):
        assert label in html
    assert "' meets threshold'" in html and "' below threshold'" in html
