"""The model is versioned by what it scores (ranking/fingerprint.py) when the
build wrote a fingerprint, and by its source otherwise."""
import pytest

from ranking import fingerprint, manifest


@pytest.fixture
def fresh_versions():
    manifest.model_version.cache_clear()
    yield
    manifest.model_version.cache_clear()


def test_the_builds_fingerprint_versions_the_model(tmp_path, monkeypatch, fresh_versions):
    written = tmp_path / "model_fingerprint.txt"
    written.write_text("fp-abc123\n")
    monkeypatch.setattr(manifest, "FINGERPRINT_FILE", written)
    assert manifest.model_version() == "fp-abc123"


def test_without_one_the_source_hash_does(tmp_path, monkeypatch, fresh_versions):
    monkeypatch.setattr(manifest, "FINGERPRINT_FILE", tmp_path / "missing.txt")
    assert manifest.model_version() == manifest.source_version()


def test_the_fingerprint_moves_with_the_scores_and_nothing_else():
    draft, league = fingerprint.draft_rows(30), fingerprint.league_rows(30)
    first = fingerprint.compute(draft=draft, league=league)
    assert first.startswith("fp-")
    assert fingerprint.compute(draft=draft, league=league) == first

    # one player's rating moves -> his scores move -> a new fingerprint
    league[0] = {**league[0], "CON P": "80", "CON": "75"}
    assert fingerprint.compute(draft=draft, league=league) != first


def test_every_league_with_its_own_fits_is_fingerprinted():
    leagues = {league for engine, _, league, _ in fingerprint.combinations() if engine == "v2"}
    assert {None, "yfmlb", "wbf"} <= leagues
