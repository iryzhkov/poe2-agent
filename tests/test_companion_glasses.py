"""The glasses' cards (companion.glasses) over the example states, and their routes."""

import asyncio
import json

import pytest
from starlette.testclient import TestClient

from poe2agent.companion import glasses
from poe2agent.companion.server import WEB_DIR, Companion, create_app

STATES = {
    path.stem: doc["state"]
    for path in sorted((WEB_DIR / "fixtures").glob("*.json"))
    if (doc := json.loads(path.read_text(encoding="utf-8"))).get("state")
}


def cards(name, **changes):
    return {card["id"]: card for card in glasses.view({**STATES[name], **changes})["cards"]}


def texts(card):
    return [line["text"] for line in card["lines"]]


@pytest.mark.parametrize("name", STATES)
def test_every_example_state_makes_cards_that_fit(name):
    view = glasses.view(STATES[name])
    ids = [card["id"] for card in view["cards"]]
    assert ids and len(ids) == len(set(ids))
    for card in view["cards"]:
        assert card["title"] and card["tone"] in ("calm", "todo", "bad", "good")
        assert len(card["lines"]) <= glasses.LINES
        for line in card["lines"]:
            assert line["text"] and "None" not in line["text"] and "{" not in line["text"]
            assert line["at"] is None or line["at"] in glasses.COMPASS
    assert "Example" not in json.dumps([card for card in view["cards"] if card["id"] in ("run", "session")]), "no character names"


def test_an_empty_state_still_has_a_card():
    assert glasses.view({})["cards"][0]["title"] == "Push on"


def test_the_first_card_is_the_thing_to_do():
    now = cards("cemetery")["now"]
    assert (now["title"], now["at"], now["label"]) == ("Talk to Lachlann the Lost", "S", "Cemetery of the Eternals · level 7")
    now = cards("upgrades")["now"]
    assert (now["title"], now["tone"]) == ("+2 passives", "todo")
    assert "5 levels under · Farm here" in texts(cards("under-level")["now"])
    assert cards("halls-of-the-dead")["now"]["title"] == "3 upgrades left here"
    assert cards("boss-prep")["boss"]["tone"] == "bad"


def test_steps_that_wait_on_a_locked_exit_are_left_out():
    words = [step["text"] for step in glasses.open_steps(STATES["jungle-locked"])]
    assert words and not any("Matlan Waterways" in text or "Return later" in text for text in words)


def test_town_names_an_errand_once():
    now = cards("go-back-town")["now"]
    assert now["title"] == "Before you leave: Give the letter to Shambrin"
    assert not any("Shambrin" in text for text in texts(now))
    assert any(text.startswith("Collect +10% Cold Resistance") for text in texts(cards("town")["now"]))


def test_the_filter_alert_waits_for_town():
    warning = {"kind": "reload", "filter": "Example.filter"}
    assert glasses.view({**STATES["town"], "filterWarning": warning})["alert"]["text"] == "Reload your item filter"
    assert glasses.view({**STATES["cemetery"], "filterWarning": warning})["alert"] is None


def test_what_was_left_behind_is_the_alert_and_is_spoken():
    view = glasses.view(STATES["left-behind"])
    assert view["alert"]["text"] == "Left behind: +1 charm slot in Valley of the Titans"
    assert view["say"] == {"key": view["alert"]["key"], "text": view["alert"]["text"]}
    assert glasses.view(STATES["cemetery"])["say"]["text"] == "Talk to Lachlann the Lost, south"


def test_a_closed_game_is_said_first_and_stops_the_clocks():
    view = glasses.view({**STATES["map-card"], "game": {"offline": True}})
    assert view["cards"][0]["id"] == "off" and view["say"] is None
    assert all(not card["clock"]["running"] for card in view["cards"] if card["clock"])
    assert cards("map-card")["now"]["clock"] == {"seconds": 190.0, "running": True}


def test_routes(tmp_path):
    log = tmp_path / "Client.txt"
    log.write_text("", encoding="utf-8")
    companion = Companion(db_path=tmp_path / "companion.db", log=log)
    app = create_app(companion)
    with TestClient(app) as client:
        page = client.get("/glasses")
        assert page.status_code == 200 and "mrbd-web-app-capable" in page.text
        assert client.get("/api/glasses").json()["cards"]
        assert client.post("/api/glasses", json={}).status_code == 405, "the glasses only read"

    async def first_messages():
        route = next(route for route in app.routes if getattr(route, "path", "") == "/api/glasses/stream")
        response = await route.endpoint(None)
        body = response.body_iterator
        sent = [await anext(body)]
        companion.broadcast()
        sent.append(await anext(body))
        assert companion.listeners
        await body.aclose()
        assert not companion.listeners
        return sent

    for message in asyncio.run(first_messages()):
        assert json.loads(message.removeprefix("data: "))["cards"]
