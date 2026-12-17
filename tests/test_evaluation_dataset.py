"""The evaluation dataset: validation rules, content hash, selection, and the real file."""

import copy
import json

import pytest

from app.data.default_documents import DOCUMENT_TITLES, LINKEDIN_URL
from app.evaluation import dataset as ds


def _raw():
    return json.loads(ds.DATASET_PATH.read_text(encoding="utf-8"))


def _case(raw, case_id):
    return next(case for case in raw["cases"] if case["id"] == case_id)


def _expect_error(raw, *fragments):
    with pytest.raises(ds.DatasetError) as info:
        ds.parse_dataset(raw)
    for fragment in fragments:
        assert fragment in str(info.value)


# --- Malformed variants: each error names the case it is about ----------------


def test_unknown_field_names_the_case():
    raw = _raw()
    _case(raw, "dxc-dates")["source"] = "x"
    _expect_error(raw, "dxc-dates", "unknown field")


def test_duplicate_id_names_the_case():
    raw = _raw()
    raw["cases"].append(copy.deepcopy(_case(raw, "education")))
    _expect_error(raw, "education", "duplicate")


def test_empty_question_names_the_case():
    raw = _raw()
    _case(raw, "education")["question"] = "   "
    _expect_error(raw, "education", "question")


def test_empty_expected_answer_names_the_case():
    raw = _raw()
    _case(raw, "education")["expected_answer"] = ""
    _expect_error(raw, "education", "expected_answer")


def test_unknown_document_names_the_case_and_the_document():
    raw = _raw()
    _case(raw, "education")["expected_documents"] = ["kai_salary_v1"]
    _expect_error(raw, "education", "kai_salary_v1")


def test_answerable_case_without_documents():
    raw = _raw()
    _case(raw, "education")["expected_documents"] = []
    _expect_error(raw, "education", "at least one expected document")


def test_unanswerable_case_with_documents():
    raw = _raw()
    _case(raw, "speaks-german")["expected_documents"] = ["kai_overview_v1"]
    _expect_error(raw, "speaks-german", "must not list")


def test_unanswerable_tag_and_flag_disagree():
    raw = _raw()
    _case(raw, "education")["tags"] = ["fact", "unanswerable"]
    _expect_error(raw, "education", "unanswerable")


def test_unknown_tag_names_the_case():
    raw = _raw()
    _case(raw, "education")["tags"] = ["fact", "trivia"]
    _expect_error(raw, "education", "trivia")


def test_bad_id_is_refused():
    raw = _raw()
    _case(raw, "education")["id"] = "Education!"
    _expect_error(raw, "id must match")


def test_fewer_than_30_cases():
    raw = _raw()
    raw["cases"] = raw["cases"][:29]
    _expect_error(raw, "29 cases")


def test_more_than_100_cases():
    raw = _raw()
    extra = []
    for n in range(80):
        case = copy.deepcopy(_case(raw, "education"))
        case["id"] = f"extra-{n}"
        extra.append(case)
    raw["cases"].extend(extra)
    _expect_error(raw, "111 cases")


def test_smoke_subset_too_small():
    raw = _raw()
    _case(raw, "rates")["tags"] = ["unanswerable"]
    _case(raw, "who-is-kai")["tags"] = ["who", "alias"]
    _expect_error(raw, "4 cases are tagged 'smoke'")


def test_smoke_subset_too_large():
    raw = _raw()
    for case in raw["cases"][:11]:
        if "smoke" not in case["tags"]:
            case["tags"] = case["tags"] + ["smoke"]
    _expect_error(raw, "tagged 'smoke'")


def test_smoke_subset_missing_a_category():
    raw = _raw()
    # Replace the only unanswerable smoke case with an answerable one.
    _case(raw, "rates")["tags"] = ["unanswerable"]
    _case(raw, "education")["tags"] = ["fact", "smoke"]
    _expect_error(raw, "don't cover", "unanswerable")


def test_category_on_fewer_than_two_cases():
    raw = _raw()
    for case in raw["cases"]:
        if "alias" in case["tags"] and case["id"] != "who-is-kai":
            case["tags"] = [t for t in case["tags"] if t != "alias"]
    _expect_error(raw, "'alias'")


def test_unknown_dataset_field():
    raw = _raw()
    raw["owner"] = "x"
    _expect_error(raw, "unknown dataset field")


def test_unreadable_file(tmp_path):
    path = tmp_path / "broken.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ds.DatasetError):
        ds.load_dataset(path)


# --- Content hash --------------------------------------------------------------


def test_hash_ignores_key_order():
    dataset = ds.load_dataset()
    reordered = _raw()
    reordered["cases"] = [dict(reversed(list(case.items()))) for case in reordered["cases"]]
    assert ds.parse_dataset(reordered).version == dataset.version


def test_hash_changes_when_a_case_is_edited():
    raw = _raw()
    before = ds.parse_dataset(raw).version
    _case(raw, "education")["expected_answer"] += " Edited."
    assert ds.parse_dataset(raw).version != before


def test_hash_is_12_hex_digits_and_differs_for_a_subset():
    dataset = ds.load_dataset()
    assert len(dataset.version) == 12
    int(dataset.version, 16)
    assert ds.content_hash(dataset.cases[:5]) != dataset.version


# --- Selection -------------------------------------------------------------------


def test_select_all_keeps_dataset_order():
    dataset = ds.load_dataset()
    assert [c.id for c in ds.select(dataset)] == [c.id for c in dataset.cases]


def test_select_by_tag_keeps_order():
    dataset = ds.load_dataset()
    selected = ds.select(dataset, tags=["multi-doc"])
    assert [c.id for c in selected] == ["career-path", "dxc-vs-orient", "industries", "ai-and-certs"]


def test_select_by_ids_keeps_dataset_order_not_request_order():
    dataset = ds.load_dataset()
    selected = ds.select(dataset, case_ids=["rates", "who-is-kai"])
    assert [c.id for c in selected] == ["who-is-kai", "rates"]


def test_select_with_limit():
    dataset = ds.load_dataset()
    selected = ds.select(dataset, tags=["fact"], limit=3)
    assert [c.id for c in selected] == ["kha-vo-employer", "kai-location", "years-experience"]


def test_select_unknown_id_is_refused():
    with pytest.raises(ds.SelectionError, match="nope"):
        ds.select(ds.load_dataset(), case_ids=["nope"])


def test_select_unknown_tag_is_refused():
    with pytest.raises(ds.SelectionError, match="nope"):
        ds.select(ds.load_dataset(), tags=["nope"])


def test_select_limit_below_one_is_refused():
    with pytest.raises(ds.SelectionError):
        ds.select(ds.load_dataset(), limit=0)


# --- The real dataset file -------------------------------------------------------


def test_real_dataset_is_valid_and_sized():
    dataset = ds.load_dataset()
    assert dataset.name == "kai-profile"
    assert 30 <= len(dataset.cases) <= 100
    assert len(dataset.cases) == 31
    assert sum(1 for c in dataset.cases if not c.answerable) == 4


def test_every_category_tag_appears_at_least_twice():
    dataset = ds.load_dataset()
    for tag in ds.CATEGORY_TAGS:
        assert sum(1 for c in dataset.cases if tag in c.tags) >= 2, tag


def test_smoke_cases_are_the_six_in_the_design():
    dataset = ds.load_dataset()
    smoke = [c for c in dataset.cases if ds.SMOKE_TAG in c.tags]
    assert [c.id for c in smoke] == [
        "who-is-kai", "dxc-project", "production-incidents",
        "dxc-vs-orient", "build-with-ai-organizer", "rates",
    ]
    covered = {tag for c in smoke for tag in c.tags}
    assert set(ds.CATEGORY_TAGS) <= covered


def test_rates_is_unanswerable_and_points_to_linkedin():
    rates = next(c for c in ds.load_dataset().cases if c.id == "rates")
    assert rates.question == "What are Kai's rates?"
    assert rates.answerable is False
    assert "doesn't cover" in rates.expected_answer


def test_unanswerable_answers_point_to_linkedin():
    for case in ds.load_dataset().cases:
        if not case.answerable:
            assert LINKEDIN_URL in case.expected_answer, case.id
            assert "profile doesn't" in case.expected_answer, case.id


def test_expected_documents_are_default_documents():
    for case in ds.load_dataset().cases:
        for doc_id in case.expected_documents:
            assert doc_id in DOCUMENT_TITLES, (case.id, doc_id)


def test_summary_lists_name_version_count_and_tags():
    dataset = ds.load_dataset()
    summary = dataset.summary()
    assert summary["name"] == "kai-profile"
    assert summary["version"] == dataset.version
    assert summary["case_count"] == 31
    assert "smoke" in summary["tags"] and "unanswerable" in summary["tags"]
