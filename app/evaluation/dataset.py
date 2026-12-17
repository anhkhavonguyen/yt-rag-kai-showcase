"""
The evaluation dataset: loading, validation, selection and content hash.

The dataset is JSON in the repository (datasets/kai_profile.json), so it is
reviewed in pull requests and versioned with the code it tests. Each run stores
a snapshot of the cases it used in Supabase. Validation runs at load time and in
the test suite; every error names the case it is about.
"""

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from ..data.default_documents import DOCUMENT_TITLES

DATASET_PATH = Path(__file__).parent / "datasets" / "kai_profile.json"

# Tags that describe what a case tests. Each must appear on at least two cases.
CATEGORY_TAGS: Tuple[str, ...] = ("fact", "multi-doc", "process", "who", "alias", "unanswerable")
# Marks the small subset used for routine, low-cost runs.
SMOKE_TAG = "smoke"
KNOWN_TAGS = frozenset(CATEGORY_TAGS + (SMOKE_TAG,))

MIN_CASES, MAX_CASES = 30, 100
MIN_SMOKE, MAX_SMOKE = 5, 10
MIN_CATEGORY_CASES = 2

_CASE_FIELDS = ("id", "question", "expected_answer", "expected_documents", "answerable", "tags")
_DATASET_FIELDS = ("name", "cases")
_ID_PATTERN = re.compile(r"^[a-z0-9-]+$")


class DatasetError(ValueError):
    """The dataset file is invalid. The message names the case when there is one."""


class SelectionError(ValueError):
    """A requested selection of cases is invalid (unknown ID or tag, empty, bad limit)."""


@dataclass(frozen=True)
class EvalCase:
    id: str
    question: str
    expected_answer: str
    expected_documents: Tuple[str, ...]
    answerable: bool
    tags: Tuple[str, ...]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "question": self.question,
            "expected_answer": self.expected_answer,
            "expected_documents": list(self.expected_documents),
            "answerable": self.answerable,
            "tags": list(self.tags),
        }


@dataclass(frozen=True)
class Dataset:
    name: str
    cases: Tuple[EvalCase, ...]

    @property
    def version(self) -> str:
        """Content hash of the whole dataset."""
        return content_hash(self.cases)

    def tags(self) -> List[str]:
        """Tags used by at least one case, sorted."""
        return sorted({tag for case in self.cases for tag in case.tags})

    def summary(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "case_count": len(self.cases),
            "tags": self.tags(),
        }


def content_hash(cases: Iterable[EvalCase]) -> str:
    """First 12 hex digits of SHA-256 over the canonical JSON of the cases.

    Keys are sorted and whitespace removed, so key order never matters; any
    edit to a case, or a different selection, gives a different hash.
    """
    canonical = json.dumps(
        [case.to_dict() for case in cases],
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]


def _case_error(case_id: str, problem: str) -> DatasetError:
    return DatasetError(f"case '{case_id}': {problem}")


def _parse_case(raw: Any, index: int) -> EvalCase:
    if not isinstance(raw, dict):
        raise DatasetError(f"case #{index + 1}: must be a JSON object")
    case_id = raw.get("id")
    if not isinstance(case_id, str) or not _ID_PATTERN.match(case_id):
        raise DatasetError(f"case #{index + 1}: id must match {_ID_PATTERN.pattern}")

    unknown = sorted(set(raw) - set(_CASE_FIELDS))
    if unknown:
        raise _case_error(case_id, f"unknown field(s) {', '.join(unknown)}")
    missing = [field for field in _CASE_FIELDS if field not in raw]
    if missing:
        raise _case_error(case_id, f"missing field(s) {', '.join(missing)}")

    question, expected = raw["question"], raw["expected_answer"]
    if not isinstance(question, str) or not question.strip():
        raise _case_error(case_id, "question is empty")
    if not isinstance(expected, str) or not expected.strip():
        raise _case_error(case_id, "expected_answer is empty")

    answerable = raw["answerable"]
    if not isinstance(answerable, bool):
        raise _case_error(case_id, "answerable must be true or false")

    documents = raw["expected_documents"]
    if not isinstance(documents, list) or not all(isinstance(d, str) for d in documents):
        raise _case_error(case_id, "expected_documents must be a list of document IDs")
    unknown_docs = [d for d in documents if d not in DOCUMENT_TITLES]
    if unknown_docs:
        raise _case_error(case_id, f"unknown document(s) {', '.join(unknown_docs)}")
    if answerable and not documents:
        raise _case_error(case_id, "an answerable case needs at least one expected document")
    if not answerable and documents:
        raise _case_error(case_id, "an unanswerable case must not list expected documents")

    tags = raw["tags"]
    if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
        raise _case_error(case_id, "tags must be a list of strings")
    unknown_tags = [t for t in tags if t not in KNOWN_TAGS]
    if unknown_tags:
        raise _case_error(case_id, f"unknown tag(s) {', '.join(unknown_tags)}")
    if ("unanswerable" in tags) == answerable:
        raise _case_error(case_id, "the 'unanswerable' tag must match answerable: false")

    return EvalCase(
        id=case_id,
        question=question.strip(),
        expected_answer=expected.strip(),
        expected_documents=tuple(documents),
        answerable=answerable,
        tags=tuple(tags),
    )


def parse_dataset(data: Any) -> Dataset:
    """Validate parsed JSON and return the dataset. Raises DatasetError."""
    if not isinstance(data, dict):
        raise DatasetError("the dataset must be a JSON object")
    unknown = sorted(set(data) - set(_DATASET_FIELDS))
    if unknown:
        raise DatasetError(f"unknown dataset field(s) {', '.join(unknown)}")
    name = data.get("name")
    if not isinstance(name, str) or not name.strip():
        raise DatasetError("the dataset needs a name")
    raw_cases = data.get("cases")
    if not isinstance(raw_cases, list):
        raise DatasetError("cases must be a list")

    cases: List[EvalCase] = []
    seen = set()
    for index, raw in enumerate(raw_cases):
        case = _parse_case(raw, index)
        if case.id in seen:
            raise _case_error(case.id, "duplicate id")
        seen.add(case.id)
        cases.append(case)

    if not MIN_CASES <= len(cases) <= MAX_CASES:
        raise DatasetError(f"the dataset has {len(cases)} cases; it needs {MIN_CASES} to {MAX_CASES}")
    for tag in CATEGORY_TAGS:
        count = sum(1 for case in cases if tag in case.tags)
        if count < MIN_CATEGORY_CASES:
            raise DatasetError(f"category tag '{tag}' is on {count} case(s); it needs at least {MIN_CATEGORY_CASES}")

    smoke = [case for case in cases if SMOKE_TAG in case.tags]
    if not MIN_SMOKE <= len(smoke) <= MAX_SMOKE:
        raise DatasetError(f"{len(smoke)} cases are tagged '{SMOKE_TAG}'; it needs {MIN_SMOKE} to {MAX_SMOKE}")
    smoke_tags = {tag for case in smoke for tag in case.tags}
    missing = [tag for tag in CATEGORY_TAGS if tag not in smoke_tags]
    if missing:
        raise DatasetError(f"the '{SMOKE_TAG}' cases don't cover the category tag(s) {', '.join(missing)}")

    return Dataset(name=name.strip(), cases=tuple(cases))


def load_dataset(path: Path = DATASET_PATH) -> Dataset:
    """Read and validate the dataset file. Raises DatasetError."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DatasetError(f"can't read {Path(path).name}: {type(exc).__name__}") from None
    return parse_dataset(data)


def select(
    dataset: Dataset,
    case_ids: Optional[Sequence[str]] = None,
    tags: Optional[Sequence[str]] = None,
    limit: Optional[int] = None,
) -> List[EvalCase]:
    """Cases to evaluate, in dataset order.

    With neither IDs nor tags, every case. Otherwise the cases with any of the
    given IDs or any of the given tags. `limit` then keeps the first N.
    Unknown IDs or tags, a limit below 1 and an empty result raise SelectionError.
    """
    known_ids = {case.id for case in dataset.cases}
    unknown_ids = [case_id for case_id in (case_ids or []) if case_id not in known_ids]
    if unknown_ids:
        raise SelectionError(f"unknown case ID(s): {', '.join(unknown_ids)}")
    used_tags = set(dataset.tags())
    unknown_tags = [tag for tag in (tags or []) if tag not in used_tags]
    if unknown_tags:
        raise SelectionError(f"unknown tag(s): {', '.join(unknown_tags)}")
    if limit is not None and limit < 1:
        raise SelectionError("limit must be at least 1")

    if case_ids or tags:
        wanted_ids, wanted_tags = set(case_ids or []), set(tags or [])
        selected = [
            case for case in dataset.cases
            if case.id in wanted_ids or wanted_tags.intersection(case.tags)
        ]
    else:
        selected = list(dataset.cases)
    if limit is not None:
        selected = selected[:limit]
    if not selected:
        raise SelectionError("the selection is empty")
    return selected
