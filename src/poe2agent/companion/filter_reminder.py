"""Remember the selected loot profile for each identity the log tracker confirms."""

import json

from .stage import FilterStage


class FilterReminder:
    def __init__(self, stage: FilterStage):
        self.stage = stage

    def observe(self, tracker):
        character = tracker._meta("char")
        if not character:
            return False
        run = tracker.playing_run()
        if run and (run["character"] != character or tracker.identity(run["id"])["status"] != "confirmed"):
            return False
        loaded = self.stage.loaded(tracker.last_filter, tracker.game_start)
        if not loaded:
            return False
        selected = loaded["filter"].removesuffix(".filter").casefold()
        previous = json.loads(tracker._meta("filter_profile_observed") or "null")
        observation = [character, selected]
        if observation == previous:
            return False

        profile = self.stage.active_profile(loaded)
        key = "filter_profile_for:" + character
        remembered = tracker._meta(key)
        # A switch in identity and filter can appear in the same poll. Keep the known preference
        # until the new character is observed changing the selection, or the expected filter loads.
        if profile and (not remembered or (previous and previous[0] == character) or profile["name"] == remembered):
            tracker.set_meta(key, profile["name"])
        tracker.set_meta("filter_profile_observed", json.dumps(observation))
        return True

    def message(self, tracker):
        observation = json.loads(tracker._meta("filter_profile_observed") or "null")
        if observation is None:
            return None
        name = tracker._meta("filter_profile_for:" + observation[0])
        if not name:
            return None
        _, plans = self.stage._all_plans()
        profile = next((plan for plan in plans if plan["name"] == name and "policy" in plan), None)
        output = (profile.get("output") or name) if profile else None
        return output if output and output.casefold() != observation[1] else None
