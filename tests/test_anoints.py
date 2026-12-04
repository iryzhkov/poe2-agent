import pytest

from poe2agent import anoints, economy


def snapshot(**prices):
    names = {"Fear": "Concentrated Liquid Fear", "Ire": "Diluted Liquid Ire", "Envy": "Liquid Envy",
             "Contempt": "Potent Liquid Contempt"}
    items = {names[word]: {"name": names[word], "category": "Delirium", "divine": value}
             for word, value in prices.items()}
    items["Ancient Concentrated Liquid Fear"] = {
        "name": "Ancient Concentrated Liquid Fear", "category": "Delirium", "divine": 0.001}
    return {"league": "Test", "fetched": "now", "items": items}


def test_prices_ignore_ancient_emotions(monkeypatch):
    monkeypatch.setattr(economy, "prices", lambda *args, **kwargs: snapshot(Fear=2, Ire=0.1, Envy=1, Contempt=7))
    sent = {}

    def call(command, **params):
        sent.update(params, command=command)
        return {"results": [{"recipe": ["Fear", "Ire", "Unknown"]}]}

    result = anoints.suggest(call, max_divine=5, query="mana")
    assert sent["emotionPrices"] == {"Fear": 2, "Ire": 0.1, "Envy": 1, "Contempt": 7}
    assert (sent["source"], sent["maxDivine"], sent["query"]) == ("anoint", 5, "mana")
    assert result["results"][0]["recipe"] == ["Concentrated Liquid Fear", "Diluted Liquid Ire", "Unknown"]
    assert result["prices"]["league"] == "Test"


def test_missing_prices_rank_without_a_budget_but_never_ignore_one(monkeypatch):
    def offline(*args, **kwargs):
        raise economy.FetchError("offline")

    monkeypatch.setattr(economy, "prices", offline)
    result = anoints.suggest(lambda *args, **kwargs: {"results": [{"recipe": ["Fear"]}]})
    assert result["results"] == [{"recipe": ["Fear"]}]
    assert result["prices"] == {"error": "offline"}
    with pytest.raises(RuntimeError, match="budget without prices"):
        anoints.suggest(lambda *args, **kwargs: {}, max_divine=5)


@pytest.mark.parametrize("budget", [0, -1, float("nan"), float("inf")])
def test_budget_must_be_positive(budget):
    with pytest.raises(ValueError, match="positive"):
        anoints.suggest(lambda *args, **kwargs: {}, max_divine=budget)
