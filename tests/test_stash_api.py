"""The stash search surfaces: companion routes, the poe2 stash command and the MCP tools."""

import json
from datetime import datetime, timedelta, timezone

import pytest
from starlette.testclient import TestClient

from poe2agent import cli, item_check, mcp_server, paths, settings, stash_bands, vendor
from poe2agent.companion import server
from test_companion import content, make  # noqa: F401 - content is a fixture

NOW = datetime(2026, 11, 28, 12, tzinfo=timezone.utc)


@pytest.fixture
def stash_home(scratch_home, stash_repoe, monkeypatch, tmp_path):
    """A data folder and settings file of the test's own, over the RePoE excerpt."""
    monkeypatch.setenv("POE2AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("POE2AGENT_REPOE", str(stash_repoe))
    monkeypatch.setenv("POE2AGENT_CONFIG", str(tmp_path / "config.toml"))
    assert paths.home().is_relative_to(tmp_path) and settings.config_path().is_relative_to(tmp_path)
    settings._cache.clear()
    yield tmp_path
    settings._cache.clear()


def _study(home, finished="2026-11-28T09:00:00Z"):
    """A synthetic finished ring study: one tier to price individually and three priced tiers."""
    def tier(name, price, regex):
        return {"name": name, "priceDivine": price, "samples": 8, "depth": 40, "date": finished,
                "regex": regex, "step": "1 div"}
    record = {
        "id": "20261128T090000-test", "kind": "rings", "league": "Test League", "status": "complete",
        "planned": 3, "done": 3, "error": None, "finished": finished,
        "rates": {"divine": 1.0, "exalted": 0.0025, "alch": 0.0125},
        "results": {"rings-all": {"tiers": [
            {"name": "Price individually", "priceDivine": None, "samples": 0, "regex": None,
             "manualProbes": ["3+ strong rolls"], "date": finished},
            tier("Cast Speed", 1.6, '"^Item Class: Rings$" "^Rarity: Rare$" "cast speed"'),
            tier("Maximum Mana", 0.6, '"^Item Class: Rings$" "^Rarity: Rare$" "maximum mana"'),
            tier("Market floor", 0.1, '"^Item Class: Rings$" "^Rarity: Rare$"'),
        ]}},
    }
    folder = home / "home" / "trade" / "studies"
    folder.mkdir(parents=True)
    (folder / f"{record['id']}.json").write_text(json.dumps(record), encoding="utf-8")


def test_sell_bands_from_saved_studies(stash_home):
    _study(stash_home)
    result = stash_bands.bands("Rings", now=NOW, league="Test League")
    group = next(g for g in result["groups"] if g["target"] == "rings-all")
    # The lowest band is about 0.5 divine as a whole number of exalted orbs (0.5 / 0.0025 = 200).
    assert group["floor"] == {"amount": 200, "currency": "exalted", "priceDivine": 0.5, "label": "200 exalted"}
    assert [card["title"] for card in group["bands"]] == ["List at 1.5 divine", "List at 240 exalted"]
    assert group["notBanded"] == ["Market floor"] and "1 cheaper tier is not banded" in group["note"]
    assert group["freshness"] == {"state": "fresh", "hours": 3.0}
    assert group["individual"][0]["title"] == "Price individually"
    assert stash_bands.freshness("2026-11-27T00:00:00Z", NOW)["state"] == "stale"
    assert stash_bands.floor({})["label"] == "0.5 divine"
    assert stash_bands.price_label(0.3, {"exalted": 0.0025}) == "120 exalted"
    with pytest.raises(ValueError, match="no sell bands for belts"):
        stash_bands.bands("Belts")
    with pytest.raises(ValueError, match="changed"):
        stash_bands.find("Rings", None, "rings-all:99")


def test_stash_routes(stash_home, content, monkeypatch):
    _study(stash_home)
    companion = make(stash_home, content, [])
    copied = []
    monkeypatch.setattr(vendor, "copy_to_clipboard", lambda text: copied.append(text))
    with TestClient(server.create_app(companion)) as client:
        flows = client.get("/api/stash/flows").json()
        assert flows["stage"] == "early" and flows["build"] is None
        rings = next(row for row in flows["classes"] if row["id"] == "Rings")
        assert "keep" not in rings["intents"] and "Breach Ring" in rings["variants"]
        assert flows["check"][0]["rule"] == "breach-bases-rings" and flows["check"][0]["receipt"] is None
        assert "breach-provenance" in flows["unverified"]

        assert client.post("/api/stash/stage", json={"stage": "late"}).json() == {"stage": "late"}
        assert client.post("/api/stash/stage", json={"stage": "mid"}).status_code == 400
        assert client.get("/api/stash/flows").json()["stage"] == "late"
        assert 'league_stage = "late"' in settings.config_path().read_text(encoding="utf-8")

        flow = {"itemClass": "wand", "intent": "sell"}
        plan = client.post("/api/stash/plan", json=flow).json()
        card = plan["cards"][0]
        assert plan["stage"] == "late" and card["receipt"] is None
        assert item_check.search_matches(card["regex"], ["Item Class: Wands", "Rarity: Rare", "Doom Loop",
                                                         "Withered Wand", "+4 to Level of all Spell Skills"])
        receipt = client.post("/api/stash/copy", json={"source": "plan", "flow": flow, "card": card["id"]}).json()
        assert receipt["copied"] and copied == [card["regex"]] and receipt["receipt"]["title"] == card["title"]
        again = client.post("/api/stash/plan", json=flow).json()["cards"][0]
        assert again["receipt"]["sentAt"] == receipt["receipt"]["sentAt"]
        # A card from another stage is a different search: its receipt does not carry over.
        early = client.post("/api/stash/plan", json={**flow, "stage": "early"}).json()["cards"][0]
        assert early["id"] == card["id"] and early["receipt"] is None

        check = client.post("/api/stash/copy", json={"source": "check", "card": "amulet-spell-levels"}).json()
        assert check["copied"] and "Amulets" in copied[-1]
        bands = client.get("/api/stash/bands", params={"class": "ring"}).json()
        band = next(g for g in bands["groups"] if g["target"] == "rings-all")["bands"][0]
        assert client.post("/api/stash/copy", json={"source": "band", "band": {"itemClass": "Rings"},
                                                    "card": band["id"]}).json()["copied"]
        assert copied[-1] == band["regex"]

        page = client.get("/").text
        assert "/static/stash.js" in page and "/static/stash.css" in page and "<span>Stash</span>" in page
        assert "function openStash" in client.get("/static/stash.js").text
        assert client.post("/api/stash/copy", json={"source": "plan", "flow": flow, "card": "nope"}).status_code == 409
        assert client.post("/api/stash/plan", json={"itemClass": "boots", "intent": "craft"}).status_code == 400
        assert client.post("/api/stash/plan", json={"itemClass": "ring", "intent": "keep"}).status_code == 400
        assert client.post("/api/stash/plan", content="{}", headers={"content-type": "text/plain"}).status_code == 415
        monkeypatch.setattr(vendor, "copy_to_clipboard", lambda text: "Clipboard unavailable")
        failed = client.post("/api/stash/copy", json={"source": "check", "card": "amulet-spell-levels"})
        assert failed.status_code == 503 and failed.json()["regex"]


def test_stash_command(stash_home, capsys, monkeypatch):
    copied = []
    monkeypatch.setattr(vendor, "copy_to_clipboard", lambda text: copied.append(text))
    assert cli.main(["stash", "stage"]) == 0 and capsys.readouterr().out.strip() == "early"
    assert cli.main(["stash", "stage", "late"]) == 0 and capsys.readouterr().out.strip() == "late"
    assert cli.main(["stash", "plan", "staves", "--intent", "craft", "--copy", "1"]) == 0
    out = capsys.readouterr()
    assert out.out.startswith("1. Magic staves with top spell levels") and "+6 to Level of all Spell Skills" in out.out
    assert copied and "Copied search 1" in out.err
    assert cli.main(["stash", "plan", "ring", "--intent", "craft", "--stage", "early", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["stage"] == "early" and result["cards"][0]["rule"] == "craft-rings-top"
    assert cli.main(["stash", "plan", "amulet", "--intent", "keep", "--build", "caster-lightning-ci", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["build"] == "caster-lightning-ci"
    assert cli.main(["stash", "check", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["cards"][0]["rule"] == "breach-bases-rings"
    assert cli.main(["stash", "flows"]) == 0 and json.loads(capsys.readouterr().out)["stage"] == "late"
    with pytest.raises(SystemExit):
        cli.main(["stash", "plan", "boots", "--intent", "craft"])
    _study(stash_home)
    assert cli.main(["stash", "bands", "rings"]) == 0
    assert "List at 1.5 divine - Cast Speed" in capsys.readouterr().out


def test_stash_mcp_tools(stash_home, monkeypatch):
    copied = []
    monkeypatch.setattr(vendor, "copy_to_clipboard", lambda text: copied.append(text))
    result = mcp_server.stash_search("amulet", "craft", stage="late", copy_card=1)
    assert result["copied"] and copied == [result["cards"][0]["regex"]]
    assert mcp_server.stash_search("", "check", stage="late")["cards"][0]["rule"] == "breach-bases-rings"
    tablet = mcp_server.stash_search("tablet", "craft", variant="Breach", stage="late")
    assert tablet["cards"][0]["unverified"][0]["id"] == "corrupted-tablet-mods"
    with pytest.raises(ValueError, match="tablet type"):
        mcp_server.stash_search("tablet", "craft")
    with pytest.raises(ValueError, match="copy_card"):
        mcp_server.stash_search("ring", "craft", copy_card=99)
    _study(stash_home)
    bands = mcp_server.stash_bands("ring")
    assert next(g for g in bands["groups"] if g["target"] == "rings-all")["bands"]
