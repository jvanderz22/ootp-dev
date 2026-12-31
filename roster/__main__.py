"""The best 26 from an org, on current ratings (plans/roster-optimizer-plan.md).

    python -m roster --league yfmlb --org 31 [--data-dir fly_data]
    python -m roster --league yfmlb --all       every org: WAR and by position
    python -m roster --league yfmlb --org 31 --view active   the active roster, and its moves
    python -m roster --league yfmlb --org 31 --simulate 20000  check each lineup's order in simulated games

`--org` takes an org id or part of its name. The pool is the whole org,
minors included, those out over 15 days (offseason: past opening day) left off.
"""
import argparse
import json
from pathlib import Path

from context import default_base_dir
from roster import league as league_program
from roster import lineup as lineup_program
from roster import moves as moves_program
from roster import simulate
from roster import pitchers as pitcher_program
from roster import plan as roster_plan
from roster.inputs import csv_rows, league_orgs, resolve_org


def report(name, data) -> str:
    lines = [f"{name}: {data['hitters']} hitters, {data['pitchers']} pitchers in the org",
             f"Roster WAR {data['war']:.1f}  (hitters {data['hitter_war']:.1f}, pitchers {data['pitcher_war']:.1f})", ""]
    for lineup in data["lineups"]:
        lines.append(f"vs {lineup['hand'][1]}HP")
        for s in lineup["spots"]:
            p = s["player"]
            lines.append(f"  {s['order']}. {s['position']:<3} {p['name']:<24} {p['level']:<4} {p['bats'] or '?'}  "
                         f"{s['wrc']:4.0f} wRC+  {s['war']:4.1f} WAR")
        lines.append("")
    lines.append("Bench")
    for b in data["bench"]:
        p = b["player"]
        lines.append(f"  {b['role']:<18} {p['name']:<24} {p['level']:<4} {p['bats'] or '?'}  "
                     f"{b['wrc_vr']:4.0f}/{b['wrc_vl']:.0f} wRC+ vR/vL  {b['days']:3.0f} days  PH {b['pinch_war']:3.1f} WAR  "
                     f"covers {' '.join(b['covers']) or '-'}")
    lines += ["", "Rotation"]
    for r in data["rotation"]:
        p = r["player"]
        lines.append(f"  {r['role']} {p['name']:<24} {p['level']:<4} {p['throws'] or '?'}  "
                     f"stamina {r['stamina']:<3} {r['war']:4.1f} WAR")
    lines += ["", "Bullpen"]
    for r in data["bullpen"]:
        p = r["player"]
        lines.append(f"  {r['role']:<3} {p['name']:<24} {p['level']:<4} {p['throws'] or '?'}  LI {r['leverage']:.2f}  "
                     f"{r['lhb_share']:4.0%} LHB  {r['era_vr']:.2f}/{r['era_vl']:.2f} ERA vR/vL  {r['war']:4.1f} WAR")
    if data["notes"]:
        lines += ["", *data["notes"]]
    nxt = data["next_up"]
    cell = lambda pick: f"{pick['player']['name'][:20]:<20} {pick['player']['level']:<4} {pick['war']:4.1f}" if pick else f"{'-':<30}"
    lines += ["", "Next man up: hitters        bench                          call-up"]
    for n in nxt["hitters"]:
        lines.append(f"  {n['position']:<3} {cell(n['bench'])}     {cell(n['call_up'])}")
    lines += ["", "Next man up: rotation"]
    for o in nxt["rotation"]:
        how = f"from the pen ({o['pen_role']})" if o["promoted"] else f"call-up ({o['player']['level']})"
        back = f", {o['backfill']['name']} into the pen" if o["backfill"] else ""
        lines.append(f"  {o['order']}. {o['player']['name']:<24} {how:<20} {o['war']:4.1f} WAR as SP, staff {o['net']:+.1f}{back}")
    lines += ["", "Next man up: bullpen"]
    for n in nxt["bullpen"]:
        lines.append(f"  {cell(n)}")
    return "\n".join(lines)


def moves_report(data) -> str:
    lines = ["", f"Moves (active {data['war']:.1f} WAR{', offseason: onto the MLB roster' if data['offseason'] else ''})"]
    for m in data["moves"]:
        out = m["out"]["name"] if m["out"] else "open spot"
        lines.append(f"  {m['side']:<8} in {m['player']['name']:<22} {m['player']['level']:<4} for {out:<22} "
                     f"{m['war']:+5.2f}  -> {m['total']:.1f}" + ("  (40-man spot)" if m["needs_forty_man"] else ""))
    return "\n".join(lines)


def simulate_report(plan, games) -> str:
    """Each lineup's best order against best to worst by wRC+, in the Markov
    model and in `games` simulated games (common random numbers)."""
    lines = ["", f"Batting order, checked in {games:,} simulated games (runs a season)"]
    for hand in ("vR", "vL"):
        lineup = plan.lineups.lineups[hand]
        players = [x for _, x in lineup]
        if len(players) < 2:
            continue
        got = lineup_program.best(lineup, hand)
        hitters = [({h: x.events.get(h) or lineup_program.average_events() for h in lineup_program.HANDS},
                    x.speed, x.running_rating) for x in players]
        best = [players.index(x) for _, x in got["order"]]
        by_wrc = sorted(range(len(players)), key=lambda i: -players[i].wrc[hand])
        diff, se = simulate.compare(hitters, best, by_wrc, hand, games)
        sim = simulate.Sim([hitters[i] for i in best], hand)
        mean, mse = sim.runs(games)
        tup = lambda x: ({h: x.events.get(h) or lineup_program.average_events() for h in lineup_program.HANDS},
                         x.speed, x.running_rating)
        bench, eligible = simulate.pinch_bench(got["order"], [x for x in plan.lineups.roster if x not in players])
        ph, phse, per_game = simulate.bench_value([hitters[i] for i in best], [tup(x) for x in bench], hand, games,
                                                  eligible=eligible)
        lines.append(f"  vs {hand[1]}HP: {got['runs']:.3f} R/G Markov, {mean:.3f} +/- {mse:.3f} simulated; "
                     f"over wRC+ order {(got['runs'] - got['by_wrc']) * 162:+.1f} Markov, "
                     f"{diff * 162:+.1f} +/- {se * 162:.1f} simulated; matchup relievers cost "
                     f"{got['exposure'] * 162:.1f}; pinch hitting adds {ph * 162:+.1f} +/- {phse * 162:.1f} "
                     f"({per_game:.1f} a game)")
        lines.append("    " + " ".join(f"{n}.{x.name.split()[-1]}" for n, (_, x) in enumerate(got["order"], 1)))
    return "\n".join(lines)


def league_report(teams) -> str:
    name = lambda t: t["org_name"][:22]
    lines = [f"{'#':>2}  {'Org':<22} {'WAR':>5} {'Hit':>5} {'SP':>5} {'RP':>5}"]
    for t in teams:
        lines.append(f"{t['ranks']['war']:>2}  {name(t):<22} {t['war']:5.1f} {t['hitter_war']:5.1f} "
                     f"{t['starter_war']:5.1f} {t['reliever_war']:5.1f}" + (f"  {', '.join(t['holes'])}" if t["holes"] else ""))
    lines += ["", f"{'By position':<24}" + "".join(f"{x['position']:>5}" for x in (teams[0]["positions"] if teams else ()))]
    for t in teams:
        lines.append(f"{name(t):<24}" + "".join(f"{x['war']:5.1f}" for x in t["positions"]))
    return "\n".join(lines)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--league", default="yfmlb")
    who = p.add_mutually_exclusive_group(required=True)
    who.add_argument("--org", help="org id or part of its name")
    who.add_argument("--all", action="store_true", help="every org in the league")
    p.add_argument("--data-dir", help="where the snapshot CSVs are, e.g. fly_data: a raw_store export (default: the app's)")
    p.add_argument("--min-lefties", type=int, default=pitcher_program.MIN_LEFTIES)
    p.add_argument("--view", choices=roster_plan.VIEWS, default="best")
    p.add_argument("--simulate", type=int, metavar="GAMES", help="check each lineup's order in simulated games")
    args = p.parse_args(argv)
    base = Path(args.data_dir) if args.data_dir else default_base_dir()
    snapshot = base / "league_snapshots" / args.league
    if args.all:
        print(league_report(league_program.solve(csv_rows(snapshot / "players.csv"), league_orgs(snapshot))))
        return
    org, name = resolve_org(snapshot, args.org)
    try:   # the in-game date, for injuries in the offseason
        league_date = json.loads((snapshot / "meta.json").read_text()).get("league_date")
    except (OSError, ValueError):
        league_date = None
    plan = roster_plan.solve(csv_rows(snapshot / "players.csv"), org, args.min_lefties, args.view, league_date)
    print(report(name, roster_plan.payload(plan)))
    if args.view == "active":
        print(moves_report(moves_program.payload(plan, moves_program.moves(plan))))
    if args.simulate:
        print(simulate_report(plan, args.simulate))


if __name__ == "__main__":
    main()
