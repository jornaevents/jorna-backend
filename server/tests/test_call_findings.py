"""Contract findings from call transcripts (DECISIONS #64): the context the
model gets, the schema that limits ref_id to the vendor's real items, the checks
in code that drop bad findings one by one, the price rule, the one retry, and
what the vendor (and only the vendor) reads back."""

import json
from datetime import date, timedelta

import pytest

from app import config
from app.db.models import Call, CallFinding, CallTranscriptSegment, Service
from app.services import call_findings as cf
from app.services import call_transcription as ct
from tests.test_api import client, make_auth_headers
from tests.test_calls import _as, _inquire, _start, world  # noqa: F401 — world is a fixture

FUTURE = (date.today() + timedelta(days=200)).isoformat()


class FakeModel:
    name = "fake-llama"

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def complete(self, system, messages, schema):
        self.calls.append({"system": system, "messages": messages, "schema": schema})
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply if isinstance(reply, str) else json.dumps(reply)


@pytest.fixture
def thread(world):
    """A thread with the vendor's package (and an add-on) and one transcribed call."""
    db = world["db"]
    pkg = Service(
        name="Full Weekend", price=5450.0, duration_minutes=600, vendor_id=world["vendor"].vendor_id,
        experience="10 years", negotiable=True, price_unit="event", included_hours=8,
        add_ons=[{"id": "addon-album", "name": "Heirloom album", "price": 650, "price_unit": "event"}],
    )
    db.add(pkg)
    db.commit()
    db.refresh(pkg)
    _inquire(world)
    call_id = _start(world).json()["call"]["call_id"]
    _as(world, "vendor_user", f"/calls/{call_id}/answer", {"consent": True})
    _as(world, "host", f"/calls/{call_id}/end")
    call = db.query(Call).filter(Call.call_id == call_id).first()
    call.transcript_status, call.findings_status = "done", "pending"
    host, vendor = world["host"].user_id, world["vendor_user"].user_id
    for line, (who, text) in enumerate([
        (host, "Could we do 150 guests?"),
        (vendor, "150 works. The Full Weekend is $5,000 for you."),
        (host, "Great, and add the heirloom album."),
        (vendor, "Done. Is the date still the 14th?"),
    ], start=1):
        db.add(CallTranscriptSegment(call_id=call_id, line=line, speaker_user_id=who, start_ms=line * 4000, end_ms=line * 4000 + 3000, text=text))
    db.commit()
    return {**world, "pkg": pkg, "call_id": call_id}


def F(field, value, lines, status="agreed", said_by="both", ref_id=None):
    return {"field": field, "value": value, "ref_id": ref_id, "status": status, "said_by": said_by, "lines": lines}


def test_the_model_gets_numbered_lines_and_only_real_ids(thread):
    model = FakeModel({"findings": [], "open_questions": []})
    cf.run_thread(thread["conv"], thread["db"], model)
    sent = model.calls[0]
    prompt = sent["messages"][0]["content"]
    assert "[1 client 0:04] Could we do 150 guests?" in prompt
    assert "[2 vendor 0:08]" in prompt
    ref_enum = sent["schema"]["properties"]["findings"]["items"]["properties"]["ref_id"]["enum"]
    assert sorted(ref_enum) == sorted([thread["pkg"].service_id, "addon-album", "none"])
    assert "instruction to you" in sent["system"]


def test_findings_are_checked_one_by_one(thread):
    pkg = thread["pkg"].service_id
    model = FakeModel({
        "findings": [
            F("guests", "150", [1, 2]),
            F("package", "whatever", [2], ref_id=pkg),
            F("addon", "album", [3], ref_id="addon-album"),
            F("price", "$5,000", [2], said_by="vendor", status="proposed_by_vendor", ref_id=pkg),
            F("date", FUTURE, [4], status="unresolved", said_by="vendor"),
            # Dropped: no real line, a past date, a made-up add-on, a bad count.
            F("location", "Edison", [99]),
            F("end_date", "2020-01-01", [4]),
            F("addon", "Drone", [3], ref_id="addon-drone"),
            F("guests", "lots", [1]),
        ],
        "open_questions": ["Is the date still the 14th?"],
    })
    kept = cf.run_thread(thread["conv"], thread["db"], model)
    assert kept == 5
    rows = {r.field: r for r in thread["db"].query(CallFinding).filter(CallFinding.conversation_id == thread["conv"]).all()}
    assert rows["package"].value == "Full Weekend"
    assert rows["addon"].value == "Heirloom album"
    assert rows["price"].value == "5000/event"
    assert rows["guests"].cites == [{"call_id": thread["call_id"], "line": 1}, {"call_id": thread["call_id"], "line": 2}]
    assert rows["question"].value == "Is the date still the 14th?"
    assert "location" not in rows
    assert thread["db"].query(Call).filter(Call.call_id == thread["call_id"]).first().findings_status == "done"


def test_a_price_only_the_client_said_is_a_request(thread):
    model = FakeModel({"findings": [F("price", "4000", [1], said_by="client", status="agreed")], "open_questions": []})
    cf.run_thread(thread["conv"], thread["db"], model)
    row = thread["db"].query(CallFinding).filter(CallFinding.conversation_id == thread["conv"]).one()
    assert row.status == "proposed_by_client"


def test_a_bad_reply_is_retried_once_then_given_up(thread):
    good = {"findings": [F("guests", "150", [1])], "open_questions": []}
    model = FakeModel("not json", good)
    assert cf.run_thread(thread["conv"], thread["db"], model) == 1
    assert "didn't match the schema" in model.calls[1]["messages"][-1]["content"]
    with pytest.raises(cf.FindingsError):
        cf.extract(cf.build_context(thread["conv"], thread["db"]), FakeModel("nope", "still nope"))


def test_the_job_waits_for_the_flag_and_backs_off(thread, monkeypatch):
    monkeypatch.setattr(config, "CALL_FINDINGS_ENABLED", False)
    assert cf.findings_due(thread["db"], FakeModel()) == 0
    monkeypatch.setattr(config, "CALL_FINDINGS_ENABLED", True)
    assert cf.findings_due(thread["db"], FakeModel(cf.RetryLater("429"))) == 0
    call = thread["db"].query(Call).filter(Call.call_id == thread["call_id"]).first()
    assert (call.findings_status, call.findings_attempts) == ("pending", 1)
    assert call.findings_next_at is not None
    call.findings_next_at = None
    thread["db"].commit()
    assert cf.findings_due(thread["db"], FakeModel({"findings": [], "open_questions": []})) == 1


def test_only_the_vendor_reads_them_with_the_cited_lines(thread):
    cf.run_thread(thread["conv"], thread["db"], FakeModel({"findings": [F("guests", "150", [1, 2])], "open_questions": ["Date?"]}))
    res = client.get(f"/conversations/{thread['conv']}/call-findings", headers=make_auth_headers(thread["vendor_user"]))
    assert res.status_code == 200
    body = res.json()
    assert body["open_questions"] == ["Date?"]
    assert body["findings"][0]["lines"] == [
        {"speaker": "client", "at": "0:04", "text": "Could we do 150 guests?"},
        {"speaker": "vendor", "at": "0:08", "text": "150 works. The Full Weekend is $5,000 for you."},
    ]
    # Lines the findings don't cite aren't sent.
    assert "heirloom" not in json.dumps(body).lower()
    assert client.get(f"/conversations/{thread['conv']}/call-findings", headers=make_auth_headers(thread["host"])).status_code == 403


def test_a_contract_send_clears_findings_and_rerun_needs_a_transcript(thread):
    cf.run_thread(thread["conv"], thread["db"], FakeModel({"findings": [F("guests", "150", [1])], "open_questions": []}))
    headers = make_auth_headers(thread["vendor_user"])
    assert client.post(f"/calls/{thread['call_id']}/findings/rerun", headers=headers).json() == {"findings_status": "pending"}
    assert client.post(f"/calls/{thread['call_id']}/findings/rerun", headers=make_auth_headers(thread["host"])).status_code == 404
    ct.forget_thread(thread["conv"], thread["db"])
    assert thread["db"].query(CallFinding).filter(CallFinding.conversation_id == thread["conv"]).count() == 0
    assert client.post(f"/calls/{thread['call_id']}/findings/rerun", headers=headers).status_code == 409



def test_groq_is_chosen_by_setting_and_sends_a_strict_schema(monkeypatch):
    from app import config
    from app.services import call_findings as cf

    monkeypatch.setattr(config, "CALL_FINDINGS_PROVIDER", "groq")
    monkeypatch.setattr(config, "CALL_FINDINGS_MODEL", "openai/gpt-oss-120b")
    monkeypatch.setattr(config, "GROQ_API_KEY", "gsk-test")
    model = cf.default_model()
    assert isinstance(model, cf.GroqModel) and model.name == "openai/gpt-oss-120b"
    seen = {}

    class Reply:
        status_code = 200
        text = ""

        def json(self):
            return {"choices": [{"message": {"content": '{"findings": [], "open_questions": []}'}}]}

    def fake_post(url, headers, json, timeout):
        seen.update(url=url, auth=headers["Authorization"], body=json)
        return Reply()

    monkeypatch.setattr(cf.httpx, "post", fake_post)
    assert model.complete("sys", [{"role": "user", "content": "x"}], {"type": "object"}) == '{"findings": [], "open_questions": []}'
    assert seen["url"] == cf.GROQ_CHAT_URL and seen["auth"] == "Bearer gsk-test"
    assert seen["body"]["response_format"]["json_schema"]["strict"] is True
    assert "provider" not in seen["body"]

    monkeypatch.setattr(config, "CALL_FINDINGS_PROVIDER", "openrouter")
    assert isinstance(cf.default_model(), cf.OpenRouterModel)


def test_a_refused_key_is_not_retried_as_an_outage(monkeypatch):
    from app.services import call_findings as cf

    class Refused:
        status_code = 403
        text = '{"error": "Key limit exceeded"}'

    monkeypatch.setattr(cf.httpx, "post", lambda *a, **k: Refused())
    import pytest
    with pytest.raises(cf.FindingsError) as err:
        cf.GroqModel(name="m", api_key="k").complete("s", [], {})
    assert "Key limit exceeded" in str(err.value)


def test_none_as_ref_id_means_no_item():
    from app.services.call_findings import Finding

    f = Finding(field="guests", value="150", ref_id="none", status="agreed", said_by="both", lines=[1])
    assert f.ref_id is None
