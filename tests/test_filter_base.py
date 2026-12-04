"""Updating the NeverSink base filter, whether the game loaded the result, and the league's age.

The bases here are small and made up; NeverSink's own file is never part of the tests, and no test
goes to the network: the fetcher is injected.
"""

import json
import os
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote

import pytest
from starlette.testclient import TestClient

from poe2agent import economy, economy_history, filter_base, paths
from poe2agent.cli import build_parser
from poe2agent.companion.logwatch import parse_line
from poe2agent.companion.server import Companion, create_app
from poe2agent.companion.stage import FilterStage
from poe2agent.filter_base import BaseChanged, BaseUpdater, newer, version_key
from poe2agent.filter_store import FilterStore, GameItems, PlanCompiler, PlanStore
from poe2agent.filters import FilterError
from poe2agent.trade_client import TradeClient
from test_filters import ladder  # noqa: F401
from test_loot_styles import BASE, NAMES, RINGS, game_items, tagged_plan

PIN = {"X-Edit-Pin": "0042"}
DAY = 86400


def base_text(version: str, blocks: str = BASE, strictness: str = "3-STRICT") -> str:
    return (f"#=====\n# NeverSink's Indepth Loot Filter\n#=====\n# VERSION:  {version}\n# TYPE:     {strictness}\n\n{blocks}")


OLD = base_text("0.9.4.2026.327.17", BASE + '\n#Show # $type->exotic $tier->off\n#\tBaseType == "Gold"\n')
NEW_BLOCKS = (
    BASE.replace('"Divine Orb"', '"Divine Orb" "Chaos Orb"').replace('"Chaos Orb" "Gnawed Jawbone"', '"Gnawed Jawbone"')
    .replace("Show # $type->currency $tier->c", "Hide # $type->currency $tier->c")
    .replace("Hide # $type->sockets->general $tier->supplylow", "Show # $type->sockets->general $tier->supplylow")
    .replace('"Medved\'s Saga" "Omen of Light"', '"Medved\'s Saga"')
    .replace('"Breach Splinter"', '"Breach Splinter" "Orb of 1.0"')
    + '\nShow # $type->currency->omen $tier->e\n\tBaseType == "Omen of Light"\n'
    + '\nShow # $type->brandnew $tier->x\n\tBaseType == "Divine Orb"\n')
NEW = base_text("1.0.0", NEW_BLOCKS)  # the release below is 1.0.0a: the file can lag behind its tag


class Site:
    """GitHub, as far as the updater uses it."""

    def __init__(self, tag="1.0.0a", **files):
        self.tag, self.files, self.calls = tag, files or {"3-STRICT": NEW}, []

    def __call__(self, url):
        self.calls.append(url)
        if url == filter_base.RELEASE_URL:
            return json.dumps({"tag_name": self.tag}).encode()
        for strictness, text in self.files.items():
            if url == f"{filter_base.RAW_URL}{self.tag}/{quote(f'NeverSink{chr(39)}s filter 2 - {strictness}.filter')}":
                return text.encode() if isinstance(text, str) else text
        raise FilterError("Could not download from raw.githubusercontent.com: 404")


def offline(url):
    raise FilterError("offline")


@pytest.fixture
def setup(tmp_path, monkeypatch, ladder):  # noqa: F811
    """Two plans on one base, both compiled, and a made-up release."""
    game = game_items(tmp_path / "repoe", [*NAMES, *RINGS])
    monkeypatch.setenv("POE2AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("POE2AGENT_FILTER_DIR", str(tmp_path / "filters"))
    monkeypatch.setenv("POE2AGENT_REPOE", str(game.dir))
    monkeypatch.setenv("POE2AGENT_EDIT_PIN", PIN["X-Edit-Pin"])
    paths.filter_dir().mkdir()
    (paths.filter_dir() / "NS Test.filter").write_text(OLD, encoding="utf-8", newline="")
    plans = PlanStore()
    plans.save_shared_policy({"early_league": False})
    plans.save(tagged_plan())
    plans.save({"name": "Plain", "base": "ns test.filter", "rules": []})
    plans.save({"name": "Other", "rules": []})
    compiler = PlanCompiler(FilterStore(), ladder)
    for name in ("Colours", "Plain"):
        paths.filter_dir().joinpath(f"{name}.filter").write_text(compiler.build(plans.get(name))[0].render())
    site = Site()
    monkeypatch.setattr(filter_base, "download", site)
    return site


@pytest.fixture
def full_data(setup, ladder, monkeypatch):  # noqa: F811
    """Treat the few items of the tests as a full game export that has every class our rules name."""
    compiled = PlanCompiler(FilterStore(), ladder).build(PlanStore().get("Colours"))[0]
    classes = {value for block in compiled.blocks for line in block.lines if line.keyword == "Class" for value in line.values}
    monkeypatch.setattr(GameItems, "class_names", classes | {"Stackable Currency", "Omen", "Augment", "Rings"})
    monkeypatch.setattr(GameItems, "complete", True)


def files():
    """Every filter, plan and backup, to prove that nothing was written."""
    return {str(path): path.read_bytes() for root in (paths.filter_dir(), paths.filter_plans_dir(), paths.filter_backups_dir())
            for path in root.rglob("*") if path.is_file()}


@pytest.mark.parametrize("version, key", [
    ("0.10.4", (0, 10, 4, "")), ("0.10.4a", (0, 10, 4, "a")), ("0.10.4a.2026.327.17", (0, 10, 4, "a")),
    ("0.10.4.2026.327.17", (0, 10, 4, "")), ("v1.0", (1, 0, 0, "")), ("soon", None), ("", None), (None, None)])
def test_versions_are_read_without_the_filterblade_build_date(version, key):
    assert version_key(version) == key


@pytest.mark.parametrize("release, current, expected", [
    ("0.10.4a", "0.10.4a.2026.327.17", False), ("0.10.4a", "0.10.4", True), ("0.10.10", "0.10.4a", True),
    ("1.0.0", "0.10.4a.2026.327.17", True), ("0.10.4a", "1.0.0", False), ("0.10.4a", None, False), (None, "0.10.4", False)])
def test_newer_release(release, current, expected):
    assert newer(release, current) is expected


@pytest.mark.parametrize("content, reason", [
    ("<!doctype html>\n<p>Not here</p>\n", "not a valid filter"),
    (b"\x89PNG\xff\xfe", "not a text file"),
    (BASE, "no NeverSink VERSION header"),
    (base_text("soon"), "no NeverSink VERSION header"),
    (base_text("1.0.0", 'Show\n\tClass == "Rings"\n'), "tags"),
    (NEW + '\n\tBaseType == "Chaos Orb"\n', "outside a Show or Hide block"),
    (base_text("1.0.0", strictness="0-SOFT"), "not the 3-STRICT filter"),
])
def test_a_download_that_is_no_neversink_filter_is_refused(setup, ladder, content, reason):  # noqa: F811
    setup.files = {"3-STRICT": content}
    before = files()
    with pytest.raises(FilterError, match=reason):
        BaseUpdater(ladder).preview()
    assert files() == before


def test_download_limits(monkeypatch):
    class Response:
        def __init__(self, data, length=None):
            self.data, self.headers = data, {} if length is None else {"Content-Length": str(length)}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def read(self, limit):
            return self.data[:limit]

    class Opener:
        def open(self, request, timeout):
            assert timeout and request.full_url.startswith("https://") and "@" not in request.get_header("User-agent")
            if isinstance(answer, Exception):
                raise answer
            return answer

    monkeypatch.setattr(filter_base.urllib.request, "build_opener", lambda *handlers: Opener())
    answer = Response(b"fine", 4)
    assert filter_base.download("https://example.invalid/x") == b"fine"
    for answer, reason in ((Response(b"x" * (filter_base.MAX_BYTES + 1)), "too large"), (Response(b"half", 9), "cut off"),
                           (URLError("no route"), "Could not download"), (TimeoutError(), "Could not download"),
                           (HTTPError("https://example.invalid/x", 302, "Found", {}, None), "Could not download")):
        with pytest.raises(FilterError, match=reason):
            filter_base.download("https://example.invalid/x")
    assert filter_base._NoRedirect().redirect_request() is None


def test_the_release_is_asked_every_twelve_hours_and_fails_quietly(setup, ladder, monkeypatch):  # noqa: F811
    status = BaseUpdater(ladder).status()
    base, = status["bases"]
    assert (status["latest"], base["name"], base["version"], base["strictness"]) == ("1.0.0a", "NS Test", "0.9.4.2026.327.17", "3-STRICT")
    assert base["updateAvailable"] and not base["canUndo"] and base["plans"] == ["Colours", "Plain"]
    BaseUpdater(ladder).status()
    assert setup.calls == [filter_base.RELEASE_URL]
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + filter_base.CHECK_SECONDS + 1)
    assert BaseUpdater(ladder, offline).status()["latest"] == "1.0.0a", "the last known answer"
    setup.tag = "../../evil/main"
    assert BaseUpdater(ladder).status()["latest"] == "1.0.0a"
    (paths.home() / "neversink-release.json").unlink()
    setup.calls.clear()
    status = BaseUpdater(ladder, offline).status()
    assert status["latest"] is None and not status["bases"][0]["updateAvailable"]
    with pytest.raises(FilterError, match="latest release"):
        BaseUpdater(ladder, offline).preview()
    setup.tag = "1.0.0a"
    assert BaseUpdater(ladder).status()["latest"] is None and not setup.calls, "the failure is remembered"
    later = now + filter_base.CHECK_SECONDS + 2 + filter_base.RETRY_SECONDS
    monkeypatch.setattr(time, "time", lambda: later)
    assert BaseUpdater(ladder).status()["latest"] == "1.0.0a" and setup.calls == [filter_base.RELEASE_URL]


def test_preview_groups_the_changes_and_writes_nothing(setup, full_data, ladder):  # noqa: F811
    before = files()
    preview = BaseUpdater(ladder).preview()
    assert files() == before
    assert preview["source"] == "official:3-STRICT" and not preview["errors"] and not preview["identical"]
    assert (preview["current"]["version"], preview["new"]["version"]) == ("0.9.4.2026.327.17", "1.0.0a")
    changes = next(plan["changes"] for plan in preview["plans"] if plan["plan"] == "Colours")
    rows = {group: {row["item"]: row for row in found["items"]} for group, found in changes.items()}
    assert {group: found["count"] for group, found in changes.items()} == {group: len(found) for group, found in rows.items()}
    assert rows["up"]["Chaos Orb"] == {"item": "Chaos Orb", "from": "Valuable (B)", "to": "Top (S)"}
    assert rows["down"]["Omen of Light"]["from"] == "Wanted (A)" and rows["down"]["Omen of Light"]["to"] == "On the way (E)"
    assert rows["newlyHidden"]["Armourer's Scrap"]["to"] == "Hidden"
    # Maps always show runes, so only the campaign changes.
    assert rows["newlyShown"]["Iron Rune"]["where"] == ["Campaign"]
    assert "Divine Orb" not in {name for found in rows.values() for name in found}
    assert preview["newItems"] == ["Orb of 1.0"] and preview["removedItems"] == []
    assert "brandnew x" in preview["unmapped"]
    blocks = {row["block"]: (row["current"], row["new"]) for row in preview["blocks"]}
    assert blocks == {"currency c": ("Show", "Hide"), "sockets->general supplylow": ("Hide", "Show"),
                      "exotic off": ("off", "missing"), "currency->omen e": ("missing", "Show"), "brandnew x": ("missing", "Show")}
    assert preview["unknownNames"] == ["Orb of 1.0"]
    warnings = " ".join(preview["warnings"])
    assert "FilterBlade" in warnings and "poe2 data update" in warnings


def test_preview_sees_changes_of_larger_stacks_only(setup, ladder):  # noqa: F811
    stacked = 'Show # $type->currency->splinter $tier->{}\n\tBaseType == "Breach Splinter"\n\tStackSize >= 20\n\n'
    (paths.filter_dir() / "NS Test.filter").write_text(base_text("0.9.4", stacked.format("t3") + BASE), encoding="utf-8")
    setup.files = {"3-STRICT": base_text("1.0.0", stacked.format("t2") + BASE)}
    plan = next(plan for plan in BaseUpdater(ladder).preview()["plans"] if plan["plan"] == "Colours")
    assert plan["changes"]["up"] == {"count": 1, "items": [
        {"item": "Breach Splinter", "from": "Detour (C)", "to": "Valuable (B)", "stacks": [20]}]}
    assert sum(group["count"] for group in plan["changes"].values()) == 1


def test_an_older_base_needs_an_explicit_confirmation(setup, ladder):  # noqa: F811
    path = paths.filter_dir() / "NS Test.filter"
    path.write_text(OLD.replace("0.9.4.2026", "1.0.1.2026"), encoding="utf-8")
    updater = BaseUpdater(ladder)
    note = "Older than your base (1.0.1.2026.327.17)."
    status = updater.status()["bases"][0]
    assert not status["updateAvailable"] and status["releaseNote"] == note
    preview = updater.preview()
    assert preview["older"] and preview["warnings"][0] == note
    before = files()
    with pytest.raises(FilterError, match="older than your base.*--allow-older"):
        updater.prepare_update(preview["token"])
    assert files() == before
    assert updater.prepare_update(preview["token"], allow_older=True).text.endswith(NEW)
    # The same release, refreshed by FilterBlade later.
    path.write_text(OLD.replace("0.9.4.2026", "1.0.0a.2026"), encoding="utf-8")
    preview = updater.preview()
    assert not preview["older"] and "replaces those refreshed item lists" in preview["warnings"][0]
    assert updater.prepare_update(preview["token"])


def test_update_writes_the_base_and_its_plans_and_undo_brings_them_back(setup, ladder):  # noqa: F811
    store = FilterStore()
    before = files()
    updater = BaseUpdater(ladder)
    preview = updater.preview()
    result = updater.commit(BaseUpdater(ladder).prepare_update(preview["token"]))
    assert result["outputs"] == ["Colours", "Plain"] and result["version"] == "1.0.0a"
    assert store._local("NS Test").read_text(encoding="utf-8").endswith(NEW)
    for name in ("Colours", "Plain"):
        assert "Orb of 1.0" in store._local(name).read_text(encoding="utf-8")
    assert not store._local("Other").exists()
    status = BaseUpdater(ladder).status()["bases"][0]
    assert status["version"] == "1.0.0a" and status["canUndo"] and not status["updateAvailable"]
    assert BaseUpdater(ladder).preview()["identical"]

    undone = updater.commit(BaseUpdater(ladder).prepare_undo())
    assert undone["undone"] and undone["outputs"] == ["Colours", "Plain"]
    assert store._local("NS Test").read_bytes() == OLD.encode()
    assert {path: data for path, data in files().items() if path in before} == before, "the plans are compiled on it again"
    with pytest.raises(FilterError, match="none to undo"):
        BaseUpdater(ladder).prepare_undo()


def test_undo_is_refused_after_a_later_change(setup, ladder):  # noqa: F811
    updater = BaseUpdater(ladder)
    updater.commit(updater.prepare_update(updater.preview()["token"]))
    path = FilterStore()._local("NS Test")
    updated = path.read_text(encoding="utf-8")
    path.write_text(updated + "\nShow # mine\n", encoding="utf-8")
    with pytest.raises(BaseChanged, match="edited after the update"):
        BaseUpdater(ladder).prepare_undo()
    FilterStore().write("NS Test", updated, "edit: set")
    with pytest.raises(FilterError, match="none to undo"):
        BaseUpdater(ladder).prepare_undo()


@pytest.mark.parametrize("change", ["download", "settings", "base", "token", "source"])
def test_only_the_previewed_content_is_applied(setup, ladder, change):  # noqa: F811
    token, source = BaseUpdater(ladder).preview()["token"], None
    if change == "download":
        setup.files = {"3-STRICT": NEW.replace('"Orb of 1.0"', '"Orb of 1.1"')}
    elif change == "settings":
        PlanStore().save_shared_policy({"items": {"Chaos Orb": "quiet"}})
    elif change == "base":
        (paths.filter_dir() / "NS Test.filter").write_text(OLD + "# note\n", encoding="utf-8")
    elif change == "token":
        token = ""
    else:
        setup.files["4-VERY-STRICT"] = base_text("1.0.0", NEW_BLOCKS, "4-VERY-STRICT")
        source = "official:4-VERY-STRICT"
    before = files()
    with pytest.raises(BaseChanged, match="Preview the update again"):
        BaseUpdater(ladder).prepare_update(token, source=source)
    assert files() == before


def test_a_change_between_the_check_and_the_write_is_refused(setup, ladder):  # noqa: F811
    updater = BaseUpdater(ladder)
    change = updater.prepare_update(updater.preview()["token"])
    PlanStore().save_shared_policy({"items": {"Chaos Orb": "quiet"}})
    before = files()
    with pytest.raises(BaseChanged):
        updater.commit(change)
    assert files() == before


@pytest.mark.parametrize("change", ["added", "moved"])
def test_the_plans_that_use_the_base_are_checked_again_at_the_write(setup, ladder, change):  # noqa: F811
    updater = BaseUpdater(ladder)
    prepared = updater.prepare_update(updater.preview()["token"])
    PlanStore().save({"name": "Other", "base": "NS Test", "rules": []} if change == "added" else {"name": "Plain", "rules": []})
    before = files()
    with pytest.raises(BaseChanged):
        updater.commit(prepared)
    assert files() == before


def test_two_plans_that_write_the_same_file_are_refused(setup, ladder):  # noqa: F811
    PlanStore().save({"name": "Other", "base": "NS Test", "output": "COLOURS.filter", "rules": []})
    updater = BaseUpdater(ladder)
    assert "same filter" in updater.preview()["errors"][0]["message"]
    assert not any(source.casefold() == "filter:colours" for source in updater.status()["bases"][0]["sources"])


def test_a_failed_index_write_keeps_the_old_index(setup, monkeypatch):
    store = FilterStore()
    store.write("NS Test", NEW, "first")
    history, replaced = store.history("NS Test"), os.replace

    def fail(source, target):
        if str(target).endswith("index.json"):
            raise OSError("disk full")
        return replaced(source, target)

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError, match="disk full"):
        store.write("NS Test", OLD, "second")
    assert store.history("NS Test") == history and history


def test_one_plan_with_an_error_leaves_every_file_untouched(setup, ladder):  # noqa: F811
    PlanStore().save({"name": "Plain", "base": "NS Test", "rules": [{"name": "bad", "match": {"ItemLevel": ["high"]}}]})
    before = files()
    preview = BaseUpdater(ladder).preview()
    assert preview["token"] is None and [row["plan"] for row in preview["errors"]] == ["Plain"]
    assert "expects numbers" in preview["errors"][0]["message"]
    assert next(plan for plan in preview["plans"] if plan["plan"] == "Colours")["changes"]
    with pytest.raises(FilterError, match="Nothing was changed. Plain: "):
        BaseUpdater(ladder).prepare_update("any")
    assert files() == before


@pytest.mark.parametrize("undo", [False, True])
def test_a_failed_write_puts_everything_back(setup, ladder, monkeypatch, undo):  # noqa: F811
    updater = BaseUpdater(ladder)
    change = updater.prepare_update(updater.preview()["token"])
    if undo:
        updater.commit(change)
        change = BaseUpdater(ladder).prepare_undo()
    before = files()
    write = FilterStore.write

    def fail(self, name, *args, **kwargs):
        if name == "Plain":
            raise OSError("disk full")
        return write(self, name, *args, **kwargs)

    monkeypatch.setattr(FilterStore, "write", fail)
    with pytest.raises(OSError, match="disk full"):
        updater.commit(change)
    assert files() == before


def test_an_installed_filter_can_be_the_new_base(setup, ladder):  # noqa: F811
    online = paths.filter_dir() / "OnlineFilters"
    online.mkdir()
    (online / "AbCd").write_text("#Online Item Filter\n#name:My Blade\n#version:0.5.5h\n" + base_text("1.0.0.2027.12.3", NEW_BLOCKS))
    sources = BaseUpdater(ladder).status()["bases"][0]["sources"]
    assert sources["filter:online:AbCd"] == "My Blade (subscription)"
    assert not {"filter:NS Test", "filter:Colours", "filter:Plain"} & set(sources), "never itself or a compiled filter"
    updater = BaseUpdater(ladder, offline)
    preview = updater.preview(source="filter:online:AbCd")
    assert preview["new"] == {"version": "1.0.0.2027.12.3", "strictness": "3-STRICT", "filterBlade": True}
    assert not any("FilterBlade" in warning for warning in preview["warnings"]), "its choices are not lost"
    updater.commit(updater.prepare_update(preview["token"], source="filter:online:AbCd"))
    assert "#Online Item Filter" not in (paths.filter_dir() / "NS Test.filter").read_text()
    for source in ("filter:Colours", "filter:../x", "https://example.com/x.filter", "official:9"):
        with pytest.raises(FilterError, match="Choose a source"):
            updater.preview(source=source)


def test_which_base(setup, ladder):  # noqa: F811
    (paths.filter_dir() / "Second.filter").write_text(OLD)
    with pytest.raises(FilterError, match="No filter plan uses 'Second'"):
        BaseUpdater(ladder).preview("Second")
    PlanStore().save({"name": "Third", "base": "Second", "rules": []})
    with pytest.raises(FilterError, match="several base filters"):
        BaseUpdater(ladder).preview()
    assert [plan["plan"] for plan in BaseUpdater(ladder).preview("second")["plans"]] == ["Third"]


def test_command_line_arguments():
    args = build_parser().parse_args(["filter", "base", "update", "abc", "--source", "official:3-STRICT"])
    assert (args.base_command, args.token, args.source, args.base) == ("update", "abc", "official:3-STRICT", None)
    for command in ("status", "preview", "undo"):
        assert build_parser().parse_args(["filter", "base", command]).base_command == command


@pytest.fixture
def desk(setup, tmp_path, ladder):  # noqa: F811
    companion = Companion(tmp_path / "tracker.db", log=tmp_path / "Client.txt")
    companion.filter_stage._ladder = ladder
    with TestClient(create_app(companion)) as client:
        yield client, companion


def test_desk_base_card(desk):
    client, _ = desk

    def post(action, body, headers=PIN):
        return client.post(f"/api/filter/base/{action}", json=body, headers=headers)

    assert client.get("/api/filter/base").json()["bases"][0]["updateAvailable"]
    before = files()
    preview = post("preview", {"base": "NS Test"}, {}).json()
    body = {key: preview[key] for key in ("base", "source", "token")}
    for action in ("update", "undo"):
        assert post(action, body, {}).status_code == 401
        assert post(action, body, {**PIN, "Origin": "https://example.org"}).status_code == 403
    assert post("update", {**body, "token": "0" * 64}).status_code == 409
    assert post("update", {**body, "token": 5}).status_code == 422
    assert files() == before
    base = paths.filter_dir() / "NS Test.filter"
    base.write_bytes(OLD.replace("0.9.4.2026", "2.0.0.2026").encode())
    older = {**body, "token": post("preview", {"base": "NS Test"}, {}).json()["token"]}
    for answer in (None, "yes", False):
        assert post("update", {**older, "allowOlder": answer}).status_code == 422
    base.write_bytes(OLD.encode())
    updated = post("update", body)
    assert updated.status_code == 200 and "Reload Colours, Plain" in updated.json()["inGame"], updated.text
    assert client.get("/api/filter/base").json()["bases"][0]["canUndo"]
    assert post("undo", {"base": "NS Test"}).status_code == 200
    assert (paths.filter_dir() / "NS Test.filter").read_bytes() == OLD.encode()
    assert post("undo", {"base": "NS Test"}).status_code == 422


# Did the game load it -------------------------------------------------------------------------


def game_settings(chosen, loaded, written):
    config = paths.filter_dir() / "poe2_production_Config.ini"
    config.write_text(f"[UI]\nitem_filter={chosen}\nitem_filter_loaded_successfully={loaded}\n")
    os.utime(config, (written, written))


def test_load_states(setup):
    output = paths.filter_dir() / "Colours.filter"
    os.utime(output, (2000, 2000))
    stage = FilterStage()

    def status(log=None, start=None):
        return stage.load_status("Colours", stage.loaded(log, start), start)

    assert status() == {"state": "unknown", "selected": False, "needsReload": False}
    assert stage.load_status("Never compiled", None, None) is None
    game_settings("Colours.filter", "Colours.filter", 2100)
    for start in (None, 1500):
        assert status(start=start) == {"state": "unknown", "selected": True, "needsReload": False}, "any option writes the file"
    assert status(start=2050) == {"state": "unknown", "selected": True, "needsReload": False}
    game_settings("Colours.filter", "Colours.filter", 1900)
    assert status(start=1500) == {"state": "unknown", "selected": True, "needsReload": True}
    assert status(start=2200) == {"state": "unknown", "selected": True, "needsReload": False}
    game_settings("Old one.filter", "Colours.filter", 1900)
    assert status(start=2200)["state"] == "unknown", "another filter is chosen"
    game_settings("Colours.filter", "Old one.filter", 2300)
    assert status() == {"state": "not-loaded", "lastLoaded": "Old one"}
    game_settings("Colours.filter", "", 2400)
    assert status() == {"state": "not-loaded", "lastLoaded": None}
    game_settings("Old one.filter", "Old one.filter", 2500)
    assert status() == {"state": "unknown", "selected": False, "needsReload": False}
    # The log names an online filter loaded after the settings were written.
    game_settings("Colours.filter", "Colours.filter", 2600)
    assert status({"filter": "AbCd", "ok": True, "time": 2700.0})["state"] == "unknown"
    assert status({"filter": "Colours", "ok": True, "time": 2700.0}) == {"state": "loaded", "time": 2700.0}


def test_a_failed_online_filter_says_why(desk):
    client, companion = desk
    line = ("2026/11/24 23:00:48 3060666231 ddd288d2 [INFO Client 336] [Item Filter] Finished reloading online filter AbCd. "
            "Result: {}. Hash: b63eb663. Type: {}. Message: {}")
    assert parse_line(line.format("true", "Normal", "")).data == {"filter": "AbCd", "ok": True, "type": "Normal"}
    failed = parse_line(line.format("false", "Normal", "No item classes found matching 'X'. Line: 12"))
    assert failed.data == {"filter": "AbCd", "ok": False, "type": "Normal", "message": "No item classes found matching 'X'. Line: 12"}
    assert client.get("/api/filter/profiles").json()["onlineError"] is None
    companion.tracker.handle(failed)
    error = client.get("/api/filter/profiles").json()["onlineError"]
    assert error["message"] == "No item classes found matching 'X'. Line: 12" and error["filter"] == "AbCd"
    game_settings("AbCd", "Colours.filter", failed.time + 5)
    assert companion.filter_stage.online_error(companion.tracker.last_filter), "still the chosen filter"
    game_settings("Colours.filter", "Colours.filter", failed.time + 5)
    assert companion.filter_stage.online_error(companion.tracker.last_filter) is None


@pytest.mark.parametrize("rule, refused", [
    ({"Class": ["Ringz"]}, "Class 'Ringz'"),
    ({"Class": ["Ring"]}, None),
    ({"BaseType": {"op": "==", "values": ["Orb of 1.0", "Chaos Orb"]}}, None),  # unknown names of our rules are left out
])
def test_names_neither_the_data_nor_the_base_has_stop_the_write(setup, full_data, ladder, rule, refused):  # noqa: F811
    plan = PlanStore().save({"name": "Plain", "base": "NS Test", "rules": [{"name": "mine", "match": rule}]})
    before = files()
    compiler = PlanCompiler(FilterStore(), ladder)
    if refused is None:
        assert compiler.compile(plan)["written"]
        return
    with pytest.raises(FilterError, match=refused):
        compiler.compile(plan)
    assert files() == before


def test_a_rule_keeps_names_only_the_base_knows_and_names_what_it_drops(setup, full_data, ladder):  # noqa: F811
    plan = PlanStore().save({"name": "Plain", "base": "NS Test", "rules": [
        {"name": "mine", "match": {"BaseType": {"op": "==", "values": ["Orb of 1.0", "Typo Orb", "Chaos Orb"]}}}]})
    (paths.filter_dir() / "NS Test.filter").write_text(NEW, encoding="utf-8")
    compiler = PlanCompiler(FilterStore(), ladder)
    report = compiler.compile(plan)
    rule = compiler.build(plan)[0].blocks[0]
    assert rule.get("BaseType").values == ["Orb of 1.0", "Chaos Orb"]
    assert "Rule 'mine' left out names neither the game data nor the base filter knows: Typo Orb." in report["warnings"]


def test_names_of_the_base_filter_stay_warnings(setup, full_data, ladder):  # noqa: F811
    base = paths.filter_dir() / "NS Test.filter"
    plan = PlanStore().get("Colours")
    typed = {"mapping": {"currency": {"always_show": {"bases": ["Orb of 1.0"]}}, "hide_below": "wanted"}}
    PlanStore().save_shared_policy(typed)
    base.write_text(OLD.replace('BaseType == "Exalted Orb" "Scroll of Wisdom"', 'BaseType "Orb"'))
    with pytest.raises(FilterError, match="BaseType 'Orb of 1.0' is neither in the game data nor in the base filter"):
        PlanCompiler(FilterStore(), ladder).compile(plan, write=False)
    base.write_text(base.read_text() + '\nShow # $type->currency $tier->a\n\tBaseType == "Orb of 1.0"\n\tClass "Relicz"\n')
    assert not PlanCompiler(FilterStore(), ladder).compile(plan, write=False)["errors"]
    base.write_text(OLD + "\nMinimal\n\tClass == \"Rings\"\n")
    with pytest.raises(FilterError, match="Minimal"):
        PlanCompiler(FilterStore(), ladder).compile(plan, write=False)


# League age -----------------------------------------------------------------------------------


@pytest.fixture
def league_list(tmp_path, monkeypatch):
    monkeypatch.setenv("POE2AGENT_HOME", str(tmp_path / "home"))
    now = 1_700_000_000.0  # 2023-11-14, so the cached list is never from the future

    class Response:
        status, headers = 200, {}

        def __init__(self, names):
            self.names = names

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def read(self):
            return json.dumps({"result": [{"id": name} for name in self.names]}).encode()

    def fetch(day, *names):
        clock = lambda: now + day * DAY  # noqa: E731
        TradeClient(opener=lambda *args, **kwargs: Response(names), clock=clock, monotonic=clock).leagues(ttl=0)

    def refuse(*args, **kwargs):
        raise AssertionError("a page load went to the network")

    monkeypatch.setattr("urllib.request.urlopen", refuse)
    monkeypatch.setattr(economy_history, "_today", lambda: "2023-11-24")
    return fetch


def test_league_age_from_a_known_launch(league_list, monkeypatch):
    assert economy_history.league_age() is None, "nothing is cached"
    league_list(0, "Runes of Aldur", "Standard")
    monkeypatch.setattr(economy_history, "_today", lambda: "2026-12-02")
    assert economy_history.league_age() == {"league": "Runes of Aldur", "day": 186}


@pytest.mark.parametrize("gap, expected", [(1, {"league": "Next League", "day": 9}), (2, {"league": "Next League", "day": 8}), (3, None)])
def test_a_new_league_started_when_the_list_first_had_it(league_list, gap, expected):
    league_list(0, "Old League", "Standard")
    league_list(gap, "Next League", "Old League", "Standard")
    assert economy_history.league_age() == expected
    league_list(gap + 1, "Old League", "Standard")  # gone from the list for a moment
    league_list(gap + 2, "Next League", "Old League", "Standard")
    assert economy_history.league_age() == expected, "the first day is kept"


def test_no_league_age_without_a_reliable_start(league_list):
    league_list(0, "Next League", "Standard")
    assert economy_history.league_age() is None, "the first list ever does not say when its leagues began"
    archive = economy_history.new_archive("Next League")
    economy_history.merge_rates(archive, {"2023-11-10": 100.0})
    economy_history.save(archive)
    assert economy_history.league_age() is None, "the archive only says when price tracking began"
    league_list(1, "Standard")
    league_list(1.5, "Next League", "Standard")
    assert economy_history.league_age() is None, "it was listed before"


def test_the_setup_shows_the_league_age_without_the_network(desk, monkeypatch):
    client, _ = desk
    monkeypatch.setattr(economy, "default_league", lambda *, cache_only: "Runes of Aldur" if cache_only else pytest.fail("not cached"))
    monkeypatch.setattr(economy_history, "_today", lambda: "2026-06-10")
    info = client.get("/api/filter/setup/mapping").json()
    assert info["leagueAge"] == {"league": "Runes of Aldur", "day": 11}
    monkeypatch.setattr(economy_history, "_today", lambda: "2026-05-01")
    assert client.get("/api/filter/setup/mapping").json()["leagueAge"] is None
