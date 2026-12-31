"""Live league snapshot: the whole player pool pulled from StatsPlus, ranked.

Parallel to the draft-class flow (`context.py` / `pipeline.py`) but covering every
player in a league instead of one hand-uploaded draft class. Its StatsPlus
endpoints (see `statsplus_api.py`) are joined on the OOTP player `ID` and their
columns renamed to the OOTP scouting-export headers `models/game_players.py`'s
`PLAYER_FIELDS` expects, so the existing rankers score a snapshot row exactly as
they score a draft-class row.

    ratings CSV  (GET /api/ratings/, async)  -> the scouting grid
    players CSV  (GET /api/players/)         -> level, org / parent-team ids
    teams CSV    (GET /api/teams/)           -> id -> name for org resolution
    contract CSVs (GET /api/contract/, /api/contractextension/) -> the card's contract

`DEM` (demand), `Sign` (signability) and `AD` (adaptability) have no API source
and are left blank: `rankers/overall_ranker.py` and
`rankers/overall_potential_ranker.py` - the only two methods the league view
offers - reference none of them (only `DraftClassRanker` does).

VALUE-MAPPING CAVEATS (a few ratings columns are codes, not the export's words -
verify against a real in-game scouting report before trusting them):
  * ``G/F``  is bucketed from the numeric ``GB`` column via ``GF_BUCKETS`` -
    thresholds are a first guess.
  * ``GBT`` / ``FBT`` come from the ``GBType`` / ``FBType`` integer codes; the
    Pull vs Spray ordering is unconfirmed.
  * ``Lev`` names come from ``LEVEL_NAMES`` keyed on the integer level code.
  * ``C ABI`` is taken from ``CBlk`` (catcher blocking).
"""
import csv
import gzip
import io
import json
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import db
import raw_store
import results_store
from context import default_base_dir
from models.game_players import (
    PLAYER_FIELDS, SPLIT_HEADERS, SPLIT_SIDES, GamePlayer, split_header,
)
from rankers.base_ranker import DEFAULT_BATCH_SIZE
import ranking_engine
from statsplus_api import (
    StatsPlusError,
    fetch_contract_extensions,
    fetch_contracts,
    fetch_league_date,
    fetch_players,
    fetch_ratings,
    fetch_teams,
)

# The league view only ever offers these two ranking methods (see the plan / the
# `statsplus-api` memory): neither reads `demand` / `adaptability`, the fields the
# API can't supply.
LEAGUE_RANKING_METHODS = ("overall", "potential")

# Every OOTP header the pipeline can read. We write them all; the ones with no
# API source (DEM / Sign / AD and any unmapped extra) stay blank.
OUTPUT_FIELDNAMES = list(dict.fromkeys(PLAYER_FIELDS.values()))
UNSOURCED_FIELDS = {"DEM", "Sign", "AD"}

# Non-OOTP bookkeeping columns kept alongside the scouting grid, all sourced from
# `/api/players/` and all invisible to the rankers (`GamePlayer` ignores columns
# it doesn't know):
#   snap_team_id / snap_org_id  - the web layer groups a snapshot by these
#   snap_league_id              - the OOTP in-game league the player's team plays
#                                 in (abs value; StatsPlus negates it for the
#                                 international complex). Lets the web layer scope
#                                 the by-org / farm-system views to one in-game
#                                 league when a StatsPlus export spans several
#                                 (see `web/leagues.py` `game_league_ids`).
#   mlb_service_years           - gates the potential ranking to < 1 year MLS
#   mlb_service_days            - his career MLB days, all of them (OOTP's
#                                 service year is 172); see `service_time`
#   contract                    - `contract_terms` as JSON ("" without one)
#   is_amateur ("1" / "")       - the amateur draft class + international
#                                 amateur pool; excluded from BOTH rankings
#                                 (see `_is_amateur`)
#   rule_5_eligible ("1" / "")  - exposed in the upcoming Rule 5 draft (see
#                                 `_is_rule5_eligible`)
#   is_active ("1" / "0")       - on the big-league club's active roster (in
#                                 the offseason that's the whole MLB roster)
#   on_40_man ("1" / "")        - `is_on_secondary`
#   pitcher_role                - OOTP's staff role: SP / RP / CL ("" if none)
#   injury_days                 - days until he's back ("0" healthy)
#   on_il ("1" / "")            - on the 10- or 60-day injured list
# The roster optimizer's Active view and moves read the last five (`roster/`).
SNAPSHOT_META_FIELDS = [
    "snap_team_id", "snap_org_id", "snap_league_id", "mlb_service_years",
    "mlb_service_days", "contract",
    "is_amateur", "rule_5_eligible",
    "is_active", "on_40_man", "pitcher_role", "injury_days", "on_il",
]
# `/api/players/` Role codes for a pitcher's staff role
PITCHER_ROLES = {"11": "SP", "12": "RP", "13": "CL"}
SNAPSHOT_FIELDNAMES = OUTPUT_FIELDNAMES + SPLIT_HEADERS + SNAPSHOT_META_FIELDS


# --------------------------------------------------------------- column mapping
# ratings CSV column -> OOTP scouting-export header. Straight renames only;
# anything needing a value transform is handled in `_map_row`.
RATINGS_COLUMN_MAP = {
    "ID": "ID",
    "Name": "Name",
    "Pos": "POS",
    "Age": "Age",
    # batting - current
    "Cntct": "CON", "Gap": "GAP", "Pow": "POW", "Eye": "EYE", "Ks": "K's",
    "BABIP": "BABIP",
    # batting - potential
    "PotCntct": "CON P", "PotGap": "GAP P", "PotPow": "POW P",
    "PotEye": "EYE P", "PotKs": "K P", "PotBABIP": "HT P",
    # infield / outfield / catcher defense
    "IFR": "IF RNG", "IFE": "IF ERR", "IFA": "IF ARM", "TDP": "TDP",
    "OFR": "OF RNG", "OFE": "OF ERR", "OFA": "OF ARM",
    "CBlk": "C ABI", "CArm": "C ARM", "CFrm": "C FRM",
    # speed / baserunning
    "Speed": "SPE", "Steal": "STE", "Run": "RUN",
    # pitching - current / potential
    "Stf": "STU", "Mov": "MOV", "Ctrl": "CONT", "HRA": "HRA", "PBABIP": "PBABIP",
    "PotStf": "STU P", "PotMov": "MOV P", "PotCtrl": "CONT P",
    "PotHRA": "HRA P", "PotPBABIP": "PBABIP P",
    "Stm": "STM", "Vel": "VT", "ArmSlot": "Slot",
    # individual pitches - current
    "Fst": "FB", "Snk": "SI", "Cutt": "CT", "Crv": "CB", "Sld": "SL", "Chg": "CH",
    "Splt": "SP", "Frk": "FO", "CirChg": "CC", "Scr": "SC", "Kncrv": "KC", "Knbl": "KN",
    # individual pitches - potential
    "PotFst": "FBP", "PotSnk": "SIP", "PotCutt": "CTP", "PotCrv": "CBP",
    "PotSld": "SLP", "PotChg": "CHP", "PotSplt": "SPP", "PotFrk": "FOP",
    "PotCirChg": "CCP", "PotScr": "SCP", "PotKncrv": "KCP", "PotKnbl": "KNP",
    # makeup / overall
    "Int": "INT", "WrkEthic": "WE", "Greed": "FIN", "Loy": "LOY", "Lead": "LEA",
    "Prone": "Prone", "Ovr": "OVR", "Pot": "POT",
}

# Platoon splits of the current ratings: `<col>_L` / `<col>_R` (vs left / right -
# handed pitchers for a batter, batters for a pitcher) -> "CON vL" etc.
_SPLIT_SOURCES = {
    "contact_ovr": "Cntct", "gap_ovr": "Gap", "power_ovr": "Pow", "eye_ovr": "Eye",
    "avoid_k_ovr": "Ks", "babip_ovr": "BABIP", "stuff_ovr": "Stf", "movement_ovr": "Mov",
    "control_ovr": "Ctrl", "hr_allowed_ovr": "HRA", "pbabip_ovr": "PBABIP",
}
RATINGS_COLUMN_MAP.update(
    {
        f"{src}_{side[1]}": split_header(field, side)
        for field, src in _SPLIT_SOURCES.items()
        for side in SPLIT_SIDES
    }
)

# --- value maps for the columns that are codes rather than words --------------
HAND_NAMES = {"R": "Right", "L": "Left", "S": "Switch", "B": "Switch"}

# `Acc` -> the words `modifiers/scouting_accuracy_modifier.py` keys on.
SCT_ACC_NAMES = {
    "VH": "Very High", "H": "High", "A": "Average", "L": "Low", "VL": "Very Low",
}

# `GBType` / `FBType` integer code -> the pull-tendency words in
# `modifiers/batter_hit_profile_modifier.py` (comparisons only, so a wrong guess
# nudges a modifier rather than crashing). Pull vs Spray ordering unconfirmed.
GB_TENDENCY_NAMES = {"0": "Normal", "1": "Pull", "2": "Spray", "3": "Ex. Pull"}
FB_TENDENCY_NAMES = {"0": "Normal", "1": "Spray", "2": "Pull"}

# Individual-pitch columns (current + potential headers). The ratings CSV uses
# ``0`` for "doesn't throw this pitch"; OOTP exports leave it blank / "-". Left as
# ``0`` a phantom pitch slips into `GamePlayer.get_pitches()` and blows up the
# pitch-count modifier maps, so these are blanked when 0.
PITCH_COLUMNS = (
    "FB", "SI", "CT", "CB", "SL", "CH", "SP", "FO", "CC", "SC", "KN", "KC",
    "FBP", "SIP", "CTP", "CBP", "SLP", "CHP", "SPP", "FOP", "CCP", "SCP", "KNP", "KCP",
)

# integer level code -> level name, from StatsPlus's documented `Level` table
# (wiki.statsplus.net/web-tools/statsplus-api, "Reference tables"):
#   1 ml · 2 aaa · 3 aa · 4 a · 5 short a · 6 rookie · 7 indy · 8 international
#   10 college · 11 high school
# OOTP has only one full-season "A" level (code 4 covers every A-ball league), so
# there is no "A+". Code 0 is "no team" - a released pro shows here as a free
# agent; the amateur pools are filtered out upstream (`_is_amateur`).
LEVEL_NAMES = {
    "0": "FA", "1": "MLB", "2": "AAA", "3": "AA", "4": "A", "5": "A-",
    "6": "R", "7": "Indy", "8": "INT", "10": "NCAA", "11": "HS",
}

# Level shown for a player StatsPlus flags as international-complex (negative
# league id) - they carry their parent MLB club's id at level 1, so their raw
# `Level` code would otherwise read "MLB".
INTL_COMPLEX_LEVEL = "INT"

# Display order for the `Lev` column, best (highest) level first. Values not
# listed sort last, alphabetically. Shared by the web layer for the by-org team
# picker and the level filter.
LEVEL_ORDER = ["MLB", "AAA", "AA", "A", "A-", "R", "Indy", "INT", "NCAA", "HS", "FA"]

# `G/F` bucketed from the numeric `GB` column: (exclusive-upper-bound, label),
# then `GF_DEFAULT` above the last bound. Must resolve to one of the keys in
# `pitcher_scorer.rp_groundball_type_modifier_map` for every player.
GF_BUCKETS = ((40, "EX FB"), (47, "FB"), (53, "NEU"), (60, "GB"))
GF_DEFAULT = "EX GB"
# The five labels a valid `G/F` cell holds - `pitcher_scorer` keys its modifier
# maps on exactly these.
GF_LABELS = frozenset(label for _, label in GF_BUCKETS) | {GF_DEFAULT}


def _int(value, default=None):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


# A never-signed international player at level 0 this age or younger is in the
# international amateur pool; older, he's a regular free agent (a foreign pro, a
# long-unsigned prospect). StatsPlus has no flag for the pool. Verified vs `yfmlb`
# 2026-11-20: every never-pro, non-draft player under 22 is an international
# amateur.
INTL_AMATEUR_MAX_AGE = 21

# A nation is "domestic" - covered by the Rule 4 draft rather than the
# international pool - when it supplies at least this share of the league's draft
# class. On `yfmlb` (2026-11-20) the US (93%), Puerto Rico (3.3%) and Canada
# (2.3%) clear it, then a sharp drop to Cuba at 0.27% (players at US schools).
DRAFT_NATION_MIN_SHARE = 0.01


def draft_nations(players) -> set:
    """Nation ids the league's amateur draft covers, read off its own draft class
    (`draft_eligible == 1`) since StatsPlus doesn't expose the draft rules."""
    counts: dict = {}
    for ply in players:
        if (ply.get("draft_eligible") or "").strip() != "1":
            continue
        nation = (ply.get("nation_id") or "").strip()
        if nation:
            counts[nation] = counts.get(nation, 0) + 1
    total = sum(counts.values())
    return {n for n, c in counts.items() if c >= DRAFT_NATION_MIN_SHARE * total}


def _is_amateur(ply: dict, level_code: str, domestic_nations=frozenset()) -> bool:
    """Whether a player is in an amateur pool - the upcoming Rule 4 draft class or
    the international amateur pool - rather than a real free agent.

    `draft_eligible == 1` is the draft class exactly, at any age. A domestic
    player (from one of `domestic_nations`) is otherwise a free agent - an
    undrafted college senior, a commissioner-created player. The international
    pool has no flag: like every unsigned player it sits at level 0 with no
    service time and no `last_team_id`, so it's told apart from foreign free
    agents by age. With no draft class to read nations from, everyone is treated
    as international.
    """
    if not ply or (level_code or "").strip() not in ("", "0"):
        return False
    if (ply.get("draft_eligible") or "").strip() == "1":
        return True
    if (ply.get("nation_id") or "").strip() in domestic_nations:
        return False
    never_pro = (
        _int(ply.get("pro_service_years"), 0) == 0
        and _int(ply.get("pro_service_days"), 0) == 0
    )
    no_last_team = (ply.get("last_team_id") or "").strip() in ("", "0")
    age = _int(ply.get("Age"))
    young = age is not None and age <= INTL_AMATEUR_MAX_AGE
    return never_pro and no_last_team and young


def _is_rule5_eligible(ply: dict, org_id: str) -> bool:
    """Whether an org's player is exposed in the upcoming Rule 5 draft. StatsPlus
    has no eligibility flag, so derive it from `/api/players/`:

    - `is_on_secondary` - on the 40-man roster, i.e. protected
    - `years_protected_from_rule_5` - OOTP's protection window, fixed at signing
      (5 if signed at 18 or younger, 4 if 19+; 0 for a few veterans). It does
      NOT count down.
    - `pro_service_years` - pro seasons served, counting the signing year but
      not the current season until the new-season rollover (a 2039 draftee
      shows 3 in Nov 2042). Hence the `+ 1` for the season in progress, which
      holds year-round: verified against `yfmlb` in Nov 2042, where a 2039
      college draftee (window 4, 3 years) is eligible and a 2039 HS draftee
      (window 5, 3 years) becomes eligible the following year.
    """
    if not ply or not org_id:
        return False
    if (ply.get("is_on_secondary") or "").strip() == "1":
        return False
    protected = _int(ply.get("years_protected_from_rule_5"))
    served = _int(ply.get("pro_service_years"))
    if protected is None or served is None:
        return False
    return served + 1 >= protected


def _is_intl_complex(rat: dict, ply: dict) -> bool:
    """StatsPlus flags an international-complex player with a NEGATIVE league id -
    `League` in the ratings CSV, `League ID` in the players CSV (documented at
    wiki.statsplus.net/web-tools/statsplus-api). These teenagers are carried on
    the parent MLB club's id at level 1, so without this check they'd be scored
    and grouped as big leaguers."""
    for value in ((rat or {}).get("League"), (ply or {}).get("League ID")):
        n = _int(value)
        if n is not None and n < 0:
            return True
    return False


def gf_from_gb(gb) -> str:
    """Bucket the numeric ratings `GB` column into a pitcher GB/FB profile."""
    n = _int(gb)
    if n is None:
        return "NEU"
    for upper, label in GF_BUCKETS:
        if n < upper:
            return label
    return GF_DEFAULT


def coerce_gf(value) -> str:
    """Return a valid `G/F` label. A snapshot written by an older build (before
    the numeric `GB` column was bucketed here) stored the raw rating in `G/F`;
    re-bucket anything that isn't already one of `GF_LABELS` so a stale data file
    doesn't `KeyError` the pitcher scorer."""
    text = (str(value).strip() if value is not None else "")
    if text in GF_LABELS:
        return text
    return gf_from_gb(text)


# ------------------------------------------------------------------- the context
# `league_snapshots` columns surfaced by `load_meta` (the old meta.json keys)
_META_COLUMNS = (
    "league_id", "version", "fetched_at", "last_checked_at", "player_count",
    "total_row_count", "league_date",
)


@dataclass
class LeagueSnapshotContext:
    """One league's stored snapshot: its `league_snapshots` row and raw rows
    (`raw_store`), plus the archives and solved pages under ``$DATA_DIR/league_snapshots/<league_id>/``. Deliberately has none of
    the draft-class-only concepts (custom order, drafted players, upload file)."""

    league_id: str

    @property
    def base_dir(self) -> Path:
        return default_base_dir()

    @property
    def snapshot_dir(self) -> Path:
        return self.base_dir / "league_snapshots" / self.league_id

    @property
    def archive_dir(self) -> Path:
        return self.snapshot_dir / "archive"

    def season_snapshot_file(self, season: int) -> Path:
        return self.archive_dir / f"{season}.csv.gz"

    def has_season_snapshot(self, season: int) -> bool:
        return self.season_snapshot_file(season).exists()

    @property
    def farm_dir(self) -> Path:
        return self.snapshot_dir / "farm"

    def farm_snapshot_file(self, slot: str) -> Path:
        return self.farm_dir / f"{slot}.csv.gz"

    def farm_snapshots(self) -> dict:
        """{slot: (its file, the in-game date it was taken)}, oldest first. A
        season archive stands in for its slot when that has no file of its own:
        the seasons from before the farm snapshots."""
        found = {}
        for folder in (self.archive_dir, self.farm_dir):
            for path in folder.glob("*.csv.gz"):
                try:
                    note = path.with_name(path.name.replace(".csv.gz", ".json"))
                    date = json.loads(note.read_text())["league_date"]
                except (OSError, ValueError, KeyError):
                    continue
                slot = farm_slot(date)
                if slot:
                    found[slot] = (path, date)
        return dict(sorted(found.items()))

    def ensure_dirs(self) -> None:
        self.snapshot_dir.mkdir(parents=True, exist_ok=True)

    def exists(self) -> bool:
        return raw_store.has_snapshot(self.league_id)

    def load_meta(self) -> dict:
        row = db.query_one(
            f"SELECT {', '.join(_META_COLUMNS)} FROM league_snapshots WHERE league_id = ?",
            (self.league_id,),
        )
        return dict(row) if row else {}


# --------------------------------------------------------------- join + rename
def _rows(csv_text: str):
    return csv.DictReader(io.StringIO(csv_text))


def _map_row(rat: dict, ply: dict, teams: dict, domestic_nations=frozenset()) -> dict:
    row = {name: "" for name in SNAPSHOT_FIELDNAMES}

    for src, dst in RATINGS_COLUMN_MAP.items():
        value = rat.get(src)
        if value is not None:
            row[dst] = value

    row["B"] = HAND_NAMES.get((rat.get("Bats") or "").strip(), rat.get("Bats") or "")
    row["T"] = HAND_NAMES.get((rat.get("Throws") or "").strip(), rat.get("Throws") or "")
    row["SctAcc"] = SCT_ACC_NAMES.get(
        (rat.get("Acc") or "").strip(), rat.get("Acc") or ""
    )

    row["GBT"] = GB_TENDENCY_NAMES.get((rat.get("GBType") or "").strip(), "Normal")
    row["FBT"] = FB_TENDENCY_NAMES.get((rat.get("FBType") or "").strip(), "Normal")
    row["BBT"] = "Normal"  # no API source; model default
    row["G/F"] = gf_from_gb(rat.get("GB"))

    intl_complex = _is_intl_complex(rat, ply)
    level_code = ((ply.get("Level") if ply else "") or rat.get("LgLvl") or "").strip()
    row["Lev"] = (
        INTL_COMPLEX_LEVEL if intl_complex else LEVEL_NAMES.get(level_code, "")
    )

    # In-game league id of the player's team. StatsPlus negates it for the
    # international complex (see `_is_intl_complex`); store the magnitude so those
    # teenagers count toward their parent club's real league. Blank for a free
    # agent / unaffiliated player.
    league_code = _int(
        (rat.get("League") or (ply.get("League ID") if ply else "") or "").strip()
    )
    row["snap_league_id"] = str(abs(league_code)) if league_code else ""

    org_id = (
        (rat.get("Org") or "").strip()
        or (ply.get("Organization ID") if ply else "")
        or (ply.get("Parent Team ID") if ply else "")
        or (ply.get("Team ID") if ply else "")
    ).strip()
    # OOTP lists the 16 international sides (Japan, Cuba, China, ...) as top-level
    # "teams". A player whose org is one of those is in the international pool, not
    # a member of that club - treat them as unaffiliated so they don't show up as
    # a bogus org in the by-org view.
    if _is_national_team(org_id, teams):
        org_id = ""
    row["ORG"] = _resolve_org_name(org_id, teams)

    for col in PITCH_COLUMNS:
        if _int(row.get(col), 0) == 0:
            row[col] = ""

    row["ID"] = (rat.get("ID") or "").strip()
    row["Name"] = rat.get("Name") or ""

    team_id = (
        (rat.get("Team") or "").strip() or (ply.get("Team ID") if ply else "") or ""
    ).strip()
    # Keep the org but drop the roster team for a player who isn't actually on a
    # real affiliate: either StatsPlus flags him as international-complex (carried
    # on the parent MLB id at level 1), or his "team" is a top-level club (an MLB
    # parent, an independent league, a national team) while he plays below the
    # majors - the org-pool / complex slot. Otherwise he'd show up on the
    # big-league club in the by-team view.
    if team_id and (
        intl_complex
        or (level_code != "1" and _is_top_level_team(team_id, teams))
    ):
        team_id = ""
    row["snap_team_id"] = team_id
    row["snap_org_id"] = org_id
    # `/api/players/` reports MLB service as a floored whole-year count and
    # the career total of days; the potential ranking only wants players under a year, i.e.
    # `mlb_service_years == 0`. Missing players row (unjoined id) -> treat as 0.
    row["mlb_service_years"] = (
        (ply.get("mlb_service_years") if ply else "") or ""
    ).strip()
    row["mlb_service_days"] = ((ply.get("mlb_service_days") if ply else "") or "").strip()
    row["is_amateur"] = "1" if _is_amateur(ply, level_code, domestic_nations) else ""
    row["rule_5_eligible"] = (
        "1" if not row["is_amateur"] and _is_rule5_eligible(ply, org_id) else ""
    )
    row.update(_roster_status(ply))
    return row


def _roster_status(ply: dict) -> dict:
    """The roster optimizer's status columns from a `/api/players/` row (all
    blank without one, so an old-style row reads as "unknown")."""
    if not ply:
        return {"is_active": "", "on_40_man": "", "pitcher_role": "", "injury_days": "", "on_il": ""}
    flag = lambda key: (ply.get(key) or "").strip() == "1"
    injured = flag("injury_is_injured")
    return {
        "is_active": (ply.get("is_active") or "").strip(),
        "on_40_man": "1" if flag("is_on_secondary") else "",
        "pitcher_role": PITCHER_ROLES.get((ply.get("Role") or "").strip(), ""),
        "injury_days": str(max(0, _int(ply.get("injury_left"), 0))) if injured else "0",
        "on_il": "1" if flag("is_on_dl") or flag("is_on_dl60") else "",
    }


# days in an OOTP year of MLB service
SERVICE_YEAR = 172


def service_time(years, days) -> "str | None":
    """MLB service as "4.140" (years.days) from the snapshot's whole years and
    career total of days. Just the years where the days don't fit them: an
    overseas league's season is shorter than 172 days. None when unknown (a
    snapshot from before the days were stored)."""
    years, days = _int(years), _int(days)
    if years is None or days is None:
        return None
    left = days - years * SERVICE_YEAR
    return f"{years}.{left:03d}" if 0 <= left < SERVICE_YEAR else str(years)


_MAX_CONTRACT_YEARS = 15     # salary0 .. salary14
_OPTION_KINDS = ("team", "player", "vesting")


def contract_terms(row: dict) -> "dict | None":
    """What's left of the contract in a `/api/contract/` (or
    `/contractextension/`) row, from its current season on: the GraphQL
    `Contract`'s fields but `extension`. None for a blank row, which most are.

    `season_year` is its first season and `current_year` counts the seasons
    already gone; option years are the last of its `years`. A minor-league
    deal (`is_major` 0) carries no terms worth showing."""
    years = min(_int(row.get("years"), 0), _MAX_CONTRACT_YEARS)
    gone = _int(row.get("current_year"), 0)
    if years <= gone:
        return None
    major = (row.get("is_major") or "").strip() == "1"
    first = _int(row.get("season_year"), 0)
    if not major:
        return {"minor": True, "no_trade": False, "options": []}
    season = lambda year: first + year if first else None
    pay = [_int(row.get(f"salary{i}"), 0) for i in range(gone, years)]
    options = []
    for prefix, year in (("next_last_year", years - 2), ("last_year", years - 1)):
        if year < gone:
            continue
        for kind in _OPTION_KINDS:
            if (row.get(f"{prefix}_{kind}_option") or "").strip() == "1":
                options.append({"season": season(year), "kind": kind.upper(),
                                "buyout": _int(row.get(f"{prefix}_option_buyout"), 0) or None})
    return {
        "minor": False, "start": season(gone), "through": season(years - 1),
        "salary": pay[0], "years": len(pay), "total": sum(pay),
        "no_trade": (row.get("no_trade") or "").strip() == "1", "options": options,
    }


def contracts_by_id(contracts_csv: str, extensions_csv: str = "") -> dict:
    """{player id: his `contract_terms`, with a signed extension under
    `extension`}, for the players who have either."""
    out = {}
    for r in _rows(contracts_csv or ""):
        terms = contract_terms(r)
        if terms:
            out[(r.get("player_id") or "").strip()] = terms
    for r in _rows(extensions_csv or ""):
        terms = contract_terms(r)
        now = out.get((r.get("player_id") or "").strip())
        # old rows linger: an extension starts after the deal it extends
        if (terms and now and not terms["minor"] and terms["start"]
                and terms["start"] > (now.get("through") or now.get("start") or 0)):
            now["extension"] = terms
    return out


def _is_top_level_team(team_id: str, teams: dict) -> bool:
    team = teams.get((team_id or "").strip())
    return bool(team) and (team.get("Parent Team ID") or "").strip() in ("", "0")


def _is_national_team(team_id: str, teams: dict) -> bool:
    """The international sides (Japan, Cuba, ...) are the top-level teams with no
    nickname - real clubs (incl. the indy-league ones) always carry a nickname."""
    team = teams.get((team_id or "").strip())
    return (
        _is_top_level_team(team_id, teams)
        and bool(team)
        and not (team.get("Nickname") or "").strip()
    )


def _resolve_org_name(team_id: str, teams: dict) -> str:
    """Walk `Parent Team ID` up to the top-level (MLB / independent) club and
    return its name. StatsPlus's ratings `Org` is already the parent, but the
    `players` fallbacks (`Team ID`) can point at an affiliate."""
    seen = set()
    tid = (team_id or "").strip()
    while tid and tid != "0" and tid in teams and tid not in seen:
        seen.add(tid)
        team = teams[tid]
        parent = (team.get("Parent Team ID") or "").strip()
        if not parent or parent == "0":
            return team.get("Name") or ""
        tid = parent
    return teams.get(tid, {}).get("Name", "") if tid in teams else ""


def join_rows(
    ratings_csv: str, players_csv: str, teams_csv: str,
    contracts_csv: str = "", extensions_csv: str = "",
) -> list[dict]:
    """Left-join the ratings rows (the base population) onto players + teams
    (+ contracts) and rename every column to its OOTP scouting-export header."""
    teams = {r["ID"]: r for r in _rows(teams_csv) if r.get("ID")}
    ratings = [r for r in _rows(ratings_csv) if (r.get("ID") or "").strip()]
    rated_ids = {r["ID"].strip() for r in ratings}
    # `/api/players/` carries every player the league has ever had - ~78k rows on
    # `yfmlb` in Nov 2042, 82% of them retired - while the ratings export is the
    # ~14k live pool. Keep only the rows that join: holding the rest as dicts
    # cost ~250 MB and OOM-killed the 1 GB Fly machine mid-refresh.
    players = {
        pid: r for r in _rows(players_csv)
        if (pid := (r.get("ID") or "").strip()) in rated_ids
    }
    domestic = draft_nations(players.values())
    contracts = contracts_by_id(contracts_csv, extensions_csv)
    out = []
    for rat in ratings:
        pid = rat["ID"].strip()
        row = _map_row(rat, players.get(pid, {}), teams, domestic)
        if pid in contracts:
            row["contract"] = json.dumps(contracts[pid], separators=(",", ":"))
        out.append(row)
    return out


# A stored snapshot older than this has its freshness re-checked against the
# league's in-game date (GET /api/date/) the next time the league page loads.
STALE_AFTER = timedelta(days=1)


# ------------------------------------------------------------ snapshot summary
# The league pickers (orgs, teams, levels, in-game leagues) only need a few
# columns of the snapshot, but a pass over every row costs ~0.3s and the league
# view asked for several per load. One pass is boiled down to the snapshot row's
# `summary` column, keyed by the snapshot's version, and held in memory on top -
# the row is what survives a Fly machine stopping and starting.

_SUMMARY_FORMAT = 1
_summary_cache: dict = {}
_summary_lock = threading.Lock()


def _summary_key(ctx) -> str:
    # fetched_at too: a deleted league's id can come back, at version 1 again
    meta = ctx.load_meta()
    return f"{_SUMMARY_FORMAT}:{meta.get('version')}:{meta.get('fetched_at')}"


def _build_summary(rows) -> dict:
    orgs, teams, levels = set(), set(), set()
    team_levels: dict = {}
    org_leagues: dict = {}
    game_leagues: dict = {}
    for r in rows:
        oid = (r.get("snap_org_id") or "").strip()
        tid = (r.get("snap_team_id") or "").strip()
        lid = (r.get("snap_league_id") or "").strip()
        lev = (r.get("Lev") or "").strip()
        if oid:
            orgs.add(oid)
        if tid:
            teams.add(tid)
            if lev:
                counts = team_levels.setdefault(tid, {})
                counts[lev] = counts.get(lev, 0) + 1
        if oid and lid:
            org_leagues.setdefault(oid, set()).add(lid)
        if r.get("is_amateur") == "1":
            continue
        if lev:
            levels.add(lev)
        if lid:
            bucket = game_leagues.setdefault(lid, {"players": 0, "orgs": {}})
            bucket["players"] += 1
            if oid:
                bucket["orgs"].setdefault(oid, (r.get("ORG") or "").strip() or oid)
    return {
        "org_ids": sorted(orgs),
        "team_ids": sorted(teams),
        # the most common level among each roster team's players (first seen
        # wins a tie, as Counter.most_common did)
        "team_levels": {t: max(c, key=c.get) for t, c in team_levels.items()},
        "org_leagues": {o: sorted(ls) for o, ls in org_leagues.items()},
        "levels": sorted(levels),
        "game_leagues": game_leagues,
    }


def snapshot_summary(ctx) -> dict:
    """The picker-facing digest of the snapshot (see above); empty before the
    league's first one."""
    if not ctx.exists():
        return {}
    key = _summary_key(ctx)
    cached = _summary_cache.get(ctx.league_id)
    if cached and cached[0] == key:
        return cached[1]
    with _summary_lock:
        cached = _summary_cache.get(ctx.league_id)
        if cached and cached[0] == key:
            return cached[1]
        summary = None
        row = db.query_one(
            "SELECT summary_key, summary FROM league_snapshots WHERE league_id = ?",
            (ctx.league_id,),
        )
        if row and row["summary_key"] == key and row["summary"]:
            try:
                summary = json.loads(row["summary"])
            except ValueError:
                pass
        if summary is None:
            summary = _build_summary(raw_store.snapshot_rows(ctx.league_id))
            if _summary_key(ctx) != key:   # a refresh landed while it was read
                return summary
            db.execute(
                "UPDATE league_snapshots SET summary_key = ?, summary = ? WHERE league_id = ?",
                (key, json.dumps(summary), ctx.league_id),
            )
        _summary_cache[ctx.league_id] = (key, summary)
        return summary


def build_snapshot(
    ctx: LeagueSnapshotContext,
    ratings_csv: str,
    players_csv: str,
    teams_csv: str,
    *,
    contracts_csv: str = "",
    extensions_csv: str = "",
    league_date: str = None,
) -> LeagueSnapshotContext:
    """Pure transform + write: join the CSV blobs and store the players, the
    teams and the snapshot row (bumping its `version`) in one transaction, so a
    failure leaves the last snapshot whole.
    `league_date` is the in-game date the data was pulled at, kept so a later
    load can tell the sim has advanced."""
    rows = join_rows(ratings_csv, players_csv, teams_csv, contracts_csv, extensions_csv)
    ctx.ensure_dirs()
    now = datetime.now(timezone.utc).isoformat()
    # `player_count` is the number the league page shows and is the count the
    # rankings actually work from: the amateur pools (draft class + international
    # / undrafted amateur FAs) are excluded from every ranking, so they don't
    # count as players here either. `total_row_count` keeps the raw snapshot size.
    ranked_pool = sum(1 for r in rows if r.get("is_amateur") != "1")
    players = raw_store.cells(rows, SNAPSHOT_FIELDNAMES)
    teams = raw_store.parse_csv(teams_csv)
    summary = json.dumps(_build_summary(rows))
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO league_snapshots (league_id, fetched_at, last_checked_at, "
            "player_count, total_row_count, league_date) VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(league_id) DO UPDATE SET version = version + 1, "
            "fetched_at = excluded.fetched_at, last_checked_at = excluded.last_checked_at, "
            "player_count = excluded.player_count, total_row_count = excluded.total_row_count, "
            "league_date = excluded.league_date",
            (ctx.league_id, now, now, ranked_pool, len(rows), league_date),
        )
        raw_store.save_snapshot(ctx.league_id, SNAPSHOT_FIELDNAMES, players, *teams)
        conn.execute("UPDATE league_snapshots SET summary_key = ?, summary = ? WHERE league_id = ?",
                     (_summary_key(ctx), summary, ctx.league_id))
    archive_season_snapshot(ctx, league_date)
    archive_farm_snapshot(ctx, league_date)
    log_injuries(ctx, rows, league_date)
    return ctx


# One stored ratings snapshot per league per season, taken on or after this
# in-game date (about opening day). StatsPlus only serves current ratings, so
# these are the ratings history the ranking models are fit on - each season's
# ratings paired with that season's stats, and how prospects develop.
SEASON_SNAPSHOT_FROM = "04-08"


def season_snapshot_due(league_date: str):
    """The season whose snapshot `league_date` is past the start date for, or
    None before it (or for a missing / malformed date)."""
    if not league_date or len(league_date) < 10:
        return None
    season, month_day = league_date[:4], league_date[5:10]
    if not season.isdigit() or month_day < SEASON_SNAPSHOT_FROM:
        return None
    return int(season)


def archive_season_snapshot(ctx: LeagueSnapshotContext, league_date: str = None) -> bool:
    """Keep the stored snapshot as its season's snapshot if it was taken on or
    after the start date and the season has none yet - the first one wins.
    Writes `archive/<season>.csv.gz` plus `<season>.json` with the in-game date
    it was taken. Returns whether it archived."""
    season = season_snapshot_due(league_date)
    if season is None or ctx.has_season_snapshot(season) or not ctx.exists():
        return False
    _archive(ctx, ctx.season_snapshot_file(season), league_date)
    return True


def _archive(ctx: LeagueSnapshotContext, target: Path, league_date: str) -> None:
    """Write the stored players to `target` (a .csv.gz), with a .json beside it
    holding the in-game date they were taken."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    with gzip.open(tmp, "wt", newline="", encoding="utf-8") as f:
        raw_store.write_players_csv(ctx.league_id, f)
    tmp.replace(target)
    target.with_name(target.name.replace(".csv.gz", ".json")).write_text(
        json.dumps({"league_date": league_date, "archived_at": datetime.now(timezone.utc).isoformat()})
    )


# The farm systems' history (web/farm_history.py) reads two snapshots a season,
# each the first taken on or after its in-game date: about opening day, and
# after the draft and the trade deadline.
FARM_SNAPSHOT_DATES = ("04-01", "08-01")


def farm_slot(league_date: str):
    """The farm snapshot `league_date` counts for, as the date it's due
    ("2042-08-01"), or None before the season's first (or for a bad date)."""
    if not league_date or len(league_date) < 10 or not league_date[:4].isdigit():
        return None
    due = [d for d in FARM_SNAPSHOT_DATES if d <= league_date[5:10]]
    return f"{league_date[:4]}-{due[-1]}" if due else None


def archive_farm_snapshot(ctx: LeagueSnapshotContext, league_date: str = None) -> bool:
    """Keep the stored snapshot as its slot's farm snapshot if the slot has
    none yet - the first one wins. Returns whether it archived."""
    slot = farm_slot(league_date)
    if slot is None or slot in ctx.farm_snapshots() or not ctx.exists():
        return False
    _archive(ctx, ctx.farm_snapshot_file(slot), league_date)
    return True


def log_injuries(ctx: LeagueSnapshotContext, rows, league_date: str = None) -> None:
    """Log the day's injuries for the season sim's injury fit
    (season/injuries.py: StatsPlus keeps no injury history, so this log is
    it). Never fails a refresh."""
    if not league_date:
        return
    try:
        from season import injuries

        injuries.write_log(ctx.league_id, league_date, rows, ctx.base_dir)
    except Exception as exc:  # noqa: BLE001 - a log, not the snapshot
        print(f"[injury log {ctx.league_id}] {exc}", flush=True)


def touch_checked(ctx: LeagueSnapshotContext, league_date: str = None) -> None:
    """Record that the snapshot was verified current (its `league_date` still
    matches the sim) so the freshness check stays quiet for another day."""
    db.execute(
        "UPDATE league_snapshots SET last_checked_at = ?, "
        "league_date = COALESCE(?, league_date) WHERE league_id = ?",
        (datetime.now(timezone.utc).isoformat(), league_date or None, ctx.league_id),
    )


def snapshot_age(ctx: LeagueSnapshotContext):
    """`timedelta` since the snapshot was last fetched or checked, or None if
    there is no snapshot / no usable timestamp."""
    meta = ctx.load_meta()
    stamp = meta.get("last_checked_at") or meta.get("fetched_at")
    if not stamp:
        return None
    try:
        when = datetime.fromisoformat(stamp)
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - when


def fetch_and_build(
    league: dict, *, auth=None, on_phase=None
) -> LeagueSnapshotContext:
    """Fetch the endpoints for `league` (a `web/leagues.py` dict) and build
    the stored snapshot. `auth` (request headers, see statsplus_api) defaults to
    the league's own StatsPlus auth.

    `on_phase`, if given, is called with a short status string as each endpoint
    is pulled - the league refresh streams these to the page."""
    if not league or not league.get("league_url"):
        raise ValueError("League has no StatsPlus URL configured.")
    if auth is None:
        from web.leagues import statsplus_auth

        auth = statsplus_auth(league)

    def _phase(msg):
        if on_phase:
            on_phase(msg)

    league_url = league["league_url"]
    league_date = None
    try:
        league_date = fetch_league_date(league_url, auth)
    except StatsPlusError:
        pass  # non-fatal: the snapshot is still valid, just can't stamp the date
    _phase("Reading ratings from StatsPlus…")
    ratings_csv = fetch_ratings(league_url, auth)
    _phase("Reading players from StatsPlus…")
    players_csv = fetch_players(league_url, auth)
    _phase("Reading team rosters from StatsPlus…")
    teams_csv = fetch_teams(league_url, auth)
    _phase("Reading contracts from StatsPlus…")
    contracts_csv = extensions_csv = ""
    try:
        contracts_csv = fetch_contracts(league_url, auth)
        extensions_csv = fetch_contract_extensions(league_url, auth)
    except StatsPlusError as exc:  # only the card reads them
        print(f"[contracts {league['id']}] {exc}", flush=True)
    _phase("Building the snapshot…")

    ctx = LeagueSnapshotContext(league["id"])
    return build_snapshot(ctx, ratings_csv, players_csv, teams_csv, contracts_csv=contracts_csv,
                          extensions_csv=extensions_csv, league_date=league_date)


# ------------------------------------------------------------------- ranking
#
# `ranked_rows(ctx, method)` scores the stored snapshot with one of the two
# league-view rankers and returns result rows (see `results_store`), so
# `web/service._player_payload` consumes a snapshot row exactly like a
# draft-class row (the `drafted*` / custom-order bits just come back empty).
#
# A full-league export is ~15k players and scoring it takes tens of seconds, so
# the run is stored (`results_store`, scope "league") and reused for as long as
# it was scored from the current snapshot `version`. The league refresh scores
# both methods up front; a request only ever re-scores if that failed.


def snapshot_version(ctx: LeagueSnapshotContext) -> int:
    return ctx.load_meta().get("version") or 0


def ranked_method_is_fresh(ctx: LeagueSnapshotContext, method: str) -> bool:
    """Whether the stored `method` ranking under the current engine was scored
    from the current snapshot by the model scoring now - i.e. it is ready to
    serve without a re-score. Drives the "model hasn't run yet" hint on the
    league page."""
    info = results_store.run_info(results_store.LEAGUE, ctx.league_id, method)
    return ctx.exists() and results_store.is_current(info, snapshot_version(ctx))


def ranked_players(rows, method: str):
    """The GamePlayers `method` ranks, of a snapshot's `rows`, lazily."""
    # The potential ranking is about players who haven't established themselves in
    # the majors yet, so it only scores players with under a year of MLB service
    # time (an OOTP service year is 172 days; `mlb_service_years` is already the
    # floored whole-year count, so "< 1 year" is exactly 0 / blank). The `overall`
    # ranking - and the draft-class pipeline, which carries no service-time
    # column - are unaffected.
    rookies_only = method == "potential"

    # Stream GamePlayers so the batched ranker never holds the whole
    # ~15k-player pool in memory at once.
    for row in rows:
        # Amateur pools (draft class + international / undrafted amateur
        # FAs) are not real rostered players - drop them from every
        # ranking, not just the potential one.
        if row.get("is_amateur") == "1":
            continue
        if rookies_only and _int(row.get("mlb_service_years"), 0) >= 1:
            continue
        # Heal a legacy snapshot that stored the raw `GB` rating here.
        row["G/F"] = coerce_gf(row.get("G/F"))
        yield GamePlayer(row)


def _score(ctx: LeagueSnapshotContext, ranker, method: str, progress=None) -> list[dict]:
    players = ranked_players(raw_store.snapshot_rows(ctx.league_id), method)
    scored = ranker.rank(players, batch_size=DEFAULT_BATCH_SIZE, progress=progress)
    return [results_store.result_from_scored(s) for s in scored]


def ranked_rows(
    ctx: LeagueSnapshotContext, ranking_method: str, progress=None
) -> list[dict]:
    """Snapshot rows scored + ordered by `ranking_method` ("overall" or
    "potential") under the current engine, best-first - the stored run when it
    is current, otherwise a fresh score that replaces it.

    `progress`, if given, is forwarded to the ranker and called with the running
    count of players scored - but only when it actually re-scores."""
    from scoring.model_cache import HEAVY_SCORING_LOCK

    if ranking_method not in LEAGUE_RANKING_METHODS:
        raise ValueError(
            f"League view supports {LEAGUE_RANKING_METHODS}, not {ranking_method!r}."
        )
    if not ctx.exists():
        raise FileNotFoundError(
            f"No league snapshot for {ctx.league_id!r}; refresh it first."
        )
    if not ranked_method_is_fresh(ctx, ranking_method):
        with HEAVY_SCORING_LOCK:
            # re-check: a concurrent caller may have scored it while we waited
            if not ranked_method_is_fresh(ctx, ranking_method):
                version = snapshot_version(ctx)
                ranker = ranking_engine.get_ranker(ranking_method, league=ctx.league_id)
                results_store.save_run(
                    results_store.LEAGUE, ctx.league_id, ranking_method, version,
                    _score(ctx, ranker, ranking_method, progress),
                    manifest=ranker.manifest(version) if hasattr(ranker, "manifest") else None,
                )
    return results_store.load_results(results_store.LEAGUE, ctx.league_id, ranking_method)
