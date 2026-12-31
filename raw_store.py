"""The raw inputs, stored in app.db: each draft class's scouting export and each
league's joined StatsPlus snapshot (players and teams).

A table's header is kept once on its parent row (`draft_classes.columns`,
`league_snapshots.columns` / `team_columns`) and every row as a JSON array of
the CSV's cells, all strings, in file order. The readers hand back the dicts
`csv.DictReader` gave when these were files - a repeated column name keeps its
last value, a short row reads None - so nothing downstream can tell.

Each reader takes the header and the rows in one SELECT, so a refresh or an
upload landing meanwhile can't pair one version's header with another's rows.

The model-fitting scripts (`eval_rankings.py`, `ranking/fitting/`) and the
roster CLI read CSVs. Write them from the database, laid out as $DATA_DIR was:

    python -m raw_store export --out DIR [--class NAME ...] [--league ID ...]
"""
import argparse
import csv
import io
import json
import os
from pathlib import Path

import db


# ------------------------------------------------------------------ headers
# The pitching-control columns collide with the batting "CON" / "CON P" headers
# in an OOTP export. Older exports reuse those headers verbatim; newer ones
# duplicate them and the CSV writer de-dupes the second copy to "CON_1" /
# "CONT P_1". Either way we want them as "CONT" (current) and "CONT P" (potential).
_CONTROL_ALIASES = {
    "CON_1": "CONT",
    "CON P_1": "CONT P",
    "CONT P_1": "CONT P",
}


def normalise_header(header) -> list:
    """`header` with the pitching-control columns named "CONT" / "CONT P",
    whichever collision form the export used."""
    header = list(header)

    def present():
        return {h.strip() for h in header}

    # Explicit de-duped aliases: "CON_1" -> "CONT", "CONT P_1" -> "CONT P", ...
    for i, col in enumerate(header):
        target = _CONTROL_ALIASES.get(col.strip())
        if target and target not in present():
            header[i] = target

    # Older form: the pitching block is STU, MOV, CON, STU P, MOV P, CON P - the
    # control columns sit right after MOV / MOV P and are still literally "CON".
    for anchor, target in (("MOV", "CONT"), ("MOV P", "CONT P")):
        if target in present():
            continue
        try:
            j = header.index(anchor) + 1
        except ValueError:
            continue
        if j < len(header) and header[j].strip() in ("CON", "CON P"):
            header[j] = target
    return header


# ---------------------------------------------------------------- encoding
def _dumps(cells) -> str:
    return json.dumps(cells, ensure_ascii=False, separators=(",", ":"))


def _row_dict(header, cells) -> dict:
    """What csv.DictReader makes of the row."""
    row = dict(zip(header, cells))
    if len(cells) < len(header):
        row.update(dict.fromkeys(header[len(cells):]))
    elif len(cells) > len(header):
        row[None] = cells[len(header):]
    return row


def _dicts(found):
    """The rows of a `_select` as dicts, decoded one at a time: the compact
    text is all that's held for a caller that streams them."""
    header = json.loads(found[0]["attrs"]) if found and found[0]["attrs"] else []
    return (_row_dict(header, json.loads(r["attrs"])) for r in found[1:])


def _select(parent, key, column, table, owner, value, where="", params=()) -> list:
    """The header (first) and the rows, in file order, from one statement."""
    return db.query(
        f"SELECT -1 AS row_index, {column} AS attrs FROM {parent} WHERE {key} = ? "
        f"UNION ALL SELECT row_index, attrs FROM {table} WHERE {owner} = ?{where} "
        "ORDER BY row_index",
        (value, value, *params),
    )


def _cell(value) -> str:
    """A value as csv.writer would write it."""
    return "" if value is None else str(value)


def _last_index(header, name) -> int:
    """Where DictReader reads `name`: its last column of that name, or -1."""
    return max((i for i, h in enumerate(header) if h == name), default=-1)


def _at(cells, i) -> str:
    return cells[i] if 0 <= i < len(cells) else ""


def _org_key(value) -> str:
    try:
        return str(int(float(value)))
    except (TypeError, ValueError):
        return ""


# ----------------------------------------------------------- draft classes
def _class(name, where="", params=()) -> list:
    return _select("draft_classes", "name", "columns", "class_players", "class_name", name, where, params)


def has_class(name) -> bool:
    """Whether the class is registered with a dataset."""
    return db.query_one("SELECT 1 FROM draft_classes WHERE name = ? AND columns IS NOT NULL", (name,)) is not None


def class_rows(name):
    """The class's dataset rows, lazily; empty without one."""
    return _dicts(_class(name))


def class_ids(name) -> set:
    return {r[0] for r in db.query(
        "SELECT DISTINCT player_id FROM class_players WHERE class_name = ? AND player_id != ''", (name,))}


def class_count(name) -> int:
    return db.query_one("SELECT COUNT(*) FROM class_players WHERE class_name = ?", (name,))[0]


def save_class(name, header, rows) -> None:
    """Replace a registered class's dataset with `rows` (lists of cells)."""
    header = normalise_header(header)
    at = _last_index(header, "ID")
    with db.transaction() as conn:
        conn.execute("UPDATE draft_classes SET columns = ? WHERE name = ?", (_dumps(header), name))
        conn.execute("DELETE FROM class_players WHERE class_name = ?", (name,))
        conn.executemany(
            "INSERT INTO class_players (class_name, row_index, player_id, attrs) VALUES (?, ?, ?, ?)",
            ((name, i, _at(r, at), _dumps(r)) for i, r in enumerate(r for r in rows if r)),
        )


# -------------------------------------------------------------- snapshots
def _players(league_id, where="", params=()) -> list:
    return _select("league_snapshots", "league_id", "columns", "snapshot_players", "league_id",
                   league_id, where, params)


def has_snapshot(league_id) -> bool:
    return db.query_one(
        "SELECT 1 FROM league_snapshots WHERE league_id = ? AND columns IS NOT NULL", (league_id,)) is not None


def snapshot_rows(league_id, org=None):
    """The league's player rows, lazily, or only `org`'s; empty before its
    first snapshot."""
    if org is None:
        return _dicts(_players(league_id))
    return _dicts(_players(league_id, " AND org_id = ?", (_org_key(org),)))


def snapshot_row(league_id, player_id) -> "dict | None":
    return next(_dicts(_players(league_id, " AND player_id = ?", (str(player_id),))), None)


def team_rows(league_id):
    return _dicts(_select("league_snapshots", "league_id", "team_columns", "snapshot_teams", "league_id", league_id))


def save_snapshot(league_id, header, rows, team_header, team_rows) -> None:
    """Replace the league's players and teams with `rows` / `team_rows` (lists
    of cells). The league_snapshots row has to exist: the caller writes it and
    this in one transaction."""
    pid, org = _last_index(header, "ID"), _last_index(header, "snap_org_id")
    with db.transaction() as conn:
        conn.execute("UPDATE league_snapshots SET columns = ?, team_columns = ? WHERE league_id = ?",
                     (_dumps(header), _dumps(team_header), league_id))
        conn.execute("DELETE FROM snapshot_players WHERE league_id = ?", (league_id,))
        conn.execute("DELETE FROM snapshot_teams WHERE league_id = ?", (league_id,))
        conn.executemany(
            "INSERT INTO snapshot_players (league_id, row_index, player_id, org_id, attrs) VALUES (?, ?, ?, ?, ?)",
            ((league_id, i, _at(r, pid), _org_key(_at(r, org)), _dumps(r))
             for i, r in enumerate(r for r in rows if r)),
        )
        conn.executemany(
            "INSERT INTO snapshot_teams (league_id, row_index, attrs) VALUES (?, ?, ?)",
            ((league_id, i, _dumps(r)) for i, r in enumerate(r for r in team_rows if r)),
        )


def cells(rows, fieldnames) -> list:
    """Row dicts as lists of cells under `fieldnames`."""
    return [[_cell(r.get(f)) for f in fieldnames] for r in rows]


def parse_csv(text) -> tuple:
    """(header, rows) of a CSV's text."""
    reader = csv.reader(io.StringIO(text, newline=""))
    return next(reader, []), list(reader)


# ------------------------------------------------------------------ export
def _write(found, f) -> None:
    writer = csv.writer(f)
    writer.writerow(json.loads(found[0]["attrs"]))
    writer.writerows(json.loads(r["attrs"]) for r in found[1:])


def write_players_csv(league_id, f) -> None:
    """The league's players as the players.csv the snapshot used to be."""
    _write(_players(league_id), f)


def _export(path: Path, found) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", newline="") as f:
        _write(found, f)
    os.replace(tmp, path)


def export(out, classes=None, leagues=None) -> list:
    """Write datasets/<class>.csv and league_snapshots/<league>/{players,teams}.csv
    + meta.json under `out`: those named, or everything when neither is given.
    Returns the paths written."""
    out = Path(out)
    if classes is None and leagues is None:
        classes = [r[0] for r in db.query("SELECT name FROM draft_classes WHERE columns IS NOT NULL ORDER BY name")]
        leagues = [r[0] for r in db.query(
            "SELECT league_id FROM league_snapshots WHERE columns IS NOT NULL ORDER BY league_id")]
    missing = [n for n in classes or () if not has_class(n)] + [n for n in leagues or () if not has_snapshot(n)]
    if missing:
        raise LookupError(f"Nothing stored for {', '.join(missing)}.")
    written = []
    for name in classes or ():
        path = out / "datasets" / f"{name}.csv"
        _export(path, _class(name))
        written.append(path)
    for league_id in leagues or ():
        from league_snapshot import LeagueSnapshotContext

        folder = out / "league_snapshots" / league_id
        _export(folder / "players.csv", _players(league_id))
        _export(folder / "teams.csv", _select(
            "league_snapshots", "league_id", "team_columns", "snapshot_teams", "league_id", league_id))
        (folder / "meta.json").write_text(json.dumps(LeagueSnapshotContext(league_id).load_meta()))
        written += [folder / "players.csv", folder / "teams.csv", folder / "meta.json"]
    return written


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)
    e = sub.add_parser("export", help="write the stored datasets and snapshots as CSVs")
    e.add_argument("--out", required=True, help="folder to write, laid out like $DATA_DIR")
    e.add_argument("--class", dest="classes", action="append", metavar="NAME", help="only this class (repeatable)")
    e.add_argument("--league", dest="leagues", action="append", metavar="ID", help="only this league (repeatable)")
    args = p.parse_args(argv)
    try:
        written = export(args.out, args.classes, args.leagues)
    except LookupError as exc:
        raise SystemExit(str(exc)) from exc
    for path in written:
        print(path)


if __name__ == "__main__":
    main()
