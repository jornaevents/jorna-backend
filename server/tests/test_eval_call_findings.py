"""The evaluation script's scoring, without a model."""

import json
from pathlib import Path

from app.services.call_findings import Finding, check
from scripts.eval_call_findings import context, score


def test_the_example_case_loads_and_scores():
    case = json.loads(Path("eval/call_findings/example_photographer.json").read_text())
    ctx = context(case)
    assert ctx.lines[1].speaker == "vendor" and ctx.lines[1].at_ms == 11_000
    raw = [
        Finding(field="package", value="x", ref_id="pkg-weekend", status="agreed", said_by="both", lines=[1, 2]),
        Finding(field="guests", value="150", ref_id=None, status="agreed", said_by="both", lines=[1, 2]),
        Finding(field="price", value="5000", ref_id="pkg-weekend", status="agreed", said_by="vendor", lines=[2]),
        Finding(field="times", value="16:00-22:00", ref_id=None, status="proposed_by_client", said_by="client", lines=[5]),
        Finding(field="location", value="Edison", ref_id=None, status="unresolved", said_by="vendor", lines=[6]),
    ]
    findings = [c for c in (check(f, ctx) for f in raw) if c]
    counts = score(case, findings)
    assert counts == {"correct": 3, "wrong": 1, "missing": 1, "extra": 1}


def test_free_text_is_matched_loosely_and_every_case_loads():
    from scripts.eval_call_findings import _same

    assert _same("location", "The Marigold Banquet Hall, Edison", "The Marigold Banquet Hall in Edison, NJ") is True
    assert _same("location", "The Marigold Banquet Hall, Edison", "Edison") is True
    assert _same("location", "The Marigold Banquet Hall, Edison", "Royal Albert's Palace") is False
    assert _same("location", "Royal Albert's Palace, Fords", "royal albert s palace fords") is True
    assert _same("special_request", "Organic henna only", "Only natural organic henna, no black henna") is True
    assert _same("special_request", "Bring havan samagri", "bring havan samagri") is True
    assert _same("guests", "150", "150.0") is False
    cases = sorted(Path("eval/call_findings").glob("*.json"))
    assert len(cases) >= 25
    for path in cases:
        case = json.loads(path.read_text())
        assert context(case).lines and isinstance(case["expected"], list)
