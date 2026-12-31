"""The big-league game log and the league's shape, for the season sim
(plans/season-sim-plan.md).

    $DATA_DIR/league_stats/<league>/games/<season>.csv   one row a game, sides named
    $DATA_DIR/league_stats/<league>/lgdata.json         clubs, leagues, divisions

    python -m season.games <league_id> [--season 2043]     fetch and store both

Fetch on the Fly machine, never against a copied app.db: a StatsPlus token
over a week old rotates on its next use and the old one dies at once.

StatsPlus's `/gamehistory/` puts the away club in `runs0` / `starter0` and the
home club in `runs1` / `starter1` (checked against the 2042 stats). Rows are
stored here with the sides named, so nothing downstream has to remember that.
"""
import argparse
import csv
import io
import json
import sys
from collections import defaultdict
from dataclasses import astuple, dataclass, fields
from pathlib import Path

import statsplus_api
from context import default_base_dir

REGULAR, PLAYOFF = 0, 3   # `game_type`


@dataclass(frozen=True)
class Game:
    game_id: str
    date: str
    game_type: int
    home: int
    away: int
    home_runs: int
    away_runs: int
    home_starter: str
    away_starter: str
    innings: int

    @property
    def season(self) -> int:
        return int(self.date[:4])

    @property
    def home_won(self) -> bool:
        return self.home_runs > self.away_runs


FIELDS = tuple(f.name for f in fields(Game))


@dataclass(frozen=True)
class Club:
    id: int
    name: str
    abbr: str
    league: int      # StatsPlus's sub-league: AL / NL, Western / Eastern
    division: int


def _int(value, default=0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def parse(text: str, unplayed: bool = False) -> list:
    """Games from `/gamehistory/` CSV text (or `/schedule/`'s, the same
    columns), sides named, oldest first: the played ones, or with `unplayed`
    every one (scores 0 until it's played)."""
    games = []
    for r in csv.DictReader(io.StringIO(text)):
        if not r.get("date") or not (unplayed or r.get("played", "1") == "1"):
            continue
        games.append(Game(
            game_id=r["game_id"], date=r["date"][:10], game_type=_int(r["game_type"]),
            home=_int(r["home_team"]), away=_int(r["away_team"]),
            home_runs=_int(r["runs1"]), away_runs=_int(r["runs0"]),
            home_starter=str(r.get("starter1") or ""), away_starter=str(r.get("starter0") or ""),
            innings=_int(r.get("innings"), 9)))
    return sorted(games, key=lambda g: (g.date, g.game_id))


def _dir(league_id: str, base=None) -> Path:
    return Path(base or default_base_dir()) / "league_stats" / league_id


def season_file(league_id: str, season: int, base=None) -> Path:
    return _dir(league_id, base) / "games" / f"{season}.csv"


def write(league_id: str, games, base=None) -> list:
    """Store `games` a file a season. Returns the files written."""
    per = defaultdict(list)
    for g in games:
        per[g.season].append(g)
    written = []
    for season, rows in sorted(per.items()):
        path = season_file(league_id, season, base)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        with open(tmp, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(FIELDS)
            w.writerows(astuple(g) for g in rows)
        tmp.replace(path)
        written.append(path)
    return written


def read(league_id: str, season: int, base=None) -> list:
    """One season's stored games, oldest first ([] when none are stored)."""
    path = season_file(league_id, season, base)
    if not path.exists():
        return []
    ints = {"game_type", "home", "away", "home_runs", "away_runs", "innings"}
    with open(path, newline="") as f:
        return [Game(**{k: int(v) if k in ints else v for k, v in r.items()}) for r in csv.DictReader(f)]


def seasons(league_id: str, base=None) -> list:
    d = _dir(league_id, base) / "games"
    return sorted(int(p.stem) for p in d.glob("*.csv")) if d.exists() else []


def write_lgdata(league_id: str, lgdata: dict, base=None) -> Path:
    path = _dir(league_id, base) / "lgdata.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(lgdata))
    return path


def read_lgdata(league_id: str, base=None) -> dict:
    return json.loads((_dir(league_id, base) / "lgdata.json").read_text())


def top_league(lgdata: dict) -> int:
    """The big league's StatsPlus league id (level 1)."""
    return min(lgdata["leagues"], key=lambda lg: (lg.get("level") or 99, lg["league_id"]))["league_id"]


def clubs(lgdata: dict) -> dict:
    """{club id: Club} for the big league's clubs."""
    top = top_league(lgdata)
    return {t["team_id"]: Club(t["team_id"], f"{t['name']} {t['nickname']}".strip(), t.get("abbr") or "",
                               t["sub_league_id"], t["division_id"])
            for t in lgdata["teams"] if t["league_id"] == top and t.get("parent_team_id", 0) == 0}


def pull(league: dict, auth=None, base=None, log=print, season=None) -> list:
    """Fetch and store the game log and lgdata for `league` (a `web/leagues.py`
    dict): every season, or just `season` (what a sim needs to bank the
    games played so far)."""
    if auth is None:
        from web.leagues import statsplus_auth

        auth = statsplus_auth(league)
    url = league["league_url"]
    text = statsplus_api.fetch_game_history(url, auth, year=season)
    if "too soon" in text[:200].lower():
        raise RuntimeError(f"StatsPlus: {text.strip()[:120]}")
    games = parse(text)
    written = write(league["id"], games, base)
    written.append(write_lgdata(league["id"], statsplus_api.fetch_league_data(url, auth), base))
    log(f"{len(games)} games, seasons {games[0].season}-{games[-1].season}" if games else "no games")
    return written


def main(argv=None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("league_id")
    p.add_argument("--season", type=int, help="only this season (default: every one)")
    args = p.parse_args(argv)

    from web.leagues import get_league, has_statsplus_auth

    league = get_league(args.league_id)
    if not league or not league.get("league_url") or not has_statsplus_auth(league):
        sys.exit(f"League {args.league_id!r} isn't set up with a StatsPlus URL and API token.")
    pull(league, season=args.season)


if __name__ == "__main__":
    main()
