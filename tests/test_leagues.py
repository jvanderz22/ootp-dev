"""Unit coverage for web/leagues.py: storage, the class<->league mapping, the
single-league fallback, and the one-time migration from the old app-wide
web_config.json league URL."""
import json

import pytest

from web import leagues


def _make_class(data_dir, name, config=None):
    from context import DraftClassContext

    (data_dir / "datasets").mkdir(parents=True, exist_ok=True)
    (data_dir / "datasets" / f"{name}.csv").write_text("ID,POS,Name\n1,SS,Test\n")
    ctx = DraftClassContext(name)
    ctx.register()
    ctx.save_config(config or {"ranking_method": "draft_class"})


def test_create_list_and_assign(data_dir):
    _make_class(data_dir, "alpha")
    _make_class(data_dir, "beta")

    lg = leagues.create_league("My League", "yfmlb", 7, ["alpha"])
    other = leagues.create_league("Other", "wbf")
    assert lg["id"] == "my-league"
    assert lg["league_url"] == "https://statsplus.net/yfmlb/"
    assert lg["default_lid"] == 7

    # two leagues -> no single-league fallback; only the explicit pin counts
    assert leagues.class_names_for_league("my-league") == ["alpha"]
    assert leagues.class_names_for_league(other["id"]) == []
    assert leagues.explicit_class_league_id("alpha") == "my-league"
    assert leagues.explicit_class_league_id("beta") is None
    assert leagues.league_for_class("alpha")["id"] == "my-league"
    assert leagues.league_for_class("beta") is None


def test_single_league_fallback(data_dir):
    _make_class(data_dir, "alpha")
    leagues.create_league("Only", "yfmlb")
    # class has no explicit league_id, but there is exactly one league
    assert leagues.explicit_class_league_id("alpha") is None
    assert leagues.league_for_class("alpha")["id"] == "only"
    # ...but listing is explicit-only: an unpinned class is "unmapped"
    assert leagues.class_names_for_league("only") == []


def test_slug_dedupe(data_dir):
    a = leagues.create_league("League")
    b = leagues.create_league("League")
    assert {a["id"], b["id"]} == {"league", "league-2"}


def test_update_reassigns_and_delete_unassigns(data_dir):
    _make_class(data_dir, "alpha")
    _make_class(data_dir, "beta")
    lg = leagues.create_league("L", "yfmlb", class_names=["alpha"])

    leagues.update_league(lg["id"], class_names=["beta"])
    assert leagues.explicit_class_league_id("alpha") is None
    assert leagues.explicit_class_league_id("beta") == lg["id"]

    leagues.delete_league(lg["id"])
    assert leagues.load_leagues() == []
    assert leagues.explicit_class_league_id("beta") is None


def test_reject_foreign_host(data_dir):
    from statsplus_api import StatsPlusError

    with pytest.raises(StatsPlusError):
        leagues.create_league("bad", "https://evil.example/x")


def test_migrates_legacy_web_config(data_dir):
    (data_dir / "web_config.json").write_text(
        json.dumps({"league_url": "https://statsplus.net/yfmlb/", "default_lid": 3,
                    "sessionid": "s", "csrftoken": "c"})
    )
    migrated = leagues.load_leagues()
    assert len(migrated) == 1
    assert migrated[0]["name"] == "yfmlb"
    assert migrated[0]["league_url"] == "https://statsplus.net/yfmlb/"
    assert migrated[0]["default_lid"] == 3
    # the old app-wide cookie is folded into the seeded league
    assert migrated[0]["sessionid"] == "s"
    assert migrated[0]["csrftoken"] == "c"
    # imported once into the database: a later web_config change is ignored
    (data_dir / "web_config.json").write_text(json.dumps({"league_url": "https://statsplus.net/x/"}))
    assert leagues.load_leagues() == migrated


def test_seeds_legacy_cookie_into_existing_leagues(data_dir):
    """An install that already has leagues.json but predates per-league cookies:
    the old app-wide cookie is folded into every cookie-less league, once."""
    (data_dir / "leagues.json").write_text(
        json.dumps({"leagues": [{"id": "a", "name": "A", "league_url": "x"}]})
    )
    (data_dir / "web_config.json").write_text(
        json.dumps({"sessionid": "leg-s", "csrftoken": "leg-c"})
    )
    seeded = leagues.load_leagues()
    assert seeded[0]["sessionid"] == "leg-s" and seeded[0]["csrftoken"] == "leg-c"

    # a later web_config change is ignored - seeding only runs once
    (data_dir / "web_config.json").write_text(json.dumps({"sessionid": "new"}))
    assert leagues.load_leagues()[0]["sessionid"] == "leg-s"


def test_per_league_cookie_crud_and_public_projection(data_dir):
    from web.settings import cookie_header

    lg = leagues.create_league("Ck", "yfmlb", sessionid="  aa ", csrftoken="csrftoken=bb")
    assert lg["sessionid"] == "aa" and lg["csrftoken"] == "bb"
    assert cookie_header(lg) == "sessionid=aa; csrftoken=bb"

    # public projection hides the values, exposes booleans only
    pub = leagues.public_league(leagues.get_league(lg["id"]))
    assert "sessionid" not in pub and "csrftoken" not in pub
    assert pub["has_sessionid"] is True and pub["has_csrftoken"] is True

    # blank keeps, non-blank replaces
    leagues.update_league(lg["id"], sessionid="", csrftoken="cc")
    stored = leagues.get_league(lg["id"])
    assert stored["sessionid"] == "aa" and stored["csrftoken"] == "cc"


def test_game_league_ids_round_trip_and_update_semantics(data_dir):
    lg = leagues.create_league("WBF", "wbf", game_league_ids=["153", 153, "abc", -7, 0])
    # deduped, positive, sorted; junk and 0 dropped; magnitude kept for negatives
    assert lg["game_league_ids"] == [7, 153]
    assert leagues.public_league(leagues.get_league(lg["id"]))["game_league_ids"] == [7, 153]

    # persisted across a reload
    assert leagues.get_league(lg["id"])["game_league_ids"] == [7, 153]

    # None on update = leave as stored; an explicit list replaces; [] clears
    leagues.update_league(lg["id"], name="WBF!")
    assert leagues.get_league(lg["id"])["game_league_ids"] == [7, 153]
    leagues.update_league(lg["id"], game_league_ids=[200])
    assert leagues.get_league(lg["id"])["game_league_ids"] == [200]
    leagues.update_league(lg["id"], game_league_ids=[])
    assert leagues.get_league(lg["id"])["game_league_ids"] == []


def test_no_legacy_config_yields_empty(data_dir):
    assert leagues.load_leagues() == []


def test_api_token_crud_and_public_projection(data_dir):
    lg = leagues.create_league("Tok", "yfmlb", api_token="Bearer abc", token_expires="2027-01-01T00:00:00Z")
    assert lg["api_token"] == "abc"
    pub = leagues.public_league(lg)
    assert pub["has_api_token"] is True and "api_token" not in pub
    assert pub["token_expires"] == "2027-01-01T00:00:00Z"
    # blank keeps it; a new one replaces it (pasted as a URL) and resets the expiry
    assert leagues.update_league(lg["id"], api_token="  ")["api_token"] == "abc"
    lg = leagues.update_league(lg["id"], api_token="https://statsplus.net/yfmlb/api/date/?token=xyz")
    assert lg["api_token"] == "xyz" and lg["token_expires"] == ""


def test_statsplus_auth_prefers_token_over_cookie(data_dir, monkeypatch):
    from datetime import datetime, timedelta, timezone

    fresh = (datetime.now(timezone.utc) + timedelta(days=89)).isoformat()
    lg = leagues.create_league(
        "Both", "yfmlb", sessionid="s", csrftoken="c", api_token="tok", token_expires=fresh,
    )
    monkeypatch.setattr(leagues.statsplus_api, "refresh_token", lambda *a: pytest.fail("not due"))
    assert leagues.statsplus_auth(lg) == {"Authorization": "Bearer tok"}
    cookie_only = leagues.create_league("Cookie", "wbf", sessionid="s", csrftoken="c")
    assert leagues.statsplus_auth(cookie_only) == {"Cookie": "sessionid=s; csrftoken=c"}
    assert leagues.has_statsplus_auth(leagues.create_league("None", "x")) is False


def test_token_renewed_once_a_week_old_and_stored(data_dir, monkeypatch):
    from datetime import datetime, timedelta, timezone

    now = datetime(2026, 11, 28, tzinfo=timezone.utc)
    # issued 10 days ago -> due
    expires = (now + timedelta(days=80)).isoformat()
    lg = leagues.create_league("Old", "yfmlb", api_token="old", token_expires=expires)
    calls = []

    def fake_refresh(url, token):
        calls.append(token)
        return {"token": "new", "expires": "2027-02-26T00:00:00Z", "rotated": True}

    monkeypatch.setattr(leagues.statsplus_api, "refresh_token", fake_refresh)
    renewed = leagues.renew_token(lg["id"], now=now)
    assert calls == ["old"]
    assert renewed["api_token"] == "new"
    assert leagues.get_league(lg["id"])["token_expires"] == "2027-02-26T00:00:00Z"
    # a stale dict passed in later still gets the stored (new) token, no second refresh
    assert leagues.renew_token(lg["id"], now=now)["api_token"] == "new"
    assert calls == ["old"]


def test_token_renewal_keeps_token_when_statsplus_is_down(data_dir, monkeypatch):
    lg = leagues.create_league("Down", "yfmlb", api_token="tok")  # no expiry -> due

    def boom(*a):
        raise leagues.statsplus_api.StatsPlusError("Could not reach StatsPlus")

    monkeypatch.setattr(leagues.statsplus_api, "refresh_token", boom)
    assert leagues.statsplus_auth(lg) == {"Authorization": "Bearer tok"}


def test_token_renewal_expired_raises(data_dir, monkeypatch):
    lg = leagues.create_league("Expired", "yfmlb", api_token="tok")

    def expired(*a):
        raise leagues.statsplus_api.StatsPlusAuthError("StatsPlus: API token has expired")

    monkeypatch.setattr(leagues.statsplus_api, "refresh_token", expired)
    with pytest.raises(leagues.statsplus_api.StatsPlusAuthError):
        leagues.statsplus_auth(lg)
