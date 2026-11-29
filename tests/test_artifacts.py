"""League-specific artifacts (ranking/artifacts.py, plans/league-models-plan.md):
a league scores on its own fit where it has one, the default league's elsewhere."""
import json
from pathlib import Path

import pytest

from ranking import artifacts, hitter_talent, manifest, value
from ranking.profiles import PROFILES
from ranking.stages.talent import Talent


@pytest.fixture
def leagues_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(artifacts, "LEAGUES_DIR", tmp_path)
    monkeypatch.setattr(artifacts, "_loaded", {})
    return tmp_path


def _own_fit(leagues_dir, league, name, **change):
    data = json.loads((artifacts.ARTIFACTS_DIR / f"{name}.json").read_text())
    data.update(change)
    folder = leagues_dir / league
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.json").write_text(json.dumps(data))


def test_a_league_without_its_own_fit_gets_the_default(leagues_dir):
    path, own = artifacts.resolve(hitter_talent.ARTIFACT, "wbf")
    assert path == artifacts.ARTIFACTS_DIR / f"{hitter_talent.ARTIFACT}.json"
    assert own is None
    assert hitter_talent.load(league="wbf") is hitter_talent.load()


def test_the_default_league_always_reads_the_default_files(leagues_dir):
    _own_fit(leagues_dir, artifacts.DEFAULT_LEAGUE, hitter_talent.ARTIFACT)
    assert artifacts.resolve(hitter_talent.ARTIFACT, artifacts.DEFAULT_LEAGUE)[1] is None


def test_a_leagues_own_fit_is_picked_up_and_labelled(leagues_dir):
    _own_fit(leagues_dir, "wbf", hitter_talent.ARTIFACT, mlb_runs_per_pa=0.2)
    own = hitter_talent.load(league="wbf")
    assert own.league == "wbf"
    assert own.mlb_runs_per_pa == 0.2
    assert hitter_talent.load().mlb_runs_per_pa != 0.2
    assert artifacts.own_files("wbf") == [hitter_talent.ARTIFACT]
    assert Talent(PROFILES["overall"], "wbf").artifacts["hitter-talent"] == f"{hitter_talent.ARTIFACT}@wbf"
    # its other artifacts stay the default's
    assert Talent(PROFILES["overall"], "wbf").artifacts["pitcher-talent"] == "pitcher_talent_v1"


def test_a_default_run_keeps_its_manifest_names(leagues_dir):
    assert Talent(PROFILES["overall"]).artifacts == Talent(PROFILES["overall"], "wbf").artifacts
    assert value.load(league="wbf").league is None


def test_a_leagues_own_fits_count_toward_the_model_version():
    league_file = Path("ranking/artifacts/leagues/wbf/hitter_talent_v1.json")
    assert any(league_file.match(pattern) for pattern in manifest.MODEL_DATA)


def test_draft_and_prospect_boards_read_the_models_their_odds_were_fit_on(leagues_dir):
    from ranking import draft_odds, get_ranker, prospect_odds

    _own_fit(leagues_dir, "wbf", hitter_talent.ARTIFACT, mlb_runs_per_pa=0.2)
    own = f"{hitter_talent.ARTIFACT}@wbf"
    assert get_ranker("overall", league="wbf").manifest()["artifact_versions"]["hitter-talent"] == own
    for method in ("draft_class", "potential"):
        assert get_ranker(method, league="wbf").manifest()["artifact_versions"]["hitter-talent"] == hitter_talent.ARTIFACT

    # until the league has odds of its own
    folder = leagues_dir / "wbf"
    for name in (draft_odds.ARTIFACT, prospect_odds.ARTIFACT):
        (folder / f"{name}.json").write_text((artifacts.ARTIFACTS_DIR / f"{name}.json").read_text())
    for method in ("draft_class", "potential"):
        assert get_ranker(method, league="wbf").manifest()["artifact_versions"]["hitter-talent"] == own
