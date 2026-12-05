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

    @staticmethod
    def from_dict(d) -> "Team":
        d = dict(d)
        d["rotation"] = [Starter(**s) for s in d["rotation"]]
        return Team(**d)


def _innings(model, stamina) -> float:
    per = model.workloads["ip_per_start"]
    return max(1.0, min(FULL_GAME, per["intercept"] + per["per_stamina"] * stamina))


def _hand(throws) -> str:
    return "vL" if (throws or "").upper().startswith("L") else "vR"


def profile(org, name, plan, model=None, offense=None) -> Team:
    """`plan` a roster/plan.py Plan. `offense` ({hand: runs a game}) when the
    best orders' runs are already known (a stored Roster page has them),
    else they're searched here (about 0.6s a lineup)."""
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
    return Team(int(org), name, offense, rotation, sum(eras) / len(eras), defense, round(plan.war, 2),
                {"hitter": round(plan.lineups.war, 2), "starter": round(staff.starter_war, 2),
                 "reliever": round(staff.reliever_war, 2)})


def solve(players_csv, orgs: dict, league=None, league_date=None, progress=None) -> dict:
    """{org id: Team} for `orgs` ({org id: name}): each org's best 26, the
    choices made the way the roster solve makes them (decided 2026-12-05)."""
    rows = rows_by_org(players_csv, orgs)
    pen = pitcher_program.Pen(league=league)
    model = value.load(league=league)
    teams = {}
    for n, (org, name) in enumerate(orgs.items(), 1):
        hitters, pitchers = read(rows.get(int(org), []), league)
        plan = roster_plan.best(hitters, pitchers, pen, league_date=league_date)
        teams[int(org)] = profile(org, name, plan, model)
        if progress:
            progress(n, len(orgs))
    return teams


def save(teams: dict, path) -> None:
    Path(path).write_text(json.dumps({str(o): asdict(t) for o, t in teams.items()}, indent=1))


def load(path) -> dict:
    return {int(o): Team.from_dict(d) for o, d in json.loads(Path(path).read_text()).items()}
