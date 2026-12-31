"""The stored raw inputs (raw_store.py): rows read back as csv.DictReader gave
them, the one-time import of the files, atomic replacement, and the export."""
import csv
import io
import json

import pytest

import db
import raw_store
import results_store
from context import DraftClassContext
from league_snapshot import LeagueSnapshotContext, build_snapshot, snapshot_summary
from tests.test_league_snapshot import make_snapshot_csvs
from web import leagues

# a repeated column, a repeated id, a blank id, a short row, a long row, a blank
# line, quoting and an accent
ODD = 'ID,POS,Name,POS\r\n1,SS,"Lee, Ann",2B\r\n1,C,Again,1B\r\n,SP,No Id,RP\r\n4,CF\r\n5,LF,José,LF,extra\r\n\r\n6,RF,Last,RF\r\n'


def _dict_rows(text):
    return list(csv.DictReader(io.StringIO(text, newline="")))


def _league(name="Raw"):
    return leagues.create_league(name, f"https://statsplus.net/{name.lower()}/")["id"]


def test_class_rows_match_dictreader(data_dir):
    DraftClassContext("odd").register()
    raw_store.save_class("odd", *raw_store.parse_csv(ODD))
    assert list(raw_store.class_rows("odd")) == _dict_rows(ODD)
    assert raw_store.class_count("odd") == len(_dict_rows(ODD))
    assert raw_store.class_ids("odd") == {"1", "4", "5", "6"}
    DraftClassContext("odd").unregister()
    assert db.query_one("SELECT COUNT(*) FROM class_players")[0] == 0


@pytest.mark.parametrize("header, want", [
    (["MOV", "CON_1", "CONT P_1"], ["MOV", "CONT", "CONT P"]),
    (["CON", "MOV", "CON", "STU P", "MOV P", "CON P"], ["CON", "MOV", "CONT", "STU P", "MOV P", "CONT P"]),
    (["CON", "MOV", "CONT"], ["CON", "MOV", "CONT"]),
])
def test_normalise_header(header, want):
    assert raw_store.normalise_header(header) == want


def test_snapshot_lookups(data_dir):
    lid = _league()
    assert not raw_store.has_snapshot(lid)
    assert list(raw_store.snapshot_rows(lid)) == [] and raw_store.snapshot_row(lid, "100") is None
    build_snapshot(LeagueSnapshotContext(lid), *make_snapshot_csvs())
    rows = list(raw_store.snapshot_rows(lid))
    assert raw_store.snapshot_row(lid, 200) == next(r for r in rows if r["ID"] == "200")
    assert raw_store.snapshot_row(lid, "nobody") is None
    org = rows[0]["snap_org_id"]
    assert list(raw_store.snapshot_rows(lid, int(org))) == [r for r in rows if r["snap_org_id"] == org]


def test_failed_refresh_keeps_the_last_snapshot(data_dir, monkeypatch):
    lid = _league()
    ctx = LeagueSnapshotContext(lid)
    build_snapshot(ctx, *make_snapshot_csvs())
    before = (ctx.load_meta(), list(raw_store.snapshot_rows(lid)), list(raw_store.team_rows(lid)))

    def broken(*args):
        raw_store.db.execute("DELETE FROM snapshot_players")
        raise RuntimeError("disk full")

    monkeypatch.setattr(raw_store, "save_snapshot", broken)
    with pytest.raises(RuntimeError):
        build_snapshot(ctx, *make_snapshot_csvs(), league_date="2042-07-01")
    assert (ctx.load_meta(), list(raw_store.snapshot_rows(lid)), list(raw_store.team_rows(lid))) == before


def test_failed_upload_keeps_the_last_dataset(data_dir, tmp_path):
    from load_draft_class import DatasetFormatError, create_dataset_from_upload

    good, bad = tmp_path / "good.csv", tmp_path / "bad.csv"
    good.write_text("ID,POS,Name\n1,SS,Ann\n")
    bad.write_text("ID,Name\n2,Bo\n")
    ctx = create_dataset_from_upload("up", good)
    version = ctx.data_version
    with pytest.raises(DatasetFormatError):
        create_dataset_from_upload("up", bad)
    assert ctx.data_version == version and raw_store.class_ids("up") == {"1"}


def test_a_new_version_rebuilds_the_summary(data_dir):
    lid = _league()
    ctx = LeagueSnapshotContext(lid)
    ratings, players, teams = make_snapshot_csvs()
    build_snapshot(ctx, ratings, players, teams)
    assert snapshot_summary(ctx)["levels"]
    lines = ratings.splitlines(keepends=True)
    build_snapshot(ctx, "".join(lines[:1]), players, teams)
    assert snapshot_summary(ctx)["levels"] == []


def _as_files(data_dir, lid):
    """Back to schema 13, the raw inputs in files as that version kept them."""
    raw_store.export(data_dir)
    with db.transaction() as conn:
        for table in ("class_players", "snapshot_players", "snapshot_teams"):
            conn.execute(f"DROP TABLE {table}")
        conn.execute("ALTER TABLE draft_classes DROP COLUMN columns")
        conn.execute("ALTER TABLE league_snapshots DROP COLUMN columns")
        conn.execute("ALTER TABLE league_snapshots DROP COLUMN team_columns")
        conn.execute("PRAGMA user_version = 13")
    db.close_all()


def test_import_round_trip_keeps_runs_current(data_dir):
    lid = _league()
    ctx = LeagueSnapshotContext(lid)
    build_snapshot(ctx, *make_snapshot_csvs())
    for name in ("odd", "no-file"):
        DraftClassContext(name).register()
    raw_store.save_class("odd", *raw_store.parse_csv(ODD))
    players, teams = list(raw_store.snapshot_rows(lid)), list(raw_store.team_rows(lid))
    meta, version = ctx.load_meta(), DraftClassContext("odd").data_version
    results_store.save_run(results_store.LEAGUE, lid, "overall", meta["version"], [])

    _as_files(data_dir, lid)

    assert db.query_one("PRAGMA user_version")[0] == len(db._MIGRATIONS)
    assert list(raw_store.class_rows("odd")) == _dict_rows(ODD)
    assert list(raw_store.snapshot_rows(lid)) == players and list(raw_store.team_rows(lid)) == teams
    assert ctx.load_meta() == meta and DraftClassContext("odd").data_version == version
    assert results_store.run_info(results_store.LEAGUE, lid, "overall")["source_version"] == meta["version"]
    assert not DraftClassContext("no-file").exists()
    assert (data_dir / "datasets" / "odd.csv").exists()   # left where it was


def test_unreadable_file_rolls_the_import_back(data_dir):
    DraftClassContext("odd").register()
    raw_store.save_class("odd", *raw_store.parse_csv(ODD))
    _as_files(data_dir, None)
    path = data_dir / "datasets" / "odd.csv"
    good = path.read_bytes()
    path.write_bytes(b"ID,POS,Name\n1,SS,\xff\xfe\n")
    with pytest.raises(UnicodeDecodeError):
        db.connect()
    path.write_bytes(good)
    assert list(raw_store.class_rows("odd")) == _dict_rows(ODD)


def test_export_writes_the_old_layout(data_dir, tmp_path):
    lid = _league()
    build_snapshot(LeagueSnapshotContext(lid), *make_snapshot_csvs(), league_date="2042-05-01")
    DraftClassContext("odd").register()
    raw_store.save_class("odd", *raw_store.parse_csv(ODD))
    out = tmp_path / "out"
    raw_store.main(["export", "--out", str(out)])
    assert _dict_rows((out / "datasets" / "odd.csv").read_bytes().decode()) == _dict_rows(ODD)
    folder = out / "league_snapshots" / lid
    assert _dict_rows((folder / "players.csv").read_bytes().decode()) == list(raw_store.snapshot_rows(lid))
    assert json.loads((folder / "meta.json").read_text())["league_date"] == "2042-05-01"

    only = tmp_path / "only"
    assert raw_store.export(only, classes=["odd"]) == [only / "datasets" / "odd.csv"]
    with pytest.raises(LookupError):
        raw_store.export(only, leagues=["nope"])
