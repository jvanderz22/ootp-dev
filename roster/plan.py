"""One org's optimal 26, solved and laid out for the CLI report and the web's
Roster page (plans/roster-optimizer-plan.md, "The Roster page")."""
from dataclasses import dataclass

from roster import hitters as hitter_program
from roster import pitchers as pitcher_program
from roster.inputs import HANDS, POSITIONS, org_rows, read

GAMES = 162
INFIELD, OUTFIELD = ("1B", "2B", "3B", "SS"), ("LF", "CF", "RF")


@dataclass
class Plan:
    hitters: list
    pitchers: list
    lineups: hitter_program.Lineups
    staff: pitcher_program.Staff
    pen: pitcher_program.Pen

    @property
    def war(self) -> float:
        return self.lineups.war + self.staff.war


def solve(players_csv, org, min_lefties=pitcher_program.MIN_LEFTIES) -> Plan:
    hitters, pitchers = read(org_rows(players_csv, org))
    pen = pitcher_program.Pen()
    return Plan(hitters, pitchers, hitter_program.solve(hitters),
                pitcher_program.solve(pitchers, pen, min_lefties=min_lefties), pen)


FIELD_ORDER = ("C", "1B", "2B", "3B", "SS", "LF", "CF", "RF")
MIDDLE = ("2B", "3B", "SS")


def utility(x) -> str:
    """"IF" when he covers two or more of 2B / 3B / SS, "OF" two or more
    outfield spots, "UT" both; None otherwise."""
    infield = len(set(x.covers) & set(MIDDLE)) >= 2
    outfield = len(set(x.covers) & set(OUTFIELD)) >= 2
    return "UT" if infield and outfield else "IF" if infield else "OF" if outfield else None


def covers(x) -> list:
    return [p for p in FIELD_ORDER if p in x.covers]


def backups(x, lineups) -> list:
    """[(position, days)] he covers the starter's rest days at, most first."""
    out = [(p, share * hitter_program.rest(p) * GAMES) for p, shares in lineups.backups.items()
           for y, share in shares if y is x]
    return sorted(out, key=lambda t: -t[1])


def bench_role(x, lineups) -> str:
    """A bench player's role: "C2" when he backs up the catcher, then "IF
    Util" / "OF Util" / "Util" by what he can cover, or else the positions
    he backs up ("1B, LF"); with his platoon starts ("IF Util / vL 3B")."""
    starts = [p for p, y in lineups.lineups["vL"] if y is x]
    backs = [p for p, _ in backups(x, lineups)]
    parts = ["C2"] if "C" in backs else []
    kind = utility(x)
    if kind:
        parts.append({"IF": "IF Util", "OF": "OF Util", "UT": "Util"}[kind])
    else:
        field = [p for p in backs if p != "C"]
        if field:
            parts.append(", ".join(field))
    parts += [f"vL {p}" for p in starts]
    return " / ".join(parts) or "Bench"


def backup_days(x, lineups) -> float:
    return sum(share * hitter_program.rest(p) * GAMES for p, shares in lineups.backups.items()
               for y, share in shares if y is x)


def positions(lineups) -> list:
    """[(position, WAR, [(player, share of its games, WAR, hand)])]: the
    hitting total by position - the nine add up to `Lineups.war` - with each
    player weighted by the games he plays there: a starter's (1 - rest) of the
    games against the hand he starts against, a backup's share of the rest
    days. `hand` is "vR" / "vL" for a platoon starter, else None."""
    out = []
    for pos in POSITIONS:
        rest = hitter_program.rest(pos)
        played = {}   # id -> [player, share, WAR, hands started against]
        for h in HANDS:
            x = next((x for p, x in lineups.lineups[h] if p == pos), None)
            if x is not None:
                e = played.setdefault(x.id, [x, 0.0, 0.0, set()])
                games = hitter_program.HAND_WEIGHT[h] * (1 - rest)
                e[1] += games
                e[2] += games * x.war(pos, h)
                e[3].add(h)
        for x, share in lineups.backups.get(pos, ()):
            e = played.setdefault(x.id, [x, 0.0, 0.0, set()])
            e[1] += share * rest
            e[2] += share * rest * hitter_program.blended(x, pos)
        rows = sorted(played.values(), key=lambda e: -e[1])
        out.append((pos, sum(e[2] for e in rows),
                    [(x, share, war, next(iter(hands)) if len(hands) == 1 else None)
                     for x, share, war, hands in rows]))
    return out


pen_role = pitcher_program.pen_role
# call-ups listed for the bullpen
PEN_CALL_UPS = 10


def on_roster(plan) -> set:
    return ({x.id for x in plan.lineups.roster} | {p.id for p in plan.staff.rotation}
            | {p.id for _, p, _ in plan.staff.bullpen})


def hitters_next(plan) -> list:
    """[(position, (bench player, WAR) or None, (call-up, WAR) or None)]: who
    takes over when the starter there goes down - a bench player (anyone on
    the 26 who isn't a vs-RHP regular) or the best hitter off it, each at a
    full season there."""
    on = on_roster(plan)
    regulars = {x.id for _, x in plan.lineups.lineups["vR"]}
    bench = [x for x in plan.lineups.roster if x.id not in regulars]
    off = [x for x in plan.hitters if x.id not in on]
    out = []
    for pos in POSITIONS:
        best = []
        for group in (bench, off):
            able = [x for x in group if pos in x.fielding]
            top = max(able, key=lambda x: hitter_program.blended(x, pos), default=None)
            best.append((top, hitter_program.blended(top, pos)) if top else None)
        out.append((pos, *best))
    return out


def bullpen_next(plan) -> list:
    """[(reliever, WAR)]: the best arms off the 26, in a middle-relief spot."""
    on = on_roster(plan)
    left = sorted((p for p in plan.pitchers if p.id not in on), key=lambda p: -plan.pen.usual(p, 5))
    return [(p, plan.pen.usual(p, 5)) for p in left[:PEN_CALL_UPS]]


def holes(plan) -> list:
    return [f"No backup {hole[1]}" if hole[0] == "backup" else f"No {hole[1]} vs {hole[2][1]}HP"
            for hole in plan.lineups.holes]


def notes(plan) -> list:
    """The callouts: holes, and the lefty a pen took over a better righty."""
    out = holes(plan)
    if plan.staff.nudged:
        lefty, righty = plan.staff.nudged
        out.append(f"LHP {lefty.name if lefty else '?'} over {righty.name if righty else '?'} "
                   f"{-plan.staff.lefty_cost:+.2f} WAR")
    return out


def _player(x, url=None) -> dict:
    return {"id": x.id, "name": x.name, "level": x.level, "age": x.age,
            "bats": getattr(x, "bats", None), "throws": getattr(x, "throws", None),
            "position": getattr(x, "position", None), "stats_plus_url": url(x.id) if url else None}


def _next(pick, url) -> dict:
    return {"player": _player(pick[0], url), "war": round(pick[1], 2)} if pick else None


def payload(plan, url=None) -> dict:
    """The Roster page's data; `url(player_id)` links a player to StatsPlus."""
    lineups, staff, pen = plan.lineups, plan.staff, plan.pen
    regulars = {x.id for _, x in lineups.lineups["vR"]}
    return {
        "war": round(plan.war, 2),
        "hitter_war": round(lineups.war, 2),
        "pitcher_war": round(staff.war, 2),
        "starter_war": round(staff.starter_war, 2),
        "reliever_war": round(staff.reliever_war, 2),
        "lineups": [{"hand": h, "spots": [
            {"order": n, "position": pos, "player": _player(x, url), "wrc": round(x.wrc[h], 1),
             "war": round(x.war(pos, h), 2)}
            for n, (pos, x) in enumerate(lineups.lineups[h], 1)]} for h in HANDS],
        "bench": [{"role": bench_role(x, lineups), "player": _player(x, url),
                   "wrc_vr": round(x.wrc["vR"], 1), "wrc_vl": round(x.wrc["vL"], 1),
                   "days": round(backup_days(x, lineups)), "utility": utility(x), "covers": covers(x),
                   "backups": [{"position": p, "days": round(d)} for p, d in backups(x, lineups) if round(d)]}
                  for x in lineups.roster if x.id not in regulars],
        "rotation": [{"role": f"SP{n}", "player": _player(p, url), "stamina": p.stamina,
                      "war": round(pitcher_program.starter(p), 2)}
                     for n, p in enumerate(staff.rotation, 1)],
        "bullpen": [{"role": pen_role(k), "spot": k, "player": _player(p, url),
                     "leverage": round(pen.leverage[k - 1], 2), "lhb_share": round(lefties, 3),
                     "era_vl": round(p.era["LHB"], 2), "era_vr": round(p.era["RHB"], 2),
                     "war": round(pen.war(p, k, lefties), 2)}
                    for k, p, lefties in staff.bullpen],
        "next_up": {
            "hitters": [{"position": pos,
                         "bench": _next(bench, url), "call_up": _next(call_up, url)}
                        for pos, bench, call_up in hitters_next(plan)],
            "rotation": [{"order": n,
                          "player": _player(o.player, url), "promoted": o.promoted, "pen_role": o.pen_role,
                          "war": round(pitcher_program.starter(o.player), 2), "net": round(o.net, 2),
                          "backfill": _player(o.backfill, url) if o.backfill else None}
                         for n, o in enumerate(pitcher_program.rotation_next(plan.pitchers, plan.staff, plan.pen), 1)],
            "bullpen": [_next(t, url) for t in bullpen_next(plan)],
        },
        "notes": notes(plan),
        "hitters": len(plan.hitters),
        "pitchers": len(plan.pitchers),
    }
