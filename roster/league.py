"""Every org's best 26 at once, for the league's Roster WAR page
(plans/league-rosters-plan.md): each org's hitting, rotation and bullpen WAR,
and its WAR at each lineup position, ranked against the league.

The same solve as one org's Roster page (roster/plan.py), less the next man
up, with the snapshot read once for every org.
"""
import csv
import hashlib
from collections import defaultdict
from pathlib import Path

from roster import hitters as hitter_program
from roster import pitchers as pitcher_program
from roster.inputs import read
from roster.plan import Plan, _player, holes, notes, positions

# the league ranks: each split's key in a summary, and its key in `ranks`
SPLITS = {"war": "war", "hitter_war": "hitter", "starter_war": "starter", "reliever_war": "reliever"}


def rows_by_org(players_csv, orgs) -> dict:
    """{org id: its snapshot rows}, every level, amateurs out."""
    wanted = {int(o) for o in orgs}
    out = defaultdict(list)
    with open(players_csv, newline="") as f:
        for r in csv.DictReader(f):
            if r.get("snap_org_id") and r.get("is_amateur") != "1":
                org = int(float(r["snap_org_id"]))
                if org in wanted:
                    out[org].append(r)
    return out


def summary(org, name, plan, url=None) -> dict:
    staff = plan.staff
    return {
        "org_id": str(org),
        "org_name": name,
        "war": round(plan.war, 2),
        "hitter_war": round(plan.lineups.war, 2),
        "starter_war": round(staff.starter_war, 2),
        "reliever_war": round(staff.reliever_war, 2),
        "holes": holes(plan),
        "notes": notes(plan),
        "positions": [
            {"position": pos, "war": round(war, 2), "players": [
                {"player": _player(x, url), "share": round(share, 3), "war": round(w, 2), "hand": hand}
                for x, share, w, hand in players]}
            for pos, war, players in positions(plan.lineups)],
    }


def ranked(teams) -> list:
    """Best WAR first, each org carrying its league rank in every split and
    at every position."""
    for key, name in SPLITS.items():
        for n, t in enumerate(sorted(teams, key=lambda t: -t[key]), 1):
            t.setdefault("ranks", {})[name] = n
    for i in range(len(teams[0]["positions"]) if teams else 0):
        for n, t in enumerate(sorted(teams, key=lambda t: -t["positions"][i]["war"]), 1):
            t["positions"][i]["rank"] = n
    return sorted(teams, key=lambda t: t["ranks"]["war"])


def solve(players_csv, orgs: dict, url=None, progress=None) -> list:
    """`orgs` is {org id: name}. `progress(done, total)` after each org."""
    rows = rows_by_org(players_csv, orgs)
    pen = pitcher_program.Pen()
    teams = []
    for n, (org, name) in enumerate(orgs.items(), 1):
        hitters, pitchers = read(rows.get(int(org), []))
        plan = Plan(hitters, pitchers, hitter_program.solve(hitters),
                    pitcher_program.solve(pitchers, pen), pen)
        teams.append(summary(org, name, plan, url))
        if progress:
            progress(n, len(orgs))
    return ranked(teams)


_ROOT = Path(__file__).resolve().parent.parent


def code_version() -> str:
    """A hash of the code and fitted models the solve runs on, so a stored
    league solve is redone after a deploy that changes them."""
    h = hashlib.sha1()
    for package in ("roster", "ranking", "scoring"):
        for f in sorted((_ROOT / package).rglob("*")):
            if f.suffix in (".py", ".json") and "__pycache__" not in f.parts:
                h.update(str(f.relative_to(_ROOT)).encode())
                h.update(f.read_bytes())
    return h.hexdigest()[:12]
