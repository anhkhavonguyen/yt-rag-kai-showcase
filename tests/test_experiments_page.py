"""The "AI Experiment Lab" admin page: access, the shared theme, navigation, sections and text-only rendering.

How the page behaves in a browser (forms, filters, keyboard, phone width) is checked by hand.
"""

import re
import time
from pathlib import Path

import pytest

import app.main
from app.core import admin_session
from app.experiments import comparison
from app.experiments.definition import design_warnings
from test_theme import HEX_COLOR, Resources

ADMIN_TOKEN = "experiments-page-token"
STATIC = Path(__file__).resolve().parent.parent / "static"
PAGE = (STATIC / "admin-experiments.html").read_text(encoding="utf-8")
SCRIPT = (STATIC / "admin-common.js").read_text(encoding="utf-8")


@pytest.fixture
def seed_token(monkeypatch):
    monkeypatch.setattr(app.main.settings, "seed_token", ADMIN_TOKEN)


def session_cookie():
    return {"Cookie": f"{admin_session.COOKIE_NAME}={admin_session.issue(ADMIN_TOKEN, time.time() - 60)}"}


def test_signed_out_visitor_is_sent_to_sign_in(client, seed_token):
    response = client.get("/admin/experiments", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/admin/login"
    assert response.headers["cache-control"] == "no-store"


def test_signed_in_admin_gets_the_page_uncached(client, seed_token):
    response = client.get("/admin/experiments", headers=session_cookie(), follow_redirects=False)

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert "<h1>AI Experiment Lab</h1>" in response.text


def test_page_uses_the_theme_and_no_colors_of_its_own():
    page = Resources(PAGE)

    assert page.stylesheets == ["/static/theme.css"]
    for css in page.style_blocks + page.style_attributes + [SCRIPT]:
        assert not HEX_COLOR.search(css), f"defines its own color: {HEX_COLOR.search(css).group()}"
    assert {"name": "color-scheme", "content": "light"} in page.metas


def test_page_loads_nothing_from_other_sites(client):
    assert Resources(PAGE).sources == ["/static/admin-common.js"]
    assert client.get("/static/admin-common.js").status_code == 200
    for text in (PAGE, SCRIPT):
        assert "http://" not in text and "https://" not in text
        assert "@import" not in text and "@font-face" not in text


@pytest.mark.parametrize("text", [PAGE, SCRIPT], ids=["page", "script"])
def test_server_text_is_never_parsed_as_markup(text):
    for name in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "DOMParser",
                 "createContextualFragment", "eval("):
        assert name not in text


@pytest.mark.parametrize("name, links", [
    ("admin.html", {"/admin/evaluation": "AI Evaluation", "/admin/experiments": "AI Experiment Lab"}),
    ("admin-evaluation.html", {"/admin": "Knowledge base", "/admin/experiments": "AI Experiment Lab"}),
    ("admin-experiments.html", {"/admin": "Knowledge base", "/admin/evaluation": "AI Evaluation"}),
])
def test_the_three_admin_pages_link_to_one_another(name, links):
    html = (STATIC / name).read_text(encoding="utf-8")
    nav = re.search(r"<nav .*?</nav>", html, re.S).group()

    for href, label in links.items():
        assert re.search(rf'<a href="{href}">\s*<svg[^>]*>.*?</svg>\s*<span[^>]*>{label}</span>', nav, re.S)


def test_page_has_the_sections_of_the_design():
    for element_id in (
            "history", "showArchived", "newButton",  # history
            "experimentForm", "template", "scope", "caseChoices", "metricChoices", "configurationEditor", "formWarning",
            "progressGrid", "continueButton", "maxCases", "activeBlock", "budgetLine", "warnings", "controlled",
            "verdicts", "metricTable", "performanceTable", "candidate", "caseFilter", "cases", "runs", "conclusion",
            "confirmDialog"):
        assert PAGE.count(f'id="{element_id}"') == 1, element_id


def test_a_batch_starts_only_after_its_estimate_is_confirmed():
    plan = PAGE.split("async function planBatch()")[1].split("async function change(")[0]

    assert plan.index("dry_run: true") < plan.index("confirmThen(") < plan.index("await api('POST', path, request)")
    assert "Keep this page open while the batch runs" in plan


def test_a_server_that_cannot_run_batches_shows_the_command():
    assert "python -m app.experiments run" in PAGE
    assert "$('runsOff').hidden = !unfinished || list.runs_enabled" in PAGE


def test_costs_are_called_estimates_and_missing_figures_are_named():
    assert "Costs are estimates at list prices; the free tier charges nothing." in PAGE
    assert "'not reported'" in PAGE and "'no price set'" in PAGE


def test_changes_are_never_color_alone():
    # Every colored mark is made by statusMark, which pairs an icon with a word.
    assert "[el('span', { 'aria-hidden': 'true', text: icons[kind] }), label]" in SCRIPT
    script = PAGE.split("<script>")[1]
    assert "status-pass" not in script and "status-fail" not in script
    assert "signed(delta, digits) + ' ') + change)" in script


def test_the_filters_are_the_classifications_of_the_comparison():
    options = re.findall(r'<option value="([^"]+)">', PAGE.split('id="caseFilter"')[1].split("</select>")[0])

    assert options == ["all", comparison.IMPROVED, comparison.DETERIORATED, comparison.MIXED, comparison.UNCHANGED,
                       comparison.NEWLY_PASSING, comparison.NEWLY_FAILING]


def test_the_form_warns_in_the_servers_words():
    """The page repeats design_warnings(), so its text must stay the same."""
    [warning] = design_warnings([{"key": key, "params": {"top_k": k, "max_context_blocks": 4}} for key, k in (("A", 4), ("B", 6))])
    rule = PAGE.split("function renderFormChecks()")[1].split("function readForm()")[0]
    parts = re.findall(r"'([^']*)'", rule)

    assert "A and B" + "".join(part for part in parts if "same passages" in part or "context limit" in part) == warning


# --- Comparing models -----------------------------------------------------------------------------


def function(name):
    """The source of one of the page's functions."""
    return PAGE.split(f"function {name}(")[1].split("\n        function ")[0].split("\n        async function ")[0]


def test_named_choices_are_a_list_that_shows_why_one_cant_be_used():
    choices = function("choiceList")

    assert "el('select'" in choices and "'aria-label': parameter.label + ' of ' + configuration.key" in choices
    assert "disabled: !choice.available" in choices and "' — ' + choice.reason" in choices
    assert "...state.list.choices.map((parameter) => el('td', {}, [choiceList(parameter, configuration)]))" in PAGE


def test_a_template_without_enough_models_cant_be_chosen_and_says_why():
    form = function("openForm")

    assert "disabled: !item.configurations.length" in form
    assert "$('templateNote').textContent" in form and PAGE.count('id="templateNote"') == 1


def test_a_batch_asks_for_reasons_only_when_the_box_is_ticked():
    assert re.search(r'<input type="checkbox" id="withReasons">', PAGE)
    assert "if ($('withReasons').checked) request.include_reason = true;" in function("planBatch")


def test_every_quota_is_shown_with_its_own_reset():
    assert "when(list.budget_resets[quota])" in function("renderActions")
    assert "when(plan.budget_resets[model])" in function("planBatch")


def test_failed_cases_show_metric_both_values_and_reason():
    assert PAGE.count('id="failed"') == PAGE.count('id="failedSection"') == 1
    item = function("failedCase")
    assert "score(m.score) + ', threshold ' + score(m.threshold)" in item and "m.reason" in item
    assert "'Not evaluated'" in item and "item.reason" in item


def test_the_comparison_names_provider_model_and_what_was_served():
    table = function("renderComparison")

    assert "'Answered by'" in table and "model.provider" in table and "'served by '" in table
    assert "'Model of ' + key" in function("renderControlled")
    assert "A free model is shown with the price of its paid version." in PAGE
