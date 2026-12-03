"""The background model warm-up: lookups wait for it, then it hands over."""
import threading

from scoring import model_cache


def test_scorer_lookups_wait_for_the_background_warm_up(monkeypatch):
    release, handed_over = threading.Event(), threading.Event()
    monkeypatch.setattr(model_cache, "warm", lambda: release.wait(5))
    model_cache.start_background_warm(then=handed_over.set)

    got = []
    lookup = threading.Thread(target=lambda: got.append(model_cache.get_pitcher_scorer()))
    lookup.start()
    lookup.join(0.2)
    assert not got  # still warming

    release.set()
    lookup.join(5)
    assert got and got[0] is model_cache.get_pitcher_scorer()
    assert handed_over.wait(5)


def test_a_failed_warm_up_still_frees_the_lookups(monkeypatch):
    def boom():
        raise RuntimeError("no training data")

    handed_over = threading.Event()
    monkeypatch.setattr(model_cache, "warm", boom)
    model_cache.start_background_warm(then=handed_over.set)
    assert handed_over.wait(5)
    assert model_cache.get_position_player_scorer() is not None
