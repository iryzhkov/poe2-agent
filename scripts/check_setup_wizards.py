"""Exercise Desk setup navigation, draft persistence and review in Chromium."""

import argparse
import json
import os
import tempfile
from pathlib import Path

from readme_shots import free_port, start_server

FIXTURES = Path(__file__).resolve().parents[1] / "src/poe2agent/companion/web/fixtures"
PIN = "0042"


# Options that are wider than the text area of their select, so the chosen one would be cut off.
CUT_OFF_OPTIONS = """selects => {
  const pen = document.createElement("canvas").getContext("2d");
  return selects.flatMap(select => {
    const style = getComputedStyle(select);
    pen.font = style.font;
    const room = select.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight) - 16;
    return [...select.options].map(option => option.text).filter(text => pen.measureText(text).width > room);
  });
}"""


def fixture(name):
    return json.loads((FIXTURES / f"desk-setup-{name}.json").read_text())["filterSetup"]


def campaign(page, expect):
    setup = page.locator("#desk-setup")
    page.get_by_role("button", name="New campaign profile", exact=True).click()
    setup.get_by_label("Profile name").fill("Act practice")
    expect(setup.get_by_label("Base filter")).to_have_count(0)
    for name in ("Salvage: quality and sockets: show gear with quality or sockets",
                 "Rares for gold: show other rares to sell"):
        tile = setup.get_by_role("button", name=name, exact=True)
        expect(tile).to_have_attribute("aria-pressed", "true")
        tile.press("Space")
        expect(tile).to_have_attribute("aria-pressed", "false")
    expect(setup.get_by_role("heading", name="Weapons and off-hand")).to_be_visible()

    setup.get_by_role("button", name="Spell", exact=True).click()
    focus = setup.get_by_role("button", name="Focus", exact=True)
    expect(focus).to_have_attribute("aria-pressed", "true")
    focus.press("Space")
    expect(focus).to_have_count(0)
    expect(setup.get_by_role("button", name="All weapons", exact=True)).to_be_focused()
    wands = setup.get_by_role("button", name="Wands", exact=True)
    expect(wands).to_have_attribute("aria-pressed", "true")
    wands.press("Enter")
    expect(wands).to_have_count(0)
    expect(setup.get_by_role("button", name="Wand + Focus: Energy Shield, Evasion / Energy Shield", exact=True)).to_have_count(0)
    show_all = setup.get_by_role("button", name="All weapons", exact=True)
    show_all.press("Enter")
    expect(wands).to_have_attribute("aria-pressed", "false")
    expect(setup.get_by_role("button", name="1H Maces", exact=True)).to_be_visible()
    expect(setup.get_by_role("button", name="Mace + Shield: Armour, Armour / Evasion", exact=True)).to_be_visible()
    show_all.press("Space")
    expect(wands).to_have_count(0)
    setup.get_by_role("button", name="Ranged", exact=True).click()
    bow_combo = setup.get_by_role("button", name="Bow + Quiver: Evasion, Evasion / Energy Shield", exact=True)
    bow_combo.click()
    expect(focus).to_have_count(0)
    quiver = setup.get_by_role("button", name="Quiver", exact=True)
    expect(quiver).to_have_attribute("aria-pressed", "true")
    quiver.press("Space")
    expect(quiver).to_have_attribute("aria-pressed", "false")
    expect(quiver).to_be_focused()
    quiver.press("Enter")
    expect(quiver).to_have_attribute("aria-pressed", "true")
    expect(bow_combo).to_have_attribute("aria-pressed", "true")
    expect(setup.get_by_role("button", name="Act 1 Evasion", exact=True)).to_have_attribute("aria-pressed", "true")
    expect(setup.get_by_role("button", name="Act 2 Evasion", exact=True)).to_have_attribute("aria-pressed", "true")
    all_armour = setup.get_by_role("button", name="Ar: Armour for all acts", exact=True)
    all_armour.click()
    expect(setup.get_by_role("button", name="Act 2 Armour", exact=True)).to_have_attribute("aria-pressed", "true")
    all_armour.click()
    expect(setup.get_by_role("button", name="Act 2 Armour", exact=True)).to_have_attribute("aria-pressed", "false")
    setup.get_by_role("button", name="Act 1 Evasion", exact=True).click()
    setup.get_by_role("button", name="Act 1 Evasion / Energy Shield", exact=True).click()
    setup.get_by_role("button", name="Act 1 Armour / Energy Shield", exact=True).click()
    expect(bow_combo).to_have_count(0)
    setup.get_by_role("button", name="Bow + Quiver", exact=True).click()
    expect(setup.get_by_text("Armour kept as you set it", exact=True)).to_be_visible()
    expect(setup.get_by_role("button", name="Act 1 Armour / Energy Shield", exact=True)).to_have_attribute("aria-pressed", "true")
    expect(setup.get_by_role("button", name="Act 1 Armour", exact=True)).to_have_attribute("aria-pressed", "false")
    expect(setup.get_by_role("button", name="Act 1 Energy Shield", exact=True)).to_have_attribute("aria-pressed", "false")
    setup.get_by_role("button", name="Finish later").click()

    page.reload()
    page.get_by_role("button", name="Resume campaign setup", exact=True).click()
    expect(setup.get_by_role("heading", name="Weapons and off-hand")).to_be_visible()
    expect(setup.get_by_role("button", name="Bows", exact=True)).to_have_attribute("aria-pressed", "true")
    expect(setup.get_by_label("Profile name")).to_have_value("Act practice")
    expect(setup.get_by_role("button", name="Act 1 Armour / Energy Shield", exact=True)).to_have_attribute("aria-pressed", "true")
    setup.get_by_text("More options", exact=True).click()
    expect(setup.locator('.fm-quick-setup input[type="checkbox"]')).to_have_count(0)
    setup.get_by_role("button", name="Add wanted item").click()
    setup.get_by_label("Add an optional field").select_option("class")
    setup.get_by_label("Item Class", exact=True).fill("Wands")
    setup.get_by_label("Add an optional field").select_option("to")
    expiry = setup.get_by_label("Ends before", exact=True)
    expect(expiry.get_by_text("Act 3", exact=True)).to_have_count(1)
    expiry.select_option('"act:3"')
    setup.get_by_role("button", name="Review changes").click()
    expect(setup.get_by_role("heading", name="Review and apply")).to_be_visible()
    act_one = setup.locator(".fm-act-review > div").filter(has=page.get_by_text("Act 1", exact=True))
    expect(act_one.locator(".fm-defence-chip")).to_have_text(["Armour / Energy Shield"])
    expect(setup.get_by_role("button", name="Create and compile")).to_be_visible()
    setup.get_by_role("button", name="Cancel", exact=True).click()
    page.reload()
    expect(setup.get_by_role("button", name="New campaign profile", exact=True)).to_be_visible()
    assert page.evaluate("localStorage.getItem('companion.filterSetup.v1.campaign')") is None


def mapping(page, expect):
    setup = page.locator("#desk-setup")
    setup.get_by_role("button", name="Mapping setup", exact=True).click()
    expect(setup.get_by_text("T1–4 · Area 65–68")).to_be_visible()
    expect(setup.get_by_label("T1–4 end tier")).to_be_hidden()
    setup.get_by_text("Change band edges", exact=True).click()
    setup.get_by_label("T1–4 end tier").select_option("4")
    expect(setup.get_by_text("T1–3 · Area 65–67")).to_be_visible()
    band = setup.locator(".fm-mapping-band").filter(has_text="T11–14 · Area 75–78")
    early = setup.get_by_role("switch", name="Early league")
    expect(early).to_have_attribute("aria-checked", "true")
    expect(setup.get_by_text("Every currency and crafting item is shown and raised.")).to_be_visible()
    early.click()
    expect(early).to_have_attribute("aria-checked", "false")
    signals = setup.get_by_label("Sound, beam and minimap icon from")
    expect(signals).to_have_value("wanted")
    expect(signals.locator("option")).to_have_text(
        ["On the way (E)", "Notable (D)", "Detour (C)", "Valuable (B)", "Wanted (A)", "Top (S)"])
    signals.select_option("detour")
    hide = band.get_by_label("T11–14 hide drops below")
    expect(hide).to_have_value("notable")
    expect(hide.locator("option")).to_have_text(
        ["Nothing extra", "Below On the way (E)", "Below Notable (D)", "Below Detour (C)", "Below Valuable (B)",
         "Below Wanted (A)", "Below Top (S)"])
    cut_off = setup.locator(".fm-mapping-band select, [data-mapping=signals]").evaluate_all(CUT_OFF_OPTIONS)
    assert not cut_off, cut_off
    hide.select_option("detour")
    band.get_by_label("T11–14 lowest waystone").select_option("11")
    setup.get_by_role("button", name="Next").click()
    gear = setup.locator('[data-category="gear"]')
    gear.get_by_text("Settings", exact=True).click()
    spell = setup.get_by_label("Minimum spell skill levels")
    spell.fill("3")
    spell.blur()
    expect(gear.locator("[data-category-summary]")).to_contain_text("+3 spell levels")
    rare_five = setup.get_by_role("button", name="Rare unidentified tiers: T5", exact=True)
    rare_five.click()
    expect(rare_five).to_have_attribute("aria-pressed", "true")
    expect(rare_five).to_be_focused()
    switches = setup.locator('.fm-category-head [role="switch"]')
    for index in range(switches.count()):
        switch = switches.nth(index)
        expect(switch).to_have_attribute("aria-checked", "true")
        switch.click()
        expect(switch).to_have_attribute("aria-checked", "false")
        switch.click()
    setup.locator('[data-category="jewellery"]').get_by_text("Settings", exact=True).click()
    expect(setup.get_by_role("button", name="Caster: already in your list", exact=True)).to_be_disabled()
    resists = setup.get_by_role("button", name="Life and resistances", exact=True)
    # The shipped list already holds the Belt life entry, so the preset starts partly included.
    expect(resists).to_have_attribute("aria-pressed", "mixed")
    resists.click()
    expect(resists).to_have_attribute("aria-pressed", "true")
    resists.click()
    expect(resists).to_have_attribute("aria-pressed", "mixed")
    setup.get_by_role("switch", name="Breach ring bases").click()
    relics = setup.locator('[data-category="relics"]')
    relics.get_by_text("Settings", exact=True).click()
    three = setup.get_by_role("button", name="Hide non-unique relics by cells: 3 cells", exact=True)
    # No relic size is hidden by default; hiding one and showing it again leaves the default.
    expect(three).to_have_attribute("aria-pressed", "false")
    three.click()
    expect(three).to_have_attribute("aria-pressed", "true")
    expect(relics.locator("[data-category-summary]")).to_contain_text("hides")
    three.click()
    expect(three).to_have_attribute("aria-pressed", "false")
    expect(relics.locator("[data-category-summary]")).not_to_contain_text("hides")
    setup.get_by_role("switch", name="Tablets always visible").click()
    page.reload()
    setup.get_by_role("button", name="Resume mapping setup").click()
    expect(gear.locator("[data-category-summary]")).to_contain_text("Rare tier 5")
    gear.get_by_text("Settings", exact=True).click()
    expect(setup.get_by_label("Minimum spell skill levels")).to_have_value("3")
    setup.locator('[data-category="jewellery"]').get_by_text("Settings", exact=True).click()
    expect(setup.get_by_role("switch", name="Breach ring bases")).to_have_attribute("aria-checked", "false")
    expect(setup.get_by_role("switch", name="Tablets always visible")).to_have_attribute("aria-checked", "false")
    setup.get_by_role("button", name="Review changes").click()
    expect(setup.get_by_role("cell", name="T11+", exact=True)).to_be_visible()
    expect(setup.get_by_role("columnheader", name="Tablets and waystones", exact=True)).to_be_visible()
    expect(setup.locator(".fm-mapping-changes")).to_contain_text("Early league on → off")
    expect(setup.locator(".fm-mapping-changes")).to_contain_text(
        "Sound, beam and minimap icon from Wanted (A) → Detour (C)")
    expect(setup.locator(".fm-mapping-changes")).to_contain_text("T11–14 hidden Below Notable (D) → Below Detour (C)")
    expect(setup.locator(".fm-mapping-changes")).to_contain_text("Breach ring bases on → off")
    expect(setup.locator(".fm-mapping-changes")).to_contain_text("Rare unidentified tiers none → 5")
    expect(setup.locator(".fm-mapping-changes")).not_to_contain_text("Hidden non-unique relic sizes")
    setup.get_by_role("button", name="Apply and compile").click()
    expect(setup.get_by_role("heading", name="Unlock filter editing")).to_be_visible()
    setup.get_by_label("PIN", exact=True).fill(PIN)
    setup.get_by_role("button", name="Unlock", exact=True).click()
    # Saving compiles the profiles, which can take a while on a busy host.
    expect(setup.get_by_text("Shared settings saved.", exact=True)).to_be_visible(timeout=60_000)
    assert page.evaluate("localStorage.getItem('companion.filterSetup.v1.mapping')") is None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chromium")
    args = parser.parse_args()
    from playwright.sync_api import expect, sync_playwright

    # The check edits a scratch companion, so it sets its own PIN.
    os.environ["POE2AGENT_EDIT_PIN"] = PIN
    with tempfile.TemporaryDirectory(prefix="setup-wizards-") as folder:
        port = free_port()
        server, thread = start_server(Path(folder), port)
        base = f"http://127.0.0.1:{port}"
        try:
            with sync_playwright() as play:
                browser = play.chromium.launch(executable_path=args.chromium)
                page = browser.new_page(viewport={"width": 390, "height": 844}, has_touch=True)
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.route("**/api/filter/setup/campaign", lambda route:
                           route.fulfill(json=fixture("campaign-build")["info"]))

                def preview(route):
                    if route.request.method == "POST" and route.request.post_data_json["mode"] == "campaign-setup":
                        document = route.request.post_data_json["document"]
                        assert "Bows" in document["campaign"]["weapons"]
                        assert document["campaign"]["weapons"] == ["Bows"]
                        assert document["campaign"]["offhand"] == ["Quivers"]
                        windows = document["campaign"]["defence"]
                        assert windows[0]["allow"] == ["armour/energy_shield"]
                        assert all(row["allow"] == ["evasion", "evasion/energy_shield"] for row in windows[1:])
                        assert document["campaign"]["rares"] == {"action": "hide"}
                        assert document["campaign"]["crafting"]["action"] == "hide"
                        assert "baseFilter" not in route.request.post_data_json
                        assert document["wanted"] == [{"class": "Wands", "to": "act:3"}]
                        route.fulfill(json={**fixture("campaign-review")["preview"], "token": "example"})
                    elif route.request.method == "POST" and route.request.post_data_json["mode"] == "mapping-setup":
                        document = route.request.post_data_json["document"]
                        assert document["early_league"] is False
                        assert document["signals_from"] == "detour"
                        assert document["mapping"]["rare_tiers"] == [5]
                        assert document["mapping"]["collectables"]["breach"] is False
                        assert document["mapping"]["always_show"]["tablets"] is False
                        assert document["relics"]["hide_non_unique_sizes"] == []
                        base = route.request.post_data_json["baseDocument"]
                        assert document["chance_bases"] == base["chance_bases"]
                        assert document["jewellery"] == base["jewellery"]
                        route.continue_()
                    else:
                        route.continue_()

                page.route("**/api/filter/preview", preview)
                page.goto(base + "/?tab=desk")
                campaign(page, expect)
                mapping(page, expect)
                assert not errors, errors
                browser.close()
        finally:
            server.should_exit = True
            thread.join(timeout=5)
    print("Campaign and Mapping setup resume, cancel and review passed.")


if __name__ == "__main__":
    main()
