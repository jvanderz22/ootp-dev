"""The best 26 from an org, on current ratings (plans/roster-optimizer-plan.md).

    python -m roster --league yfmlb --org 31 [--data-dir fly_data]

`--org` takes an org id or part of its name. The pool is the whole org,
minors included: the ideal 26 if everyone is healthy.
"""
import argparse
from pathlib import Path

from context import default_base_dir
from roster import hitters as hitter_program
from roster import pitchers as pitcher_program
from roster.inputs import HANDS, POSITIONS, org_rows, read, resolve_org

GAMES = 162


def _role(x, lineups) -> str:
    """A bench player's role: "C2", "IF", "OF", "UT", with his platoon starts."""
    starts = [p for p, y in lineups.lineups["vL"] if y is x]
    backs = [p for p, shares in lineups.backups.items() if any(y is x for y, _ in shares)]
    parts = []
    if "C" in backs:
        parts.append("C2")
    field = [p for p in backs if p != "C"]
    if field:
        infield = all(p in ("1B", "2B", "3B", "SS") for p in field)
        outfield = all(p in ("LF", "CF", "RF") for p in field)
        parts.append(field[0] if len(field) == 1 else "IF" if infield else "OF" if outfield else "UT")
    parts += [f"vL {p}" for p in starts]
    return " / ".join(parts) or "bench"


def next_up(hitters, pitchers, lineups, staff, pen) -> dict:
    """{position or role: (the best player left off, his WAR there)}."""
    on = {x.id for x in lineups.roster} | {p.id for p in staff.rotation} | {p.id for _, p, _ in staff.bullpen}
    out = {}
    for pos in POSITIONS:
        able = [x for x in hitters if x.id not in on and pos in x.fielding]
        if able:
            best = max(able, key=lambda x: hitter_program.blended(x, pos))
            out[pos] = (best, hitter_program.blended(best, pos))
    left = [p for p in pitchers if p.id not in on]
    sp = [p for p in left if p.starter_war > 0]
    if sp:
        best = max(sp, key=pitcher_program.starter)
        out["SP"] = (best, pitcher_program.starter(best))
    if left:
        best = max(left, key=lambda p: pen.usual(p, 5))
        out["RP"] = (best, pen.usual(best, 5))
    return out


def report(name, hitters, pitchers, lineups, staff, pen) -> str:
    lines = [f"{name}: {len(hitters)} hitters, {len(pitchers)} pitchers in the org",
             f"Roster WAR {lineups.war + staff.war:.1f}  (hitters {lineups.war:.1f}, pitchers {staff.war:.1f})", ""]
    for h in HANDS:
        lines.append(f"vs {h[1]}HP")
        for n, (pos, x) in enumerate(lineups.lineups[h], 1):
            lines.append(f"  {n}. {pos:<3} {x.name:<24} {x.level:<4} {x.bats or '?'}  "
                         f"{x.wrc[h]:4.0f} wRC+  {x.war(pos, h):4.1f} WAR")
        lines.append("")
    regulars = {x.id for _, x in lineups.lineups["vR"]}
    lines.append("Bench")
    for x in lineups.roster:
        if x.id in regulars:
            continue
        days = sum(share * hitter_program.rest(p) * GAMES for p, shares in lineups.backups.items()
                   for y, share in shares if y is x)
        lines.append(f"  {_role(x, lineups):<14} {x.name:<24} {x.level:<4} {x.bats or '?'}  "
                     f"{x.wrc['vR']:4.0f}/{x.wrc['vL']:.0f} wRC+ vR/vL  {days:3.0f} days")
    lines.append("")
    lines.append("Rotation")
    for n, p in enumerate(staff.rotation, 1):
        lines.append(f"  SP{n} {p.name:<24} {p.level:<4} {p.throws or '?'}  stamina {p.stamina:<3} "
                     f"{pitcher_program.starter(p):4.1f} WAR")
    lines.append("")
    lines.append("Bullpen")
    for k, p, lefties in staff.bullpen:
        lines.append(f"  RP{k} {p.name:<24} {p.level:<4} {p.throws or '?'}  LI {pen.leverage[k - 1]:.2f}  "
                     f"{lefties:4.0%} LHB  {p.era['LHB']:.2f}/{p.era['RHB']:.2f} ERA vL/vR  "
                     f"{pen.war(p, k, lefties):4.1f} WAR")
    if staff.nudged:
        lefty, righty = staff.nudged
        lines.append(f"  LHP {lefty.name if lefty else '?'} over {righty.name if righty else '?'}: "
                     f"{-staff.lefty_cost:+.2f} WAR")
    if lineups.holes:
        lines.append("")
        lines.append("Holes: " + ", ".join(
            f"no {'backup ' + h[1] if h[0] == 'backup' else h[1] + ' vs ' + h[2][1] + 'HP'}" for h in lineups.holes))
    lines.append("")
    lines.append("Next man up")
    for role, (x, war) in next_up(hitters, pitchers, lineups, staff, pen).items():
        lines.append(f"  {role:<3} {x.name:<24} {x.level:<4} {war:4.1f} WAR")
    return "\n".join(lines)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--league", default="yfmlb")
    p.add_argument("--org", required=True, help="org id or part of its name")
    p.add_argument("--data-dir", help="a DATA_DIR copy, e.g. fly_data (default: the app's)")
    p.add_argument("--min-lefties", type=int, default=pitcher_program.MIN_LEFTIES)
    args = p.parse_args(argv)
    base = Path(args.data_dir) if args.data_dir else default_base_dir()
    snapshot = base / "league_snapshots" / args.league
    org, name = resolve_org(snapshot, args.org)
    hitters, pitchers = read(org_rows(snapshot / "players.csv", org))
    pen = pitcher_program.Pen()
    lineups = hitter_program.solve(hitters)
    staff = pitcher_program.solve(pitchers, pen, min_lefties=args.min_lefties)
    print(report(name, hitters, pitchers, lineups, staff, pen))


if __name__ == "__main__":
    main()
