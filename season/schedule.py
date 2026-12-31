"""The season's schedule, every game played or not, from StatsPlus's
`/api/schedule/` (plans/season-sim-plan.md). It covers the season the league
file is in: spring training and the all-star game too, told apart by
`game_type`, so read REGULAR games off it.

    $DATA_DIR/league_stats/<league>/schedule/<season>.csv   one row a game, Game's fields

    python -m season.schedule <league_id> <season>     fetch and store it

Fetch on the Fly machine, as with season.games: a token over a week old
rotates on its next use.
"""
import argparse
import csv
import sys
from dataclasses import astuple
from pathlib import Path

import statsplus_api
from context import default_base_dir
from season import games as G

# fewer games a club than this isn't a season's schedule
MIN_GAMES_A_CLUB = 100


class ScheduleError(ValueError):
    pass


def schedule_file(league_id, season, base=None) -> Path:
    return Path(base or default_base_dir()) / "league_stats" / league_id / "schedule" / f"{season}.csv"


def write(league_id, season, games, base=None) -> Path:
    path = schedule_file(league_id, season, base)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(G.FIELDS)
        w.writerows(astuple(g) for g in games)
    tmp.replace(path)
    return path


def read(league_id, season, base=None) -> list:
    """The stored schedule for `season`, oldest first ([] when none)."""
    path = schedule_file(league_id, season, base)
    if not path.exists():
        return []
    ints = {"game_type", "home", "away", "home_runs", "away_runs", "innings"}
    with open(path, newline="") as f:
        return [G.Game(**{k: int(v) if k in ints else v for k, v in r.items()}) for r in csv.DictReader(f)]


def pull(league: dict, season: int, auth=None, base=None) -> Path:
    """Fetch and store `league`'s schedule for `season`, the season its
    league file is in. ScheduleError when StatsPlus has another season's, or
    not a full one."""
    if auth is None:
        from web.leagues import statsplus_auth

        auth = statsplus_auth(league)
    lgdata = G.read_lgdata(league["id"], base)
    text = statsplus_api.fetch_schedule(league["league_url"], auth, lid=G.top_league(lgdata))
    games = [g for g in G.parse(text, unplayed=True) if g.season == season]
    clubs = G.clubs(lgdata)
    regular = [g for g in games if g.game_type == G.REGULAR]
    if len(regular) < MIN_GAMES_A_CLUB * len(clubs) / 2:
        raise ScheduleError(f"{len(regular)} {season} regular-season games on the schedule for {len(clubs)} clubs.")
    return write(league["id"], season, games, base)


def main(argv=None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("league_id")
    p.add_argument("season", type=int, help="the season the league file is in")
    args = p.parse_args(argv)

    from web.leagues import get_league, has_statsplus_auth

    league = get_league(args.league_id)
    if not league or not league.get("league_url") or not has_statsplus_auth(league):
        sys.exit(f"League {args.league_id!r} isn't set up with a StatsPlus URL and API token.")
    path = pull(league, args.season)
    regular = [g for g in read(args.league_id, args.season) if g.game_type == G.REGULAR]
    print(f"{path}: {len(regular)} regular-season games, {regular[0].date} to {regular[-1].date}")


if __name__ == "__main__":
    main()
