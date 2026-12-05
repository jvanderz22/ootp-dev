"""The season sim (plans/season-sim-plan.md): projected records, runs and
October odds for every club, from their ratings.

    python -m season --league yfmlb [--data-dir fly_data] [--date 2043-04-06] [--sims 10000] [--no-injuries]

`--date` picks a snapshot (season archive or forecast copy, season.fit
`snapshots`); the latest by default. The calibration is
season/artifacts/calibration_v1.json (`python -m season.fit`).
"""
import argparse
from pathlib import Path

from context import default_base_dir
from season import fit as F
from season import sim


def report(result, fmt_name="") -> str:
    lines = [f"{'Club':<26} {'W':>5} {'L':>5} {'10-90%':>9} {'RS':>5} {'RA':>5}  {'Div':>5} {'Post':>5} {'Bye':>5} {'Pen':>5} {'Title':>5}"]
    for r in result.table():
        lines.append(f"{r['name'][:26]:<26} {r['wins']:5.1f} {r['losses']:5.1f} {r['p10']:4.0f}-{r['p90']:<4.0f} "
                     f"{r['rs']:5.0f} {r['ra']:5.0f}  {r['division']:5.0%} {r['playoffs']:5.0%} {r['bye']:5.0%} "
                     f"{r['pennant']:5.0%} {r['title']:5.0%}")
    return "\n".join(lines)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--league", default="yfmlb")
    p.add_argument("--data-dir", help="a DATA_DIR copy, e.g. fly_data (default: the app's)")
    p.add_argument("--date", help="the snapshot's in-game date (default: the latest)")
    p.add_argument("--sims", type=int, default=sim.SIMS)
    p.add_argument("--seed", type=int, default=sim.SEED)
    p.add_argument("--no-injuries", action="store_true", help="healthy all season (the 2026-12-05 sim)")
    args = p.parse_args(argv)
    base = Path(args.data_dir) if args.data_dir else default_base_dir()
    found = F.snapshots(args.league, base)
    if not found:
        raise SystemExit(f"No {args.league} snapshots.")
    date, path = next(((d, x) for d, x in found if d == args.date), found[-1]) if args.date else found[-1]
    if args.date and date != args.date:
        raise SystemExit(f"No snapshot dated {args.date}: {', '.join(d for d, _ in found)}")
    teams = F.teams_for(args.league, date, path, base)
    result = sim.run(args.league, date, teams, base, sims=args.sims, seed=args.seed,
                     rates=None if args.no_injuries else "league")
    banked = sum(b[0] for b in result.banked.values())
    source = sim.schedule(args.league, date, base).source
    print(f"{args.league} from {date} ({path.name}): {args.sims:,} sims, {banked} games banked, "
          f"the rest from {'the schedule grid' if source == 'grid' else source + chr(39) + 's schedule'}; "
          f"talent sd {result.talent_sd:.3f} W%, injuries {result.injury_sd:.3f}\n")
    print(report(result))


if __name__ == "__main__":
    main()
