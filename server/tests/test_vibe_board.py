"""The vibe board (PR 3): the seed makes the board match its file, a client
hearts up to three photos on their event, and their vibe is the words on
those photos, counted per photo."""
import uuid

import pytest

from app.db.models import Event, User, VibeBoardImage
from app.services.vibe_board_service import client_words
from scripts.seed_vibe_board import seed
from tests.test_api import TestingSessionLocal, client, make_auth_headers_from_parts


def _url(name):
    return f"https://img.example.com/{name}-{uuid.uuid4().hex[:6]}.jpg"


@pytest.fixture
def db():
    session = TestingSessionLocal()
    # Each test starts from an empty board.
    session.query(VibeBoardImage).delete()
    session.commit()
    yield session
    session.close()


def test_the_seed_adds_updates_and_takes_photos_off(db):
    a, b = _url("a"), _url("b")
    entries = [{"image_url": a, "words": ["Elegant"]}, {"image_url": b, "words": ["modern", "minimal"]}]
    assert seed(db, entries, apply=False) == {"added": 2, "updated": 0, "removed": 0}
    assert db.query(VibeBoardImage).count() == 0

    seed(db, entries, apply=True)
    assert seed(db, entries, apply=True) == {"added": 0, "updated": 0, "removed": 0}

    counts = seed(db, [{"image_url": b, "words": ["playful"], "credit": "Studio B"}], apply=True)
    assert counts == {"added": 0, "updated": 1, "removed": 1}
    photos = client.get("/vibe-board").json()["images"]
    assert [(p["image_url"], p["words"], p["credit"]) for p in photos] == [(b, ["playful"], "Studio B")]


@pytest.mark.parametrize("entry", [
    {"image_url": "http://x.com/a.jpg", "words": ["modern"]},
    {"image_url": "https://x.com/a.jpg", "words": []},
    {"image_url": "https://x.com/a.jpg", "words": ["boho"]},
    {"image_url": "https://x.com/a.jpg", "words": ["elegant", "modern", "playful", "minimal"]},
])
def test_the_seed_refuses_a_bad_entry(db, entry):
    with pytest.raises(ValueError):
        seed(db, [entry], apply=True)
    assert db.query(VibeBoardImage).count() == 0


def _photos(db, *word_lists):
    seed(db, [{"image_url": _url("p"), "words": w} for w in word_lists], apply=True)
    return [p["image_id"] for p in client.get("/vibe-board").json()["images"]]


def test_client_words_count_each_hearted_photo(db):
    ids = _photos(db, ["elegant", "traditional"], ["elegant"], ["modern"])
    assert client_words(ids[:2], db) == {"elegant": 2, "traditional": 1}
    assert client_words([], db) == {}


@pytest.fixture
def event(db):
    uid = uuid.uuid4().hex[:8]
    user = User(
        email=f"board_{uid}@t.com", username=f"board_{uid}", password="pw", phone="1", f_name="B",
        l_name="D", age=30, location="Edison, NJ", gender="F", language="EN", token_version=0,
    )
    db.add(user)
    db.commit()
    ev = Event(user_id=user.user_id, name="Wedding", date_iso="2027-06-05", location="Edison, NJ")
    db.add(ev)
    db.commit()
    return f"/events/{ev.event_id}", make_auth_headers_from_parts(user.user_id, user.email, 0)


def test_an_event_saves_up_to_three_hearts(db, event):
    url, headers = event
    ids = _photos(db, ["elegant"], ["modern"], ["playful"], ["minimal"])
    r = client.patch(url, headers=headers, json={"vibe_picks": [ids[0], ids[1], ids[0]]})
    assert r.status_code == 200, r.text
    assert r.json()["vibe_picks"] == [ids[0], ids[1]]

    assert client.patch(url, headers=headers, json={"vibe_picks": ids}).status_code == 422
    assert client.patch(url, headers=headers, json={"vibe_picks": ["not-a-photo"]}).status_code == 400
    assert client.patch(url, headers=headers, json={"vibe_picks": []}).json()["vibe_picks"] == []
