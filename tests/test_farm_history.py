"""web/farm_history.py: the farm snapshots kept each April and August, and the
history scored off them."""
import json

import pytest

import league_snapshot
from tests.test_graphql import gql
from tests.test_league_snapshot import make_snapshot_csvs
from web import farm_history, leagues, org_rankings


@pytest.fixture
def client(data_dir, monkeypatch):
    from starlette.testclient import TestClient

    monkeypatch.setenv("APP_PASSWORD", "")
    from web.app import app

    return TestClient(app)


@pytest.fixture
def ctx(data_dir):
    lg = leagues.create_league(name="yfmlb", league_url="https://statsplus.net/yfmlb/")
    return league_snapshot.LeagueSnapshotContext(lg["id"])


def _build(ctx, *dates):
    for date in dates:
        league_snapshot.build_snapshot(ctx, *make_snapshot_csvs(), league_date=date)


def _score_all(ctx):
    out = farm_history.league_farm_history(ctx.league_id)
    while out["pending"]:
        left = out["pending"]
        out = farm_history.score_next(ctx.league_id)
        assert out["pending"] == left - 1
    return out


@pytest.mark.parametrize("date, slot", [
    ("2042-04-01", "2042-04-01"), ("2042-07-31", "2042-04-01"), ("2042-08-01", "2042-08-01"),
    ("2042-12-31", "2042-08-01"), ("2042-03-31", None), ("2043-01-15", None), ("", None), (None, None),
])
def test_farm_slot(date, slot):
    assert league_snapshot.farm_slot(date) == slot


def test_keeps_the_first_snapshot_of_each_slot(ctx):
    _build(ctx, "2042-03-30", "2042-04-02", "2042-06-01", "2042-08-03", "2042-09-01")
    assert {s: d for s, (_, d) in ctx.farm_snapshots().items()} == {
        "2042-04-01": "2042-04-02", "2042-08-01": "2042-08-03"}
    # the season archive still starts on 4/8
    assert json.loads((ctx.archive_dir / "2042.json").read_text())["league_date"] == "2042-06-01"


def test_a_season_archive_stands_in_for_its_slot(ctx):
    _build(ctx, "2042-04-09")
    assert not ctx.farm_dir.exists()
    assert ctx.farm_snapshots()["2042-04-01"] == (ctx.season_snapshot_file(2042), "2042-04-09")


def test_history_scores_each_snapshot_then_the_current_one(ctx):
    _build(ctx, "2042-04-02", "2042-08-03")
    out = farm_history.league_farm_history(ctx.league_id)
    assert out == {"snapshots": [], "pending": 2}
    out = farm_history.score_next(ctx.league_id)   # newest first
    assert [s["date"] for s in out["snapshots"]] == ["2042-08-03"]
    out = _score_all(ctx)
    assert [(s["date"], s["current"]) for s in out["snapshots"]] == [
        ("2042-04-02", False), ("2042-08-03", False)]

    _build(ctx, "2042-09-01")
    league_snapshot.ranked_rows(ctx, "potential")
    out = farm_history.league_farm_history(ctx.league_id)
    assert out["pending"] == 0
    assert [(s["date"], s["current"]) for s in out["snapshots"]][-1] == ("2042-09-01", True)
    # the same players scored from the file and from the stored ranking agree
    assert out["snapshots"][-1]["systems"] == out["snapshots"][0]["systems"]
    assert {s["org_name"] for s in out["snapshots"][0]["systems"]} == {"Milwaukee Brewers", "Pittsburgh Pirates"}


def test_a_new_model_or_formula_scores_them_again(ctx, monkeypatch):
    _build(ctx, "2042-04-02")
    assert _score_all(ctx)["pending"] == 0
    with monkeypatch.context() as m:
        m.setattr(farm_history, "model_version", lambda: "fp-new")
        assert farm_history.league_farm_history(ctx.league_id)["pending"] == 1
    with monkeypatch.context() as m:
        m.setattr(org_rankings, "ORG_WAR_POWER", 2.0)
        assert farm_history.league_farm_history(ctx.league_id)["pending"] == 1
    assert farm_history.league_farm_history(ctx.league_id)["pending"] == 0


def test_unreadable_snapshot_is_an_error(ctx):
    _build(ctx, "2042-04-02")
    path, _ = ctx.farm_snapshots()["2042-04-01"]
    path.write_bytes(b"not gzip")
    with pytest.raises(farm_history.service.InvalidInput, match="2042-04-02"):
        farm_history.score_next(ctx.league_id)
    assert farm_history.service.league_scoring_progress(ctx.league_id, farm_history.PROGRESS) is None


def test_graphql(client, ctx):
    fields = "{ pending snapshots { date current systems { orgId orgName orgShort score top100 prospects { id name position age war } } } }"
    query = f'{{ leagueFarmHistory(leagueId: "{ctx.league_id}") {fields} }}'
    assert gql(client, query)["leagueFarmHistory"] == {"pending": 0, "snapshots": []}
    _build(ctx, "2042-04-02")
    assert gql(client, query)["leagueFarmHistory"]["pending"] == 1
    out = gql(client, f'mutation {{ scoreFarmHistory(leagueId: "{ctx.league_id}") {fields} }}')["scoreFarmHistory"]
    assert out["pending"] == 0 and len(out["snapshots"][0]["systems"]) == 2
    assert out == gql(client, query)["leagueFarmHistory"]
