"""Trials mode: the Trial of the Sekhemas and the Trial of Chaos, read from the game log.

The log has no line for entering a room. What it has, and what this module reads:

- Sekhemas: every floor is one instance ("Generating level 28 area \"Sanctum_1_Foyer_1\""), with
  rooms laid out inside it. Balbala, the advisor, says a line when a room is done, and which line
  says which kind of room (ROOM_COMPLETE). The Death Crystal countdown (": 5 Death Crystals
  remaining") is the only objective line. Keys picked up, locked caches, the fountain, the merchant
  and the floor boss have lines of their own.
- Chaos: every attempt is a fresh G3_10 instance. The Trialmaster announces each modifier chosen,
  each round's encounter or boss, each round won (at the pedestal) and the end: the reward room, an
  early cash-out or a failure.

Time model. A room's time runs from the previous room's completion line (or the floor's start) to
its own completion line, so the walk to a room counts in it. When a room's first own line (its
countdown, the boss's introduction, the merchant's greeting) comes more than ROOM_WALK_SECONDS
after the previous room ended, the time before it is an "unknown" segment: a room passed without a
completion line (a key room, say). A room left with no completion line is an unknown segment too;
nothing is dropped. A Chaos round runs from its announcement to the pedestal (or the end). A run's
time runs from the first floor's start to the last boss's death (completed), the death (died) or
leaving (abandoned); an attempt's from entering G3_10 to its end line or leaving.

Storage: one row per run or attempt in the companion database (trial_runs), with its floors, rooms,
rounds and events as JSON. Each row carries the league and patch it was played in (league_version)
and its mode (campaign below ENDGAME_AREA_LEVEL, else endgame); runs are only ever compared within
the same kind, league, patch and mode. Comparisons: best overall and best for the same class and
ascendancy, for the whole run, each floor and each room type; the room-type statistics are the
character's own last HISTORY_TRIALS trials.

Every voice line comes from content/trials.yaml; what each group of lines means is decided here,
in the constants below, so a mapping found wrong is one change.
"""

from __future__ import annotations

import json
import re
import statistics
import time
from functools import lru_cache
from pathlib import Path
from typing import Any

from .content import CONTENT_DIR, load_yaml
from .areas import is_town
from .logwatch import _PREFIX, Event
from .plan import base_class

LINES_FILE = CONTENT_DIR / "trials.yaml"
BALBALA = "Balbala, the Advisor"
TRIALMASTER = "The Trialmaster"

# ---------- areas ----------

# The relic altar room before a Sekhema run (seen in a log, campaign Act 2). Whether the endgame uses
# the same area is not confirmed; a run starts on any Sanctum floor whatever came before it.
SEKHEMA_LOBBIES = frozenset({"G2_13"})
# A floor: Sanctum_<floor>_Foyer_<k>. Sanctum_1_Foyer_1 is seen in a log; the others are in the game
# data. The Foyer number is not a room number (its meaning is not known).
SEKHEMA_FLOOR = re.compile(r"^Sanctum_([1-4])(?:_Foyer_([1-3]))?$")
CHAOS_LOBBIES = frozenset({"G3_10_Airlock", "C_G3_10_Airlock"})  # C_ (endgame) is data only
CHAOS_AREAS = frozenset({"G3_10"})  # a fresh instance, with a new seed, per attempt (seen in a log)
ENDGAME_AREA_LEVEL = 65  # trials below this area level are the campaign's (Act 2: 28, Act 3: 38)
# A campaign trial is one step of the run, not a race against earlier trials: it is recorded, but
# only endgame trials take the page over (live screen, summary, the lobby's route plan).
SHOW_CAMPAIGN_TRIALS = False

# The four Sekhema floors (game data, sanctumfloors).
FLOORS = {
    1: {"name": "Caverns", "boss": "Rattlecage"},
    2: {"name": "Ruins", "boss": "Terracotta Sentinels"},
    3: {"name": "Depths", "boss": "Ashar"},
    4: {"name": "Abyss", "boss": "Zarokh"},
}

# ---------- timing rules ----------

ROOM_WALK_SECONDS = 75  # a room's own first line this long after the last completion splits off an unknown segment
MIN_SEGMENT_SECONDS = 3  # an open segment shorter than this when a floor ends is not kept
DONE_HOLD_SECONDS = 10  # the room just completed stays the trial view's main tile this long
SUMMARY_HOURS = 3  # a finished trial's summary is offered this long after it ended
HISTORY_TRIALS = 20  # the room-type statistics and charts cover the character's last this many trials
TREND_MIN_TRIALS = 4  # fewer trials than this give no trend
TREND_FLAT_SHARE = 0.05  # a change of less than this share of the median (or 3 s) is flat
# The even band around a median: a time within this share of the median (at least BAND_MIN_SECONDS,
# at most BAND_MAX_SECONDS) either way is level with it (grey); outside it, faster is green and slower
# red. The same rule both ways, for every delta against a median on the trial view and the summary.
# The cap keeps a long reference (a floor, a whole run) from swallowing a real deficit: a floor 40 s
# behind its median is red however long the floor is.
BAND_SHARE = 0.08
BAND_MIN_SECONDS = 2
BAND_MAX_SECONDS = 20
# A best is a record, not a typical time, so it gets no share-wide band: any time under it is green
# (a new best), level or up to this many seconds over it grey, further over red (best_tone).
BEST_BAND_SECONDS = 2
TIGHT_SHARE = 0.1  # times whose spread (half the middle half's width) is within this share of the median are tight
RECENT_TRIALS = 5  # the range of the last this many trials is written beside each chart, and judged for consistency
CONSISTENT_SHARE = 0.06  # those trials are consistent when half their range is within this share of their median
# A live room whose type is not known yet: the Escape room is one of its candidates only this long,
# as its Death Crystal countdown starts within seconds of entering it (seen in a log: 4 s).
ESCAPE_GRACE_SECONDS = 12

# ---------- Sekhema room types ----------

ESCAPE, HOURGLASS, RITUAL, CHALICE, GAUNTLET = "escape", "hourglass", "ritual", "chalice", "gauntlet"
ROOM, BOSS, MERCHANT, UNKNOWN = "room", "boss", "merchant", "unknown"

# Which completion line says which room. Seen in a log: every Death Crystal countdown was followed by a
# CompleteTimerRoom line ("Impressive endurance.", "Stand tall."), and the guides call the room where
# one runs to each Death Crystal the Escape room, so CompleteTimerRoom is Escape. CompleteHourglassRoom
# ("That was close.") has not been seen; it is taken to be the Hourglass room (survive until the sand
# runs out). To swap the two, change these two constants.
TIMER_ROOM_TYPE = ESCAPE
HOURGLASS_ROOM_TYPE = HOURGLASS
# The room the Death Crystal countdown belongs to, while it runs (its completion line decides after).
COUNTER_ROOM_TYPE = ESCAPE
ROOM_COMPLETE = {
    "CompleteTimerRoom": TIMER_ROOM_TYPE,
    "CompleteHourglassRoom": HOURGLASS_ROOM_TYPE,
    "CompleteSummoningRitualRoom": RITUAL,  # "Good riddance." seen in a log
    "CompleteRareMonsterRoom": CHALICE,  # game data only
    # Said after any room; it names no type, so the room is "another room" (the Gauntlet probably
    # ends so). No map node is called that, so it is never ranked with the named types in the plan.
    "CompleteSanctumRoomGeneric": ROOM,
}
# No line is known to mark a Gauntlet (the trap room); its type is drawn but never detected.
GAUNTLET_GROUPS: tuple[str, ...] = ()
ROOM_LABELS = {
    ESCAPE: "Escape", HOURGLASS: "Hourglass", RITUAL: "Ritual", CHALICE: "Chalice", GAUNTLET: "Gauntlet",
    # An unknown segment is no room the log named: the time between two rooms with no completion line
    # (a room passed without one, or a walk), so it is an untimed gap rather than a room type.
    ROOM: "Other room", BOSS: "Boss", MERCHANT: "Merchant", UNKNOWN: "Untimed gap",
}
# The generic room in the lobby's route plan, where it is a footnote under the ranked types: what it
# most likely is, said with its doubt.
OTHER_ROOM_PLAN_LABEL = "Other (likely Gauntlet)"
# How sure the type is: log (its line was seen in a log), data (its line is only in the game data).
ROOM_CONFIDENCE = {ESCAPE: "log", RITUAL: "log", BOSS: "log", HOURGLASS: "data", CHALICE: "data", ROOM: "data", MERCHANT: "data"}

# The floor bosses' lines: (what, floor). "intro" opens the boss room, "dead" ends the floor.
BOSS_LINES = {
    "BeforeRattlecageFight": ("intro", 1), "RattlecageEmerge": ("intro", 1), "AfterRattlecageFight": ("dead", 1),
    "BeforeSentinelsFight": ("intro", 2), "StatueDuoEmerge": ("intro", 2), "AfterStatueDuoDefeat": ("dead", 2),
    "BeforeScorpionFight": ("intro", 3), "ScorpionEmerge": ("intro", 3), "ScorpionDefeated": ("dead", 3),
    "BeforeZarokhFight": ("intro", 4), "ZarokhFirstTaunt": ("intro", 4), "AfterZarokhFight": ("dead", 4),
}
BALBALA_EVENTS = {
    "UseSanctumWell": "well",  # seen in a log; an event inside a room, not a room
    "GreetingMerchant": "merchant", "CannotAffordPurchase": "merchant",
    "MinorBoomPurchased": "purchase", "MajorBoonPurchased": "purchase", "RelicPurchased": "purchase",
    "FarewellMerchantNoPurchase": "farewell", "FarewellMerchantPurchase": "farewell",
    "PlaceCoin": "coin", "PlacingCoinInsideDoor": "coin",
    "RunOverLastDeath": "runover", "MultiplayerDeath": "runover",
}
COUNTER = re.compile(r"^: (\d+) Death Crystals? remaining$", re.IGNORECASE)
KEY_COLLECTED = re.compile(r"^: Collected an? (Bronze|Silver|Gold) Key$", re.IGNORECASE)
KEY_REQUIRED = re.compile(r"^: Requires an? (Bronze|Silver|Gold) Key to open$", re.IGNORECASE)
KEY_COLOURS = ("bronze", "silver", "gold")

# ---------- Chaos ----------

# Round starts: the encounter the line names. Round 1 was announced by SpawnMonstersFirstTime in both
# attempts in the log, which does not name the encounter.
ENCOUNTERS = {
    "SpawnMonstersFirstTime": "unnamed", "EncounterKillAllMonsters": "kill", "EncounterSurviveTimer": "survive",
    "EncounterKillInCircles": "circles", "EncounterPowerMonument": "monument", "EncounterKillAllIdols": "idols",
    "EncounterEscortStoneIdol": "escort",
}
CHAOS_BOSSES = {
    "ApproachChimeraBoss": "chimera", "ApproachOwlBoss": "owl", "ApproachMutantBirdBoss": "bird", "ApproachExtraBoss": "extra",
    "InsertKeyToFinalRewardRoom": "trialmaster", "FirstTimeBossPreIntro": "trialmaster", "Boss_EmergeFirstTime": "trialmaster",
    "Boss_Emerge": "trialmaster",
}
ENCOUNTER_LABELS = {
    "unnamed": "Opening round", "kill": "Kill all", "survive": "Survive", "circles": "Kill in circles", "monument": "Power the monument",
    "idols": "Destroy the idols", "escort": "Escort the idol", "chimera": "Uxmal", "owl": "Chetza", "bird": "Bahlak",
    "extra": "Boss", "trialmaster": "The Trialmaster",
}
BOSS_ENCOUNTERS = frozenset({"chimera", "owl", "bird", "extra", "trialmaster"})
CAMPAIGN_CHAOS_ROUNDS = 4  # the campaign trial: three encounters and a boss (seen in a log)
# Modifiers: each ModSelection and Daemon group in plain words, a paraphrase of the group's own name.
# "Generic" lines do not say which modifier was picked.
MODIFIERS = {
    "ModSelectionLessAoEProjSpeed": "Less area and projectile speed",
    "ModSelectionLessGlobalDefences": "Your defences are lower",
    "ModSelectionNoDefences": "Your defences can be stripped",
    "ModSelectionLessEleResTier": "Lower elemental resistances",
    "ModSelectionNoFlaskChargesGained": "No flask charges gained",
    "ModSelectionIncreasedDamageAsChaosTier": "Monsters add chaos damage",
    "ModSelectionMonsterHitsAlwaysCrit": "Monster hits always crit",
    "ModSelectionMonsterHitsAlwaysPoisonBleed": "Monster hits poison and bleed",
    "ModSelectionMonsterAllEleRes": "Monsters resist elements",
    "ModSelectionMonsterCannotBeSlowedStunned": "Monsters cannot be slowed or stunned",
    "ModSelectionMonsterExtraLifeAsES": "Monsters have extra energy shield",
    "ModSelectionMonsterGraspingVineOnHit": "Monster hits entangle you in vines",
    "ModSelectionBossesEnraged": "Bosses are enraged",
    "ModSelectionRareMonstersExtraMod": "Rare monsters have an extra modifier",
    "ModSelectionPeriodicDealNoDamage": "You sometimes deal no damage",
    "ModSelectionLessLifeAndESRecoveryTier": "Less life and energy shield recovery",
    "ModSelectionBuffExpiryRate": "Your buffs expire faster",
    "ModSelectionExtraProj": "Monsters fire extra projectiles",
    "ModSelectionMonsterAttackCastSpeedPerSecond": "Monsters speed up over time",
    "ModSelectionDamageTakenIncreasePerSecond": "You take more damage over time",
    "ModSelectionGeneric": "Modifier chosen (the line does not name it)",
    "DaemonOmnitect": "The Omnitect appears",
    "DaemonPetrificationStatues": "Petrifying statues",
    "DaemonHeartTethers": "Heart tethers",
    "DaemonStormcallerRunes": "Lightning runes",
    "DaemonImpendingDoomRings": "Doom rings on the ground",
    "DaemonBloodOrbs": "Falling blood orbs",
    "DaemonRotatingPyramid": "Corruption pyramid",
    "DaemonBloodFog": "Blood fog empowers monsters",
    "DaemonStalkingShade": "A shade of ruin hunts you",
    "DaemonProjectileTurretsFire": "Fire turrets",
    "DaemonProjectileTurretsCold": "Cold turrets",
    "DaemonSpikedGround": "Spiked ground",
    "DaemonVolatileOrbs": "Volatile orbs chase you",
}
CHAOS_PEDESTAL = "ApproachPedestal"  # a round won, back at the pedestal
CHAOS_WON = "ApproachInRewardRoom"  # the attempt won, in the reward room
CHAOS_CASHOUT = ("OnTakingRewardsEarly",)  # data only
CHAOS_FAILED = ("FailureGeneric", "FailureTwoToFourLossStreak", "FailureFiveOrMore", "Boss_PlayerDeath")
CHAOS_TRIALMASTER_DEAD = ("Boss_DeathA", "FinalEncounterDefeatedRandom")  # data only
CHAOS_START = "StartRunApproach"

OUTCOME_WORDS = {
    "completed": "Completed", "died": "Died", "abandoned": "Left early", "won": "Won", "failed": "Failed",
    "cashed_out": "Cashed out", "active": "In progress",
}

SCHEMA = """
create table if not exists trial_runs (
  id integer primary key, kind text not null, mode text, started real not null, ended real, finish real,
  outcome text not null default 'active', character text, class text, ascendancy text, league text, patch text,
  area_level integer, seconds real, deaths integer not null default 0, dismissed integer not null default 0,
  data text not null
);
create index if not exists trial_runs_kind on trial_runs(kind, league, patch, mode);
"""


# ---------- voice lines ----------


def normalise(text: str) -> str:
    """A line compared without case, punctuation or markup ("<i>{jingakh}" is "jingakh")."""
    text = re.sub(r"<\w+>\{([^}]*)\}", r"\1", text)
    return " ".join(re.sub(r"[^\w\s]", " ", text.casefold()).split())


@lru_cache(maxsize=2)
def _tables(path: str) -> dict[str, tuple[dict[str, str], list[tuple[str, str]]]]:
    data = load_yaml(Path(path).read_text(encoding="utf-8")) or {}
    out = {}
    for speaker, name in (("balbala", BALBALA), ("trialmaster", TRIALMASTER)):
        exact: dict[str, str] = {}
        for group, lines in ((data.get("lines") or {}).get(speaker) or {}).items():
            for line in lines or []:
                exact.setdefault(normalise(str(line)), group)
        # Lines of four words or more also match a logged line that starts with them, or that they start with.
        long = sorted(((key, group) for key, group in exact.items() if len(key.split()) >= 4), key=lambda item: -len(item[0]))
        out[name] = (exact, long)
    return out


def classify(speaker: str, text: str, path: Path = LINES_FILE) -> str | None:
    """The voice-line group of a trial NPC's line, or None."""
    tables = _tables(str(path)).get(speaker)
    if not tables:
        return None
    exact, long = tables
    said = normalise(text)
    if said in exact:
        return exact[said]
    if len(said.split()) < 4:
        return None
    for key, group in long:
        if said.startswith(key) or key.startswith(said):
            return group
    return None


def _payload(line: str) -> str | None:
    match = _PREFIX.match(line.rstrip("\r\n"))
    return match.group(8) if match else None


# ---------- league version ----------

_VERSION: list[Any] = []  # [checked at, (league, patch)]
VERSION_CACHE_SECONDS = 600


def historical_trial_version(when: float) -> tuple[str | None, str | None]:
    from datetime import datetime, timezone

    from ..economy_history import KNOWN_STARTS

    day = datetime.fromtimestamp(when, timezone.utc).date().isoformat()
    starts = sorted((start, name) for name, start in KNOWN_STARTS.items())
    # Beyond the last pre-launch league, the log alone does not establish the new league.
    if day >= "2026-12-11":
        return None, None
    return next((name for start, name in reversed(starts) if start <= day), None), None


def league_version() -> tuple[str | None, str | None]:
    """The league (game.league, or the current softcore league from saved data, never fetched here)
    and the patch (major.minor of the game data installed) a trial is played in. Either may be None
    when unknown; runs are compared only with runs of the same pair."""
    if _VERSION and time.time() - _VERSION[0] < VERSION_CACHE_SECONDS:
        return _VERSION[1]
    league = patch = None
    try:
        from .. import economy

        league = economy.default_league(cache_only=True)
    except Exception:  # noqa: BLE001 - no saved league list: the league stays unknown
        league = None
    try:
        from .. import gamedata
        from .unknown import patch_tuple

        numbers = patch_tuple(gamedata.local_game_version())
        patch = ".".join(str(part) for part in numbers[:2]) if numbers else None
    except Exception:  # noqa: BLE001 - no game data installed
        patch = None
    _VERSION[:] = [time.time(), (league, patch)]
    return league, patch


def version_words(league: str | None, patch: str | None) -> str:
    return " · ".join(part for part in (league, f"patch {patch}" if patch else None) if part) or "league unknown"


# ---------- statistics ----------


def spread(values: list[float]) -> float | None:
    """How far times scatter: the middle half's width (four or more), else the whole range."""
    if len(values) < 2:
        return None
    if len(values) >= 4:
        quarters = statistics.quantiles(values, n=4)
        return quarters[2] - quarters[0]
    return max(values) - min(values)


def trend_change(series: list[float]) -> float | None:
    """The newer half's median less the older half's; None before TREND_MIN_TRIALS trials."""
    if len(series) < TREND_MIN_TRIALS:
        return None
    half = len(series) // 2
    return statistics.median(series[-half:]) - statistics.median(series[:half])


def trend(series: list[float]) -> str | None:
    """faster, slower or flat: the newer half's median against the older half's. None before
    TREND_MIN_TRIALS trials."""
    change = trend_change(series)
    if change is None:
        return None
    flat = max(3.0, TREND_FLAT_SHARE * statistics.median(series))
    return "flat" if abs(change) <= flat else "faster" if change < 0 else "slower"


def band(reference: float | None) -> int | None:
    """How far from a median a time may be and still be level with it: BAND_SHARE of the median,
    at least BAND_MIN_SECONDS and at most BAND_MAX_SECONDS."""
    return None if reference is None else min(BAND_MAX_SECONDS, max(BAND_MIN_SECONDS, round(BAND_SHARE * reference)))


def best_tone(delta: float | None) -> str | None:
    """The colour of a delta against a best: good (green) for any time under it, even (grey) level
    with it or up to BEST_BAND_SECONDS over, bad (red) further over. None without a delta."""
    if delta is None:
        return None
    if delta < 0:
        return "good"
    return "even" if delta <= BEST_BAND_SECONDS else "bad"


def tone(delta: float | None, width: float | None) -> str | None:
    """The colour of a delta against its reference: even (grey) within the band either way, else
    good (faster, green) or bad (slower, red). None without a delta."""
    if delta is None:
        return None
    if width is None or abs(delta) <= width:
        return "even"
    return "good" if delta < 0 else "bad"


def recent_window(series: list[float]) -> dict[str, Any] | None:
    """The last RECENT_TRIALS trials of a series: their range, and whether they are consistent (half
    the range within CONSISTENT_SHARE of their median, at least a second) or vary by that half range. The
    one window for both, so the words beside a chart and its range never disagree."""
    recent = series[-RECENT_TRIALS:]
    if not recent:
        return None
    low, high = min(recent), max(recent)
    half = (high - low) / 2
    several = len(recent) > 1
    return {
        "trials": len(recent), "low": round(low), "high": round(high),
        "spread": round(half) if several else None,
        "consistent": (half <= max(1.0, CONSISTENT_SHARE * statistics.median(recent))) if several else None,
    }


def verdict(trend_: str | None, by: int | None, recent: dict[str, Any] | None) -> dict[str, Any] | None:
    """The one glanceable word on a summary row: which way the times move when they move (faster in
    green, slower in red, by how much the newer half's median differs from the older half's), else
    how far the last few scatter (consistent in green, varies by so much in grey). None with too few
    trials to say either."""
    if trend_ in ("faster", "slower"):
        return {"kind": trend_, "tone": "good" if trend_ == "faster" else "bad", "by": by, "flat": False}
    if not recent or recent.get("consistent") is None:
        return None
    flat = trend_ == "flat"
    if recent["consistent"]:
        return {"kind": "consistent", "tone": "good", "by": None, "flat": flat}
    return {"kind": "varies", "tone": "even", "by": recent["spread"], "flat": flat}


def stats(values: list[float], series: list[float]) -> dict[str, Any]:
    """count, median, best, spread and whether it is tight or loose for the median, the trend, the
    even band around the median, the last RECENT_TRIALS trials (recent_window) and the row's verdict."""
    if not values:
        return {"count": 0, "median": None, "best": None, "spread": None, "consistency": None, "trend": None, "trendBy": None, "band": None,
                "recent": None, "verdict": None}
    middle = statistics.median(values)
    width = spread(values)
    share = width / 2 / middle if width is not None and middle else None
    trend_ = trend(series)
    by = _round(trend_change(series))
    recent = recent_window(series)
    return {
        "count": len(values),
        "median": round(middle),
        "best": round(min(values)),
        "spread": round(width) if width is not None else None,
        # Spread and trend are separate words: spread says how far times scatter, judged against the
        # median; the trend says which way they move.
        "consistency": None if share is None else "tight" if share <= TIGHT_SHARE else "loose",
        "trend": trend_,
        "trendBy": by,  # the trend's size: the newer half's median less the older half's
        "band": band(middle),
        "recent": recent,
        "verdict": verdict(trend_, by, recent),
    }


def _round(value: float | None) -> int | None:
    return None if value is None else round(value)


def _delta(seconds: float | None, best: float | None) -> int | None:
    return None if seconds is None or best is None else round(seconds - best)


# ---------- the store ----------


def _new_floor(number: int, index: int, area: str, level: int, seed: str | None, when: float) -> dict[str, Any]:
    return {
        "index": index, "number": number, "name": FLOORS.get(number, {}).get("name", f"Floor {number}"), "area": area,
        "level": level, "seed": seed, "started": when, "cursor": when, "finish": None, "ended": None, "boss": None,
        "bossIntro": None, "rooms": [], "open": None, "after": [],
    }


class Trials:
    """Trial runs from the log, stored in the companion database (the tracker's connection)."""

    def __init__(self, tracker: Any, lines: Path = LINES_FILE) -> None:
        self.tracker = tracker
        self.lines = lines
        self.version_at = None
        self.connection = tracker.db  # the connection the table was made on (a replaced file gets a new one)
        if tracker._meta("log_offset") and not tracker.db.execute(
            "select 1 from sqlite_schema where name = 'trial_runs'"
        ).fetchone():
            from .database_backups import DatabaseBackups

            DatabaseBackups(tracker.path).before_change(f"trial schema:{SCHEMA}")
        tracker.db.executescript(SCHEMA)

    @property
    def db(self) -> Any:
        return self.tracker.db

    # Rows

    def _load(self, row: Any) -> dict[str, Any] | None:
        if row is None:
            return None
        run = dict(row)
        run["data"] = json.loads(run["data"])
        return run

    def active(self) -> dict[str, Any] | None:
        return self._load(self.db.execute("select * from trial_runs where outcome = 'active' order by id desc limit 1").fetchone())

    def get(self, run_id: int) -> dict[str, Any] | None:
        return self._load(self.db.execute("select * from trial_runs where id = ?", (run_id,)).fetchone())

    def _save(self, run: dict[str, Any]) -> None:
        self.db.execute(
            "update trial_runs set ended = ?, finish = ?, outcome = ?, seconds = ?, deaths = ?, data = ? where id = ?",
            (run["ended"], run["finish"], run["outcome"], run["seconds"], run["deaths"], json.dumps(run["data"]), run["id"]),
        )

    def recent(self, limit: int = 20) -> list[dict[str, Any]]:
        rows = self.db.execute("select * from trial_runs order by started desc, id desc limit ?", (limit,)).fetchall()
        return [{key: row[key] for key in row.keys() if key != "data"} for row in rows]

    def dismiss(self, run_id: int) -> bool:
        return self.db.execute("update trial_runs set dismissed = 1 where id = ? and outcome != 'active'", (run_id,)).rowcount > 0

    def _start(self, kind: str, area: str, level: int, seed: str | None, when: float, before: str | None) -> dict[str, Any]:
        meta = self.tracker._meta
        named = meta("char_class")
        base = base_class(named)
        league, patch = self.version_at(when) if self.version_at else league_version()
        mode = "campaign" if (level or 0) < ENDGAME_AREA_LEVEL else "endgame"
        data: dict[str, Any] = {"lobby": before, "lastAt": when, "deathTimes": []}
        if self.version_at:
            data["historical"] = True
        if kind == "sekhema":
            number = int(SEKHEMA_FLOOR.match(area).group(1))  # type: ignore[union-attr]
            data |= {"floors": [_new_floor(number, 1, area, level, seed, when)], "keys": {}, "runOver": False}
        else:
            data |= {"seed": seed, "rounds": [], "open": None, "pending": [], "modifiers": [], "approach": None}
        cursor = self.db.execute(
            "insert into trial_runs (kind, mode, started, outcome, character, class, ascendancy, league, patch, area_level, data) "
            "values (?, ?, ?, 'active', ?, ?, ?, ?, ?, ?, ?)",
            (kind, mode, when, meta("char"), base or named, named if base and named != base else None, league, patch, level, json.dumps(data)),
        )
        return self.get(int(cursor.lastrowid or 0))  # type: ignore[return-value]

    # Events

    def handle(self, line: str, event: Event | None, when: float | None, area_before: str | None) -> bool:
        """Apply one (non-chat) log line; True when a trial changed. Called before the tracker sees the
        line, so area_before is the area the player was in."""
        if event is not None and event.kind == "zone":
            return self._zone(event, area_before)
        if event is not None and event.kind == "game_start":
            run = self.active()
            if run is None:
                return False
            self._finish(run, run["data"].get("lastAt") or event.time)  # the game restarted mid-trial
            return True
        if event is not None and event.kind == "death":
            run = self.active()
            if run is None or run["character"] not in (None, event.data.get("character")):
                return False
            return self._death(run, event.time)
        if when is None or not any(mark in line for mark in ("Death Crystal", " Key", BALBALA, TRIALMASTER)):
            return False
        body = _payload(line)
        run = self.active() if body else None
        if run is None or body is None:
            return False
        if run["kind"] == "sekhema":
            changed = self._sekhema_line(run, body, when)
        else:
            changed = self._chaos_line(run, body, when)
        if changed:
            run["data"]["lastAt"] = when
            self._save(run)
        return changed

    def _zone(self, event: Event, before: str | None) -> bool:
        area, level, when, seed = event.data["area"], event.data["areaLevel"], event.time, event.data.get("seed")
        floor = SEKHEMA_FLOOR.match(area)
        run = self.active()
        changed = False
        if run is not None and run["kind"] == "sekhema":
            if floor:
                last = run["data"]["floors"][-1]
                if (last["area"], last["seed"]) == (area, seed):
                    return False  # the same floor again (a reconnect)
                self._close_floor(last, when)
                run["data"]["floors"].append(_new_floor(int(floor.group(1)), len(run["data"]["floors"]) + 1, area, level, seed, when))
                run["data"]["lastAt"] = when
                self._save(run)
                return True
            self._finish(run, when)
            changed = True
        elif run is not None:
            if area in CHAOS_AREAS and run["data"].get("seed") == seed:
                return False  # the same attempt's instance again
            self._finish(run, when)
            changed = True
        if floor:
            self._start("sekhema", area, level, seed, when, before)
            return True
        if area in CHAOS_AREAS:
            self._start("chaos", area, level, seed, when, before)
            return True
        return changed

    def _death(self, run: dict[str, Any], when: float) -> bool:
        data = run["data"]
        run["deaths"] += 1
        data["deathTimes"].append(when)
        data["lastAt"] = when
        if run["kind"] == "sekhema":
            floor = data["floors"][-1]
            if floor["finish"] is None:
                self._room(floor, when)["events"].append({"kind": "death", "at": when})
        elif data.get("open"):
            data["open"]["died"] = True
        self._save(run)
        return True

    # Sekhema

    def _room(self, floor: dict[str, Any], when: float) -> dict[str, Any]:
        """The open segment of a floor, opened at the last completion (or the floor's start)."""
        if floor["open"] is None:
            floor["open"] = {
                "seq": len(floor["rooms"]) + 1, "type": None, "started": floor["cursor"],
                "quality": "previous" if floor["rooms"] else "floor", "objective": None, "events": [], "lastMerchant": None,
            }
        return floor["open"]

    def _close(self, floor: dict[str, Any], room: dict[str, Any], when: float, kind: str) -> None:
        room["type"] = kind
        room["ended"] = max(when, room["started"])
        room["seconds"] = room["ended"] - room["started"]
        room["seq"] = len(floor["rooms"]) + 1
        if kind == UNKNOWN and room.get("objective"):
            room["provisional"] = COUNTER_ROOM_TYPE  # a countdown ran, but no line said which room it was
        room.pop("lastMerchant", None)
        floor["rooms"].append(room)
        floor["open"] = None
        floor["cursor"] = room["ended"]

    def _own_start(self, floor: dict[str, Any], room: dict[str, Any], when: float) -> dict[str, Any]:
        """A room's own first line: when it comes long after the last completion, the time before it
        was another room that said nothing, kept as an unknown segment."""
        if room["type"] is None and room["objective"] is None and when - room["started"] > ROOM_WALK_SECONDS:
            self._close(floor, room, when, UNKNOWN)
            room = self._room(floor, when)
            room["quality"] = "signal"
        return room

    def _end_merchant(self, floor: dict[str, Any], when: float) -> None:
        room = floor["open"]
        if room is not None and room["type"] == MERCHANT:
            self._close(floor, room, room.get("lastMerchant") or when, MERCHANT)

    def _sekhema_line(self, run: dict[str, Any], body: str, when: float) -> bool:
        data = run["data"]
        floor = data["floors"][-1]
        if found := COUNTER.match(body):
            if floor["finish"] is not None:
                return False
            left = int(found.group(1))
            room = floor["open"]
            if room is not None and room["objective"] and room["objective"]["remaining"] == 0 and left > 0:
                # The last countdown ended without a completion line: that room ends where it did.
                self._close(floor, room, room["objective"]["doneAt"] or when, UNKNOWN)
            self._end_merchant(floor, when)
            room = self._room(floor, when)
            if room["objective"] is None:
                room = self._own_start(floor, room, when)
                room["objective"] = {"start": left, "remaining": left, "at": when, "doneAt": None}
            room["objective"]["remaining"] = left
            if left == 0 and room["objective"]["doneAt"] is None:
                room["objective"]["doneAt"] = when
            return True
        if found := KEY_COLLECTED.match(body):
            colour = found.group(1).lower()
            data["keys"][colour] = data["keys"].get(colour, 0) + 1
            target = floor["after"] if floor["finish"] is not None else self._room(floor, when)["events"]
            target.append({"kind": "key", "colour": colour, "at": when})
            return True
        if found := KEY_REQUIRED.match(body):
            target = floor["after"] if floor["finish"] is not None else self._room(floor, when)["events"]
            target.append({"kind": "cache", "colour": found.group(1).lower(), "at": when})
            return True
        if not body.startswith(BALBALA + ": "):
            return False
        group = classify(BALBALA, body[len(BALBALA) + 2:], self.lines)
        if group is None:
            return False
        if group in ROOM_COMPLETE or group in GAUNTLET_GROUPS:
            if floor["finish"] is not None:
                return False
            self._end_merchant(floor, when)
            room = self._room(floor, when)
            self._close(floor, room, when, GAUNTLET if group in GAUNTLET_GROUPS else ROOM_COMPLETE[group])
            return True
        if group in BOSS_LINES:
            what, number = BOSS_LINES[group]
            boss = FLOORS.get(number, {}).get("boss")
            if what == "intro":
                if floor["bossIntro"] is not None or floor["finish"] is not None:
                    return False
                self._end_merchant(floor, when)
                room = self._own_start(floor, self._room(floor, when), when)
                room["type"] = BOSS
                floor["bossIntro"], floor["boss"] = when, boss
                return True
            if floor["finish"] is not None:
                return False
            room = floor["open"]
            if room is None or room["type"] != BOSS:
                self._end_merchant(floor, when)
                room = self._room(floor, when)
            self._close(floor, room, when, BOSS)
            floor["finish"], floor["boss"] = when, boss
            return True
        what = BALBALA_EVENTS.get(group)
        if what == "runover":
            data["runOver"] = True
            return True
        if what in (None, "coin"):
            return False
        if floor["finish"] is not None:
            floor["after"].append({"kind": what, "at": when})
            return True
        room = floor["open"]
        if what == "merchant" and (room is None or (room["type"] is None and room["objective"] is None)):
            room = self._own_start(floor, self._room(floor, when), when)
            room["type"] = MERCHANT
        room = self._room(floor, when)
        room["events"].append({"kind": what, "at": when})
        if room["type"] == MERCHANT and what in ("merchant", "purchase", "farewell"):
            room["lastMerchant"] = when
            if what == "farewell":
                self._close(floor, room, when, MERCHANT)
        return True

    def _close_floor(self, floor: dict[str, Any], when: float) -> None:
        room = floor["open"]
        if room is not None:
            if floor["finish"] is not None or when - room["started"] < MIN_SEGMENT_SECONDS:
                floor["open"] = None  # the reward room after the boss, or nothing at all
            elif room["type"] == MERCHANT:
                self._close(floor, room, room.get("lastMerchant") or when, MERCHANT)
            else:
                # Left with no completion line: what it was is not known (a countdown may hint at it).
                self._close(floor, room, when, UNKNOWN)
        floor["ended"] = when
        floor["seconds"] = (floor["finish"] or when) - floor["started"]

    # Chaos

    def _chaos_line(self, run: dict[str, Any], body: str, when: float) -> bool:
        if not body.startswith(TRIALMASTER + ": "):
            return False
        group = classify(TRIALMASTER, body[len(TRIALMASTER) + 2:], self.lines)
        if group is None:
            return False
        data = run["data"]
        current = data.get("open")
        if group.startswith(CHAOS_START):
            data["approach"] = group
            return True
        if group in MODIFIERS:
            modifier = {"id": group, "warning": MODIFIERS[group], "kind": "hazard" if group.startswith("Daemon") else "mod",
                        "at": when, "round": len(data["rounds"]) + (0 if current else 1)}
            data["pending"].append(modifier)
            data["modifiers"].append(modifier)
            return True
        encounter = ENCOUNTERS.get(group) or CHAOS_BOSSES.get(group)
        if encounter is not None:
            if current is not None and current["encounter"] == encounter == "trialmaster":
                return False  # the Trialmaster's emerge line inside his own round
            if current is not None:
                self._end_round(data, when, "unknown")
            data["open"] = {
                "n": len(data["rounds"]) + 1, "encounter": encounter, "label": ENCOUNTER_LABELS[encounter],
                "boss": encounter in BOSS_ENCOUNTERS, "started": when, "modifiers": [m["id"] for m in data["pending"]], "died": False,
            }
            data["pending"] = []
            return True
        if group.startswith(CHAOS_PEDESTAL) or group in CHAOS_TRIALMASTER_DEAD:
            if current is None:
                return False
            self._end_round(data, when, "won")
            return True
        if group.startswith(CHAOS_WON) or group in CHAOS_CASHOUT or group in CHAOS_FAILED:
            if run["outcome"] != "active" or data.get("result"):
                return False
            result = "won" if group.startswith(CHAOS_WON) else "cashed_out" if group in CHAOS_CASHOUT else "failed"
            if current is not None:
                self._end_round(data, when, "died" if result == "failed" else "won" if result == "won" else "left")
            data["result"], data["resultAt"] = result, when
            return True
        return False

    def _end_round(self, data: dict[str, Any], when: float, result: str) -> None:
        current = data["open"]
        current["ended"] = max(when, current["started"])
        current["seconds"] = current["ended"] - current["started"]
        current["result"] = result
        data["rounds"].append(current)
        data["open"] = None

    # The end

    def _finish(self, run: dict[str, Any], when: float) -> None:
        data = run["data"]
        if run["kind"] == "sekhema":
            floors = data["floors"]
            last = floors[-1]
            # A death after the last room completed (before the open segment is closed below) ended the run.
            last_room = last["rooms"][-1]["ended"] if last["rooms"] else last["started"]
            self._close_floor(last, when)
            died = data.get("runOver") or any(at >= last_room for at in data["deathTimes"])
            if last["finish"] is not None:
                outcome, finish = "completed", last["finish"]
            elif died:
                outcome, finish = "died", max(data["deathTimes"] or [when])
            else:
                outcome, finish = "abandoned", when
        else:
            result = data.get("result")
            if data.get("open"):
                self._end_round(data, when, "died" if data["open"].get("died") else "left")
            if result:
                outcome, finish = result, data["resultAt"]
            elif data["deathTimes"]:
                outcome, finish = "failed", max(data["deathTimes"])
            else:
                outcome, finish = "abandoned", when
        run["outcome"], run["finish"], run["ended"] = outcome, finish, when
        run["seconds"] = max(finish - run["started"], 0)
        self._save(run)

    # Reading runs back

    def _comparable(self, run: dict[str, Any]) -> list[dict[str, Any]]:
        """Finished runs of the same kind, league, patch and mode, oldest first (this run included)."""
        rows = self.db.execute(
            "select * from trial_runs where kind = ? and coalesce(league, '') = ? and coalesce(patch, '') = ? and coalesce(mode, '') = ? "
            "and (outcome != 'active' or id = ?) "
            "and (id = ? or not coalesce(json_extract(data, '$.historical'), 0) or (league is not null and patch is not null)) "
            "order by started, id",
            (run["kind"], run["league"] or "", run["patch"] or "", run["mode"] or "", run["id"], run["id"]),
        ).fetchall()
        return [self._load(row) for row in rows]  # type: ignore[misc]


# ---------- what a run is made of ----------


def room_key(kind: str, floor_number: int) -> str:
    """A Sekhema room's stats key: its type on its floor ("escape@1"), as the same type plays very
    differently by floor; each floor's boss is its own ("boss1")."""
    return f"boss{floor_number}" if kind == BOSS else f"{kind}@{floor_number}"


def key_type(key: str) -> str:
    """The room type (encounter) of a stats key, without its floor."""
    return key.split("@", 1)[0]


def key_floor(key: str) -> int | None:
    """The floor number of a per-floor stats key (a boss's included), else None."""
    if "@" in key:
        return int(key.split("@", 1)[1])
    if key.startswith("boss") and key[4:].isdigit():
        return int(key[4:])
    return None


def _matches(segment: dict[str, Any], key: str) -> bool:
    """Whether a segment counts for a stats key: its own key, or for a room type without a floor
    (the fallback across floors) any Sekhema room of that type."""
    if segment["key"] == key:
        return True
    return "@" not in key and "floorNumber" in segment and segment["type"] == key


def segments(run: dict[str, Any]) -> list[dict[str, Any]]:
    """A run's finished rooms (Sekhemas) or rounds (Chaos) with a stats key: the room type on its
    floor (each floor's boss its own), or the encounter."""
    out = []
    if run["kind"] == "sekhema":
        for floor in run["data"]["floors"]:
            for room in floor["rooms"]:
                key = room_key(room["type"], floor["number"])
                out.append({**room, "key": key, "floor": floor["index"], "floorNumber": floor["number"]})
    else:
        for round_ in run["data"]["rounds"]:
            out.append({**round_, "key": round_["encounter"], "type": round_["encounter"]})
    return out


def _timed(segment: dict[str, Any]) -> bool:
    """Whether a segment's time says how fast its room or round went (not unknown, not the merchant,
    not a round lost or left)."""
    if segment.get("type") in (UNKNOWN, MERCHANT):
        return False
    return segment.get("result", "won") == "won"


def key_label(key: str) -> str:
    """A room type's or encounter's name; a floor boss is named alone (its icon says it is a boss)."""
    if key.startswith("boss") and key[4:].isdigit():
        return FLOORS.get(int(key[4:]), {}).get("boss", f"Floor {key[4:]} boss")
    kind = key_type(key)
    return ROOM_LABELS.get(kind) or ENCOUNTER_LABELS.get(kind) or kind.title()


def key_icon(key: str) -> str:
    if key.startswith("boss") or key in BOSS_ENCOUNTERS:
        return "boss"
    return key_type(key)


def _same_class(run: dict[str, Any], other: dict[str, Any]) -> bool:
    return bool(run["class"]) and (other["class"], other["ascendancy"]) == (run["class"], run["ascendancy"])


def _class_words(run: dict[str, Any]) -> str:
    return run["ascendancy"] or run["class"] or "this class"


def _floors_done(run: dict[str, Any]) -> int:
    if run["kind"] == "sekhema":
        return sum(1 for floor in run["data"]["floors"] if floor["finish"] is not None)
    return len(run["data"]["rounds"])


def _whole_ok(run: dict[str, Any]) -> bool:
    """A finished run whose whole time compares: a completed run, a won attempt."""
    return run["outcome"] in ("completed", "won")


def _best(values: list[float]) -> float | None:
    return min(values) if values else None


class Comparison:
    """Bests and statistics for one run against the comparable runs (same kind, league, patch and mode)."""

    def __init__(self, run: dict[str, Any], others: list[dict[str, Any]]) -> None:
        self.run = run
        self.all = others  # including this run, oldest first
        self.before = [other for other in others if other["id"] != run["id"]]
        self._stats: dict[str, dict[str, Any]] = {}
        self._segments: dict[int, list[dict[str, Any]]] = {}
        self._resolved: dict[str, tuple[str, bool]] = {}

    def segments(self, run: dict[str, Any]) -> list[dict[str, Any]]:
        if run["id"] not in self._segments:
            self._segments[run["id"]] = segments(run)
        return self._segments[run["id"]]

    def resolve(self, key: str) -> tuple[str, bool]:
        """The stats key a room is compared on, and whether it is the fallback: its type on its floor,
        or, when no earlier trial has that type timed on that floor but some have it on another, the
        type across all floors."""
        if "@" not in key:
            return key, False
        if key not in self._resolved:
            def seen(wanted: str) -> bool:
                return any(_matches(s, wanted) and _timed(s) for o in self.before for s in self.segments(o))

            kind = key_type(key)
            self._resolved[key] = (kind, True) if not seen(key) and seen(kind) else (key, False)
        return self._resolved[key]

    def whole(self, done: int | None = None) -> dict[str, Any]:
        """The best whole run before this one, overall and for the same class and ascendancy, among
        runs that finished the same number of floors (rounds): done, or as many as this run did."""
        done = _floors_done(self.run) if done is None else done
        pool = [o for o in self.before if _whole_ok(o) and _floors_done(o) == done and o["seconds"]]
        return {
            "overall": _round(_best([o["seconds"] for o in pool])),
            "class": _round(_best([o["seconds"] for o in pool if _same_class(self.run, o)])),
        }

    def reach(self, index: int) -> dict[str, Any]:
        """The best time from a run's start to the end of its index-th floor, among earlier runs that
        got that far: the live run clock's target."""
        times = []
        for other in self.before:
            floors = other["data"].get("floors") or []
            if len(floors) >= index and floors[index - 1]["finish"] is not None:
                times.append((other, floors[index - 1]["finish"] - other["started"]))
        return {"overall": _round(_best([t for _o, t in times])), "class": _round(_best([t for o, t in times if _same_class(self.run, o)]))}

    def _pick(self, timed: list[tuple[dict[str, Any], float]]) -> tuple[dict[str, Any], float, str] | None:
        """The fastest of (run, time): among runs of this run's class and ascendancy when there is one
        ("class"), else among all ("overall")."""
        mine = [item for item in timed if _same_class(self.run, item[0])]
        pool, which = (mine, "class") if mine else (timed, "overall")
        if not pool:
            return None
        run, took = min(pool, key=lambda item: item[1])
        return run, took, which

    def leader(self, index: int) -> tuple[dict[str, Any], float, str] | None:
        """The earlier run with the best time from its start to the end of its index-th floor, of the
        same class and ascendancy when one got that far (else of any): the run the live checkpoints and
        the floor-end target are compared with. (run, its time to that floor's end, class|overall)."""
        timed = []
        for other in self.before:
            floors = other["data"].get("floors") or []
            if len(floors) >= index and floors[index - 1]["finish"] is not None:
                timed.append((other, floors[index - 1]["finish"] - other["started"]))
        return self._pick(timed)

    def leader_attempt(self, done: int) -> tuple[dict[str, Any], float, str] | None:
        """The earlier attempt with the best whole time of done rounds, of the same class and
        ascendancy when there is one: the Chaos checkpoints' reference."""
        return self._pick([(o, o["seconds"]) for o in self.before if _whole_ok(o) and _floors_done(o) == done and o["seconds"]])

    def floor_versus(self, number: int, seconds: float | None) -> dict[str, Any]:
        """A floor's time against the median of that floor's times over the character's last trials
        (this run's included, so it needs another beside it): the floor's coloured delta."""
        times = [f["finish"] - f["started"] for o in self.history() for f in o["data"].get("floors") or []
                 if f["number"] == number and f["finish"] is not None]
        if len(times) < 2 or seconds is None:
            return {"median": None, "band": None, "delta": None, "tone": None}
        middle = statistics.median(times)
        delta = _delta(seconds, middle)
        return {"median": round(middle), "band": band(middle), "delta": delta, "tone": tone(delta, band(middle))}

    def floor(self, number: int) -> dict[str, Any]:
        times = [(o, f["finish"] - f["started"]) for o in self.before for f in o["data"].get("floors") or [] if f["number"] == number and f["finish"] is not None]
        return {"overall": _round(_best([t for _o, t in times])), "class": _round(_best([t for o, t in times if _same_class(self.run, o)]))}

    def key_best(self, key: str, include_self: bool = False) -> dict[str, Any]:
        """The best time of a room type on its floor (the fallback across floors when that floor has
        no earlier time), or of an encounter."""
        key = self.resolve(key)[0]
        pool = self.all if include_self else self.before
        times = [(o, s["seconds"]) for o in pool for s in self.segments(o) if _matches(s, key) and _timed(s)]
        return {"overall": _round(_best([t for _o, t in times])), "class": _round(_best([t for o, t in times if _same_class(self.run, o)]))}

    def history(self) -> list[dict[str, Any]]:
        """The character's last HISTORY_TRIALS runs, this one last."""
        mine = [o for o in self.all if o["character"] == self.run["character"]]
        return mine[-HISTORY_TRIALS:]

    def key_stats(self, keys: list[str]) -> list[dict[str, Any]]:
        """Per stats key (a room type on a floor, a room type across floors, an encounter):
        statistics over the character's last trials and the series of its time per trial (the
        average of its rooms in the trial, with how many rooms that is), this run marked."""
        history = self.history()
        out = []
        for key in keys:
            values: list[float] = []
            series = []
            for other in history:
                times = [s["seconds"] for s in self.segments(other) if _matches(s, key) and _timed(s)]
                if times:
                    values += times
                    series.append({"id": other["id"], "seconds": round(statistics.fmean(times)), "rooms": len(times),
                                   "current": other["id"] == self.run["id"]})
            row = {"key": key, "label": key_label(key), "icon": key_icon(key), "floor": key_floor(key),
                   "fallback": self.run["kind"] == "sekhema" and key_floor(key) is None,
                   **stats(values, [p["seconds"] for p in series])}
            _mark_current(series, row)
            out.append({**row, "trials": len(series), "series": series})
        return out

    def key_stat(self, key: str) -> dict[str, Any]:
        """One room type's (encounter's) statistics, worked out once per comparison."""
        if key not in self._stats:
            self._stats[key] = self.key_stats([key])[0]
        return self._stats[key]

    def versus(self, key: str | None, seconds: float | None, own: bool = True) -> dict[str, Any]:
        """A time against its room type's (encounter's) median over the character's last trials, the
        one baseline of every chip: the median, its even band, the delta and its tone. own: the time
        is one of the times the median is taken over (a finished room), so it needs another beside
        it; a running room's median is of earlier rooms only. A room type is taken on its floor, or
        across floors when that floor has no earlier time (fallback)."""
        key, fallback = self.resolve(key) if key else (None, False)
        info = self.key_stat(key) if key else None
        if not info or info["count"] < (2 if own else 1):
            return {"median": None, "band": None, "delta": None, "tone": None, "fallback": False}
        delta = _delta(seconds, info["median"])
        return {"median": info["median"], "band": info["band"], "delta": delta, "tone": tone(delta, info["band"]), "fallback": fallback}

    def whole_series(self) -> dict[str, Any]:
        """The whole run's time over the character's last trials that compare (completed, the same floors)."""
        done = _floors_done(self.run)
        pool = [o for o in self.history() if _whole_ok(o) and _floors_done(o) == done and o["seconds"]]
        series = [{"id": o["id"], "seconds": round(o["seconds"]), "current": o["id"] == self.run["id"]} for o in pool]
        times = [p["seconds"] for p in series]
        row = {"key": "run", "label": "Whole run" if self.run["kind"] == "sekhema" else "Whole attempt", "icon": "run", **stats(times, times)}
        _mark_current(series, row)
        return {**row, "trials": len(series), "series": series}

    def floor_series(self, number: int) -> dict[str, Any]:
        """One floor's time over the character's last trials that finished it: the headline of the
        summary's group of that floor's room types (its median and verdict)."""
        series = []
        for other in self.history():
            times = [f["finish"] - f["started"] for f in other["data"].get("floors") or [] if f["number"] == number and f["finish"] is not None]
            if times:
                series.append({"id": other["id"], "seconds": round(times[0]), "current": other["id"] == self.run["id"]})
        values = [p["seconds"] for p in series]
        row = {"key": f"floor{number}", "label": FLOORS.get(number, {}).get("name", f"Floor {number}"), "icon": "run", "floor": number,
               **stats(values, values)}
        _mark_current(series, row)
        return {**row, "trials": len(series), "series": series}


def _mark_current(series: list[dict[str, Any]], row: dict[str, Any]) -> None:
    """This trial's point on a chart gets the tone of its time against the median (with another
    trial beside it), so the chart's end dot follows the colour band."""
    for index, point in enumerate(series):
        if point["current"] and len(series) > 1 and row["median"] is not None:
            point["tone"] = tone(point["seconds"] - row["median"], row["band"])
            # Faster than every earlier point: a best, which the chart's end dot shows in green.
            earlier = [p["seconds"] for p in series[:index]]
            if earlier and point["seconds"] < min(earlier):
                point["pb"] = True


# ---------- the page ----------


def _character(run: dict[str, Any]) -> dict[str, Any]:
    return {"name": run["character"], "class": run["class"], "ascendancy": run["ascendancy"], "classWords": _class_words(run)}


def _versus_best(seconds: float | None, best: float | None) -> dict[str, Any]:
    """A time against a best: the delta, its tone by the best's rule (best_tone), and whether it is a new best."""
    delta = _delta(seconds, best)
    return {"best": _round(best), "bestDelta": delta, "bestTone": best_tone(delta), "pb": best is not None and seconds is not None and seconds < best}


def _pace(items: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The running pace of a run: the sum of its finished rooms' (rounds') deltas against their
    types' medians, with an even band as wide as for one room as long as all of them. None before
    a room with a median is done."""
    counted = [item for item in items if item.get("delta") is not None]
    if not counted:
        return None
    seconds = sum(item["delta"] for item in counted)
    width = band(sum(item["median"] for item in counted))
    return {"seconds": seconds, "rooms": len(counted), "band": width, "tone": tone(seconds, width)}


def _which_words(run: dict[str, Any], which: str) -> str:
    """Which best a figure is against: "best Stormweaver" (the same class and ascendancy) or "best overall"."""
    return f"best {_class_words(run)}" if which == "class" else "best overall"


def _split(run: dict[str, Any], label: str, mine: float, theirs: float, which: str) -> dict[str, Any]:
    """The run against the best run at one boundary: the delta coloured by the best's rule (best_tone:
    green when ahead, grey level, red behind), and which best it is."""
    delta = round(mine) - round(theirs)
    which_words = _which_words(run, which)
    return {"label": label, "split": split_words(label, run["kind"]), "seconds": round(mine), "best": round(theirs), "delta": delta,
            "band": BEST_BAND_SECONDS, "tone": best_tone(delta), "which": which, "whichWords": which_words,
            "versusWords": versus_words(delta, which_words)}


def split_words(label: str, kind: str = "sekhema") -> str:
    """The header's label for the run's split at a boundary, by what it ends: the whole run's (the
    attempt's) time there, never the room's own, so it cannot be read as a room against its type's
    best ("room 3 exit" is "Run at room 3 exit", "floor 1 end" "Run at floor 1 end", a Chaos "round 6
    end" "Attempt at round 6"). versus_words says against which best."""
    words = label.split()
    if kind == "chaos" and len(words) >= 2:
        return f"Attempt at {words[0]} {words[1]}"
    return f"Run at {label}"


def versus_words(delta: int | None, which_words: str) -> str:
    """The caption under the run's split: which way and against which best run (attempt, as its
    label says): "behind best Stormweaver", "ahead of best overall", "level with best Stormweaver"."""
    way = "level with" if not delta else "ahead of" if delta < 0 else "behind"
    return f"{way} {which_words}"


def pace_words(kind: str, done: int, floor: int | None = None) -> str:
    """The header's label for the run against its medians, as run pace (never a room's own): "Run vs
    median" (a Sekhema floor in play; pace_scope says over which rooms), "Floor 2 vs median" (a
    floor done), "Attempt vs median" (Chaos)."""
    if floor is not None:
        return f"Floor {floor} vs median"
    return "Attempt vs median" if kind == "chaos" else "Run vs median"


def pace_scope(kind: str, done: int, floor: int | None = None) -> str:
    """What the header's median figure covers, its caption: "rooms so far", "whole floor" (a floor
    done), "round 1" or "rounds 1–6" (the Chaos rounds done)."""
    if floor is not None:
        return "whole floor"
    if kind == "chaos" and done == 1:
        return "round 1"
    if kind == "chaos" and done > 1:
        return f"rounds 1–{done}"
    return f"{'rounds' if kind == 'chaos' else 'rooms'} so far"


def _target(run: dict[str, Any], leader: tuple[dict[str, Any], float, str] | None, label: str, floor: int | None = None) -> dict[str, Any] | None:
    """The best run's time to the end of the floor (attempt) being played: a small caption under the
    run clock. floor: the floor whose end it is, when the run has several."""
    if leader is None:
        return None
    return {"label": label, "floor": floor, "seconds": round(leader[1]), "which": leader[2], "whichWords": _which_words(run, leader[2])}


def _sekhema_target(run: dict[str, Any], compare: Comparison) -> dict[str, Any] | None:
    """The run clock's caption: the best run's time to the end of the floor being played ("best to
    floor 2 end"; a one-floor campaign run's is the "best run"). Once the floor is done its end is
    behind the run, so the caption moves on to the next floor's end, or goes when no earlier run
    reached it."""
    floors = run["data"]["floors"]
    floor = floors[-1]
    several = len(floors) > 1 or run["mode"] == "endgame"
    index = floor["index"] + (1 if floor["finish"] is not None else 0)
    if floor["finish"] is not None and not several:
        return None
    words = f"best to floor {index} end" if several else "best run"
    return _target(run, compare.leader(index), words, index if several else None)


def _sekhema_checkpoint(run: dict[str, Any], compare: Comparison) -> dict[str, Any] | None:
    """The run's time at its latest completed boundary (a room's exit, a floor's end) against the
    same boundary in the best comparable run (Comparison.leader: of the same class and ascendancy
    when there is one): "room 3 exit, 0:04 behind best Stormweaver". None when that run has no such
    boundary."""
    floors = run["data"]["floors"]
    floor = floors[-1]
    found = compare.leader(floor["index"])
    if found is None:
        return None
    leader, _took, which = found
    theirs = leader["data"]["floors"]
    if floor["finish"] is not None:
        label, mine, best = f"floor {floor['index']} end", floor["finish"], theirs[floor["index"] - 1]["finish"]
    elif floor["rooms"]:
        count = len(floor["rooms"])
        rooms = theirs[floor["index"] - 1]["rooms"]
        if len(rooms) < count:
            return None
        label, mine, best = f"room {count} exit", floor["rooms"][-1]["ended"], rooms[count - 1]["ended"]
    elif floor["index"] > 1 and floors[-2]["finish"] is not None and theirs[floor["index"] - 2]["finish"] is not None:
        label, mine, best = f"floor {floor['index'] - 1} end", floors[-2]["finish"], theirs[floor["index"] - 2]["finish"]
    else:
        return None
    return _split(run, label, mine - run["started"], best - leader["started"], which)


def _chaos_checkpoint(run: dict[str, Any], compare: Comparison, done: int) -> dict[str, Any] | None:
    """The attempt's time at the end of its last round won against the same round's end in the best
    comparable attempt (of the same class and ascendancy when there is one); None before a round is
    won, after a failure, or when that attempt is shorter."""
    rounds = run["data"]["rounds"]
    found = compare.leader_attempt(done)
    if found is None or not rounds or rounds[-1]["result"] != "won" or run["data"].get("result") == "failed":
        return None
    leader, _took, which = found
    theirs = leader["data"]["rounds"]
    if len(theirs) < len(rounds):
        return None
    count = len(rounds)
    return _split(run, f"round {count} end", rounds[-1]["ended"] - run["started"], theirs[count - 1]["ended"] - leader["started"], which)


# The room types a live room of unknown type may be, in the order of the route plan's candidates.
LADDER_TYPES = (ESCAPE, HOURGLASS, RITUAL, CHALICE, GAUNTLET, ROOM)


def ladder(compare: Comparison, floor_number: int, elapsed: float) -> list[dict[str, Any]]:
    """A live room whose type is not known yet (no line names it until it is done): this floor's room
    types it may be, fastest median first, each with its best and median over the character's last
    trials (the type across all floors when this floor has no earlier time, marked), so the bare
    clock has references to pass. The Escape room drops out once ESCAPE_GRACE_SECONDS pass with no
    Death Crystal countdown (until: the browser drops it at that second between pushes)."""
    out = []
    for kind in LADDER_TYPES:
        if kind == ESCAPE and elapsed > ESCAPE_GRACE_SECONDS:
            continue
        key, fallback = compare.resolve(room_key(kind, floor_number))
        info = compare.key_stat(key)
        if not info["count"]:
            continue
        out.append({"type": kind, "label": ROOM_LABELS[kind], "icon": key_icon(key), "best": info["best"], "median": info["median"],
                    "count": info["count"], "fallback": fallback, "until": ESCAPE_GRACE_SECONDS if kind == ESCAPE else None})
    out.sort(key=lambda row: (row["median"], row["type"]))
    return out


def ladder_tone(rows: list[dict[str, Any]], seconds: float) -> str:
    """The tint of a room clock whose type is not known yet, from its ladder (the browser repeats it
    each second): white (even) until it is past the slowest median of every type it may still be,
    then red (bad). Never green: a type that is only a guess cannot earn it. A rung whose until has
    passed (the Escape room) is no longer a candidate. No ladder: even."""
    rungs = [row for row in rows if row.get("until") is None or seconds <= row["until"]]
    if not rungs:
        return "even"
    if seconds > max(row["median"] for row in rungs):
        return "bad"
    return "even"


def _room_view(room: dict[str, Any], compare: Comparison, floor_number: int) -> dict[str, Any]:
    key = room_key(room["type"], floor_number)
    timed = _timed(room)
    best = compare.key_best(key)["overall"] if timed else None
    par = compare.versus(key, room["seconds"]) if timed else compare.versus(None, None)
    return {
        "seq": room["seq"], "type": room["type"], "key": key, "label": key_label(key),
        "icon": key_icon(key), "seconds": _round(room["seconds"]),
        # The chips' one baseline: the type's median (delta, tone); the best is for the room just done.
        **par, **_versus_best(room["seconds"], best), "provisional": room.get("provisional"),
        "events": sorted({event["kind"] for event in room["events"]}), "confidence": ROOM_CONFIDENCE.get(room["type"]),
    }


def live_sekhema(run: dict[str, Any], compare: Comparison, clock: float) -> dict[str, Any]:
    data = run["data"]
    floor = data["floors"][-1]
    room = floor["open"]
    finished = floor["finish"] is not None
    every = [_room_view(r, compare, f["number"]) for f in data["floors"] for r in f["rooms"]]
    done = every[len(every) - len(floor["rooms"]):]
    last = floor["rooms"][-1] if floor["rooms"] else None
    just = done[-1] if last is not None and clock - last["ended"] <= DONE_HOLD_SECONDS else None
    if room is not None:
        kind = room["type"] or (COUNTER_ROOM_TYPE if room["objective"] else None)
        key = room_key(kind, floor["number"]) if kind else None
        best = compare.key_best(key)["overall"] if key and kind != MERCHANT else None
        par = compare.versus(key if kind != MERCHANT else None, None, own=False)
        current = {
            "seq": len(floor["rooms"]) + 1, "type": kind, "label": key_label(key) if key else "Next room", "icon": key_icon(key) if key else "room",
            "known": kind is not None, "seconds": round(clock - room["started"]), "running": True, "best": best,
            # The running room's reference: its type's median, as for the chip it becomes.
            "median": par["median"], "band": par["band"], "fallback": par["fallback"],
            "objective": {"remaining": room["objective"]["remaining"], "start": room["objective"]["start"]} if room["objective"] else None,
            "provisional": room["type"] is None and bool(room["objective"]),
            "ladder": ladder(compare, floor["number"], clock - room["started"]) if kind is None else None,
        }
    elif finished:
        current = None
    else:
        current = {"seq": len(floor["rooms"]) + 1, "type": None, "label": "Next room", "icon": "room", "known": False,
                   "seconds": round(clock - floor["cursor"]), "running": True, "best": None, "median": None, "band": None,
                   "objective": None, "provisional": False, "ladder": ladder(compare, floor["number"], clock - floor["cursor"])}
    if current is not None and current["ladder"]:
        # The unknown room's clock is tinted by its ladder (the browser keeps it up to date).
        current["ladderTone"] = ladder_tone(current["ladder"], current["seconds"])
    whole = compare.reach(floor["index"])
    floor_best = compare.floor(floor["number"])
    run_end = floor["finish"] if finished else clock
    floor_seconds = round(run_end - floor["started"])
    floor_delta = _delta(floor_seconds, floor_best["overall"]) if finished else None
    # A floor done: its time against the median of that floor's times, the reward room's headline.
    floor_par = compare.floor_versus(floor["number"], floor_seconds if finished else None)
    pace = _pace(every)
    if finished and pace is not None and floor_par["delta"] is not None:
        # One band for the header's vs-median figure through the floor and at its finish: the floor's
        # result keeps the rooms-so-far band, so a deficit that grew room by room never turns grey
        # when the reference becomes the whole floor's median.
        floor_par = {**floor_par, "band": pace["band"], "tone": tone(floor_par["delta"], pace["band"])}
    return {
        "kind": "sekhema", "phase": "live", "id": run["id"], "title": "Trial of the Sekhemas", "mode": run["mode"],
        "character": _character(run), "version": version_words(run["league"], run["patch"]),
        "seconds": round(run_end - run["started"]), "running": not finished,
        # The best time from the start to the end of the floor being played (Comparison.reach).
        "best": whole,
        # The run's pace: its finished rooms against their types' medians (the browser adds the
        # running room's time past its median).
        "pace": pace,
        "paceWords": pace_words("sekhema", len(every), floor["index"] if finished else None),
        "paceScope": pace_scope("sekhema", len(every), floor["index"] if finished else None),
        # The run against the best comparable run (of its class and ascendancy when there is one) at
        # the latest boundary both have: the header's vs-best figure.
        "checkpoint": _sekhema_checkpoint(run, compare),
        # That run's time to the end of this floor: the run clock's caption.
        "target": _sekhema_target(run, compare),
        "floor": {
            "index": floor["index"], "number": floor["number"], "name": floor["name"], "boss": FLOORS.get(floor["number"], {}).get("boss"),
            "seconds": floor_seconds, "running": not finished, "done": finished, "best": floor_best,
            "band": BEST_BAND_SECONDS, "delta": floor_delta, "tone": best_tone(floor_delta),
            "par": floor_par,
        },
        "floors": len(data["floors"]),
        "room": current,
        "justDone": just,
        "rooms": done,
        "keys": {colour: data["keys"].get(colour, 0) for colour in KEY_COLOURS if data["keys"].get(colour)},
        "caches": sorted({event["colour"] for event in floor["after"] if event["kind"] == "cache"}),
        "wells": sum(1 for r in floor["rooms"] + ([room] if room else []) for e in r["events"] if e["kind"] == "well"),
        "deaths": run["deaths"],
    }


def live_chaos(run: dict[str, Any], compare: Comparison, clock: float) -> dict[str, Any]:
    data = run["data"]
    result = data.get("result")
    end = data["resultAt"] if result else clock
    current = data.get("open")
    rounds = []
    for r in data["rounds"]:
        won = r["result"] == "won"
        best = compare.key_best(r["encounter"])["overall"] if won else None
        par = compare.versus(r["encounter"] if won else None, r["seconds"])
        rounds.append({"n": r["n"], "encounter": r["encounter"], "label": r["label"], "icon": key_icon(r["encounter"]), "seconds": round(r["seconds"]),
                       "result": r["result"], **par, **_versus_best(r["seconds"], best)})
    total = CAMPAIGN_CHAOS_ROUNDS if run["mode"] == "campaign" else None
    if current is not None:
        best = compare.key_best(current["encounter"])["overall"]
        par = compare.versus(current["encounter"], None, own=False)
        now = {"n": current["n"], "encounter": current["encounter"], "label": current["label"], "icon": key_icon(current["encounter"]),
               "boss": current["boss"], "seconds": round(end - current["started"]), "running": not result, "best": best,
               "median": par["median"], "band": par["band"]}
    else:
        now = None
    last = data["rounds"][-1] if data["rounds"] else None
    done = total or max(len(data["rounds"]) + (1 if current else 0), 1)
    failed = result == "failed"
    return {
        "kind": "chaos", "phase": "live", "id": run["id"], "title": "Trial of Chaos", "mode": run["mode"],
        "character": _character(run), "version": version_words(run["league"], run["patch"]),
        "seconds": round(end - run["started"]), "running": not result,
        "best": compare.whole(done=done),
        # A failed attempt has no pace: the rounds won before it keep their chips, the header says
        # where it failed and the attempt's final time.
        "pace": None if failed else _pace(rounds),
        "paceWords": pace_words("chaos", len(rounds)),
        "paceScope": pace_scope("chaos", len(rounds)),
        "checkpoint": _chaos_checkpoint(run, compare, done),
        "target": _target(run, compare.leader_attempt(done), "best attempt"),
        "failedRound": (last["n"] if last is not None else 1) if failed else None,
        "result": result, "resultWords": OUTCOME_WORDS.get(result or "active"),
        "round": now, "roundsTotal": total, "next": len(data["rounds"]) + 1 if current is None and not result else None,
        "lastRound": rounds[-1] if last is not None and current is None else None,
        "rounds": rounds,
        # Newest first: the modifier just chosen leads.
        "modifiers": [{"id": m["id"], "warning": m["warning"], "kind": m["kind"], "round": m["round"]} for m in reversed(data["modifiers"])],
        "deaths": run["deaths"],
    }


def summary(run: dict[str, Any], compare: Comparison) -> dict[str, Any]:
    """The card after a trial: the run against the best overall and for its class and ascendancy,
    its floors, each room against its type's statistics, and per type the statistics and the chart
    over the character's last trials."""
    whole = compare.whole()
    seconds = _round(run["seconds"])
    rows = segments(run)
    # One statistics row per room type on each floor (the type across floors where a floor has no
    # earlier time), in floor order, the fallbacks after them.
    keys = list(dict.fromkeys(compare.resolve(s["key"])[0] for s in rows if _timed(s)))
    keys.sort(key=lambda key: (key_floor(key) is None, key_floor(key) or 0))
    types = compare.key_stats(keys)
    segments_out = []
    for s in rows:
        timed_ = _timed(s)
        best_before = compare.key_best(s["key"])["overall"] if timed_ else None
        par = compare.versus(s["key"] if timed_ else None, s["seconds"])
        segments_out.append({
            "seq": s.get("seq") or s.get("n"), "floor": s.get("floor"), "key": s["key"], "type": s["type"],
            "label": key_label(s["key"]),
            "icon": key_icon(s["key"]), "seconds": _round(s["seconds"]), **par,
            "pb": best_before is not None and s["seconds"] < best_before, "result": s.get("result"), "provisional": s.get("provisional"),
        })
    floors = []
    for floor in run["data"].get("floors") or []:
        best = compare.floor(floor["number"])
        time_ = floor["finish"] - floor["started"] if floor["finish"] is not None else None
        delta = {"overall": _delta(time_, best["overall"]), "class": _delta(time_, best["class"])}
        # The one gap a folded floor shows beside its median: to the best floor before this run, of
        # this class and ascendancy when there is one, else overall.
        which = "class" if best["class"] is not None else "overall"
        record = None
        if time_ is not None and best[which] is not None:
            record = {"which": which, "best": best[which], "delta": delta[which], "tone": best_tone(delta[which]),
                      "pb": best_tone(delta[which]) == "good"}
        floors.append({
            "index": floor["index"], "number": floor["number"], "name": floor["name"], "boss": FLOORS.get(floor["number"], {}).get("boss"),
            "seconds": _round(time_ if time_ is not None else floor.get("seconds")), "done": time_ is not None, "best": best,
            "delta": delta, "tone": {which: best_tone(delta[which]) for which in ("overall", "class")},
            "pb": {which: best_tone(delta[which]) == "good" for which in ("overall", "class")},
            "par": compare.floor_versus(floor["number"], time_), "record": record,
        })
    timed = _whole_ok(run)
    history = compare.history()
    whole_delta = {"overall": _delta(seconds, whole["overall"]) if timed else None, "class": _delta(seconds, whole["class"]) if timed else None}
    whole_row = compare.whole_series()
    # The headline: the whole run against its median over the character's last trials (the chart's
    # dashed line), coloured; the bests are records, shown as neutral words.
    par_delta = _delta(seconds, whole_row["median"]) if timed and whole_row["trials"] > 1 else None
    par = {"median": whole_row["median"] if par_delta is not None else None, "band": whole_row["band"] if par_delta is not None else None,
           "delta": par_delta, "tone": tone(par_delta, whole_row["band"])}
    # A run of more than one floor is too long to show every floor's rooms and room types at once on
    # a landscape screen: each floor collapses to its headline (its time; its median and verdict over
    # the last trials) and one floor is open, the last one played, until another is tapped.
    played = [floor["number"] for floor in run["data"].get("floors") or []]
    return {
        "kind": run["kind"], "phase": "summary", "id": run["id"],
        "title": "Trial of the Sekhemas" if run["kind"] == "sekhema" else "Trial of Chaos", "mode": run["mode"],
        "character": _character(run), "version": version_words(run["league"], run["patch"]),
        "outcome": run["outcome"], "outcomeWords": OUTCOME_WORDS.get(run["outcome"], run["outcome"]),
        "seconds": seconds, "ended": run["ended"],
        "best": whole,
        "delta": whole_delta,
        "tone": {which: best_tone(whole_delta[which]) for which in ("overall", "class")},
        "pb": timed and whole["overall"] is not None and seconds is not None and seconds < whole["overall"],
        "pbClass": timed and whole["class"] is not None and seconds is not None and seconds < whole["class"],
        "first": timed and whole["overall"] is None,
        "par": par,
        "floors": floors,
        "segments": segments_out,
        "types": types,
        "floorRows": [compare.floor_series(number) for number in dict.fromkeys(played)],
        "openFloor": played[-1] if played else None,
        "collapsed": len(set(played)) > 1,
        "whole": whole_row,
        "trials": len(history),
        "deaths": run["deaths"],
        "keys": run["data"].get("keys") or {},
        "modifiers": [m["warning"] for m in run["data"].get("modifiers") or []],
        "historyWords": f"your last {len(history)} trial{'s' if len(history) != 1 else ''}",
    }


def for_tracker(tracker: Any) -> Trials:
    """The tracker's Trials, made once per database connection (readers such as the MCP tools build
    the page state without a server)."""
    found = getattr(tracker, "trials", None)
    if not isinstance(found, Trials) or found.connection is not tracker.db:
        found = Trials(tracker)
        tracker.trials = found
    return found


def plan(trials: Trials) -> dict[str, Any]:
    """The route plan shown in the Sekhema lobby before a run: per floor, the room types ranked
    fastest to slowest by their median for this character (its last HISTORY_TRIALS runs with the
    same class and ascendancy, in the same league, patch and mode), with best, spread and count, so
    the player can pick a fast route on the trial map. The mode is the lobby's (its area level)."""
    tracker = trials.tracker
    league, patch = league_version()
    mode = "campaign" if (tracker.area_level or 0) < ENDGAME_AREA_LEVEL else "endgame"
    named = tracker._meta("char_class")
    base = base_class(named)
    cls, asc = base or named, named if base and named != base else None
    character = tracker._meta("char")
    rows = trials.db.execute(
        "select * from trial_runs where kind = 'sekhema' and outcome != 'active' and coalesce(league, '') = ? "
        "and coalesce(patch, '') = ? and coalesce(mode, '') = ? "
        "and (not coalesce(json_extract(data, '$.historical'), 0) or (league is not null and patch is not null)) order by started, id",
        (league or "", patch or "", mode),
    ).fetchall()
    runs = [trials._load(row) for row in rows]
    runs = [r for r in runs if r and r["character"] == character and (r["class"], r["ascendancy"]) == (cls, asc)][-HISTORY_TRIALS:]
    times: dict[int, dict[str, list[float]]] = {}
    for run in runs:
        for s in segments(run):
            if _timed(s):
                times.setdefault(s["floorNumber"], {}).setdefault(s["key"], []).append(s["seconds"])
    floors = []
    for number in sorted(times):
        rooms, boss, other = [], None, None
        for key, values in times[number].items():
            figures = {name: value for name, value in stats(values, []).items() if name not in ("trend", "trendBy", "recent", "verdict")}
            row = {"key": key, "type": key_type(key), "label": key_label(key), "icon": key_icon(key), **figures}
            if key.startswith("boss"):
                boss = row
            elif key_type(key) == ROOM:
                # No map node is called "room": the rooms that said only that they were done are a
                # footnote under the ranking, not a route choice.
                other = row | {"label": OTHER_ROOM_PLAN_LABEL, "confidence": ROOM_CONFIDENCE[ROOM]}
            else:
                rooms.append(row)
        # Fastest median first; a tie goes to the steadier type (the smaller spread) and both share
        # their rank ("2=").
        rooms.sort(key=lambda row: (row["median"], row["spread"] if row["spread"] is not None else float("inf"), row["key"]))
        for row in rooms:
            row["rank"] = 1 + next(i for i, other in enumerate(rooms) if other["median"] == row["median"])
            row["tied"] = sum(1 for other in rooms if other["median"] == row["median"]) > 1
        # The rooms that said only that they were done stay unranked, but stand at their place by time
        # among the ranked types ("at": how many of them come first), so a fast one is not hidden last.
        if other is not None:
            other["at"] = sum(1 for row in rooms if row["median"] <= other["median"])
        floors.append({"number": number, "name": FLOORS.get(number, {}).get("name", f"Floor {number}"), "rooms": rooms, "boss": boss, "other": other,
                       "lead": False})
    # The floor about to be played (a run starts on its first floor) leads, set largest; the later
    # floors of a long run are compact beside it.
    if floors:
        floors[0]["lead"] = True
    return {
        "kind": "sekhema", "phase": "plan", "title": "Trial of the Sekhemas", "mode": mode,
        "character": {"name": character, "class": cls, "ascendancy": asc, "classWords": asc or cls or "this class"},
        "version": version_words(league, patch), "trials": len(runs), "floors": floors,
        "next": floors[0]["number"] if floors else None, "compact": len(floors) > 2,
    }


def trial_state(trials: Trials, now: float) -> dict[str, Any] | None:
    """What the page shows for the trials: the live trial, else the last trial's summary until it is
    dismissed or the player goes on to play elsewhere, else in the Sekhema lobby the route plan,
    else None. Campaign trials show none of these unless SHOW_CAMPAIGN_TRIALS."""
    tracker = trials.tracker
    # One query on every page push: the active trial if any, else the one that ended last.
    row = trials.db.execute(
        "select * from trial_runs order by outcome = 'active' desc, coalesce(ended, started) desc, id desc limit 1"
    ).fetchone()
    last = trials._load(row)
    if last is not None and last["mode"] == "campaign" and not SHOW_CAMPAIGN_TRIALS:
        last = None
    area = tracker.area or ""
    if last is not None and last["outcome"] == "active":
        compare = Comparison(last, trials._comparable(last))
        clock = tracker.cutoff(now)
        return live_sekhema(last, compare, clock) if last["kind"] == "sekhema" else live_chaos(last, compare, clock)
    if last is not None and not last["dismissed"] and last["ended"] is not None and now - last["ended"] <= SUMMARY_HOURS * 3600:
        # Shown in the lobby, a town, the hideout, or the zone the trial was left for; gone once the
        # player plays on elsewhere.
        resting = is_town(area) or area in SEKHEMA_LOBBIES or area in CHAOS_LOBBIES or (tracker.entered or 0) <= last["ended"] + 1
        if resting:
            return summary(last, Comparison(last, trials._comparable(last)))
    # Before a run, at the relic altar: the route plan. (The endgame's lobby is not confirmed to be
    # the same area; SEKHEMA_LOBBIES holds the ones known.)
    if area in SEKHEMA_LOBBIES and (SHOW_CAMPAIGN_TRIALS or (tracker.area_level or 0) >= ENDGAME_AREA_LEVEL):
        return plan(trials)
    return None
