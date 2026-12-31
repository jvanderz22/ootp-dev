"""Operations the GraphQL resolvers call. Keeps resolver functions thin and
keeps all storage / pipeline access in one place."""
import asyncio
import dataclasses
import json
import os
import queue
import re
import shutil
import tempfile
import threading
from collections import Counter, OrderedDict
from datetime import datetime, timedelta, timezone

import anyio

import db
import league_snapshot
import pipeline
import ranking_engine
import raw_store
import results_store
from context import DraftClassContext, default_base_dir
from web import class_index, leagues, org_rankings, trade_lists
from custom_ranking import clear_order, has_custom_order, load_order, resolve_order, save_order
from drafted_players import get_drafted_player_ids, save_picks
from models.game_players import GamePlayer, GamePlayers
from models.player_type import classify
from load_draft_class import (
    DatasetFormatError,
    VALID_RANKING_METHODS,
    create_dataset_from_upload,
)
from ranking_csv import build_upload_rows
from ranking.value import draft_score
from scoring.splits import score_splits
from statsplus_api import (
    StatsPlusAuthError,
    StatsPlusError,
    fetch_draft_picks,
    fetch_league_date,
    fetch_trade_block,
    normalize_league_url,
    refresh_token,
    statsplus_player_url,
)

_pipeline_lock = asyncio.Lock()

_BATTING_SIDE = (
    "position_player_score", "batting_score_component",
    "fielding_score_component", "running_score_component",
)
_PITCHING_SIDE = (
    "pitcher_score", "starter_component", "reliever_component", "sp_era", "rp_era", "ip",
    "sp_era_vl", "sp_era_vr", "rp_era_vl", "rp_era_vr",
)
_FLOAT_FIELDS = (
    "model_score", "position_player_score", "fielding_score_component",
    "batting_score_component", "pitcher_score", "starter_component",
    "reliever_component", "running_score_component", "raw_overall_score",
    "pre_demand_score", "wrc_plus", "era", "sp_era", "rp_era", "ip", "replacement",
    "ceiling_war", "full_time_war", "war_low", "war_high", "p_regular", "p_outgrows",
    "wrc_vl", "wrc_vr", "sp_era_vl", "sp_era_vr", "rp_era_vl", "rp_era_vr",
)


class NotFound(Exception):
    pass


class InvalidInput(Exception):
    pass


# --------------------------------------------------------------------- helpers
def _ctx(name: str) -> DraftClassContext:
    ctx = DraftClassContext(name)
    if not ctx.exists():
        raise NotFound(f"Draft class {name!r} not found.")
    return ctx


def _engines_first():
    """Every engine, the current one first."""
    current = ranking_engine.current()
    return [current] + [e for e in ranking_engine.ENGINES if e != current]


def _dataset_ids(ctx) -> set:
    return raw_store.class_ids(ctx.name)


def _dataset_count(ctx) -> int:
    return raw_store.class_count(ctx.name)


def _read_ranked_rows(ctx):
    """The class's current ranking (model order) under the request's engine, or
    None if it isn't scored."""
    return pipeline.class_results(ctx)


def _to_number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _to_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _game_players_by_id(ctx):
    """The raw scouting grid for this class, keyed by OOTP id, for the detail view."""
    return GamePlayers(list(raw_store.class_rows(ctx.name))).game_players_by_id


def _pitch_ratings(gp):
    out = []
    for field in gp.pitch_fields:
        potential = getattr(gp, field)
        if potential is None:
            continue
        out.append(
            {
                "name": field.capitalize(),
                "potential": potential,
                "current": getattr(gp, f"{field}_ovr"),
            }
        )
    out.sort(key=lambda p: p["potential"], reverse=True)
    return out


def _ratings_payload(gp):
    """The scouting attributes the CLI printers show, grouped by hitter / pitcher."""
    if gp is None:
        return None
    return {
        "batHand": gp.bat_hand or None,
        "throwHand": gp.throw_hand or None,
        "injuryProne": gp.injury_prone or None,
        "workEthic": gp.work_ethic or None,
        "intelligence": gp.intelligence or None,
        "leadership": gp.leadership or None,
        "loyalty": gp.loyalty or None,
        "greed": gp.greed or None,
        "adaptability": gp.adaptibility or None,
        "scoutingAccuracy": gp.scouting_accuracy or None,
        "batting": {
            "contact": gp.contact,
            "gap": gp.gap,
            "power": gp.power,
            "eye": gp.eye,
            "avoidK": gp.avoid_k,
            "contactCur": gp.contact_ovr,
            "gapCur": gp.gap_ovr,
            "powerCur": gp.power_ovr,
            "eyeCur": gp.eye_ovr,
            "avoidKCur": gp.avoid_k_ovr,
            # Contact's parts (Contact ~ BABIP + Avoid K); None in old exports
            "babip": gp.babip,
            "babipCur": gp.babip_ovr,
            "speed": gp.speed,
            "steal": gp.steal,
            "running": gp.running_ability,
        },
        "fielding": {
            "ifRange": gp.if_range,
            "ifArm": gp.if_arm,
            "ifError": gp.if_error,
            "turnDp": gp.turn_dp,
            "ofRange": gp.of_range,
            "ofArm": gp.of_arm,
            "ofError": gp.of_error,
            "cFraming": gp.c_framing,
            "cBlocking": gp.c_blocking,
            "cArm": gp.c_arm,
        },
        "pitching": {
            "stuff": gp.stuff,
            "movement": gp.movement,
            "control": gp.control,
            "stuffCur": gp.stuff_ovr,
            "movementCur": gp.movement_ovr,
            "controlCur": gp.control_ovr,
            # Movement's parts (Movement ~ HRA + PBABIP); None in old exports
            "hra": gp.hr_allowed,
            "hraCur": gp.hr_allowed_ovr,
            "pbabip": gp.pbabip,
            "pbabipCur": gp.pbabip_ovr,
            "stamina": gp.stamina,
            "velocity": gp.velocity or None,
            "groundballType": gp.groundball_type or None,
            "armSlot": gp.arm_slot or None,
            "pitches": _pitch_ratings(gp),
        },
    }


def _source(class_name, league_id, method) -> dict:
    """Which stored ranking a row came from, engine included (GraphQL
    `RankingSource`)."""
    return {
        "class_name": class_name,
        "league_id": league_id,
        "method": method,
        "engine": ranking_engine.current(),
    }


def _player_payload(rank, row, drafted_info, game_player=None, source=None):
    info = (drafted_info or {}).get(row["id"])
    payload = {
        "rank": rank,
        "id": row["id"],
        "name": row["name"],
        "position": row["position"],
        "age": _to_int(row.get("age")),
        "bat_hand": (getattr(game_player, "bat_hand", None) or None) if game_player else None,
        "throw_hand": (getattr(game_player, "throw_hand", None) or None) if game_player else None,
        "in_game_overall": _to_int(row.get("in_game_overall")),
        "in_game_potential": _to_int(row.get("in_game_potential")),
        "demand": row.get("demand") or None,
        "drafted": info is not None,
        "drafted_team": (info.get("team") or None) if info else None,
        "drafted_pick": _to_int(info.get("overall_selection")) if info else None,
        "drafted_round": _to_int(info.get("round")) if info else None,
        "drafted_round_pick": _to_int(info.get("round_selection")) if info else None,
        "ratings": _ratings_payload(game_player),
        # which stored ranking this row came from - the client passes it back
        # to `playerBreakdown` for the detail view
        "source": source,
        # the model's best-fit fielding position; nulled for pitchers below
        "best_position": row.get("best_position") or None,
        # populated only for live-league snapshot rows (see _league_built_rows)
        "org": None,
        "team": None,
        "level": None,
        "stats_plus_url": None,
        "service_time": None,
        "injury_days": None,
        "on_il": None,
        "contract": None,
    }
    for field in _FLOAT_FIELDS:
        payload[field] = _to_number(row.get(field))
    payload["pre_demand_rank"] = _to_int(row.get("pre_demand_rank"))
    payload["type"] = row.get("player_type") or classify(
        payload["position_player_score"], payload["pitcher_score"]
    )
    # only the side(s) his type is judged on: a hitter's pitching score (and
    # a pitcher's batting one) is the model valuing a role he'll never play
    # v2 hitters: his fielding value at each position (runs, with the
    # position's adjustment), as the card's position table shows it
    payload["position_values"] = [
        {"position": pos, "value": value}
        for pos in results_store.FIELDING_POSITIONS
        if (value := _to_number(row.get(f"position_value_{pos}"))) is not None
    ]
    if payload["type"] == "Pitcher":
        for field in ("best_position", "wrc_plus", "wrc_vl", "wrc_vr", *_BATTING_SIDE):
            payload[field] = None
        payload["position_values"] = []
    if payload["type"] == "Hitter":
        for field in ("era", *_PITCHING_SIDE):
            payload[field] = None
    payload["role"] = row.get("role") or None
    payload["full_time_role"] = row.get("full_time_role") or None
    payload.update(_war_fields(payload))
    payload.update(_draft_scores(payload))
    return payload


# v2 scores are display points, 50 + 10 x WAR (ranking/value.py)
_REPLACEMENT_POINTS, _POINTS_PER_WAR = 50.0, 10.0
# WAR field -> the points it's read from (null on the side he isn't judged on)
_WAR_PARTS = {
    "batting_war": "batting_score_component",
    "fielding_war": "fielding_score_component",
    "running_war": "running_score_component",
    "starter_war": "starter_component",
    "reliever_war": "reliever_component",
}


def _war_fields(payload) -> dict:
    """A v2 row's value and its parts in WAR (all None for legacy, whose
    points aren't WAR), before the demand step. On current ratings the model
    ranks on `surplus_war`, his WAR above the league's own replacement at his
    spot; `war` adds the spot back (its price and a part-time bat's playing
    time), his everyday WAR on StatsPlus's scale (ranking/value.py).
    Elsewhere they're the same and `surplus_war` is None."""
    if payload["pre_demand_score"] is None:
        return {"war": None, "surplus_war": None, **dict.fromkeys(_WAR_PARTS)}
    value = (payload["pre_demand_score"] - _REPLACEMENT_POINTS) / _POINTS_PER_WAR
    replacement = payload.get("replacement")
    out = {"war": round(value + (replacement or 0.0), 2),
           "surplus_war": None if replacement is None else round(value, 2)}
    for field, points in _WAR_PARTS.items():
        value = payload[points]
        out[field] = None if value is None else round(value / _POINTS_PER_WAR, 2)
    return out


def board_score(model_score):
    """A v2 score (50 + 10 x WAR) on the draft board's 1-100 scale."""
    return draft_score((model_score - _REPLACEMENT_POINTS) / _POINTS_PER_WAR)


def _draft_scores(payload) -> dict:
    """A draft board's row on its 1-100 scale (ranking/value.py's
    `draft_score`): the score the rank is on (after demand), before demand,
    and his ceiling. All None off a draft board (no odds)."""
    if payload["war_low"] is None or payload["model_score"] is None:
        return dict.fromkeys(("score", "value_score", "ceiling_score"))
    return {
        "score": board_score(payload["model_score"]),
        "value_score": draft_score(payload["war"]),
        "ceiling_score": draft_score(payload["ceiling_war"], "ceiling"),
    }


_CAMEL_RE = re.compile(r"(?<!^)(?=[A-Z])")


def _camel_to_snake(name: str) -> str:
    return _CAMEL_RE.sub("_", name).lower()


def _demand_key(demand):
    """Numeric sort key for the contract-demand column. Mirrors demandSortKey in
    frontend/src/app/core/player-stats.ts ("Slot" = 0, "Impossible" sorts last)."""
    if not demand:
        return None
    s = demand.strip().lower()
    if s == "slot":
        return 0.0
    if s == "impossible":
        return 9.99e11
    digits = re.sub(r"[^0-9]", "", s)
    if not digits:
        return None
    n = float(digits)
    if s.endswith("k"):
        return n * 1_000
    if s.endswith("m"):
        return n * 100_000
    return n


# Descriptive scouting grades (personality, injury proneness, scout accuracy)
# ordered low -> high so the table can sort them meaningfully. Only relative
# order within a single column matters, so overlapping vocabularies are fine.
_GRADE_ORDINALS = {
    "l": 0, "n": 1, "h": 2,
    "wrecked": 0, "fragile": 1, "normal": 2, "durable": 3, "iron man": 4,
    "very low": 0, "low": 1, "average": 2, "high": 3, "very high": 4,
}
_RATING_META_KEYS = {
    "injuryProne", "workEthic", "intelligence", "leadership", "loyalty", "greed", "adaptability",
    "scoutingAccuracy",
}


def _grade_ordinal(value):
    if value is None:
        return None
    return _GRADE_ORDINALS.get(str(value).strip().lower())


def _sort_value(row, field):
    """Resolve a column's sort value: a flat payload key (camelCase from the
    client), a top-level `ratings` grade, a dotted rating path (`batting.power`,
    `pitching.stuff`), `pitch.<Name>` for an individual pitch potential, or
    `pos.<POS>` for his fielding value at a position."""
    if field == "demandKey":
        return _demand_key(row.get("demand"))
    if field in _RATING_META_KEYS:
        return _grade_ordinal((row.get("ratings") or {}).get(field))
    if "." not in field:
        return row.get(_camel_to_snake(field))
    head, _, tail = field.partition(".")
    if head == "pos":
        return next((p["value"] for p in row.get("position_values") or [] if p["position"] == tail), None)
    ratings = row.get("ratings") or {}
    if head == "pitch":
        for p in (ratings.get("pitching") or {}).get("pitches") or []:
            if p.get("name", "").lower() == tail.lower():
                return p.get("potential")
        return None
    return (ratings.get(head) or {}).get(tail)


# ----------------------------------------------------------------- read models
def draft_class_payload(name: str):
    ctx = DraftClassContext(name)
    if not ctx.exists():
        return None
    ranking_method = ctx.ranking_method
    # a class processed before the current engine existed is scored under it
    # when its rows are first read, so any engine's run counts as processed
    runs = (results_store.run_info(results_store.CLASS, name, ranking_method, e) for e in _engines_first())
    run = next((r for r in runs if r), None)
    last_processed = run["scored_at"] if run else None

    drafted_ids = get_drafted_player_ids(ctx)
    drafted_count = len(drafted_ids & _dataset_ids(ctx)) if drafted_ids else 0

    # Only an *explicit* pin counts as a class's league here: the single-league
    # fallback stays internal (drafted-refresh still uses it) so the UI can
    # surface genuinely unmapped classes for assignment on the Settings page.
    league = leagues.get_league(leagues.explicit_class_league_id(name))

    return {
        "name": name,
        "ranking_method": ranking_method,
        "player_count": _dataset_count(ctx),
        "has_custom_order": has_custom_order(ctx),
        "last_processed": last_processed,
        "drafted_count": drafted_count,
        "league_id": league["id"] if league else None,
        "league_name": league["name"] if league else None,
    }


# --------------------------------------------------------------------- leagues
def _league_updated_at(league_id: str):
    """When this league's snapshot was last pulled - drives the "recent leagues"
    shortcuts in the top bar. `None` if the league has never been refreshed."""
    try:
        meta = league_snapshot.LeagueSnapshotContext(league_id).load_meta()
    except Exception:
        return None
    return (meta or {}).get("fetched_at")


def league_models(league_id: str) -> list:
    """[{"key", "own"}]: each fitted model the league scores on, and whether
    it's the league's own fit or the default league's (ranking/artifacts.py,
    plans/league-models-plan.md). The default league's are all "own": False."""
    from ranking import (artifacts, draft_odds, fielding_talent, hitter_talent, pitcher_talent,
                         prospect_odds, running_talent, value)

    own = set(artifacts.own_files(league_id))
    out = [{"key": key, "own": name in own} for key, name in (
        ("hitting", hitter_talent.ARTIFACT), ("pitching", pitcher_talent.ARTIFACT),
        ("running", running_talent.ARTIFACT), ("fielding", fielding_talent.ARTIFACT),
        ("value", value.ARTIFACT), ("draft", draft_odds.ARTIFACT), ("prospect", prospect_odds.ARTIFACT),
    )]
    prices = (value._replacement_artifact() or {}).get("leagues", {})
    out.append({"key": "replacement", "own": league_id != artifacts.DEFAULT_LEAGUE and league_id in prices})
    return out


def _league_payload(league: dict) -> dict:
    return {
        **leagues.public_league(league),
        "class_names": leagues.class_names_for_league(league["id"]),
        "updated_at": _league_updated_at(league["id"]),
        "models": league_models(league["id"]),
    }


def list_leagues():
    all_leagues = leagues.load_leagues()
    buckets = {lg["id"]: [] for lg in all_leagues}
    for cname in DraftClassContext.list_classes():
        explicit = leagues.explicit_class_league_id(cname)
        if explicit in buckets:
            buckets[explicit].append(cname)
    return [
        {
            **leagues.public_league(lg),
            "class_names": sorted(buckets[lg["id"]]),
            "updated_at": _league_updated_at(lg["id"]),
            "models": league_models(lg["id"]),
        }
        for lg in all_leagues
    ]


def _checked_token(league_url, api_token):
    """`(token, expires)` for a pasted API token, checked with StatsPlus when
    the league has a URL: `/tokenrefresh` validates it and reports its expiry
    (and swaps in a new one if it is over a week old - the pasted one then no
    longer works, so the returned token is the one to store). A refused token
    is an InvalidInput; StatsPlus being unreachable saves it unchecked.
    `(None, None)` when no token was given."""
    token = leagues.clean_token(api_token)
    if not token:
        return None, None
    try:
        url = normalize_league_url(league_url or "")
    except StatsPlusError as exc:
        raise InvalidInput(str(exc)) from exc
    if not url:
        return token, ""
    try:
        out = refresh_token(url, token)
    except StatsPlusAuthError as exc:
        raise InvalidInput(f"StatsPlus didn't accept that token. {exc}") from exc
    except StatsPlusError:
        return token, ""
    return out["token"], out["expires"]


def create_league(
    name, league_url=None, default_lid=None, class_names=None, sessionid=None,
    csrftoken=None, game_league_ids=None, api_token=None,
):
    token, expires = _checked_token(league_url, api_token)
    try:
        league = leagues.create_league(
            name, league_url, default_lid, class_names, sessionid, csrftoken,
            game_league_ids=game_league_ids, api_token=token, token_expires=expires,
        )
    except ValueError as exc:
        raise InvalidInput(str(exc)) from exc
    return _league_payload(league)


def update_league(
    id,
    name=None,
    league_url=None,
    default_lid=None,
    class_names=None,
    sessionid=None,
    csrftoken=None,
    game_league_ids=None,
    my_org_id=None,
    api_token=None,
    playoff_format=None,
):
    token, expires = None, None
    if leagues.clean_token(api_token):
        stored = leagues.get_league(id)
        if stored is None:
            raise InvalidInput(f"Unknown league {id!r}.")
        url = league_url if league_url is not None else stored["league_url"]
        token, expires = _checked_token(url, api_token)
    try:
        league = leagues.update_league(
            id, name, league_url, default_lid, class_names, sessionid, csrftoken,
            game_league_ids=game_league_ids, my_org_id=my_org_id,
            api_token=token, token_expires=expires, playoff_format=playoff_format,
        )
    except ValueError as exc:
        raise InvalidInput(str(exc)) from exc
    return _league_payload(league)


def delete_league(id):
    try:
        deleted = leagues.delete_league(id)
    except ValueError as exc:
        raise InvalidInput(str(exc)) from exc
    # the snapshot row went with the league; drop its files and caches too
    results_store.delete_runs(results_store.LEAGUE, id)
    shutil.rmtree(league_snapshot.LeagueSnapshotContext(id).snapshot_dir, ignore_errors=True)
    _evict_league_payload_cache(id)
    return deleted


def set_class_league(name, league_id):
    _ctx(name)
    try:
        leagues.set_class_league(name, league_id)
    except ValueError as exc:
        raise InvalidInput(str(exc)) from exc
    return draft_class_payload(name)


def list_draft_classes():
    return [
        payload
        for name in DraftClassContext.list_classes()
        if (payload := draft_class_payload(name)) is not None
    ]


def _apply_numeric_filter(rows, nf):
    """Keep rows whose `nf['field']` value sits within the inclusive
    [min, max] bounds. Reuses `_sort_value` so any sortable column (flat key,
    dotted rating path, `pitch.<Name>`, `demandKey`, grade meta key) is
    filterable; graded columns compare on their tier ordinal. Rows with a
    missing or non-numeric value for the field are dropped."""
    field = (nf or {}).get("field")
    lo = (nf or {}).get("min")
    hi = (nf or {}).get("max")
    if not field or (lo is None and hi is None):
        return rows

    def keep(row):
        value = _sort_value(row, field)
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            return False
        if lo is not None and value < lo:
            return False
        if hi is not None and value > hi:
            return False
        return True

    return [r for r in rows if keep(r)]


def _filter_sort_page(rows, filter=None, sort=None, page=0, page_size=50, all_rows=False):
    """Apply a RankedPlayerFilter / RankedPlayerSort / paging to an already-built
    list of player payloads. Shared by the draft-class and league-snapshot pages.
    `sort` = {field, order} with order 1 asc / -1 desc."""
    f = filter or {}
    search = (f.get("search") or "").strip().lower()
    pos_set = set(f.get("positions") or [])
    best_pos_set = set(f.get("best_positions") or [])
    bat_set = set(f.get("bat_hands") or [])
    throw_set = set(f.get("throw_hands") or [])
    team_set = set(f.get("teams") or [])
    level_set = set(f.get("levels") or [])
    hide_drafted = bool(f.get("hide_drafted"))
    rule_5 = f.get("rule_5_eligible")
    if (
        search or pos_set or best_pos_set or bat_set or throw_set
        or team_set or level_set or hide_drafted or rule_5 is not None
    ):
        rows = [
            r
            for r in rows
            if (not search or search in r["name"].lower())
            and (not pos_set or r["position"] in pos_set)
            and (not best_pos_set or r.get("best_position") in best_pos_set)
            and (not bat_set or r["bat_hand"] in bat_set)
            and (not throw_set or r["throw_hand"] in throw_set)
            and (not team_set or r["drafted_team"] in team_set)
            and (not level_set or r.get("level") in level_set)
            and (not hide_drafted or not r["drafted"])
            and (rule_5 is None or bool(r.get("rule_5_eligible")) == rule_5)
        ]

    for nf in f.get("numeric") or []:
        rows = _apply_numeric_filter(rows, nf)

    total = len(rows)

    if sort and sort.get("field"):
        reverse = (sort.get("order") or 1) < 0
        keyed = [(r, _sort_value(r, sort["field"])) for r in rows]
        present = [(r, v) for r, v in keyed if v is not None]
        missing = [r for r, v in keyed if v is None]
        present.sort(key=lambda t: t[1], reverse=reverse)  # stable: ties keep rank order
        rows = [r for r, _ in present] + missing

    if not all_rows:
        start = max(page, 0) * page_size
        rows = rows[start : start + page_size]

    return {"rows": rows, "total_records": total}


def ranked_players_page(
    name: str, *, filter=None, sort=None, page=0, page_size=50, all_rows=False, compare=False
):
    """One filtered/sorted/paginated slice of a class, served from the in-memory
    index (see web/class_index.py). `filter` = {search, positions, hide_drafted};
    `sort` = {field, order} with order 1 asc / -1 desc. `compare` adds each
    engine's score and rank (web/model_compare.py), to show, filter and sort on."""
    rows = class_index.get_index(_ctx(name)).rows
    if compare:
        from web import model_compare

        rows = model_compare.with_comparison(rows, class_name=name)
    return _filter_sort_page(rows, filter, sort, page, page_size, all_rows)


def ranked_players(name: str):
    """Full ordered list, no filter/sort/paging - custom-order internals and tests."""
    return ranked_players_page(name, all_rows=True)["rows"]


def class_positions(name: str):
    return class_index.get_index(_ctx(name)).positions


def draft_teams(name: str):
    """Distinct teams that have made a pick in this class, for the team filter."""
    return class_index.get_index(_ctx(name)).draft_teams


def upload_csv_bytes(name: str) -> bytes:
    ctx = _ctx(name)
    if _read_ranked_rows(ctx) is None:
        raise InvalidInput(f"Draft class {name!r} has not been processed yet.")
    buf = []
    for row in build_upload_rows(ctx):
        buf.append(
            ",".join(
                str(row[k]) for k in ("id", "name", "position", "age", "model_score", "demand")
            )
        )
    return ("\r\n".join(buf) + "\r\n").encode()


# --------------------------------------------------------------------- mutations
async def _run_pipeline(ctx):
    async with _pipeline_lock:
        try:
            await anyio.to_thread.run_sync(pipeline.process_class, ctx)
        except (KeyError, ValueError, TypeError) as exc:
            raise InvalidInput(
                f"Couldn't rank this class: {exc}. The export is probably missing "
                f"rating columns the model needs."
            ) from exc


def delete_draft_class(name: str) -> str:
    ctx = _ctx(name)
    results_store.delete_runs(results_store.CLASS, name)
    ctx.unregister()
    for path in (ctx.data_file, ctx.processed_dir):
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        elif path.exists():
            path.unlink()
    class_index.evict(name)
    return name


async def upload_draft_class(name: str, ranking_method: str, upload):
    name = (name or "").strip()
    if not name or "/" in name or name.startswith("."):
        raise InvalidInput("Invalid class name.")
    if ranking_method not in VALID_RANKING_METHODS:
        raise InvalidInput(f"Unknown ranking method {ranking_method!r}.")

    fd, tmp_path = tempfile.mkstemp(prefix="upload-", dir=str(default_base_dir()))
    try:
        with os.fdopen(fd, "wb") as tmp:
            while chunk := await anyio.to_thread.run_sync(upload.file.read, 1 << 20):
                tmp.write(chunk)
        try:
            ctx = await anyio.to_thread.run_sync(
                create_dataset_from_upload, name, tmp_path, ranking_method
            )
        except DatasetFormatError as exc:
            raise InvalidInput(str(exc)) from exc
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass

    await _run_pipeline(ctx)
    class_index.evict(name)
    return draft_class_payload(name)


async def set_ranking_method(name: str, ranking_method: str):
    ctx = _ctx(name)
    if ranking_method not in VALID_RANKING_METHODS:
        raise InvalidInput(f"Unknown ranking method {ranking_method!r}.")
    ctx.save_config({"ranking_method": ranking_method})
    await _run_pipeline(ctx)
    class_index.evict(name)
    return draft_class_payload(name)


async def reprocess(name: str):
    ctx = _ctx(name)
    await _run_pipeline(ctx)
    class_index.evict(name)
    return draft_class_payload(name)


def save_custom_order(name: str, order):
    ctx = _ctx(name)
    rows = _read_ranked_rows(ctx)
    if rows is None:
        raise InvalidInput(f"Draft class {name!r} has not been processed yet.")
    known = [r["id"] for r in rows]
    save_order(ctx, [str(pid) for pid in order], known_ids=known)
    class_index.evict(name)
    return draft_class_payload(name)


def set_player_rank(name: str, player_id, rank):
    """Move one player to 1-based `rank` in the current order, shifting everyone
    else, and persist the result as the class's custom order."""
    ctx = _ctx(name)
    if _read_ranked_rows(ctx) is None:
        raise InvalidInput(f"Draft class {name!r} has not been processed yet.")
    order = [str(r["id"]) for r in class_index.get_index(ctx).rows]
    pid = str(player_id)
    if pid not in order:
        raise InvalidInput(f"Player {player_id!r} is not in draft class {name!r}.")
    try:
        target = int(rank)
    except (TypeError, ValueError):
        raise InvalidInput("Rank must be a whole number.")
    order.remove(pid)
    target = max(1, min(target, len(order) + 1)) - 1
    order.insert(target, pid)
    save_order(ctx, order, known_ids=order)
    class_index.evict(name)
    return draft_class_payload(name)


def clear_custom_order(name: str):
    ctx = _ctx(name)
    clear_order(ctx)
    class_index.evict(name)
    return draft_class_payload(name)


async def refresh_drafted(name: str):
    return await anyio.to_thread.run_sync(_refresh_drafted_sync, name)


def _refresh_drafted_sync(name: str):
    ctx = _ctx(name)
    league = leagues.league_for_class(name)
    if not league:
        raise InvalidInput(
            f"Draft class {name!r} isn't assigned to a league yet. Assign one from "
            f"the class menu (Move to league…) or the Settings page, then retry."
        )
    if not league.get("league_url"):
        raise InvalidInput(
            f"League {league['name']!r} has no StatsPlus URL. Add one on the Settings page."
        )
    if not leagues.has_statsplus_auth(league):
        raise InvalidInput(
            f"League {league['name']!r} has no StatsPlus API token. Add one on "
            f"the Settings page (edit the league)."
        )
    picks = fetch_draft_picks(
        league["league_url"],
        leagues.statsplus_auth(league),
        league.get("default_lid"),
    )
    save_picks(ctx, picks)
    class_index.evict(name)

    dataset_ids = _dataset_ids(ctx)
    matched = sum(1 for p in picks if p.id in dataset_ids)
    return {
        "drafted_count": matched,
        "matched_by_id": matched,
        "matched_by_name": 0,
        "unmatched": len(picks) - matched,
    }


# ------------------------------------------------------- league snapshot (live)
#
# The live-league view (whole player pool pulled from StatsPlus) reuses the
# RankedPlayer* GraphQL types: a snapshot payload is `_player_payload` with no
# `drafted_info` (the drafted* fields come back null/false) and the built rows
# are grouped to a roster team / parent org before the shared filter/sort/page.

_LEAGUE_PAYLOAD_MAX = 2  # (league, method) pairs; keep memory tight on a 512MB box
_league_payload_cache: "OrderedDict[tuple, dict]" = OrderedDict()
_ORG_PAYLOAD_MAX = 8  # (league, method, engine, org) lists, ~300 rows each
_org_payload_cache: "OrderedDict[tuple, dict]" = OrderedDict()
_league_payload_lock = threading.Lock()  # guards both


def _league_ctx(league_id: str):
    lg = leagues.get_league(league_id)
    if not lg:
        raise NotFound(f"League {league_id!r} not found.")
    return lg, league_snapshot.LeagueSnapshotContext(league_id)


def league_snapshot_payload(league_id: str):
    _, ctx = _league_ctx(league_id)
    if not ctx.exists():
        return None
    meta = ctx.load_meta()
    return {
        "league_id": league_id,
        "fetched_at": meta.get("fetched_at"),
        "player_count": meta.get("player_count") or 0,
        "ranked_methods": [
            m
            for m in league_snapshot.LEAGUE_RANKING_METHODS
            if league_snapshot.ranked_method_is_fresh(ctx, m)
        ],
    }


# the Roster page's solves, by (league, org, snapshot fetched_at); a solve is
# ~0.3s, so this only spares repeat visits
_roster_cache: "OrderedDict[tuple, dict]" = OrderedDict()
_roster_lock = threading.Lock()
_ROSTER_MAX = 64


def _org_snapshot(league_id: str, org_id: str):
    """(league, ctx, org id, org name) for one org's roster views, or None
    before the league's first snapshot."""
    lg, ctx = _league_ctx(league_id)
    if not ctx.exists():
        return None
    org = str(org_id or "").strip()
    if not org.isdigit():
        raise InvalidInput(f"Org {org_id!r} isn't an org id.")
    names = _team_display_names(ctx)
    if org not in names:
        raise NotFound(f"Org {org_id!r} isn't in the league's snapshot.")
    return lg, ctx, org, names[org]


def _roster_plan(ctx, org: str, view: str, meta: dict):
    from roster import plan as roster_plan

    try:
        return roster_plan.solve(raw_store.snapshot_rows(ctx.league_id, org), int(org), view=view, league_date=meta.get("league_date"),
                                 league=ctx.league_id)
    except roster_plan.NoStatus as exc:
        raise InvalidInput(str(exc)) from exc


def _roster_cached(key, build):
    with _roster_lock:
        if key in _roster_cache:
            _roster_cache.move_to_end(key)
            return _roster_cache[key]
    out = build()
    with _roster_lock:
        _roster_cache[key] = out
        while len(_roster_cache) > _ROSTER_MAX:
            _roster_cache.popitem(last=False)
    return out


def league_roster(league_id: str, org_id: str, view: str = "best"):
    """One org's 26 on current ratings (roster/plan.py): "forty", the best 26
    of its 40-man roster, "best", the best 26 from the whole org, or
    "active", the active roster as it stands. None
    when the league has no snapshot yet."""
    from roster import plan as roster_plan

    view = (view or "best").lower()
    if view not in roster_plan.VIEWS:
        raise InvalidInput(f"View {view!r} isn't one of {', '.join(roster_plan.VIEWS)}.")
    found = _org_snapshot(league_id, org_id)
    if found is None:
        return None
    lg, ctx, org, name = found
    meta = ctx.load_meta() or {}
    url = lambda pid: statsplus_player_url(lg.get("league_url") or "", pid)

    def build():
        page = _stored_roster_page(ctx, view, org, _rosters_stamp(lg, meta))
        if page is None:
            page = roster_plan.payload(_roster_plan(ctx, org, view, meta), url)
        return {"org_id": org, "org_name": name, **page}

    return _roster_cached((league_id, org, view, meta.get("fetched_at")), build)


def roster_orders(league_id: str, org_id: str, view: str = "best", hand: str = "vR"):
    """The best few batting orders for one of an org's lineups on its Roster
    page (roster/lineup.py `top`), searched on each call: never stored or
    cached. Each order's runs a season are against the page's order. None
    before a snapshot."""
    from roster import lineup as lineup_program
    from roster.inputs import org_rows, read

    if hand not in lineup_program.HANDS:
        raise InvalidInput(f"Hand {hand!r} isn't one of {', '.join(lineup_program.HANDS)}.")
    page = league_roster(league_id, org_id, view)
    if page is None:
        return None
    lg, ctx, org, _ = _org_snapshot(league_id, org_id)
    spots = next((l["spots"] for l in page["lineups"] if l["hand"] == hand), [])
    # the lineup's hitters, read from their rows alone: each one's reads don't
    # depend on the rest of the org
    ids = {s["player"]["id"] for s in spots}
    hitters = {x.id: x for x in read([r for r in org_rows(raw_store.snapshot_rows(ctx.league_id, org), int(org)) if str(r.get("ID")) in ids], ctx.league_id)[0]}
    if any(s["player"]["id"] not in hitters for s in spots):
        raise InvalidInput("The lineup's hitters aren't all in the snapshot; reload the page.")
    lineup = [(s["position"], hitters[s["player"]["id"]]) for s in spots]
    players = {s["player"]["id"]: s["player"] for s in spots}
    shown = [x.id for _, x in lineup]
    orders, runs = lineup_program.top(lineup, hand)
    return [{"runs": round(o["runs"], 3), "delta": round((o["runs"] - runs) * lineup_program.GAMES, 1),
             "shown": [x.id for _, x in o["order"]] == shown,
             "spots": [{"order": n, "position": pos, "player": players[x.id]} for n, (pos, x) in enumerate(o["order"], 1)]}
            for o in orders]


# Each org's Roster page from the league solve's plans, written in the
# background once the leaderboard is stored (building a page is ~2s an org,
# mostly its batting orders and next man up), so a page opens without a
# solve, even after a restart. A page is good for the stamp it was built on.
_ROSTER_PAGES_DIR = "roster-pages"
_roster_pages_lock = threading.Lock()
# (league, view) -> set once the last solve's pages job is done
_roster_pages_done: dict = {}


def _in_background(fn, *args) -> None:
    threading.Thread(target=fn, args=args, daemon=True).start()


def _roster_page_path(ctx, view: str, org: str):
    return ctx.snapshot_dir / _ROSTER_PAGES_DIR / f"{view}-{org}.json"


def _stored_roster_page(ctx, view: str, org: str, stamp) -> "dict | None":
    from roster import plan as roster_plan

    try:
        hit = json.loads(_roster_page_path(ctx, view, org).read_text())
    except (OSError, ValueError):
        return None
    fresh = hit.get("stamp") == stamp and hit.get("version") == roster_plan.PAGE_VERSION
    return hit["page"] if fresh else None


def _write_roster_pages(ctx, view: str, stamp, plans: dict, url, done=None) -> None:
    """Each org's Roster page payload from `plans` ({org: Plan}), one at a
    time (one job at a time across leagues). The Best 26 pages also give each
    club's season-sim run profile (season/teams.py), its offense read off the
    page's best orders, all written together in season-teams.json. `done` (an
    Event) is set at the end, pages written or not."""
    from roster import plan as roster_plan

    try:
        with _roster_pages_lock:
            folder = ctx.snapshot_dir / _ROSTER_PAGES_DIR
            folder.mkdir(exist_ok=True)
            profiles = {}
            for org, plan in plans.items():
                try:
                    page = roster_plan.payload(plan, url)
                except Exception as exc:  # the page solves on demand instead
                    print(f"[roster pages {view} {org}] {exc}", flush=True)
                    continue
                path = _roster_page_path(ctx, view, org)
                tmp = path.with_suffix(".tmp")
                tmp.write_text(json.dumps({"stamp": stamp, "version": roster_plan.PAGE_VERSION, "page": page}))
                tmp.replace(path)
                if view == "best":
                    profiles[org] = (plan, {l["hand"]: l["runs"] for l in page["lineups"]}, page)
            if view == "best" and profiles:
                try:
                    _write_season_teams(ctx, stamp, profiles)
                except Exception as exc:  # the season sim builds them itself
                    print(f"[season teams] {exc}", flush=True)
    finally:
        if done is not None:
            done.set()


def roster_moves(league_id: str, org_id: str):
    """The moves that add the most WAR to one org's active roster
    (roster/moves.py), with its best 26 for scale; None before a snapshot."""
    from roster import moves as roster_moves_program

    found = _org_snapshot(league_id, org_id)
    if found is None:
        return None
    lg, ctx, org, name = found
    meta = ctx.load_meta() or {}
    url = lambda pid: statsplus_player_url(lg.get("league_url") or "", pid)

    def build():
        plan = _roster_plan(ctx, org, "active", meta)
        out = roster_moves_program.payload(plan, roster_moves_program.moves(plan), url)
        best = league_roster(league_id, org, "best")
        return {"org_id": org, "org_name": name, "best_war": best["war"], **out}

    return _roster_cached(("moves", league_id, org, meta.get("fetched_at")), build)


# Every org's best 26, or its active roster (roster/league.py): ~50s a view on
# a full league, so solved on a button press (Roster WAR), once per snapshot
# and code version, kept here (by league and view) and in the snapshot's
# rosters.json / rosters-active.json (a restart or a woken machine reads it
# back).
_league_rosters: dict = {}
_league_rosters_locks: dict = {}
_league_rosters_guard = threading.Lock()
_ROSTERS_FILES = {"best": "rosters.json", "active": "rosters-active.json"}
_roster_code: list = []


def _roster_code_version() -> str:
    if not _roster_code:
        from roster import league as league_program
        _roster_code.append(league_program.code_version())
    return _roster_code[0]


def _rosters_stamp(lg, meta) -> list:
    """What a stored league solve is good for: the snapshot, the league and
    the code."""
    return [meta.get("version"), meta.get("fetched_at"), lg.get("league_url") or "",
            _roster_code_version()]


def league_ranks(league_id: str, org_id) -> "dict | None":
    """An org's league ranks ({war, hitter, starter, reliever}) from the
    stored league solve, or None when the league isn't solved for the current
    snapshot and code. Never solves: the Roster page shouldn't wait ~10s on
    every org for its header."""
    lg, ctx = _league_ctx(league_id)
    stamp = _rosters_stamp(lg, ctx.load_meta() or {})
    hit = _league_rosters.get((league_id, "best"))
    if hit is None or hit["stamp"] != stamp:
        try:
            hit = json.loads((ctx.snapshot_dir / _ROSTERS_FILES["best"]).read_text())
        except (OSError, ValueError):
            return None
        if hit.get("stamp") != stamp:
            return None
        _league_rosters[(league_id, "best")] = hit
    team = next((t for t in hit["teams"] if t["org_id"] == str(org_id)), None)
    return team["ranks"] if team else None


def _rosters_view(view) -> str:
    view = (view or "best").lower()
    if view not in _ROSTERS_FILES:
        raise InvalidInput(f"View {view!r} isn't one of {', '.join(_ROSTERS_FILES)}.")
    return view


def _read_rosters(ctx, view: str) -> "dict | None":
    try:
        return json.loads((ctx.snapshot_dir / _ROSTERS_FILES[view]).read_text())
    except (OSError, ValueError):
        return None


def league_rosters(league_id: str, view: str = "best"):
    """Every org's best 26 ("best") or active roster ("active", each with
    `vs_best`, its WAR less the org's best 26) on current ratings, ranked:
    `{fetched_at, teams, stale}`, or None before the first snapshot. Never
    solves (that's `solve_league_rosters`, on a button press): with no solve
    for this snapshot it's the last one on the same code, `stale`, or no
    teams."""
    view = _rosters_view(view)
    lg, ctx = _league_ctx(league_id)
    if not ctx.exists():
        return None
    stamp = _rosters_stamp(lg, ctx.load_meta() or {})
    hit = _league_rosters.get((league_id, view))
    if hit is not None and hit["stamp"] == stamp:
        return {**hit, "stale": False}
    out = _read_rosters(ctx, view)
    if out and out.get("stamp") == stamp:
        _league_rosters[(league_id, view)] = out
        return {**out, "stale": False}
    # an older snapshot's solve reads fine; an older code's may not
    if out and (out.get("stamp") or [])[2:] == stamp[2:]:
        return {**out, "stale": True}
    return {"fetched_at": None, "teams": [], "stale": True}


def solve_league_rosters(league_id: str, view: str = "best", on_progress=None):
    """Solve every org's best 26 or active roster for the current snapshot
    (~50s a view on a full league; active solves best first), store it in the
    snapshot's rosters.json / rosters-active.json and write each org's Roster
    page; then `league_rosters`. A no-op when it's already solved. While it
    solves, its running line is in `leagueScoringProgress(method: "rosters")`
    (and passed to `on_progress`)."""
    from roster import league as league_program
    from roster import plan as roster_plan

    view = _rosters_view(view)
    lg, ctx = _league_ctx(league_id)
    if not ctx.exists():
        return None
    meta = ctx.load_meta() or {}
    stamp = _rosters_stamp(lg, meta)
    key = (league_id, view)
    with _league_rosters_guard:
        lock = _league_rosters_locks.setdefault(key, threading.Lock())
    with lock:   # a second press waits for the first's solve
        current = league_rosters(league_id, view)
        if not current["stale"]:
            return current
        if view == "active":
            best = solve_league_rosters(league_id, "best", on_progress)
        else:
            best = None
        orgs = {o["id"]: o["name"] for o in list_league_orgs(league_id)}
        what = "active rosters" if view == "active" else "rosters"
        pkey = (league_id, "rosters")

        def progress(done, total):
            line = f"Solving {what} — {done} of {total} orgs"
            _scoring_progress[pkey] = line
            if on_progress:
                on_progress(line)

        _scoring_progress[pkey] = f"Solving {what}…"
        url = lambda pid: statsplus_player_url(lg.get("league_url") or "", pid)
        plans = {}
        try:
            teams = league_program.solve(raw_store.snapshot_rows(ctx.league_id), orgs, url, progress, view=view,
                                         league_date=meta.get("league_date"),
                                         on_plan=lambda org, plan: plans.__setitem__(str(org), plan),
                                         league=ctx.league_id)
        except roster_plan.NoStatus as exc:
            raise InvalidInput(str(exc)) from exc
        finally:
            _scoring_progress.pop(pkey, None)
        if best is not None:
            teams = league_program.against(teams, best["teams"])
        short = org_short_names(ctx)
        for t in teams:
            t["org_short"] = short.get(t["org_id"]) or t["org_name"]
        out = {"stamp": stamp, "fetched_at": meta.get("fetched_at"), "teams": teams}
        path = ctx.snapshot_dir / _ROSTERS_FILES[view]
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(out))
        tmp.replace(path)
        done = threading.Event()
        _roster_pages_done[key] = done
        _in_background(_write_roster_pages, ctx, view, stamp, plans, url, done)
        _league_rosters[key] = out
        return {**out, "stale": False}


# ------------------------------------------------------------------ season sim
# plans/season-sim-plan.md. Each club's run profile comes out of the Best 26
# solve (season-teams.json, written with its Roster pages); the sims run on
# the Simulate button - this season's games and its schedule pulled,
# then 10,000 seasons, a few seconds - and are kept in season.json, stamped
# like the league solve plus the season code and the playoff format.
_SEASON_TEAMS_FILE = "season-teams.json"
_SEASON_FILE = "season.json"
_season_cache: dict = {}
_season_locks: dict = {}
_season_code: list = []
# how long Simulate waits on the Roster pages job for the profiles
_SEASON_TEAMS_WAIT = 600


def _season_code_version() -> str:
    """A hash of the season package and its calibration."""
    if not _season_code:
        import hashlib
        from pathlib import Path

        import season

        h = hashlib.sha1()
        root = Path(season.__file__).resolve().parent
        for f in sorted(root.rglob("*")):
            if f.suffix in (".py", ".json") and "__pycache__" not in f.parts:
                h.update(str(f.relative_to(root)).encode())
                h.update(f.read_bytes())
        _season_code.append(h.hexdigest()[:12])
    return _season_code[0]


def _season_teams_stamp(rosters_stamp) -> list:
    return [*rosters_stamp, _season_code_version()]


def _write_season_teams(ctx, rosters_stamp, profiles: dict) -> None:
    """`profiles` {org: (Plan, {hand: best order's runs} or None, its Roster
    page or None)}."""
    from ranking import value
    from season import teams as season_teams

    model = value.load(league=ctx.league_id)
    names = _team_display_names(ctx)
    prone = _prone_by_id(ctx)
    teams = {int(org): season_teams.profile(org, names.get(str(org), str(org)), plan, model, offense,
                                            prone=prone, page=page)
             for org, (plan, offense, page) in profiles.items()}
    out = {"stamp": _season_teams_stamp(rosters_stamp),
           "teams": {str(o): dataclasses.asdict(t) for o, t in teams.items()}}
    path = ctx.snapshot_dir / _SEASON_TEAMS_FILE
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(out))
    tmp.replace(path)


def _prone_by_id(ctx) -> dict:
    """{player id: Prone} from the snapshot, for the season sim's injuries."""
    return {r["ID"]: r.get("Prone") or "" for r in raw_store.snapshot_rows(ctx.league_id)}


def _read_season_teams(ctx, stamp) -> "dict | None":
    from season import teams as season_teams

    try:
        hit = json.loads((ctx.snapshot_dir / _SEASON_TEAMS_FILE).read_text())
    except (OSError, ValueError):
        return None
    if hit.get("stamp") != stamp:
        return None
    return {int(o): season_teams.Team.from_dict(d) for o, d in hit["teams"].items()}


def _season_teams(league_id, lg, ctx, meta, progress) -> dict:
    """Every club's run profile for the current snapshot: from the Best 26
    solve's pages job, solving first when the league isn't solved."""
    from roster import league as league_program

    rosters_stamp = _rosters_stamp(lg, meta)
    stamp = _season_teams_stamp(rosters_stamp)
    got = _read_season_teams(ctx, stamp)
    if got:
        return got
    if league_rosters(league_id, "best")["stale"]:
        solve_league_rosters(league_id, "best", on_progress=progress)
    done = _roster_pages_done.get((league_id, "best"))
    if done is not None:
        progress("Writing rosters…")
        done.wait(_SEASON_TEAMS_WAIT)
        got = _read_season_teams(ctx, stamp)
        if got:
            return got
    # solved before the profiles came with the pages (or the pages job
    # failed): solve again for the plans, offense from the stored pages
    orgs = {o["id"]: o["name"] for o in list_league_orgs(league_id)}
    plans = {}
    league_program.solve(raw_store.snapshot_rows(ctx.league_id), orgs, None,
                         lambda d, t: progress(f"Solving rosters — {d} of {t} orgs"),
                         league_date=meta.get("league_date"),
                         on_plan=lambda org, plan: plans.__setitem__(str(org), plan), league=ctx.league_id)
    profiles = {}
    for org, plan in plans.items():
        page = _stored_roster_page(ctx, "best", org, rosters_stamp)
        profiles[org] = (plan, {l["hand"]: l["runs"] for l in page["lineups"]} if page else None, page)
    _write_season_teams(ctx, rosters_stamp, profiles)
    return _read_season_teams(ctx, stamp)


def _season_stamp(lg, meta) -> list:
    return [*_rosters_stamp(lg, meta), _season_code_version(),
            json.dumps(leagues.playoff_format(lg), sort_keys=True)]


def league_season(league_id: str):
    """The last season sim: `{fetched_at, league_date, season, played,
    schedule, sims, format, teams, stale}`, or None before the first
    snapshot. Never simulates (that's `simulate_season`); `stale` when it
    isn't for the current snapshot, code and playoff format."""
    lg, ctx = _league_ctx(league_id)
    if not ctx.exists():
        return None
    stamp = _season_stamp(lg, ctx.load_meta() or {})
    hit = _season_cache.get(league_id)
    if hit is None:
        try:
            hit = json.loads((ctx.snapshot_dir / _SEASON_FILE).read_text())
        except (OSError, ValueError):
            hit = None
    if hit is None:
        return {"teams": [], "played": 0, "sims": 0, "stale": True}
    _season_cache[league_id] = hit
    return {**hit, "teams": _with_roster_war(ctx, hit), "stale": hit.get("stamp") != stamp}


def _with_roster_war(ctx, hit) -> list:
    """The rows with each club's Best 26 WAR (total, hitters, pitchers) from
    the league solve the run was on: a season stamp starts with its rosters
    stamp. None when that solve isn't stored any more."""
    rosters = _read_rosters(ctx, "best") or {}
    n = len(rosters.get("stamp") or [])
    same = n and rosters["stamp"] == (hit.get("stamp") or [])[:n]
    war = {t["org_id"]: t for t in rosters.get("teams", [])} if same else {}
    out = []
    for row in hit.get("teams", []):
        t = war.get(row["org_id"])
        out.append({**row,
                    "war": t["war"] if t else None,
                    "hitter_war": t["hitter_war"] if t else None,
                    "pitcher_war": round(t["starter_war"] + t["reliever_war"], 2) if t else None})
    return out


def _pull_season_games(lg, year, progress) -> None:
    """This season's games and lgdata (every season the first time: the
    sim's parks and run environment come from the seasons before). StatsPlus
    allows one game-log pull every 5 minutes: a refused one is fine when
    there are games stored."""
    from season import fit as season_fit
    from season import games as season_games

    have = season_games.seasons(lg["id"])
    progress("Pulling games…")
    try:
        if len([s for s in have if s < year]) <= season_fit.PARK_SEASONS:
            season_games.pull(lg, log=lambda m: None)
        else:
            season_games.pull(lg, season=year, log=lambda m: None)
    except RuntimeError as exc:   # too soon
        if not have:
            raise InvalidInput("StatsPlus allows one game-log pull every 5 minutes. Try again shortly.") from exc
    except StatsPlusError as exc:
        if not have:
            raise InvalidInput(str(exc)) from exc


def _pull_schedule(lg, season, progress) -> None:
    """The season's schedule; the sim falls back to last season's
    schedule without it."""
    from season import schedule as season_schedule

    progress("Pulling schedule…")
    try:
        season_schedule.pull(lg, season)
    except (StatsPlusError, season_schedule.ScheduleError, OSError, ValueError) as exc:
        print(f"[season schedule {lg['id']} {season}] {exc}", flush=True)


def simulate_season(league_id: str, on_progress=None):
    """Simulate the rest of the season (or next season, in the offseason)
    from the current snapshot: the Best 26 profiles (solving the league
    first when needed), this season's games banked, the rest of its
    schedule, the league's playoff format. Stores and returns
    `league_season`. A no-op when it's current. Progress under
    `leagueScoringProgress(method: "season")`."""
    from season import fit as season_fit
    from season import games as season_games
    from season import playoffs
    from season import sim

    lg, ctx = _league_ctx(league_id)
    if not ctx.exists():
        return None
    meta = ctx.load_meta() or {}
    league_date = (meta.get("league_date") or "")[:10]
    if not league_date:
        raise InvalidInput("Refresh from StatsPlus first: the snapshot has no league date.")
    pkey = (league_id, "season")
    with _league_rosters_guard:
        lock = _season_locks.setdefault(league_id, threading.Lock())
    with lock:
        current = league_season(league_id)
        if current and not current["stale"]:
            return current

        def progress(line):
            _scoring_progress[pkey] = line
            if on_progress:
                on_progress(line)

        progress("Simulating…")
        try:
            teams = _season_teams(league_id, lg, ctx, meta, progress)
            year = int(league_date[:4])
            _pull_season_games(lg, year, progress)
            if sim.season_of(league_id, league_date) == year:
                _pull_schedule(lg, year, progress)
            progress(f"Simulating {sim.SIMS:,} seasons…")
            fmt = playoffs.format_for(league_id, lg.get("playoff_format"))
            result = sim.run(league_id, league_date, teams, sims=sim.SIMS, cal=season_fit.load(league_id), fmt=fmt)
            schedule = sim.schedule(league_id, league_date)
            lgdata = season_games.read_lgdata(league_id)
        except (ValueError, KeyError) as exc:
            raise InvalidInput(f"Couldn't simulate the season: {exc}") from exc
        finally:
            _scoring_progress.pop(pkey, None)
        out = {"stamp": _season_stamp(lg, meta), "fetched_at": meta.get("fetched_at"),
               "league_date": league_date, "season": schedule.season, "played": len(schedule.banked),
               "schedule": schedule.source, "sims": sim.SIMS, "format": playoffs.to_dict(fmt),
               "teams": _season_rows(ctx, result, lgdata)}
        path = ctx.snapshot_dir / _SEASON_FILE
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(out))
        tmp.replace(path)
        _season_cache[league_id] = out
        return {**out, "teams": _with_roster_war(ctx, out), "stale": False}


def _season_rows(ctx, result, lgdata) -> list:
    from season import games as season_games

    top = season_games.top_league(lgdata)
    leagues_ = {s["sub_league_id"]: s for s in lgdata["subleagues"] if s["league_id"] == top}
    # "East Division" -> "East"
    divisions = {(d["sub_league_id"], d["division_id"]): d["name"].removesuffix(" Division").strip() or d["name"]
                 for d in lgdata["divisions"] if d["league_id"] == top}
    clubs = season_games.clubs(lgdata)
    short = org_short_names(ctx)
    rows = []
    # by league and division in OOTP's order, most projected wins first
    for r in sorted(result.table(), key=lambda r: (clubs[r["club"]].league, clubs[r["club"]].division, -r["wins"])):
        c = clubs[r["club"]]
        sub = leagues_.get(c.league, {})
        w, l, rs, ra = r["banked"]
        rows.append({
            "org_id": str(r["club"]), "org_name": r["name"], "org_short": short.get(str(r["club"])) or r["name"],
            "league": sub.get("abbr") or sub.get("name") or str(c.league),
            "division": divisions.get((c.league, c.division), str(c.division)),
            "w": w, "l": l, "wins": round(r["wins"], 1), "losses": round(r["losses"], 1),
            "low": r["p10"], "high": r["p90"], "rs": round(r["rs"]), "ra": round(r["ra"]),
            "win_division": round(r["division"], 4), "playoffs": round(r["playoffs"], 4),
            "bye": round(r["bye"], 4), "pennant": round(r["pennant"], 4), "title": round(r["title"], 4)})
    return rows


def _team_rows(ctx) -> list:
    return [r for r in raw_store.team_rows(ctx.league_id) if r.get("ID")]


def org_short_names(ctx) -> dict:
    """{team id: "Padres"} for a phone; the club name when the nickname isn't
    one on its own ("Diablos Rojos", not "de CDMX")."""
    return {r["ID"]: next((x for x in (r.get("Nickname"), r.get("Name"))
                           if x and x.strip()[:1].isupper()), "").strip()
            for r in _team_rows(ctx)}


def _team_payload(row: dict) -> dict:
    name = (row.get("Name") or "").strip()
    nickname = (row.get("Nickname") or "").strip()
    parent = (row.get("Parent Team ID") or "").strip()
    return {
        "id": row["ID"],
        "name": f"{name} {nickname}".strip() or name or row["ID"],
        "parent_team_id": parent if parent and parent != "0" else None,
    }


def _is_org(row: dict) -> bool:
    return (row.get("Parent Team ID") or "").strip() in ("", "0")


def _snapshot_membership(ctx):
    """`(org_ids, team_ids)` that roster at least one player in the stored
    snapshot - so the grouping pickers only offer clubs you can actually pick."""
    summary = league_snapshot.snapshot_summary(ctx)
    return set(summary.get("org_ids", ())), set(summary.get("team_ids", ()))


def _snapshot_org_leagues(ctx) -> dict:
    """`{org_id: set(in-game league id strings)}` from the stored snapshot - which
    OOTP league(s) each parent org fields players in. Empty when the snapshot
    predates the `snap_league_id` column (a refresh adds it)."""
    summary = league_snapshot.snapshot_summary(ctx)
    return {o: set(ls) for o, ls in summary.get("org_leagues", {}).items()}


def _allowed_org_ids(league: dict, ctx):
    """The set of parent-org ids the league's `game_league_ids` config permits,
    or `None` when the league scopes nothing (show every org). Also `None` if the
    snapshot carries no `snap_league_id` yet, so an un-refreshed snapshot keeps
    working instead of showing an empty picker."""
    wanted = {str(x) for x in (league.get("game_league_ids") or [])}
    if not wanted:
        return None
    org_leagues = _snapshot_org_leagues(ctx)
    if not org_leagues:
        return None
    return {oid for oid, lids in org_leagues.items() if lids & wanted}


def _level_sort_key(level):
    """(rank, label) so `Lev` values sort in `league_snapshot.LEVEL_ORDER`
    (MLB, AAA, AA, ...) with anything unknown trailing alphabetically."""
    order = {lv: i for i, lv in enumerate(league_snapshot.LEVEL_ORDER)}
    return (order.get(level, len(order)), level or "")


def _snapshot_team_levels(ctx) -> dict:
    """`{team_id: level}` - the most common `Lev` among a roster team's players
    in the snapshot. Drives the level label + ordering of the by-org team picker."""
    return league_snapshot.snapshot_summary(ctx).get("team_levels", {})


def list_league_teams(league_id: str) -> list:
    """Roster teams that field a player in the snapshot, each tagged with its
    playing level and ordered MLB -> AAA -> ... so the by-org picker reads
    top-down."""
    _, ctx = _league_ctx(league_id)
    rows = _team_rows(ctx)
    _, members = _snapshot_membership(ctx)
    if members:
        rows = [r for r in rows if r["ID"] in members]
    levels = _snapshot_team_levels(ctx)
    out = []
    for r in rows:
        payload = _team_payload(r)
        payload["level"] = levels.get(r["ID"])
        out.append(payload)
    out.sort(key=lambda t: (_level_sort_key(t.get("level")), t["name"]))
    return out


def list_league_levels(league_id: str) -> list:
    """Distinct `Lev` values present in the snapshot's ranked pool, ordered
    MLB-first - the option set for the level filter."""
    _, ctx = _league_ctx(league_id)
    levels = league_snapshot.snapshot_summary(ctx).get("levels", ())
    return sorted(levels, key=_level_sort_key)


def list_league_orgs(league_id: str) -> list:
    """Top-level clubs that actually field players in the snapshot - i.e. the
    ~30 MLB parents, not every stub franchise StatsPlus lists. When the league
    pins `game_league_ids`, only orgs in those OOTP in-game leagues are kept, so
    a StatsPlus export that spans several leagues still yields one league's orgs."""
    lg, ctx = _league_ctx(league_id)
    rows = [r for r in _team_rows(ctx) if _is_org(r)]
    members, _ = _snapshot_membership(ctx)
    if members:
        rows = [r for r in rows if r["ID"] in members]
    allowed = _allowed_org_ids(lg, ctx)
    if allowed is not None:
        rows = [r for r in rows if r["ID"] in allowed]
    return [_team_payload(r) for r in rows]


def _team_display_names(ctx) -> dict:
    return {
        r["ID"]: _team_payload(r)["name"] for r in _team_rows(ctx)
    }


def _snapshot_side_tables(ctx, org=None):
    """`(game_players_by_id, {player_id: {org_id, team_id, org, team, level}})`
    from the stored snapshot (one org's players with `org`) - the scouting grid
    for the ratings payload plus the roster/org identity shown in the league
    table and used by the grouping."""
    raw = list(raw_store.snapshot_rows(ctx.league_id, org=org))
    game_players = GamePlayers(raw).game_players_by_id
    team_names = _team_display_names(ctx)
    meta = {r["ID"]: _snapshot_meta(r, team_names) for r in raw if r.get("ID")}
    return game_players, meta


def _snapshot_meta(r, team_names) -> dict:
    """The roster/org identity of one snapshot row."""
    team_id = r.get("snap_team_id") or ""
    org_id = r.get("snap_org_id") or ""
    return {
        "org_id": org_id,
        "team_id": team_id,
        # prefer the "City Nickname" from the teams; fall back to the plain
        # ORG name the snapshot join wrote.
        "org": team_names.get(org_id) or r.get("ORG") or None,
        "team": team_names.get(team_id) or None,
        "level": r.get("Lev") or None,
        "rule_5_eligible": r.get("rule_5_eligible") == "1",
        "service_time": league_snapshot.service_time(r.get("mlb_service_years"), r.get("mlb_service_days")),
        "injury_days": _to_int(r.get("injury_days")),
        "on_il": r.get("on_il") == "1",
        "contract": json.loads(r["contract"]) if r.get("contract") else None,
    }


def _league_row_payload(rank, row, game_player, meta, league_url, source) -> dict:
    payload = _player_payload(rank, row, None, game_player, source)
    payload["org_id"] = meta.get("org_id", "")
    payload["team_id"] = meta.get("team_id", "")
    payload["org"] = meta.get("org")
    payload["team"] = meta.get("team")
    payload["level"] = meta.get("level")
    payload["rule_5_eligible"] = meta.get("rule_5_eligible", False)
    for field in ("service_time", "injury_days", "on_il", "contract"):
        payload[field] = meta.get(field)
    payload["stats_plus_url"] = statsplus_player_url(league_url, row["id"])
    return payload


def _league_run_stamp(ctx, method):
    """What a built-rows cache entry is valid for: the snapshot version plus the
    stored run it was built from (None while the run is missing or stale)."""
    if not league_snapshot.ranked_method_is_fresh(ctx, method):
        return None
    run = results_store.run_info(results_store.LEAGUE, ctx.league_id, method)
    return (run["source_version"], run["scored_at"])


# A request that finds its league ranking stale re-scores it in place (a minute
# or so for a full league); while it does, the page polls
# `leagueScoringProgress` for this running line. One process serves the app, so
# memory is enough.
_scoring_progress: "dict[tuple[str, str], str]" = {}


def _scoring_line(label: str, done: int, total: int, step: str = None) -> str:
    """'Scoring Prospects (model 2 of 2) — 3,000 of 10,892 players'."""
    count = f"{done:,} of {total:,}" if total else f"{done:,}"
    return f"Scoring {label}{f' ({step})' if step else ''} — {count} players"


def league_scoring_progress(league_id: str, method: str):
    """The running line of a re-score in flight for this league's `method`,
    or None."""
    return _scoring_progress.get((league_id, method))


def _league_built_rows(league_id: str, method: str) -> list:
    lg, ctx = _league_ctx(league_id)
    if not ctx.exists():
        raise NotFound(
            f"League {league_id!r} has no snapshot yet - refresh it from StatsPlus first."
        )
    key = (league_id, method, ranking_engine.current())
    stamp = _league_run_stamp(ctx, method)
    with _league_payload_lock:
        hit = _league_payload_cache.get(key)
        if hit is not None and stamp is not None and hit["stamp"] == stamp:
            _league_payload_cache.move_to_end(key)
            return hit["rows"]

    label = _METHOD_LABELS.get(method, method)
    total = ctx.load_meta().get("player_count") or 0
    progress_key = (league_id, method)

    def _progress(done):
        _scoring_progress[progress_key] = _scoring_line(label, done, total)

    if stamp is None:
        _scoring_progress[progress_key] = f"Scoring {label}…"
    try:
        ranked = league_snapshot.ranked_rows(ctx, method, progress=_progress)
    except ValueError as exc:  # method not in LEAGUE_RANKING_METHODS
        raise InvalidInput(str(exc)) from exc
    finally:
        _scoring_progress.pop(progress_key, None)
    stamp = _league_run_stamp(ctx, method)
    game_players, meta = _snapshot_side_tables(ctx)
    league_url = lg.get("league_url")
    source = _source(None, league_id, method)
    built = [
        _league_row_payload(
            i + 1, row, game_players.get(row["id"]), meta.get(row["id"], {}), league_url, source,
        )
        for i, row in enumerate(ranked)
    ]

    with _league_payload_lock:
        _league_payload_cache[key] = {"stamp": stamp, "rows": built}
        _league_payload_cache.move_to_end(key)
        while len(_league_payload_cache) > _LEAGUE_PAYLOAD_MAX:
            _league_payload_cache.popitem(last=False)
    return built


def _league_org_rows(league_id: str, method: str, org_id: str) -> list:
    """One org's rows of the league ranking, league-wide ranks included. Served
    from the built-rows cache when it is warm; otherwise only the org's own
    payloads are built (and kept, for the next sort or page), so a cold process
    doesn't build all ~11k to show ~300. A stale run falls back to the full
    build (which re-scores it)."""
    lg, ctx = _league_ctx(league_id)
    key = (league_id, method, ranking_engine.current())
    stamp = _league_run_stamp(ctx, method)
    with _league_payload_lock:
        hit = _league_payload_cache.get(key)
    if stamp is None or (hit is not None and hit["stamp"] == stamp):
        return _grouped(_league_built_rows(league_id, method), "ORG", org_id)
    org_key = (*key, org_id)
    with _league_payload_lock:
        hit = _org_payload_cache.get(org_key)
        if hit is not None and hit["stamp"] == stamp:
            _org_payload_cache.move_to_end(org_key)
            return hit["rows"]

    game_players, meta = _snapshot_side_tables(ctx, org=org_id)
    league_url = lg.get("league_url")
    source = _source(None, league_id, method)
    built = _grouped([
        _league_row_payload(
            rank, row, game_players.get(row["id"]), meta[row["id"]], league_url, source,
        )
        for rank, row in enumerate(league_snapshot.ranked_rows(ctx, method), 1)
        if row["id"] in meta
    ], "ORG", org_id)

    with _league_payload_lock:
        _org_payload_cache[org_key] = {"stamp": stamp, "rows": built}
        _org_payload_cache.move_to_end(org_key)
        while len(_org_payload_cache) > _ORG_PAYLOAD_MAX:
            _org_payload_cache.popitem(last=False)
    return built


def _grouped(rows, group_by, group_id):
    gb = (group_by or "LEAGUE").upper()
    if gb == "LEAGUE":
        return rows
    if not group_id:
        return []  # ORG / TEAM view with nothing picked yet
    field = "org_id" if gb == "ORG" else "team_id"
    gid = str(group_id)
    return [r for r in rows if str(r.get(field) or "") == gid]


def league_snapshot_players_page(
    league_id: str,
    method: str,
    *,
    group_by="LEAGUE",
    group_id=None,
    filter=None,
    sort=None,
    page=0,
    page_size=50,
    all_rows=False,
    compare=False,
):
    # No snapshot yet is a normal state (the league page loads before the first
    # refresh) - hand back an empty page rather than erroring the whole query.
    _, ctx = _league_ctx(league_id)
    if not ctx.exists():
        return {"rows": [], "total_records": 0}
    # ORG / TEAM view with nothing selected: skip the (expensive) score+build
    # entirely - the page shows a "pick one" prompt, not a table.
    if (group_by or "LEAGUE").upper() in ("ORG", "TEAM") and not group_id:
        return {"rows": [], "total_records": 0}
    if (group_by or "LEAGUE").upper() == "ORG":
        rows = _league_org_rows(league_id, method, str(group_id))
    else:
        rows = _grouped(_league_built_rows(league_id, method), group_by, group_id)
    if compare:
        from web import model_compare

        rows = model_compare.with_comparison(rows, league_id=league_id, method=method)
    return _filter_sort_page(rows, filter, sort, page, page_size, all_rows)


# StatsPlus's trade block changes whenever a GM edits it, not with the game
# date, so it's kept apart from the snapshot and pulled again once it's this
# old (the badge on the player tables).
_TRADE_BLOCK_FILE = "trade-block.json"
_TRADE_BLOCK_AGE = timedelta(hours=1)


def _pull_trade_block(lg, ctx) -> "list | None":
    """Pull and store the league's trade block. None when StatsPlus can't say."""
    try:
        ids = fetch_trade_block(lg["league_url"], leagues.statsplus_auth(lg))
    except (StatsPlusError, StatsPlusAuthError) as exc:
        print(f"[trade block {lg['id']}] {exc}", flush=True)
        return None
    path = ctx.snapshot_dir / _TRADE_BLOCK_FILE
    tmp = path.with_suffix(f".{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps({"fetched_at": _now_iso(), "player_ids": ids}))
    tmp.replace(path)
    return ids


def league_trade_block(league_id: str) -> list:
    """Ids of the players on the league's trade block: the stored one while
    it's fresh, else pulled (the stored one again if that fails)."""
    lg, ctx = _league_ctx(league_id)
    if not ctx.exists():
        return []
    stored, age = [], None
    try:
        hit = json.loads((ctx.snapshot_dir / _TRADE_BLOCK_FILE).read_text())
        stored = hit["player_ids"]
        age = datetime.now(timezone.utc) - datetime.fromisoformat(hit["fetched_at"])
    except (OSError, ValueError, KeyError):
        pass
    if age is not None and age < _TRADE_BLOCK_AGE:
        return stored
    if not lg.get("league_url") or not leagues.has_statsplus_auth(lg):
        return stored
    pulled = _pull_trade_block(lg, ctx)
    return stored if pulled is None else pulled


def league_snapshot_player(league_id: str, method: str, player_id):
    """One player's row of the league ranking - the player card off the Roster
    page. Served from the built-rows cache when it is warm; otherwise built from
    that player's stored result and snapshot row alone, so a cold process
    doesn't build all ~11k payloads to show one card. A stale run falls back to
    the full build (which re-scores it). None if the player isn't ranked."""
    lg, ctx = _league_ctx(league_id)
    if not ctx.exists():
        return None
    pid = str(player_id)
    key = (league_id, method, ranking_engine.current())
    stamp = _league_run_stamp(ctx, method)
    with _league_payload_lock:
        hit = _league_payload_cache.get(key)
    if stamp is None or (hit is not None and hit["stamp"] == stamp):
        rows = _league_built_rows(league_id, method)
        return next((r for r in rows if r["id"] == pid), None)

    row = results_store.load_result(results_store.LEAGUE, league_id, method, pid)
    if row is None:
        return None
    snap = raw_store.snapshot_row(league_id, pid)
    game_player = GamePlayers([snap]).game_players_by_id.get(pid) if snap else None
    meta = _snapshot_meta(snap, _team_display_names(ctx)) if snap else {}
    return _league_row_payload(
        row["model_rank"], row, game_player, meta, lg.get("league_url"),
        _source(None, league_id, method),
    )


def league_org_rankings(league_id: str) -> list:
    """Rank the league's farm systems against each other using the potential
    model - the web equivalent of `print_org_summaries.py`. Reuses the
    `(league, "potential")` built-rows cache, so this is cheap once the
    potential model has been scored for the snapshot once.

    Scoped to the league's `game_league_ids` when set, so a farm system from
    another in-game league in the same StatsPlus export isn't ranked in."""
    lg, ctx = _league_ctx(league_id)
    if not ctx.exists():
        return []
    rows = _league_built_rows(league_id, "potential")
    allowed = _allowed_org_ids(lg, ctx)
    if allowed is not None:
        rows = [r for r in rows if str(r.get("org_id") or "") in allowed]
    return org_rankings.summarize_orgs(rows, engine=ranking_engine.current())


def list_league_game_leagues(league_id: str) -> list:
    """The OOTP in-game leagues present in the stored snapshot - the option set
    for a league's `game_league_ids` config. Each entry carries a handful of org
    names so the user can tell which id is which without opening OOTP."""
    _, ctx = _league_ctx(league_id)
    if not ctx.exists():
        return []
    names = _team_display_names(ctx)
    by_league = league_snapshot.snapshot_summary(ctx).get("game_leagues", {})
    out = []
    for lid, bucket in by_league.items():
        # the teams' "City Nickname" over the plain ORG the snapshot wrote
        org_names = sorted(names.get(oid) or fallback for oid, fallback in bucket["orgs"].items())
        out.append({
            "id": int(lid),
            "org_count": len(bucket["orgs"]),
            "player_count": bucket["players"],
            "sample_orgs": org_names[:4],
        })
    # biggest league (most orgs) first - the "main" league a user usually wants
    out.sort(key=lambda x: (-x["org_count"], -x["player_count"], x["id"]))
    return out


# ------------------------------------------------------------ score breakdown
def _named(values) -> list:
    return [{"name": k, "value": v} for k, v in (values or {}).items()]


def _breakdown_payload(player_type: str, b: dict) -> dict:
    """The stored nested breakdown (scoring/runtime_components.py) in the
    GraphQL `ScoreBreakdown` shape. A side pruned for the player's type is null."""
    bat, pit, adj = b.get("batting"), b.get("pitching"), b.get("rank_adjust")

    def role(r):
        r = r or {}
        return {k: r.get(k) for k in ("model", "base_modifier", "pitch_mix", "hr_risk", "score")}

    batting = None
    if bat is not None:
        model = bat.get("model") or {}
        batting = {
            "batting_model": model.get("batting"),
            "running_model": model.get("running"),
            "position_model": model.get("overall"),
            "best_position_score": model.get("best_position_score"),
            "utility_bonus": model.get("utility_bonus"),
            "positions": [
                {"position": pos, "runs": v.get("runs"), "value": v.get("value"),
                 "floor": v.get("floor"), "covers": bool(v.get("covers"))}
                for pos, v in (bat.get("positions") or {}).items()
            ],
            "modifiers": {"modifiers": _named(bat.get("modifiers")), "total": bat.get("modifier_total")},
        }
    pitching = None
    if pit is not None:
        pitching = {
            "starter": role(pit.get("starter")),
            "reliever": role(pit.get("reliever")),
            "modifiers": {"modifiers": _named(pit.get("modifiers")), "total": pit.get("modifier_total")},
        }
    rank_adjust = None
    if adj:
        pre_rank = adj.get("pre_rank")
        rank_adjust = {
            "pre_rank": int(pre_rank) if pre_rank is not None else None,
            "pre_score": adj.get("pre_score"),
            "modifiers": _named(adj.get("modifiers")),
        }
    legacy = {**(bat or {}).get("legacy", {}), **(pit or {}).get("legacy", {}), **b.get("legacy", {})}
    return {
        "player_type": player_type,
        "batting": batting,
        "pitching": pitching,
        "rank_adjust": rank_adjust,
        "legacy": _named(legacy),
    }


def player_splits(source: dict, player_id):
    """vs-L / vs-R overalls for one live-league player (see `scoring/splits.py`).
    None for a draft class (OOTP's export has no splits), a player not in the
    snapshot, or a snapshot pulled before splits were stored."""
    league_id = (source or {}).get("league_id")
    if not league_id:
        return None
    _, ctx = _league_ctx(league_id)
    row = raw_store.snapshot_row(ctx.league_id, player_id)
    if row is None:
        return None
    row["G/F"] = league_snapshot.coerce_gf(row.get("G/F"))
    scored = score_splits(GamePlayer(row), league_id)
    if scored is None:
        return None
    return {"combined": scored["combined"], "vs_l": scored["vL"], "vs_r": scored["vR"]}


def player_breakdown(source: dict, player_id):
    """How one player's score was built, from the stored ranking `source` names
    (a row's `source`: a class, or a league + method, and the engine - the
    request's when it doesn't say)."""
    source = source or {}
    method = source.get("method")
    try:
        engine = ranking_engine.validate(source.get("engine") or ranking_engine.current())
    except ValueError as exc:
        raise InvalidInput(str(exc)) from exc
    if source.get("class_name"):
        ctx = _ctx(source["class_name"])
        scope, scope_id, method = results_store.CLASS, ctx.name, method or ctx.ranking_method
    elif source.get("league_id"):
        _league_ctx(source["league_id"])
        if method not in league_snapshot.LEAGUE_RANKING_METHODS:
            raise InvalidInput(f"League rankings are {league_snapshot.LEAGUE_RANKING_METHODS}, not {method!r}.")
        scope, scope_id = results_store.LEAGUE, source["league_id"]
    else:
        raise InvalidInput("A ranking source needs a className or a leagueId.")
    found = results_store.load_breakdown(scope, scope_id, method, player_id, engine)
    if not found:
        return None
    player_type, breakdown, ledger = found
    info = results_store.run_info(scope, scope_id, method, engine) or {}
    roles = ((breakdown.get("pitching") or {}).get("value") or {})
    side = (ledger or {}).get("side")
    return {
        **_breakdown_payload(player_type, breakdown),
        "engine": engine,
        "unit": (info.get("manifest") or {}).get("unit"),
        "ledger": _ledger_payload(ledger),
        "role": (ledger or {}).get("role"),
        "role_war": [{"name": n, "value": roles[k]} for n, k in (("SP", "starter_war"), ("RP", "reliever_war"))
                     if roles.get(k) is not None],
        "role_era": [{"name": n, "value": roles[k]} for n, k in (("SP", "starter_era"), ("RP", "reliever_era"))
                     if roles.get(k) is not None],
        **_splits_payload(breakdown, side),
    }


def _splits_payload(breakdown, side) -> dict:
    """v2: the side he's judged on, against each hand - a hitter's wRC+ vs
    LHP / RHP (his splits, or the expected ones for his hand), a pitcher's ERA
    vs LHB / RHB in the role he's valued in (his splits, or estimated from his
    hand, slot and pitches)."""
    v = ((breakdown.get(side) or {}).get("value") or {}) if side else {}
    if side == "batting" and v.get("wrc_vl") is not None:
        return {"splits": [{"name": "vs LHP", "value": v["wrc_vl"]}, {"name": "vs RHP", "value": v["wrc_vr"]}],
                "split_stat": "wRC+", "splits_expected": bool(v.get("splits_expected"))}
    if side == "pitching" and v.get("era_vl") is not None:
        return {"splits": [{"name": "vs LHB", "value": v["era_vl"]}, {"name": "vs RHB", "value": v["era_vr"]}],
                "split_stat": "ERA", "splits_expected": bool(v.get("splits_expected"))}
    return {"splits": [], "split_stat": None, "splits_expected": False}


def _ledger_payload(ledger) -> list:
    """A stored ledger as GraphQL `LedgerLine`s; `counted` is whether the line
    adds to the score (combined lines, and the side the player is judged on)."""
    if not ledger:
        return []
    side = ledger.get("side")
    out = []
    for stage, label, delta, line_side, *detail in ledger.get("lines") or []:
        stat, note = detail or (None, None)
        out.append({"stage": stage, "label": label, "delta": delta, "side": line_side,
                    "counted": line_side is None or line_side == side, "stat": stat, "note": note})
    return out


# --------------------------------------------------------- custom trade lists
#
# Named, per-league lists of trade targets. `web/trade_lists.py` is plain table
# CRUD; the one call that does real work is `trade_list_players`, which resolves
# each entry against the current league snapshot for live model scores / ratings
# and falls back to the entry's add-time denormalized fields when a player has
# left the snapshot.

# Established veterans are only in the `overall` ranking (the `potential` ranking
# is rookies-only), so an entry is resolved against both and whichever hits wins;
# `potential` is preferred for a rookie-eligible target.
_TRADE_LIST_METHODS = ("potential", "overall")


def _trade_list_payload(lst: dict) -> dict:
    entries = lst.get("entries") or []
    return {
        "id": lst.get("id"),
        "name": lst.get("name"),
        "entry_count": len(entries),
        "entry_ids": [e["playerId"] for e in entries],
        "created_at": lst.get("createdAt"),
    }


def _entry_denorm(ctx, player_id: str) -> dict:
    """Add-time snapshot capture (name / position / org) stored on an entry so it
    still renders after the player leaves the snapshot. Empty when the player is
    not in the current snapshot (or there is no snapshot)."""
    r = raw_store.snapshot_row(ctx.league_id, player_id)
    if r is None:
        return {}
    org_id = (r.get("snap_org_id") or "").strip()
    return {
        "name": (r.get("Name") or "").strip(),
        "position": (r.get("POS") or "").strip(),
        "org": _team_display_names(ctx).get(org_id)
        or (r.get("ORG") or "").strip()
        or None,
    }


def list_trade_lists(league_id: str) -> list:
    _league_ctx(league_id)  # 404 for an unknown league
    return [_trade_list_payload(x) for x in trade_lists.lists_for_league(league_id)]


def create_trade_list(league_id: str, name: str) -> dict:
    _league_ctx(league_id)
    try:
        return _trade_list_payload(trade_lists.create_list(league_id, name))
    except ValueError as exc:
        raise InvalidInput(str(exc)) from exc


def rename_trade_list(league_id: str, list_id: str, name: str) -> dict:
    _league_ctx(league_id)
    try:
        return _trade_list_payload(trade_lists.rename_list(league_id, list_id, name))
    except ValueError as exc:
        raise InvalidInput(str(exc)) from exc


def delete_trade_list(league_id: str, list_id: str) -> str:
    _league_ctx(league_id)
    try:
        return trade_lists.delete_list(league_id, list_id)
    except ValueError as exc:
        raise InvalidInput(str(exc)) from exc


def add_to_trade_list(
    league_id: str, list_id: str, player_id: str, priority=None, note=None
) -> dict:
    _, ctx = _league_ctx(league_id)
    try:
        lst = trade_lists.add_entry(
            league_id,
            list_id,
            player_id,
            priority=priority,
            note=note,
            denorm=_entry_denorm(ctx, player_id),
        )
    except ValueError as exc:
        raise InvalidInput(str(exc)) from exc
    return _trade_list_payload(lst)


def remove_from_trade_list(league_id: str, list_id: str, player_id: str) -> dict:
    _league_ctx(league_id)
    try:
        lst = trade_lists.remove_entry(league_id, list_id, player_id)
    except ValueError as exc:
        raise InvalidInput(str(exc)) from exc
    return _trade_list_payload(lst)


def set_trade_list_entry(
    league_id: str, list_id: str, player_id: str, priority=None, note=None
) -> dict:
    _league_ctx(league_id)
    try:
        lst = trade_lists.set_entry(
            league_id, list_id, player_id, priority=priority, note=note
        )
    except ValueError as exc:
        raise InvalidInput(str(exc)) from exc
    return _trade_list_payload(lst)


def _stale_entry_payload(league_id: str, entry: dict) -> dict:
    """A RankedPlayer-shaped row for an entry whose player is no longer in the
    snapshot: identity from the denormalized fields, every score / rating null.
    Its `source` points at the league's overall ranking, where `playerBreakdown`
    finds nothing for it."""
    row = {
        "id": entry["playerId"],
        "name": entry.get("name") or f"Player {entry['playerId']}",
        "position": entry.get("position") or "",
    }
    source = _source(None, league_id, "overall")
    payload = _player_payload(0, row, None, None, source)
    payload["org"] = entry.get("org") or None
    return payload


def trade_list_players(league_id: str, list_id: str) -> dict:
    """Resolve a trade list's entries against the current league snapshot. Rows
    carry live model scores / ratings plus the per-entry `note` / `priority`;
    `stale: true` marks a player who has left the snapshot (rendered from the
    add-time denormalized fields). Sorted by priority, then model score desc."""
    lst = trade_lists.get_list(league_id, list_id)
    if lst is None:
        raise NotFound(f"Trade list {list_id!r} not found.")
    _, ctx = _league_ctx(league_id)
    entries = lst.get("entries") or []

    built = {}
    if ctx.exists():
        for method in _TRADE_LIST_METHODS:
            for row in _league_built_rows(league_id, method):
                built.setdefault(row["id"], row)

    rows = []
    for entry in entries:
        pid = entry["playerId"]
        hit = built.get(pid)
        if hit is not None:
            payload = dict(hit)
            payload["stale"] = False
        else:
            payload = _stale_entry_payload(league_id, entry)
            payload["stale"] = True
        payload["note"] = entry.get("note") or ""
        payload["priority"] = entry.get("priority")
        rows.append(payload)

    rows.sort(
        key=lambda p: (
            trade_lists.priority_rank(p.get("priority")),
            -(p.get("model_score") or 0),
        )
    )
    return {"rows": rows, "total_records": len(rows)}


def _evict_league_payload_cache(league_id: str) -> None:
    with _league_payload_lock:
        for cache in (_league_payload_cache, _org_payload_cache):
            for key in [k for k in cache if k[0] == league_id]:
                del cache[key]


# A league refresh (StatsPlus pull + rebuild + both models + the roster solve)
# takes minutes, so it runs in the background and the page polls
# `leagueRefreshStatus`. The job's state lives in `refresh_jobs`, so navigating
# away and back re-attaches to the same run instead of losing the progress
# indicator.
#
# Refreshes share one queue across every league, worked by a single thread:
# prod has one vCPU, so two at once only split it and each finishes
# later than it would have waiting its turn (and the wake-up season check can
# start one per league at once). A job waiting its turn reads as "running" with
# a "Queued…" line and no `started_at` - its clock starts when the worker takes it.
_refresh_queue: "queue.Queue[str]" = queue.Queue()
_refresh_live: "set[str]" = set()  # queued or running in this process
_refresh_worker: "threading.Thread | None" = None
_refresh_lock = threading.Lock()

_JOB_COLUMNS = ("state", "started_at", "finished_at", "error", "progress")
_QUEUED = "Queued…"
_CONTACTING = "Contacting StatsPlus…"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# Backstop for a worker that is alive but stuck: a job still "running" this long
# after the worker took it is reported as failed so the page can offer a retry.
_REFRESH_MAX_AGE = timedelta(minutes=20)


def _load_job(league_id: str) -> dict:
    row = db.query_one(
        f"SELECT {', '.join(_JOB_COLUMNS)} FROM refresh_jobs WHERE league_id = ?",
        (league_id,),
    )
    return dict(row) if row else {}


def _save_job(league_id: str, **fields) -> None:
    """Upsert the job row; columns not in `fields` keep their stored value (or
    NULL on insert)."""
    cols = ["league_id", *fields]
    db.execute(
        f"INSERT INTO refresh_jobs ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))}) "
        "ON CONFLICT(league_id) DO UPDATE SET "
        + ", ".join(f"{k} = excluded.{k}" for k in fields),
        (league_id, *fields.values()),
    )


def _job_is_stale(league_id: str, job: dict) -> bool:
    """A "running" job this process isn't working or holding in its queue (the
    machine was stopped / restarted mid-run), or that has run implausibly long."""
    if not job or job.get("state") != "running":
        return False
    if league_id not in _refresh_live:
        return True
    if _refresh_worker is None or not _refresh_worker.is_alive():
        return True
    started = job.get("started_at")
    if not started:
        return False  # still waiting its turn
    try:
        when = datetime.fromisoformat(started)
    except ValueError:
        return True
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - when > _REFRESH_MAX_AGE


def _refresh_status(league_id: str) -> dict:
    with _refresh_lock:
        job = _load_job(league_id)
        stale = _job_is_stale(league_id, job)
    state = job.get("state", "idle")
    error = job.get("error")
    if stale:
        state = "error"
        error = "The refresh was interrupted before it finished. Try again."
    return {
        "league_id": league_id,
        "state": state,
        "started_at": job.get("started_at"),
        "finished_at": job.get("finished_at"),
        "error": error,
        "progress": job.get("progress") if state == "running" else None,
        "snapshot": league_snapshot_payload(league_id),
    }


def _set_refresh_progress(league_id: str, message: str) -> None:
    """Stash a human-readable progress line on the in-flight job so the polling
    page can show what the refresh is doing right now, and echo it to stdout so
    the same status shows up in the prod log stream."""
    print(f"[league refresh {league_id}] {message}", flush=True)
    db.execute(
        "UPDATE refresh_jobs SET progress = ? WHERE league_id = ? AND state = 'running'",
        (message, league_id),
    )


def league_refresh_status(league_id: str) -> dict:
    _league_ctx(league_id)  # 404 for an unknown league
    return _refresh_status(league_id)


def _run_league_refresh(league_id: str) -> None:
    db.execute(
        "UPDATE refresh_jobs SET started_at = ? WHERE league_id = ?", (_now_iso(), league_id)
    )
    _set_refresh_progress(league_id, _CONTACTING)
    try:
        _refresh_league_snapshot_sync(league_id)
        state, error = "done", None
        print(f"[league refresh {league_id}] done", flush=True)
    except Exception as exc:  # surface any failure to the poller
        state, error = "error", str(exc)
        print(f"[league refresh {league_id}] error: {exc}", flush=True)
    # settle the row and leave the live set together, so a refresh started in
    # between can't be dropped from it (or read as interrupted)
    with _refresh_lock:
        try:
            _save_job(league_id, state=state, error=error, finished_at=_now_iso())
        finally:
            _refresh_live.discard(league_id)


def _refresh_worker_loop() -> None:
    while True:
        league_id = _refresh_queue.get()
        try:
            _run_league_refresh(league_id)
        except Exception as exc:  # never let one job take the worker down
            print(f"[league refresh {league_id}] worker: {exc}", flush=True)
            with _refresh_lock:
                _refresh_live.discard(league_id)
        finally:
            _refresh_queue.task_done()


def _ensure_refresh_worker() -> None:
    """Start the queue's worker if it isn't running. Call under `_refresh_lock`."""
    global _refresh_worker
    if _refresh_worker is None or not _refresh_worker.is_alive():
        _refresh_worker = threading.Thread(
            target=_refresh_worker_loop, name="league-refresh", daemon=True
        )
        _refresh_worker.start()


def start_league_refresh(league_id: str) -> dict:
    lg, _ = _league_ctx(league_id)
    with _refresh_lock:
        job = _load_job(league_id)
        in_flight = league_id in _refresh_live or (
            job.get("state") == "running" and not _job_is_stale(league_id, job)
        )
        if not in_flight:
            if lg.get("league_url"):
                waiting = bool(_refresh_live)  # another league holds the worker
                _save_job(
                    league_id, state="running", finished_at=None, error=None,
                    started_at=None if waiting else _now_iso(),
                    progress=_QUEUED if waiting else _CONTACTING,
                )
                _refresh_live.add(league_id)
                _ensure_refresh_worker()
                _refresh_queue.put(league_id)
                if waiting:
                    print(f"[league refresh {league_id}] {_QUEUED}", flush=True)
            else:
                _save_job(
                    league_id, state="running", started_at=_now_iso(), finished_at=None,
                    error=None, progress=_CONTACTING,
                )
    if in_flight:
        return _refresh_status(league_id)  # already in flight - just report it

    if not lg.get("league_url"):
        _save_job(
            league_id,
            state="error",
            finished_at=_now_iso(),
            error=f"League {lg['name']!r} has no StatsPlus URL. Add one on the Settings page.",
        )
    return _refresh_status(league_id)


async def refresh_league_snapshot(league_id: str):
    """Kick off a background refresh and return its status immediately."""
    return await anyio.to_thread.run_sync(start_league_refresh, league_id)


_METHOD_LABELS = {"overall": "Current", "potential": "Prospects"}


def _refresh_league_snapshot_sync(league_id: str):
    lg, ctx = _league_ctx(league_id)
    if not lg.get("league_url"):
        raise InvalidInput(
            f"League {lg['name']!r} has no StatsPlus URL. Add one on the Settings page."
        )
    if not leagues.has_statsplus_auth(lg):
        raise InvalidInput(
            f"League {lg['name']!r} has no StatsPlus API token. Add one on "
            f"the Settings page (edit the league)."
        )

    def _phase(msg):
        _set_refresh_progress(league_id, msg)

    league_snapshot.fetch_and_build(
        lg, auth=leagues.statsplus_auth(lg), on_phase=_phase
    )
    _evict_league_payload_cache(league_id)
    _pull_trade_block(lg, ctx)
    total = league_snapshot_payload(league_id).get("player_count") or 0
    # Score both rankings now, inside this background job, so the league overview
    # only ever reads a stored run and never blocks a request on a full model run.
    methods = league_snapshot.LEAGUE_RANKING_METHODS
    for i, method in enumerate(methods, 1):
        label = _METHOD_LABELS.get(method, method)
        step = f"model {i} of {len(methods)}"

        def _progress(done, _label=label, _step=step):
            _set_refresh_progress(league_id, _scoring_line(_label, done, total, _step))

        _set_refresh_progress(league_id, f"Scoring {label} ({step})…")
        try:
            league_snapshot.ranked_rows(ctx, method, progress=_progress)
        except Exception:  # a transient scorer failure shouldn't fail the refresh
            pass
    # the league's roster solve (Roster WAR) waits for its button: ~100s of
    # CPU a refresh otherwise
    return league_snapshot_payload(league_id)


def collect_season_snapshots() -> dict:
    """Make sure every league has this season's ratings snapshot and its farm
    snapshots so far (see `league_snapshot.archive_season_snapshot` and
    `archive_farm_snapshot`). Runs when the app wakes up:
    the stored snapshot is archived if it already qualifies; otherwise, once
    the league's in-game date is past one that's missing, the normal
    refresh is started, and it archives as it builds. Returns
    `{league_id: [what happened, ...]}`."""
    out = {}
    for lg in leagues.load_leagues():
        league_id = lg["id"]
        ctx = league_snapshot.LeagueSnapshotContext(league_id)
        notes = out.setdefault(league_id, [])
        stored = (ctx.load_meta() or {}).get("league_date")
        if league_snapshot.archive_season_snapshot(ctx, stored):
            notes.append(f"archived the stored {stored} snapshot")
        if league_snapshot.archive_farm_snapshot(ctx, stored):
            notes.append(f"kept the stored {stored} snapshot for the farm history")
        if not lg.get("league_url") or not leagues.has_statsplus_auth(lg):
            notes.append("no StatsPlus login")
            continue
        try:
            current = fetch_league_date(lg["league_url"], leagues.statsplus_auth(lg))
        except (StatsPlusError, StatsPlusAuthError) as exc:
            notes.append(f"couldn't check the in-game date: {exc}")
            continue
        season = league_snapshot.season_snapshot_due(current)
        slot = league_snapshot.farm_slot(current)
        due = []
        if season is not None and not ctx.has_season_snapshot(season):
            due.append(f"{season} season")
        if slot is not None and slot not in ctx.farm_snapshots():
            due.append(f"{slot} farm")
        if due:
            start_league_refresh(league_id)
            notes.append(f"refreshing for the {' and '.join(due)} snapshot ({current})")
    return out


def _collect_season_snapshots_logged() -> None:
    try:
        for league_id, notes in collect_season_snapshots().items():
            for note in notes:
                print(f"[season snapshot {league_id}] {note}", flush=True)
    except Exception as exc:  # best effort - never take the app down over it
        print(f"[season snapshot] skipped: {exc}", flush=True)


def start_season_snapshot_collection() -> None:
    """Run `collect_season_snapshots` on a background thread (app startup)."""
    threading.Thread(target=_collect_season_snapshots_logged, daemon=True).start()


async def check_league_snapshot_freshness(league_id: str):
    return await anyio.to_thread.run_sync(_check_league_snapshot_freshness_sync, league_id)


def _check_league_snapshot_freshness_sync(league_id: str) -> dict:
    """Is the stored snapshot still current? Cheap unless the snapshot is more
    than a day old, in which case the league's in-game date (`GET /api/date/`) is
    checked: an advance since the snapshot was pulled -> `stale: True`, and the
    caller (the league page) refreshes. A match just quiets the check for a day."""
    lg, ctx = _league_ctx(league_id)
    snap = league_snapshot_payload(league_id)
    idle = {"snapshot": snap, "stale": False, "checked": False, "league_date": None}
    if snap is None:
        return idle

    age = league_snapshot.snapshot_age(ctx)
    if age is not None and age < league_snapshot.STALE_AFTER:
        return idle
    if not lg.get("league_url") or not leagues.has_statsplus_auth(lg):
        return idle
    try:
        current = fetch_league_date(lg["league_url"], leagues.statsplus_auth(lg))
    except (StatsPlusError, StatsPlusAuthError):
        return idle  # can't check now; keep serving what we have

    stored = (ctx.load_meta() or {}).get("league_date")
    if stored and current == stored:
        league_snapshot.touch_checked(ctx, current)
        return {"snapshot": snap, "stale": False, "checked": True, "league_date": current}
    return {"snapshot": snap, "stale": True, "checked": True, "league_date": current}
