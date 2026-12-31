"""Each club's strength in runs, from its roster solve (plans/season-sim-plan.md,
layer 1): what a game needs to know, read once so a sim never re-solves.

    offense    runs a game his lineup scores against each starter hand: the
               batting-order Markov game (roster/lineup.py) of the best order,
               against a league-average starter and the opponent's matchup pen
    rotation   the five starters: hand, ERA as a starter, innings a start by
               stamina (ranking/value.py's workload fit)
    pen        the bullpen's ERA, the 8 relievers alike, at the share of
               left-handed batters their spots face
    defense    the lineups' fielding, in runs a game (each position's runs
               with its position adjustment: the same nine adjustments for
               every club, so they cancel once the league is centered)

All are on the talent models' own scale. How they turn into runs on the
field (and runs into wins) is fit against the game log (season/fit.py), not
assumed.

For injuries (season/injuries.py), each club also carries its players whose
absence moves those numbers, each against the next man up:

    a regular      runs a game he adds over the best hitter left at his
                   position (bench or call-up), at bat and in the field,
                   in each lineup he's in
    a starter      his rotation slot; `depth`, the starters who'd take a
                   slot over, in order (roster/pitchers.py rotation_next)
    a reliever     the pen ERA he saves over the best arm off the 26
    hurt, off the 26   back on his return date: what he adds then (over the
                   regular at his best spot, the worst starter, the worst
                   reliever)
"""
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ranking import value
from roster import lineup as lineup_program
from roster import pitchers as pitcher_program
from roster import plan as roster_plan
from roster.hitters import HAND_WEIGHT
from roster.inputs import read
from roster.league import rows_by_org

HANDS = lineup_program.HANDS   # the opposing starter's hand
FULL_GAME = 9.0
# ERA of a pitcher slot nobody fills (a hole in the rotation or pen): a
# replacement arm, about Control-30 bad
HOLE_ERA = 6.0


@dataclass
class Starter:
    id: str
    name: str
    hand: str           # "vR" / "vL": the hand a lineup faces
    era: float
    innings: float      # a start


@dataclass
class Team:
    org: int
    name: str
    offense: dict                       # {starter hand: runs a game}
    rotation: list                      # [Starter], best first
    pen: float                          # ERA
    defense: float                      # fielding runs a game (adjustments in)
    war: float = 0.0                    # Roster WAR, for reference
    parts: dict = field(default_factory=dict)   # {"hitter" | "starter" | "reliever": WAR}
    players: list = field(default_factory=list)  # [Injury]: who moves the numbers when out
    depth: list = field(default_factory=list)    # [Starter]: who takes a rotation slot over

    @staticmethod
    def from_dict(d) -> "Team":
        d = dict(d)
        d["rotation"] = [Starter(**s) for s in d["rotation"]]
        d["depth"] = [Starter(**s) for s in d.get("depth", [])]
        d["players"] = [Injury(**x) for x in d.get("players", [])]
        return Team(**d)


@dataclass
class Injury:
    """One player as the injury draws see him. Values are what the club
    loses while he's out (for one `back` from injury: gains once he's back),
    all in the profile's units: `off` {hand: runs a game}, `field` fielding
    runs a game, `pen` the pen's ERA. A starter's is his `slot`, the depth
    chart taking it over; one coming back takes slot `slot` with `starter`."""
    id: str
    name: str
    side: str                       # "H" / "P"
    prone: int                      # season/injuries.PRONE index
    days: int = 0                   # out today
    back: bool = False              # off the profile today, back on his return date
    off: dict = field(default_factory=dict)
    field: float = 0.0
    pen: float = 0.0
    slot: int = -1
    starter: dict = None            # back: his Starter


def _innings(model, stamina) -> float:
    per = model.workloads["ip_per_start"]
    return max(1.0, min(FULL_GAME, per["intercept"] + per["per_stamina"] * stamina))


def _hand(throws) -> str:
    return "vL" if (throws or "").upper().startswith("L") else "vR"


def profile(org, name, plan, model=None, offense=None, prone=None, page=None) -> Team:
    """`plan` a roster/plan.py Plan. `offense` ({hand: runs a game}) when the
    best orders' runs are already known (a stored Roster page has them),
    else they're searched here (about 0.6s a lineup). `prone` {player id:
    Prone}; `page` the plan's Roster page, for its rotation depth (else it's
    solved here)."""
    model = model or value.load()
    offense = dict(offense or {})
    defense = 0.0
    for hand in HANDS:
        lineup = plan.lineups.lineups.get(hand) or []
        if hand not in offense:
            offense[hand] = lineup_program.best(lineup, hand)["runs"] if len(lineup) >= 2 else 0.0
        fielding_war = sum(x.fielding.get(pos, 0.0) for pos, x in lineup)
        defense += HAND_WEIGHT[hand] * fielding_war / model.hitter["per_defense_run"] / lineup_program.GAMES
    rotation = [Starter(p.id, p.name, _hand(p.throws), p.starter_era.get("all", HOLE_ERA),
                        _innings(model, p.stamina))
                for p in plan.staff.rotation]
    while len(rotation) < pitcher_program.ROTATION:
        rotation.append(Starter("", "(none)", "vR", HOLE_ERA, _innings(model, 40)))
    eras = [pitcher_program.Pen.era(p, pitcher_program.LHB_SHARE[pitcher_program.group(k)])
            for k, p, _ in plan.staff.bullpen]
    eras += [HOLE_ERA] * (pitcher_program.BULLPEN - len(eras))
    staff = plan.staff
    team = Team(int(org), name, offense, rotation, sum(eras) / len(eras), defense, round(plan.war, 2),
                {"hitter": round(plan.lineups.war, 2), "starter": round(staff.starter_war, 2),
                 "reliever": round(staff.reliever_war, 2)})
    team.depth = _depth(plan, model, page)
    team.players = injuries(plan, team, model, prone or {})
    return team


def _starter(model, p) -> Starter:
    return Starter(p.id, p.name, _hand(p.throws), p.starter_era.get("all", HOLE_ERA), _innings(model, p.stamina))


def _depth(plan, model, page=None) -> list:
    """The starters who'd take a rotation slot over, in order, holes after."""
    by_id = {p.id: p for p in plan.pitchers}
    if page is not None:
        ids = [o["player"]["id"] for o in page.get("next_up", {}).get("rotation", [])]
        arms = [by_id[i] for i in ids if i in by_id]
    else:
        arms = [o.player for o in pitcher_program.rotation_next(plan.pitchers, plan.staff, plan.pen)]
    out = [_starter(model, p) for p in arms]
    while len(out) < pitcher_program.ROTATION_DEPTH:
        out.append(Starter("", "(none)", "vR", HOLE_ERA, _innings(model, 40)))
    return out


def _runs(model, x, pos, hand) -> tuple:
    """(offense, fielding) runs a game: a full season at `pos` against `hand`."""
    if x is None:
        return 0.0, 0.0
    h = model.hitter
    off = x.batting[hand] / h["per_batting_run"] + x.running / h["per_defense_run"]
    return off / lineup_program.GAMES, x.fielding.get(pos, 0.0) / h["per_defense_run"] / lineup_program.GAMES


def _replacement(pool, pos, hand):
    able = [x for x in pool if pos in x.fielding]
    return max(able, key=lambda x: x.war(pos, hand), default=None)


def injuries(plan, team, model, prone) -> list:
    """[Injury] for `plan`'s club: its regulars, starters and relievers, and
    its hurt players off the 26 who're due back."""
    pk = lambda x: _prone(prone.get(x.id))
    out = {}
    roster = plan.lineups.roster
    off_26 = [x for x in plan.hitters if x.id not in roster_plan.on_roster(plan)]
    for hand in HANDS:
        lineup = plan.lineups.lineups.get(hand) or []
        playing = {x.id for _, x in lineup}
        pool = [x for x in roster if x.id not in playing] + off_26
        for pos, x in lineup:
            rep = _replacement(pool, pos, hand)
            mine, theirs = _runs(model, x, pos, hand), _runs(model, rep, pos, hand)
            e = out.setdefault(x.id, Injury(x.id, x.name, "H", pk(x), x.status.injury_days))
            # signed: a glove-first regular can out-field what he out-hits
            e.off[hand] = round(mine[0] - theirs[0], 4)
            e.field = round(e.field + HAND_WEIGHT[hand] * (mine[1] - theirs[1]), 4)
    for n, p in enumerate(plan.staff.rotation):
        out[p.id] = Injury(p.id, p.name, "P", pk(p), p.status.injury_days, slot=n)
    pen_next = roster_plan.bullpen_next(plan)
    call_up = (pitcher_program.Pen.era(pen_next[0][0], pitcher_program.LHB_SHARE[pitcher_program.group(5)])
               if pen_next else HOLE_ERA)
    for k, p, lefties in plan.staff.bullpen:
        era = pitcher_program.Pen.era(p, lefties)
        out[p.id] = Injury(p.id, p.name, "P", pk(p), p.status.injury_days,
                           pen=round(max(0.0, call_up - era) / pitcher_program.BULLPEN, 4))
    # hurt and off the 26: what each adds once back
    here = set(out) | roster_plan.on_roster(plan)
    worst_pen = max((pitcher_program.Pen.era(p, l) for _, p, l in plan.staff.bullpen), default=HOLE_ERA)
    worst_slot = max(range(len(team.rotation)),
                     key=lambda n: (team.rotation[n].era, -team.rotation[n].innings), default=-1)
    for x in plan.hurt:
        if x.id in here:
            continue
        if hasattr(x, "batting"):
            e = _back_hitter(plan, model, x, pk(x))
        else:
            e = _back_arm(model, x, pk(x), team, worst_slot, worst_pen)
        if e:
            out[x.id] = e
    return list(out.values())


def _back_hitter(plan, model, x, prone):
    e = Injury(x.id, x.name, "H", prone, x.status.injury_days, back=True)
    for hand in HANDS:
        best = None
        for pos, regular in plan.lineups.lineups.get(hand) or []:
            if pos not in x.fielding:
                continue
            gain = x.war(pos, hand) - regular.war(pos, hand)
            if gain > 0 and (best is None or gain > best[0]):
                best = (gain, pos, regular)
        if best:
            _, pos, regular = best
            mine, theirs = _runs(model, x, pos, hand), _runs(model, regular, pos, hand)
            e.off[hand] = round(mine[0] - theirs[0], 4)
            e.field = round(e.field + HAND_WEIGHT[hand] * (mine[1] - theirs[1]), 4)
    return e if e.off else None


def _back_arm(model, p, prone, team, worst_slot, worst_pen):
    if p.starter_war > 0 and worst_slot >= 0:
        s = _starter(model, p)
        w = team.rotation[worst_slot]
        if F_runs(s, team.pen) < F_runs(w, team.pen):
            return Injury(p.id, p.name, "P", prone, p.status.injury_days, back=True, slot=worst_slot,
                          starter=asdict(s))
    era = pitcher_program.Pen.era(p, pitcher_program.LHB_SHARE[pitcher_program.group(5)])
    if era < worst_pen:
        return Injury(p.id, p.name, "P", prone, p.status.injury_days, back=True,
                      pen=round((worst_pen - era) / pitcher_program.BULLPEN, 4))
    return None


def F_runs(s, pen) -> float:
    """Runs a game allowed with `s` starting (season/fit.py _game_runs)."""
    innings = min(s.innings, FULL_GAME)
    return (s.era * innings + pen * (FULL_GAME - innings)) / FULL_GAME


def _prone(value) -> int:
    from season.injuries import prone_index

    return prone_index(value)


def solve(snapshot_rows, orgs: dict, league=None, league_date=None, progress=None) -> dict:
    """{org id: Team} for `orgs` ({org id: name}): each org's best 26, the
    choices made the way the roster solve makes them (decided 2026-12-05)."""
    rows = rows_by_org(snapshot_rows, orgs)
    pen = pitcher_program.Pen(league=league)
    model = value.load(league=league)
    teams = {}
    for n, (org, name) in enumerate(orgs.items(), 1):
        org_rows = rows.get(int(org), [])
        hitters, pitchers = read(org_rows, league)
        plan = roster_plan.best(hitters, pitchers, pen, league_date=league_date)
        teams[int(org)] = profile(org, name, plan, model, prone={r["ID"]: r.get("Prone") for r in org_rows})
        if progress:
            progress(n, len(orgs))
    return teams


def save(teams: dict, path) -> None:
    Path(path).write_text(json.dumps({str(o): asdict(t) for o, t in teams.items()}, indent=1))


def load(path) -> dict:
    return {int(o): Team.from_dict(d) for o, d in json.loads(Path(path).read_text()).items()}
