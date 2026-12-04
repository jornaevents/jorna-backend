"""Score the call findings model on the evaluation set (DECISIONS #64).

    OPENROUTER_API_KEY=... venv/bin/python -m scripts.eval_call_findings eval/call_findings

For each case: the model's findings after the same checks the app runs, compared
field by field with what a person wrote down. A field is correct when value and
status both match, wrong when the field is there with another value or status,
missing when it isn't there, and extra when the model found a field nobody
expected. Spends real money: one model request per case, two if the first reply
doesn't fit.
"""

import json
import sys
import time
from collections import Counter
from pathlib import Path

from app.services.call_findings import Line, RetryLater, ThreadContext, default_model, extract


def _ms(at: str) -> int:
    minutes, _, seconds = at.partition(":")
    return (int(minutes) * 60 + int(seconds or 0)) * 1000


def context(case: dict) -> ThreadContext:
    lines = [
        Line(number=i, call_id="eval", line=i, speaker=t["speaker"], at_ms=_ms(t.get("at", "0:00")), text=t["text"])
        for i, t in enumerate(case["transcript"], start=1)
    ]
    return ThreadContext(
        today=case["today"], inquiry=case.get("inquiry"), agreed=case.get("agreed", []),
        packages=case["packages"], lines=lines,
    )


# Said in people's own words, so matched loosely: every word of one (leaving
# out filler) is in the other, ignoring case and punctuation. Everything else
# must match exactly.
LOOSE = ("location", "special_request")
FILLER = {"the", "a", "an", "in", "at", "of", "to", "and", "please", "nj"}


def _words(text: str) -> set[str]:
    return set("".join(ch.lower() if ch.isalnum() else " " for ch in text).split()) - FILLER


def _same(field: str, expected: str, got: str) -> bool:
    if field in LOOSE:
        a, b = _words(expected), _words(got)
        return bool(a and b) and (a <= b or b <= a)
    return expected == got


def score(case: dict, findings) -> Counter:
    got: dict[str, list] = {}
    for f in findings:
        if f.status == "turned_down":
            continue
        value = f.ref_id if f.field in ("package", "addon") else f.value
        got.setdefault(f.field, []).append((value, f.status))
    counts: Counter = Counter()
    expected_fields = set()
    for e in case["expected"]:
        expected_fields.add(e["field"])
        found = got.get(e["field"], [])
        if any(_same(e["field"], e["value"], value) and status == e["status"] for value, status in found):
            counts["correct"] += 1
        elif found:
            counts["wrong"] += 1
            print(f"    wrong   {e['field']}: expected {e['value']} ({e['status']}), got {found}")
        else:
            counts["missing"] += 1
            print(f"    missing {e['field']}: expected {e['value']} ({e['status']})")
    for field in set(got) - expected_fields:
        counts["extra"] += 1
        print(f"    extra   {field}: {got[field]}")
    return counts


def _extract_patiently(ctx, model, tries: int = 6):
    """Free tiers (Groq's) limit tokens per minute: a rate limit waits and
    tries again rather than failing the case."""
    for attempt in range(tries):
        try:
            return extract(ctx, model)
        except RetryLater:
            if attempt == tries - 1:
                raise
            time.sleep(20 * (attempt + 1))


def main(folder: str) -> int:
    model = default_model()
    total: Counter = Counter()
    for path in sorted(Path(folder).glob("*.json")):
        case = json.loads(path.read_text())
        print(f"{path.name}: {case.get('name', '')}")
        try:
            findings, questions = _extract_patiently(context(case), model)
        except Exception as exc:  # noqa: BLE001 — a failed case is a result too
            print(f"    failed: {exc}")
            total["failed_cases"] += 1
            continue
        counts = score(case, findings)
        total.update(counts)
        print(f"    {dict(counts)}; open questions: {questions}")
    checked = total["correct"] + total["wrong"] + total["missing"]
    print("\nTotal:", dict(total))
    if checked:
        print(f"Correct {total['correct'] / checked:.0%}, wrong {total['wrong'] / checked:.0%}, missing {total['missing'] / checked:.0%}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "eval/call_findings"))
