"""Where a fitted artifact comes from (plans/league-models-plan.md).

A league scores on its own fit of an artifact when it has one, at
`artifacts/leagues/<league>/<name>.json`, and on the default league's
(`artifacts/<name>.json`, yfmlb's) everywhere else. A league with no files of
its own scores exactly as the default league does.
"""
from pathlib import Path

ARTIFACTS_DIR = Path(__file__).resolve().parent / "artifacts"
LEAGUES_DIR = ARTIFACTS_DIR / "leagues"
# the league the default artifacts are fit on
DEFAULT_LEAGUE = "yfmlb"

_loaded = {}


def resolve(name: str, league: str = None) -> tuple:
    """(path, own): `league`'s own file and `league`, or the default file and
    None."""
    if league and league != DEFAULT_LEAGUE:
        path = LEAGUES_DIR / league / f"{name}.json"
        if path.exists():
            return path, league
    return ARTIFACTS_DIR / f"{name}.json", None


def load(name: str, league, build):
    """`build(path)` for `league`'s `name`, once per file. The result's
    `league` is the league whose own fit it is (None for the default)."""
    path, own = resolve(name, league)
    key = (build, path)
    if key not in _loaded:
        model = build(path)
        model.league = own
        _loaded[key] = model
    return _loaded[key]


def label(version: str, own: str = None) -> str:
    """The manifest's name for an artifact: its version, with "@<league>" for
    a league's own fit."""
    return f"{version}@{own}" if own else version


def own_files(league: str) -> list:
    """The artifacts `league` has its own fit of, by name."""
    folder = LEAGUES_DIR / league
    return sorted(p.stem for p in folder.glob("*.json")) if league and folder.is_dir() else []
