"""The season's schedule, every game played or not, from OOTP's HTML reports
on StatsPlus (plans/season-sim-plan.md). The API has no schedule; the report
`leagues/league_<lid>_schedule_grid.html` does, on one public page.

The grid is one row a date (month, day; no year: it's the season the league
file is in) and one column a club. A cell names the opponent, linked to his
club id, with the class saying where: `gh` the column's club is home, `ga`
away, `go` an off day. Every game shows up twice, once in each club's
column; it's read from the home side.

It includes spring training. The regular season starts after the first
league-wide break of BREAK_DAYS or more before May (yfmlb 2043: spring
training 3/2-4/2, nothing 4/3-4/5, opening day 4/6).

    $DATA_DIR/league_stats/<league>/schedule/<season>.csv   one row a game, Game's fields

    python -m season.schedule <league_id> <season>     fetch, parse and store it
"""
import argparse
import csv
import re
import sys
from dataclasses import astuple
from datetime import date
from pathlib import Path

import statsplus_api
from context import default_base_dir
from season import games as G

SPRING = 2      # StatsPlus's game_type for spring training
BREAK_DAYS = 2
BREAK_BEFORE = "05-01"
# a grid with fewer games a club than this isn't a season's schedule
MIN_GAMES_A_CLUB = 100

_ROW = re.compile(r"<tr>\s*(<td class=\"g[et]\".*?)</tr>", re.S)
_CELL = re.compile(r'<td class="(g[a-z])"[^>]*>(.*?)</td>', re.S)
_OPPONENT = re.compile(r"team_(\d+)\.html")
_TAGS = re.compile(r"<[^>]+>")


class GridError(ValueError):
    pass


def parse(html: str, season: int) -> list:
    """[Game] for every game on the grid, oldest first: spring training games
    as SPRING, the rest REGULAR, scores blank."""
    header, games = None, []
    for row in _ROW.findall(html):
        cells = _CELL.findall(row)
        if cells and cells[0][0] == "gt":
            header = [_TAGS.sub("", c).strip() for _, c in cells]
            continue
        if header is None or len(cells) != len(header):
            continue
        try:
            day = date(season, int(_TAGS.sub("", cells[0][1])), int(_TAGS.sub("", cells[1][1])))
        except ValueError:
            continue
        for col, (cls, content) in enumerate(cells[2:], start=2):
            if cls != "gh":
                continue
            # the column's club is home; the cell links his opponent (two
            # links: a doubleheader)
            for opp in _OPPONENT.findall(content):
                games.append((day, col, int(opp)))
    if header is None:
        raise GridError("No schedule grid on the page.")
    return _resolve(games, header, html, season)


def _club_ids(html: str) -> dict:
    """{abbreviation: club id} from the grid's own links (each opponent cell
    links his club and shows his abbreviation)."""
    out = {}
    for tid, abbr in re.findall(r'team_(\d+)\.html">([^<]+)<', html):
        out.setdefault(abbr.strip(), int(tid))
    return out


def _resolve(raw, header, html, season) -> list:
    ids = _club_ids(html)
    missing = [a for a in header[2:] if a not in ids]
    if missing:
        raise GridError(f"Clubs on the grid with no link to their id: {', '.join(missing)}")
    games = [(day, ids[header[col]], away) for day, col, away in raw]
    games.sort()
    start = regular_start(sorted({d for d, _, _ in games}))
    return [G.Game(f"grid{n}", d.isoformat(), G.REGULAR if d >= start else SPRING, home, away, 0, 0, "", "", 9)
            for n, (d, home, away) in enumerate(games)]


def regular_start(days) -> date:
    """The first day of the regular season: the first game day after a
    league-wide break of BREAK_DAYS or more that comes before May and after
    some games; the first game day when there's no such break."""
    for a, b in zip(days, days[1:]):
        if (b - a).days - 1 >= BREAK_DAYS and b.strftime("%m-%d") < BREAK_BEFORE:
            return b
    return days[0] if days else date.max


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


def pull(league: dict, season: int, base=None) -> Path:
    """Fetch, parse and store `league`'s schedule grid as `season`'s (the
    season its league file is in)."""
    lgdata = G.read_lgdata(league["id"], base)
    html = statsplus_api.fetch_schedule_grid(league["league_url"], G.top_league(lgdata))
    games = parse(html, season)
    clubs = G.clubs(lgdata)
    regular = [g for g in games if g.game_type == G.REGULAR]
    if len(regular) < MIN_GAMES_A_CLUB * len(clubs) / 2:
        raise GridError(f"{len(regular)} regular-season games on the grid for {len(clubs)} clubs.")
    return write(league["id"], season, games, base)


def main(argv=None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("league_id")
    p.add_argument("season", type=int, help="the season the league file is in (the grid has no year)")
    args = p.parse_args(argv)

    from web.leagues import get_league

    league = get_league(args.league_id)
    if not league or not league.get("league_url"):
        sys.exit(f"League {args.league_id!r} has no StatsPlus URL.")
    path = pull(league, args.season)
    games = read(args.league_id, args.season)
    regular = [g for g in games if g.game_type == G.REGULAR]
    print(f"{path}: {len(regular)} regular-season games from {regular[0].date}, {len(games) - len(regular)} in spring training")


if __name__ == "__main__":
    main()
