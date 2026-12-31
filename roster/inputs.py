"""The roster optimizer's per-player inputs (plans/roster-optimizer-plan.md,
step 1): the value model's parts on current ratings, before anything the
roster decides for itself.

The ranking's value folds in the platoon line (share of starts by side), the
utility credit, the league's spot prices and a reliever's matchups. The
roster decides each of those itself - two lineups, backup slots, the 26 it
fills, the bullpen's left-handed pockets - so they're left out here:

    hitter    full-season WAR at each position he can start (floor factor
              above 0, or DH) against each pitcher hand: batting by side
              (calibrated wRC+ vs LHP / vs RHP) + fielding with its position
              adjustment + baserunning + the position-player allowance; and
              the positions he `covers` as a backup (clears the floors and
              fields within COVER_RUNS of average)
    pitcher   starter WAR (innings by stamina, his `sp` matchups in, 0 when
              he can't start) and his relief ERA against LHB and RHB, plus
              his Control floor (pitchers.py applies it above replacement),
              and his ERA as a starter, overall and by hand, for the page

They're read off the value stage run on the full-time profile (no league
replacement), so a player is valued here exactly as the card values him.
"""
import csv
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from league_snapshot import GamePlayer, coerce_gf
from ranking import fielding_talent, value
from ranking.profiles import CURRENT_FULL_TIME as FULL_TIME
from ranking.ratings import RatingsView
from ranking.stages.talent import Talent
from ranking.stages.value import Value
from ranking.state import PlayerState
from scoring.runtime_components import get_runtime_components, runtime_components_scope

HANDS = ("vR", "vL")   # the opposing starter's hand
POSITIONS = (*fielding_talent.POSITIONS, fielding_talent.DH)
PITCHER_POSITIONS = ("SP", "RP", "CL", "P")


@dataclass
class Status:
    """Where he is on the depth chart today, from the snapshot's roster
    columns (league_snapshot.SNAPSHOT_META_FIELDS)."""
    active: bool = False        # on the big-league club's active roster
    on_40: bool = False
    role: str = ""              # OOTP's staff role: SP / RP / CL
    injury_days: int = 0        # days until he's back
    on_il: bool = False


def status(row) -> Status:
    on_club = bool(row.get("snap_team_id")) and row.get("snap_team_id") == row.get("snap_org_id")
    try:
        days = int(row.get("injury_days") or 0)
    except ValueError:
        days = 0
    return Status(on_club and row.get("is_active") == "1", row.get("on_40_man") == "1",
                  row.get("pitcher_role") or "", days, row.get("on_il") == "1")


def has_status(rows) -> bool:
    """Whether the snapshot carries the roster columns (pulled since they
    were added)."""
    return any(r.get("is_active") for r in rows)


@dataclass
class Hitter:
    id: str
    name: str
    level: str
    age: int
    bats: str
    position: str               # his best position, as the card has it
    wrc: dict                   # {hand: calibrated wRC+}
    batting: dict               # {hand: batting WAR, a full season}
    fielding: dict              # {position he can start: fielding WAR, a full season}
    running: float
    allowance: float
    covers: frozenset           # positions he can back up
    on_base: dict = field(default_factory=dict)   # {hand: Eye + Contact}, the leadoff read
    status: Status = field(default_factory=Status)
    # the batting order's reads (roster/lineup.py): {hand: per-PA events}
    # from the hitter talent model, and his Speed and baserunning (RUN)
    events: dict = field(default_factory=dict)
    speed: int = 50
    running_rating: int = 50
    pa: float = 600.0           # the full season `batting` is over

    def war(self, position, hand) -> float:
        """A full season at `position` against `hand`."""
        return self.batting[hand] + self.fielding[position] + self.running + self.allowance


@dataclass
class Pitcher:
    id: str
    name: str
    level: str
    age: int
    throws: str
    stamina: int
    starter_war: float          # 0 when he can't start
    era: dict                   # relief ERA {"LHB" | "RHB": ...}
    floor: float = 1.0          # his Control floor (ranking/value.py control_floor)
    status: Status = field(default_factory=Status)
    # his ERA as a starter {"all" | "LHB" | "RHB": ...}, empty when he can't start
    starter_era: dict = field(default_factory=dict)


def csv_rows(path) -> list:
    """A snapshot CSV's rows (the CLI and the fitting; the app reads raw_store)."""
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def org_rows(rows, org) -> list:
    """`org`'s players among the snapshot `rows`, every level, amateurs out."""
    return [r for r in rows
            if r.get("snap_org_id") and int(float(r["snap_org_id"])) == int(org) and r.get("is_amateur") != "1"]


def league_orgs(snapshot_dir: Path, min_players: int = 26) -> dict:
    """{org id: name} for the top-level clubs fielding at least `min_players`
    players in the snapshot (the CLI's stand-in for the web's org list)."""
    with open(Path(snapshot_dir) / "teams.csv", newline="") as f:
        teams = {int(r["ID"]): f"{r['Name']} {r['Nickname']}".strip() for r in csv.DictReader(f)
                 if r.get("Parent Team ID") in ("0", "")}
    counts = {}
    with open(Path(snapshot_dir) / "players.csv", newline="") as f:
        for r in csv.DictReader(f):
            if r.get("snap_org_id") and r.get("is_amateur") != "1":
                org = int(float(r["snap_org_id"]))
                counts[org] = counts.get(org, 0) + 1
    return {o: n for o, n in teams.items() if o and counts.get(o, 0) >= min_players}


def resolve_org(snapshot_dir: Path, org: str) -> tuple:
    """(org id, its name) for an id or a team name ("Arizona", "Diamondbacks",
    "Arizona Diamondbacks")."""
    with open(Path(snapshot_dir) / "teams.csv", newline="") as f:
        teams = {r["ID"]: f"{r['Name']} {r['Nickname']}".strip() for r in csv.DictReader(f)
                 if r.get("Parent Team ID") in ("0", "")}
    if org.isdigit():
        if org not in teams:
            raise SystemExit(f"no org {org} in {snapshot_dir}")
        return int(org), teams[org]
    found = [(i, n) for i, n in teams.items() if org.lower() in n.lower()]
    if len(found) != 1:
        options = ", ".join(f"{i} {n}" for i, n in sorted(found or teams.items(), key=lambda t: int(t[0])))
        raise SystemExit(f"{'no' if not found else 'more than one'} org matches {org!r}: {options}")
    return int(found[0][0]), found[0][1]


def read(rows, league=None) -> tuple:
    """([Hitter], [Pitcher]) for snapshot `rows`: each player on the side he's
    valued on, by `league`'s own fitted models where it has them
    (ranking/artifacts.py)."""
    players, by_id = [], {}
    for r in rows:
        r = dict(r)
        r["G/F"] = coerce_gf(r.get("G/F"))
        players.append(GamePlayer(r))
        by_id[str(r.get("ID"))] = r
    stage = Value(FULL_TIME, league=league)
    with runtime_components_scope():
        states = [PlayerState(p) for p in players]
        Talent(FULL_TIME, league=league).run(states, FULL_TIME)
        stage.run(states, FULL_TIME)
        hitters, pitchers = [], []
        for s in states:
            # his listed position, unless his other side is worth more and
            # above replacement (a two-way player; a kid below replacement
            # both ways stays where he's listed)
            pitcher = s.player.position in PITCHER_POSITIONS
            own, other = (s.pitching, s.batting) if pitcher else (s.batting, s.pitching)
            if other.score > max(own.score, 0.0):
                pitcher = not pitcher
            if pitcher:
                if p := _pitcher(stage, s):
                    pitchers.append(p)
            elif h := _hitter(stage, s):
                hitters.append(h)
    for x in (*hitters, *pitchers):
        x.status = status(by_id.get(x.id, {}))
    return hitters, pitchers


def _hitter(stage, state):
    reads = stage.hitter_reads(state)
    if reads is None:
        return None
    model, cal, player = stage.model, stage.model.calibrated, state.player
    sides = reads["sides"] or {"vL": reads["wrc"], "vR": reads["wrc"]}
    wrc = {h: float(cal("wrc_plus", sides[h])) for h in HANDS}
    pa, per_pa = model.hitter_pa, stage.hitting_model.mlb_runs_per_pa
    parts = {h: model.hitting((wrc[h] / 100 - 1) * per_pa * pa, 0.0, 0.0) for h in HANDS}
    batting = {h: parts[h]["batting"] for h in HANDS}
    # the allowance rides every position and hand, and so does the low-OVR line
    allowance = parts["vR"]["allowance"] + stage.low_ovr_war(player)
    running = model.hitting(0.0, 0.0, float(cal("baserunning", reads["baserunning"])) * pa / 600)["running"]
    adjustment = stage.fielding_model.position_adjustment
    fielding = {fielding_talent.DH: model.hitting(0.0, model.fielding_value(0.0, stage.fielding_model.dh_adjustment), 0.0)["fielding"]}
    covers = set()
    for pos, (raw, floor) in (state.fitted["fielding"].positions or {}).items():
        if floor <= 0:
            continue
        runs = float(model.fielding_runs(raw, pos))
        fielding[pos] = model.hitting(0.0, float(model.fielding_value(runs, adjustment[pos])), 0.0)["fielding"]
        # FieldingTalent.covers: clears every floor (so these runs are unfloored)
        if floor >= 1 and raw >= fielding_talent.COVER_RUNS:
            covers.add(pos)
    on_base = {}
    for h in HANDS:
        split = player.with_split(h) or player
        on_base[h] = (split.eye_ovr or 0) + (split.contact_ovr or 0)
    return Hitter(str(player.id), player.name, player.level, player.age, RatingsView.bats(player),
                  state.fitted["fielding"].best_position, wrc, batting, fielding, running, allowance,
                  frozenset(covers), on_base, events=_events(stage.hitting_model, player),
                  speed=player.speed or 50, running_rating=player.running_ability or 50, pa=float(pa))


def _events(model, player) -> dict:
    """{hand: per-PA events} against each pitcher hand: his splits, else the
    expected ones for his batting hand, else his combined ratings both ways."""
    view = RatingsView(FULL_TIME.ratings)
    sides = view.hitting_splits(player)
    if sides is None:
        combined = view.hitting(player)
        if combined is None:
            return {}
        bats = view.bats(player)
        if bats:
            expected = model.expected_sides({k: np.array([v], dtype=float) for k, v in combined.items()}, [bats])
            sides = {s: {k: float(v[0]) for k, v in expected[s].items()} for s in ("vL", "vR")}
        else:
            sides = {"vL": combined, "vR": combined}
    speed = player.speed or 50
    return {h: {k: float(np.asarray(v).reshape(-1)[0]) for k, v in model.events(sides[h], speed).items()} for h in HANDS}


def _pitcher(stage, state):
    if state.fitted["pitching"] is None:
        return None
    player = state.player
    parts = (get_runtime_components(player.id) or {}).get("pitching", {}).get("value", {})
    blended = parts.get("reliever_era", state.rp_era)
    era = {"LHB": parts.get("rp_era_vl", blended), "RHB": parts.get("rp_era_vr", blended)}
    starter = parts.get("starter_era")
    starter_era = {} if starter is None else {
        "all": starter, "LHB": parts.get("sp_era_vl", starter), "RHB": parts.get("sp_era_vr", starter)}
    return Pitcher(str(player.id), player.name, player.level, player.age, RatingsView.throws(player),
                   stage.ratings.stamina(player), parts.get("starter_war", 0.0), era,
                   value.control_floor(stage.ratings.control(player)), starter_era=starter_era)
