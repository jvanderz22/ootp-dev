"""One org's optimal 26, solved and laid out for the CLI report and the web's
Roster page (plans/roster-optimizer-plan.md, "The Roster page")."""
from dataclasses import dataclass
from datetime import date

from roster import hitters as hitter_program
from roster import lineup as lineup_program
from roster import pitchers as pitcher_program
from roster.inputs import HANDS, POSITIONS, has_status, org_rows, read

GAMES = 162
ROSTER = 26
# out longer than this, he isn't available: off the Active roster and off the
# moves (a day-to-day knock doesn't count)
OUT_DAYS = 15
# in the offseason, back by opening day (about April 1) is available
OPENING_DAY = (4, 1)
VIEWS = ("forty", "best", "active")


class NoStatus(ValueError):
    """The snapshot predates the roster columns: refresh it."""


def available(x, out_days=OUT_DAYS) -> bool:
    return x.status.injury_days <= out_days


def to_opening_day(league_date) -> int:
    """Days from `league_date` ("2042-11-07") to the next opening day; 0
    without a date."""
    try:
        today = date.fromisoformat(str(league_date)[:10])
    except ValueError:
        return 0
    opening = date(today.year, *OPENING_DAY)
    if opening < today:
        opening = date(today.year + 1, *OPENING_DAY)
    return (opening - today).days
INFIELD, OUTFIELD = ("1B", "2B", "3B", "SS"), ("LF", "CF", "RF")


@dataclass
class Plan:
    hitters: list
    pitchers: list
    lineups: hitter_program.Lineups
    staff: pitcher_program.Staff
    pen: pitcher_program.Pen
    view: str = "best"
    # Active: the roster the lineups and staff came from, the hitters it
    # carries on the 26, and the 26 it has (in the offseason the MLB roster
    # runs to 40, and the view is the best 26 of it)
    bats: list = None
    arms: list = None
    size: int = hitter_program.HITTERS
    carried: int = ROSTER
    min_lefties: int = pitcher_program.MIN_LEFTIES
    hurt: list = ()             # the club's injured, longest out first

    @property
    def war(self) -> float:
        return self.lineups.war + self.staff.war

    @property
    def offseason(self) -> bool:
        return self.carried > ROSTER


def solve(snapshot_rows, org, min_lefties=pitcher_program.MIN_LEFTIES, view="best", league_date=None,
          league=None) -> Plan:
    """`view` "best": the org's best 26. "forty": the best 26 of its 40-man
    roster, the call-ups off it too. "active": the active roster, deployed
    as the solve would; the org's other available players are the call-ups.
    All leave off those out over OUT_DAYS (in the offseason: past opening
    day)."""
    rows = org_rows(snapshot_rows, org)
    hitters, pitchers = read(rows, league)
    pen = pitcher_program.Pen(league=league)
    if view in ("active", "forty") and not has_status(rows):
        raise NoStatus("Refresh from StatsPlus to pull active rosters.")
    if view == "active":
        return active(hitters, pitchers, pen, min_lefties, league_date)
    if view == "forty":
        return forty(hitters, pitchers, pen, min_lefties, league_date)
    return best(hitters, pitchers, pen, min_lefties, league_date)


def out_days(hitters, pitchers, league_date=None) -> int:
    """The days out past which a player is left off: OUT_DAYS, or in the
    offseason (the MLB roster runs past 26) to opening day."""
    carried = sum(x.status.active for x in (*hitters, *pitchers))
    return max(OUT_DAYS, to_opening_day(league_date)) if carried > ROSTER else OUT_DAYS


def best(hitters, pitchers, pen, min_lefties=pitcher_program.MIN_LEFTIES, league_date=None) -> Plan:
    """The org's best 26 from everyone available (the snapshot without
    injuries: everyone)."""
    limit = out_days(hitters, pitchers, league_date)
    bats = [x for x in hitters if available(x, limit)]
    arms = [p for p in pitchers if available(p, limit)]
    return Plan(bats, arms, hitter_program.solve(bats),
                pitcher_program.solve(arms, pen, min_lefties=min_lefties), pen,
                min_lefties=min_lefties, hurt=injured(hitters, pitchers))


def forty(hitters, pitchers, pen, min_lefties=pitcher_program.MIN_LEFTIES, league_date=None) -> Plan:
    """The best 26 of the 40-man roster (the active roster is on it), with
    the club's injured as the org's."""
    on = lambda x: x.status.on_40 or x.status.active
    plan = best([x for x in hitters if on(x)], [p for p in pitchers if on(p)], pen, min_lefties, league_date)
    plan.view, plan.hurt = "forty", injured(hitters, pitchers)
    return plan


def active(hitters, pitchers, pen, min_lefties=pitcher_program.MIN_LEFTIES, league_date=None) -> Plan:
    carried = sum(x.status.active for x in (*hitters, *pitchers))
    limit = out_days(hitters, pitchers, league_date)
    ok = lambda x: available(x, limit)
    bats = [x for x in hitters if x.status.active and ok(x)]
    arms = [p for p in pitchers if p.status.active and ok(p)]
    size = len(bats) if carried <= ROSTER else hitter_program.HITTERS
    return Plan([x for x in hitters if ok(x)], [p for p in pitchers if ok(p)],
                hitter_program.solve(bats, size), pitcher_program.solve(arms, pen, min_lefties=min_lefties),
                pen, "active", bats, arms, size, carried, min_lefties, injured(hitters, pitchers))


def injured(hitters, pitchers) -> list:
    """The big-league club's injured, longest out first: its active roster
    and the MLB IL (a farmhand on a minor-league IL is left off)."""
    hurt = [x for x in (*hitters, *pitchers) if x.status.injury_days
            and (x.status.active or (x.status.on_il and x.level == "MLB"))]
    return sorted(hurt, key=lambda x: -x.status.injury_days)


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
    """[(position, days)] he covers the starter's rest days at, or plays
    while its regular slides over to cover another's, most first."""
    days = {}
    for p, shares in lineups.backups.items():
        for y, share in shares:
            if y is x:
                days[p] = days.get(p, 0.0) + share * hitter_program.rest(p) * GAMES
    for p, rows in lineups.fills.items():
        for y, games in rows:
            if y is x:
                days[p] = days.get(p, 0.0) + games * GAMES
    return sorted(days.items(), key=lambda t: -t[1])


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
    return sum(days for _, days in backups(x, lineups))


PH = "PH"


def pinch(x, lineups) -> float:
    """His pinch-hitting WAR a season."""
    return sum(w for rows in lineups.pinch.values() for y, _, w in rows if y is x)


def positions(lineups) -> list:
    """[(position, WAR, [(player, share of its games, WAR, hand)])]: the
    hitting total by position, then pinch hitting ("PH", each pinch hitter's
    share the games he pinch hits) - the ten add up to `Lineups.war` - with
    each player weighted by the games he plays there: a starter's (1 - rest)
    of the games against the hand he starts against, a backup's share of the
    rest days. `hand` is "vR" / "vL" for a platoon starter, else None."""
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
                e[2] += games * lineups.start_war(x, pos, h)
                e[3].add(h)
        for x, share in lineups.backups.get(pos, ()):
            e = played.setdefault(x.id, [x, 0.0, 0.0, set()])
            e[1] += share * rest
            e[2] += share * rest * hitter_program.blended(x, pos)
        for x, games in lineups.fills.get(pos, ()):
            e = played.setdefault(x.id, [x, 0.0, 0.0, set()])
            e[1] += games
            e[2] += games * hitter_program.blended(x, pos)
        for x, q, p, share in lineups.slides:   # his games here on p's rest days
            if q == pos:
                games = share * hitter_program.rest(p)
                e = played[x.id]
                e[1] -= games
                e[2] -= games * hitter_program.blended(x, pos)
        rows = sorted(played.values(), key=lambda e: -e[1])
        out.append((pos, sum(e[2] for e in rows),
                    [(x, share, war, next(iter(hands)) if len(hands) == 1 else None)
                     for x, share, war, hands in rows]))
    hit = {}
    for rows in lineups.pinch.values():
        for x, games, w in rows:
            e = hit.setdefault(x.id, [x, 0.0, 0.0])
            e[1] += games
            e[2] += w
    rows = sorted(hit.values(), key=lambda e: -e[2])
    out.append((PH, sum(e[2] for e in rows), [(x, games, w, None) for x, games, w in rows]))
    return out


pen_role = pitcher_program.pen_role
# the page's shape, or how it's built (3: the batting order's runners and
# three-batter pen): a stored page (web/service.py) from another is rebuilt
PAGE_VERSION = 3
# call-ups listed for the bullpen
PEN_CALL_UPS = 10
# the bullpen spot a call-up is valued at: middle relief
NEXT_PEN_SPOT = 5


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
    left = sorted((p for p in plan.pitchers if p.id not in on), key=lambda p: -plan.pen.usual(p, NEXT_PEN_SPOT))
    return [(p, plan.pen.usual(p, NEXT_PEN_SPOT)) for p in left[:PEN_CALL_UPS]]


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
            "position": getattr(x, "position", None), "stats_plus_url": url(x.id) if url else None,
            "injury_days": x.status.injury_days, "on_forty_man": x.status.on_40, "role": x.status.role or None}


def _next(pick, url) -> dict:
    return {"player": _player(pick[0], url), "war": round(pick[1], 2)} if pick else None


def _starter_eras(p) -> dict:
    """His ERA as a starter, overall and vs LHB / RHB (None where he can't start)."""
    e = p.starter_era
    return {"era": _round(e.get("all")), "era_vl": _round(e.get("LHB")), "era_vr": _round(e.get("RHB"))}


def _relief_eras(p, lefties) -> dict:
    """His relief ERA at `lefties` share of left-handed batters, and vs LHB / RHB."""
    return {"era": round(pitcher_program.Pen.era(p, lefties), 2),
            "era_vl": round(p.era["LHB"], 2), "era_vr": round(p.era["RHB"], 2)}


def _round(x):
    return None if x is None else round(x, 2)


def _lineup(lineups, hand, url) -> dict:
    """One lineup in its best order (roster/lineup.py): its runs a game, what
    the order gains a season over batting them best to worst by wRC+, and
    what the opponent's matchup relievers take from it."""
    got = lineup_program.best(lineups.lineups[hand], hand)
    return {"hand": hand, "runs": round(got["runs"], 3),
            "gain": round((got["runs"] - got["by_wrc"]) * lineup_program.GAMES, 1),
            "exposure": round(got["exposure"] * lineup_program.GAMES, 1),
            "spots": [{"order": n, "position": pos, "player": _player(x, url), "wrc": round(x.wrc[hand], 1),
                       "obp": round(lineup_program.on_base(x.events[hand]), 3) if x.events.get(hand) else None,
                       "war": round(lineups.start_war(x, pos, hand), 2)}
                      for n, (pos, x) in enumerate(got["order"], 1)]}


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
        "lineups": [_lineup(lineups, h, url) for h in HANDS],
        "bench": [{"role": bench_role(x, lineups), "player": _player(x, url),
                   "wrc_vr": round(x.wrc["vR"], 1), "wrc_vl": round(x.wrc["vL"], 1),
                   "days": round(backup_days(x, lineups)), "pinch_war": round(pinch(x, lineups), 2),
                   "utility": utility(x), "covers": covers(x),
                   "backups": [{"position": p, "days": round(d)} for p, d in backups(x, lineups) if round(d)]}
                  for x in lineups.roster if x.id not in regulars],
        "rotation": [{"role": f"SP{n}", "player": _player(p, url), "stamina": p.stamina,
                      "war": round(pitcher_program.starter(p), 2), **_starter_eras(p)}
                     for n, p in enumerate(staff.rotation, 1)],
        "bullpen": [{"role": pen_role(k), "spot": k, "player": _player(p, url),
                     "leverage": round(pen.leverage[k - 1], 2), "lhb_share": round(lefties, 3),
                     **_relief_eras(p, lefties),
                     "war": round(pen.war(p, k, lefties), 2)}
                    for k, p, lefties in staff.bullpen],
        "next_up": {
            "hitters": [{"position": pos,
                         "bench": _next(bench, url), "call_up": _next(call_up, url)}
                        for pos, bench, call_up in hitters_next(plan)],
            "rotation": [{"order": n,
                          "player": _player(o.player, url), "promoted": o.promoted, "pen_role": o.pen_role,
                          "war": round(pitcher_program.starter(o.player), 2), "net": round(o.net, 2),
                          **_starter_eras(o.player),
                          "backfill": _player(o.backfill, url) if o.backfill else None}
                         for n, o in enumerate(pitcher_program.rotation_next(plan.pitchers, plan.staff, plan.pen), 1)],
            "bullpen": [{**_next(t, url), **_relief_eras(t[0], pitcher_program.LHB_SHARE[pitcher_program.group(NEXT_PEN_SPOT)])}
                        for t in bullpen_next(plan)],
        },
        "notes": notes(plan),
        "hitters": len(plan.hitters),
        "pitchers": len(plan.pitchers),
        "view": plan.view,
        "carried": plan.carried if plan.view == "active" else None,
        "offseason": plan.offseason,
        "injured": [{"player": _player(x, url), "days": x.status.injury_days, "il": x.status.on_il}
                    for x in plan.hurt],
    }
