import json
import pytest

from context import DraftClassContext
from drafted_players import (
    get_drafted_player_ids,
    get_drafted_players_info,
    resolve_selection_rows,
    save_drafted_info,
    save_picks,
)
import pytest as _pytest

import statsplus_api
from statsplus_api import (
    StatsPlusAuthError,
    StatsPlusError,
    _api_url,
    _draft_url,
    _parse_draft_csv,
    fetch_draft_picks,
    fetch_league_date,
    normalize_league_url,
    poll_ratings_export,
    start_ratings_job,
)


class _FakeResp:
    def __init__(self, text, status_code=200):
        self.text = text
        self.status_code = status_code


def _stub_get(monkeypatch, *responses):
    """Patch httpx.get to hand back `responses` in order (last one repeats)."""
    import httpx

    seq = list(responses)

    def fake_get(*_a, **_k):
        return seq.pop(0) if len(seq) > 1 else seq[0]

    monkeypatch.setattr(httpx, "get", fake_get)


def test_fetch_league_date(monkeypatch):
    _stub_get(monkeypatch, _FakeResp("2042-05-19\n"))
    assert fetch_league_date("yfmlb", "sessionid=x; csrftoken=y") == "2042-05-19"


def test_start_ratings_job_parses_poll_url(monkeypatch):
    uuid = "3de70b01-337b-4baf-a948-f18831706dc4"
    _stub_get(
        monkeypatch,
        _FakeResp(f"queued; poll https://statsplus.net/yfmlb/api/mycsv/?request={uuid}"),
    )
    assert start_ratings_job("yfmlb", "c").endswith(f"request={uuid}")


def test_start_ratings_job_pins_poll_url_to_league_host(monkeypatch):
    # StatsPlus builds the poll URL on the apex host even when the league lives
    # on a per-node subdomain; it must be pinned back to the configured host so
    # poll_ratings_export doesn't chase a cross-host 301.
    uuid = "3de70b01-337b-4baf-a948-f18831706dc4"
    _stub_get(
        monkeypatch,
        _FakeResp(f"check https://statsplus.net/wbf/api/mycsv/?request={uuid}"),
    )
    poll = start_ratings_job("https://atl-01.statsplus.net/wbf/", "c")
    assert poll == f"https://atl-01.statsplus.net/wbf/api/mycsv/?request={uuid}"


def test_start_ratings_job_without_poll_url_raises(monkeypatch):
    _stub_get(monkeypatch, _FakeResp("Request too soon, wait 284 seconds"))
    with pytest.raises(StatsPlusError):
        start_ratings_job("yfmlb", "c")


def test_poll_ratings_export_waits_then_returns_csv(monkeypatch):
    _stub_get(
        monkeypatch,
        _FakeResp("...still in progress..."),
        _FakeResp("ID,Name\n1,Bob\n"),
    )
    out = poll_ratings_export(
        "https://statsplus.net/yfmlb/api/mycsv/?request=abc", "c",
        interval=0, _sleep=lambda _s: None,
    )
    assert out.startswith("ID,Name")


def test_poll_ratings_export_times_out(monkeypatch):
    _stub_get(monkeypatch, _FakeResp("still in progress"))
    with pytest.raises(StatsPlusError):
        poll_ratings_export("https://x/api/mycsv/?request=abc", "c",
                            timeout=0, interval=0, _sleep=lambda _s: None)


@_pytest.mark.parametrize(
    "raw,expected",
    [
        ("yfmlb", "https://statsplus.net/yfmlb/"),
        ("https://statsplus.net/yfmlb/", "https://statsplus.net/yfmlb/"),
        ("statsplus.net/yfmlb", "https://statsplus.net/yfmlb/"),
        ("http://statsplus.net/yfmlb", "https://statsplus.net/yfmlb/"),
        ("atl-01.statsplus.net/wbf/", "https://atl-01.statsplus.net/wbf/"),
        ("", ""),
    ],
)
def test_normalize_league_url(raw, expected):
    assert normalize_league_url(raw) == expected


def test_normalize_league_url_rejects_other_hosts():
    with _pytest.raises(StatsPlusError):
        normalize_league_url("https://example.com/yfmlb")


@_pytest.mark.parametrize(
    "raw,host",
    [
        # a per-node subdomain is used as configured: the apex host only
        # 301-redirects there for leagues that live on a node, and a league
        # does not move hosts.
        ("https://atl-01.statsplus.net/wbf/", "https://atl-01.statsplus.net"),
        ("atl-01.statsplus.net/wbf", "https://atl-01.statsplus.net"),
        ("https://statsplus.net/wbf/", "https://statsplus.net"),
        ("wbf", "https://statsplus.net"),  # a bare slug defaults to the apex
    ],
)
def test_api_calls_target_the_configured_host(raw, host):
    assert _api_url(raw, "ratings") == f"{host}/wbf/api/ratings/"
    assert _draft_url(raw) == f"{host}/wbf/api/draftv2/"


def test_login_notice_body_is_an_auth_error(monkeypatch):
    _stub_get(
        monkeypatch,
        _FakeResp(
            "This API requires user to be logged in, visit "
            "https://statsplus.net/wbf/ and log in to a linked team"
        ),
    )
    with pytest.raises(StatsPlusAuthError):
        fetch_league_date("https://atl-01.statsplus.net/wbf/", "sessionid=x")


def test_start_ratings_job_login_notice_is_an_auth_error(monkeypatch):
    _stub_get(
        monkeypatch,
        _FakeResp("This API requires user to be logged in, visit ... linked team"),
    )
    with pytest.raises(StatsPlusAuthError):
        start_ratings_job("wbf", "c")

DRAFTV2_CSV = (
    "ID,Round,Pick In Round,Supp,Overall,Player Name,Team,Team ID,Position,Age,College,Auto Pick,Time (UTC)\n"
    "76230,1,1,,1,Pat Calhoon,Expos,5,SP,22,,No,2026-01-01 00:00:00\n"
    "999999,1,2,,2,Nobody Here,Yanks,3,SS,19,State U,Yes,2026-01-01 00:01:00\n"
)


def test_parse_draftv2_csv():
    picks = _parse_draft_csv(DRAFTV2_CSV)
    assert [p.id for p in picks] == ["76230", "999999"]
    assert picks[0].name == "Pat Calhoon"
    assert picks[0].position == "SP"
    assert picks[0].team == "Expos"


def test_fetch_requires_cookie():
    with pytest.raises(StatsPlusAuthError):
        fetch_draft_picks("yfmlb", auth="")


def test_write_and_read_exact_id_match(sample_class):
    ctx = DraftClassContext(sample_class)
    save_picks(ctx, _parse_draft_csv(DRAFTV2_CSV))

    info = get_drafted_players_info(ctx)
    assert "76230" in info                       # id present in the dataset
    assert info["76230"]["team"] == "Expos"
    assert get_drafted_player_ids(ctx) == {"76230", "999999"}


def test_legacy_selection_format_resolves_to_ids(sample_class):
    ctx = DraftClassContext(sample_class)
    rows = [{"Round": "1", "Pick": "1", "Overall": "1", "Team": "Montreal",
             "Selection": "SP Pat Calhoon"}]
    save_drafted_info(ctx, resolve_selection_rows(ctx, rows))
    ids = get_drafted_player_ids(ctx)
    assert "76230" in ids  # matched by name+position against the dataset


def _capture_get(monkeypatch, resp):
    import httpx

    seen = {}

    def fake_get(url, *, headers=None, **_k):
        seen["url"], seen["headers"] = url, headers
        return resp

    monkeypatch.setattr(httpx, "get", fake_get)
    return seen


def test_token_auth_sends_bearer_header(monkeypatch):
    seen = _capture_get(monkeypatch, _FakeResp("2042-05-19\n"))
    fetch_league_date("yfmlb", statsplus_api.token_auth(" abc-123 "))
    assert seen["headers"]["Authorization"] == "Bearer abc-123"
    assert "Cookie" not in seen["headers"]
    assert seen["headers"]["User-Agent"]


def test_cookie_string_still_works(monkeypatch):
    seen = _capture_get(monkeypatch, _FakeResp("2042-05-19\n"))
    fetch_league_date("yfmlb", "sessionid=a; csrftoken=b")
    assert seen["headers"]["Cookie"] == "sessionid=a; csrftoken=b"


def test_401_carries_statsplus_reason(monkeypatch):
    _stub_get(monkeypatch, _FakeResp("API token has expired", status_code=401))
    with pytest.raises(StatsPlusAuthError, match="API token has expired"):
        fetch_league_date("yfmlb", statsplus_api.token_auth("t"))


class _JsonResp(_FakeResp):
    def __init__(self, data, status_code=200):
        super().__init__(json.dumps(data), status_code)
        self._data = data

    def json(self):
        return self._data


def test_refresh_token_posts_bearer_and_parses(monkeypatch):
    import httpx

    seen = {}

    def fake_post(url, *, headers=None, **_k):
        seen["url"], seen["headers"] = url, headers
        return _JsonResp({"token": "new-tok", "expires": "2027-02-26T00:00:00Z", "rotated": True})

    monkeypatch.setattr(httpx, "post", fake_post)
    out = statsplus_api.refresh_token("yfmlb", "old-tok")
    assert seen["url"] == "https://statsplus.net/yfmlb/api/tokenrefresh/"
    assert seen["headers"]["Authorization"] == "Bearer old-tok"
    assert out == {"token": "new-tok", "expires": "2027-02-26T00:00:00Z", "rotated": True}


def test_refresh_token_rejected(monkeypatch):
    import httpx

    monkeypatch.setattr(
        httpx, "post", lambda *a, **k: _FakeResp("Invalid or unknown API token", status_code=401)
    )
    with pytest.raises(StatsPlusAuthError, match="unknown API token"):
        statsplus_api.refresh_token("yfmlb", "bad")
