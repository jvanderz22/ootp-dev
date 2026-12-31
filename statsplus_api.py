"""StatsPlus HTTP API client - replaces the Selenium draft-board scrape.

`GET <league-url>/api/draftv2/?lid=<optional>` returns a CSV of every pick so far,
including the OOTP player `ID`, which lets us match drafted players exactly
instead of parsing "POS Firstname Lastname" strings.

`<league-url>` is the league's StatsPlus home, and every `/api/` request is sent
to that host exactly as configured. Most leagues live on the apex host
(`https://statsplus.net/<slug>/`), but some are served from a per-node subdomain
(`https://atl-01.statsplus.net/<slug>/`) that the apex host only 301-redirects
to - so we never rewrite the configured host to a "canonical" one; a league does
not move hosts. A wrong host still fails cleanly: an unauthenticated `/api/`
call comes back with a "This API requires user to be logged in" notice, which
`_looks_like_login_notice` turns into a `StatsPlusAuthError`.

Auth is the league's StatsPlus API token (Preferences page; one team in one
league, valid 90 days), sent as `Authorization: Bearer <token>` and renewed by
`refresh_token` (`POST /api/tokenrefresh/`). A browser session cookie
(`sessionid=<v>; csrftoken=<v>`) still works on most endpoints and is the
fallback for a league with no token. Every fetch takes `auth`: a dict of request
headers (`token_auth` / `cookie_auth`), or a bare string read as a cookie.
"""
import csv
import io
import json
import re
import time
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlparse, urlunparse


_STATSPLUS_DOMAIN = "statsplus.net"


class StatsPlusAuthError(RuntimeError):
    """Raised when StatsPlus rejects the credentials (expired / unknown / missing)."""


class StatsPlusError(RuntimeError):
    pass


@dataclass
class DraftPick:
    id: str
    name: str
    position: str
    round: str
    pick: str
    overall: str
    team: str


# The site filters bots; a tool that names itself is less likely to be caught.
_USER_AGENT = "ootp-draft-tool/1.0 (+httpx)"
_MISSING_AUTH = "No StatsPlus API token is set for this league."
_REJECTED_AUTH = (
    "StatsPlus rejected this league's login - paste a fresh API token from the "
    "StatsPlus Preferences page."
)


def token_auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token.strip()}"} if (token or "").strip() else {}


def cookie_auth(cookie: str) -> dict:
    return {"Cookie": cookie.strip()} if (cookie or "").strip() else {}


def _headers(auth, accept="text/csv, */*") -> dict:
    """Request headers for `auth` (a header dict, or a bare cookie string).
    Raises StatsPlusAuthError when it carries no credential."""
    creds = dict(auth) if isinstance(auth, dict) else cookie_auth(auth or "")
    if not creds:
        raise StatsPlusAuthError(_MISSING_AUTH)
    return {**creds, "Accept": accept, "User-Agent": _USER_AGENT}


def _auth_rejected(resp) -> "StatsPlusAuthError | None":
    """The error for a response that refuses the credentials, or None. StatsPlus
    answers a missing / expired / unknown token with a 401 and a plain-text
    reason ("API token has expired..."), which is worth showing as-is."""
    if resp.status_code == 401:
        reason = (resp.text or "").strip()[:200]
        return StatsPlusAuthError(f"StatsPlus: {reason}" if reason else _REJECTED_AUTH)
    if resp.status_code in (301, 302, 403):
        return StatsPlusAuthError(_REJECTED_AUTH)
    return None


def normalize_league_url(value: str) -> str:
    """Accept a full URL (`https://statsplus.net/yfmlb/`, `atl-01.statsplus.net/wbf`)
    or a bare slug (`yfmlb`) and return a normalised `scheme://host/path/` string.
    Returns "" for empty input; raises StatsPlusError for a non-StatsPlus host."""
    value = (value or "").strip()
    if not value:
        return ""

    candidate = value if "://" in value else f"https://{value}"
    parsed = urlparse(candidate)

    host = parsed.netloc.lower()
    path = parsed.path
    if "." not in host:
        # bare slug like "yfmlb" -> parsed as host; treat as statsplus.net/<slug>
        host, path = _STATSPLUS_DOMAIN, f"/{value.strip('/')}"

    if not (host == _STATSPLUS_DOMAIN or host.endswith("." + _STATSPLUS_DOMAIN)):
        raise StatsPlusError(f"{host!r} is not a statsplus.net host.")

    path = "/" + path.strip("/")
    if not path.rstrip("/"):
        raise StatsPlusError("Missing the league slug in the StatsPlus URL.")
    return urlunparse(("https", host, path + "/", "", "", ""))


def statsplus_player_url(league_url: str, player_id) -> Optional[str]:
    """Public link to a player's page on the StatsPlus web app,
    ``<league-host>/<slug>/player/<id>`` on the league's configured host;
    returns ``None`` when the league has no usable StatsPlus URL or the id is
    missing."""
    pid = str(player_id or "").strip()
    if not pid:
        return None
    try:
        base = normalize_league_url(league_url)
    except StatsPlusError:
        return None
    if not base:
        return None
    return f"{base.rstrip('/')}/player/{pid}"


def _draft_url(league_url: str) -> str:
    return normalize_league_url(league_url).rstrip("/") + "/api/draftv2/"


def fetch_draft_picks(league_url: str, auth, lid=None, timeout: float = 30.0):
    if not (league_url or "").strip():
        raise StatsPlusError("StatsPlus league URL is not configured.")
    headers = _headers(auth)

    import httpx

    params = {"lid": lid} if lid else {}
    try:
        resp = httpx.get(
            _draft_url(league_url), params=params, headers=headers, timeout=timeout,
            follow_redirects=False,
        )
    except httpx.HTTPError as exc:  # noqa: F821 - httpx imported above
        raise StatsPlusError(f"Could not reach StatsPlus: {exc}") from exc

    rejected = _auth_rejected(resp)
    if rejected:
        raise rejected
    if resp.status_code >= 400:
        raise StatsPlusError(f"StatsPlus returned HTTP {resp.status_code}.")

    body = resp.text.strip()
    if not body:
        return []
    if body.lstrip().startswith("<"):  # got an HTML login page, not CSV
        raise StatsPlusAuthError("StatsPlus returned a login page instead of draft data.")
    if _looks_like_login_notice(body):
        raise _login_notice_error(body)

    return _parse_draft_csv(body)


# --------------------------------------------------------------------- league snapshot
#
# The draft-board scrape only ever needed `/api/draftv2/`. The live-league
# snapshot (see league_snapshot.py) pulls the whole player pool from three more
# endpoints, all under the same `<league-url>/api/` root and the same auth:
#
#   GET /api/ratings/  -> fires an async CSV export, body carries a
#                         `.../api/mycsv/?request=<uuid>` poll URL (valid ~30 min)
#   GET <poll-url>     -> "...still in progress..." until ready, then the full CSV
#   GET /api/players/  -> biographical / roster / contract CSV (one row per player)
#   GET /api/teams/    -> id -> name CSV for the numeric team/org/league ids
#
# These return raw CSV text (unlike `fetch_draft_picks`, which returns parsed
# rows) so the join/rename logic downstream can be unit-tested against small
# fixture strings.

_MYCSV_URL_RE = re.compile(r"https?://[^\s\"'<>]+/api/mycsv/\?request=[0-9a-fA-F-]+")

# StatsPlus answers an unauthenticated `/api/` call with HTTP 200 and a short
# plain-text notice (not an HTML login page), so the `startswith("<")` check
# below misses it. Sniff the body for the notice and treat it as an auth error.
_LOGIN_NOTICE_MARKERS = (
    "requires user to be logged in",
    "log in to a linked team",
    "you must be logged in",
    "please log in",
    "not logged in",
)


def _looks_like_login_notice(body: str) -> bool:
    head = (body or "")[:500].lower()
    return any(marker in head for marker in _LOGIN_NOTICE_MARKERS)


def _login_notice_error(body: str) -> StatsPlusAuthError:
    return StatsPlusAuthError(
        f"StatsPlus rejected the login for this league (response: {body.strip()[:160]!r}). "
        "Paste a fresh API token from the StatsPlus Preferences page, and check "
        "the league URL."
    )


def _api_url(league_url: str, endpoint: str) -> str:
    return normalize_league_url(league_url).rstrip("/") + f"/api/{endpoint}/"


def _pin_to_league_host(league_url: str, url: str) -> str:
    """`url` with its scheme + host swapped for the league's configured host.
    The async ratings export hands back a poll URL on the apex `statsplus.net`
    even when the request went to a per-node subdomain; forcing it onto the
    league host keeps every `/api/` call on one host instead of chasing a 301
    across hosts (see module docstring)."""
    league = urlparse(normalize_league_url(league_url))
    target = urlparse(url)
    return urlunparse(
        (league.scheme, league.netloc, target.path, target.params,
         target.query, target.fragment)
    )


def _get_api_text(url: str, auth, *, params=None, timeout: float = 60.0) -> str:
    """GET `url` with the league's StatsPlus auth and return the body text,
    applying the same auth / HTML-login detection as `fetch_draft_picks`."""
    if not (url or "").strip():
        raise StatsPlusError("StatsPlus league URL is not configured.")
    headers = _headers(auth)

    import httpx

    try:
        resp = httpx.get(
            url, params=params or None, headers=headers, timeout=timeout,
            follow_redirects=False,
        )
    except httpx.HTTPError as exc:  # noqa: F821 - httpx imported above
        raise StatsPlusError(f"Could not reach StatsPlus: {exc}") from exc

    rejected = _auth_rejected(resp)
    if rejected:
        raise rejected
    if resp.status_code >= 400:
        raise StatsPlusError(f"StatsPlus returned HTTP {resp.status_code}.")

    body = resp.text
    if body.lstrip().startswith("<"):  # got an HTML login page, not CSV
        raise StatsPlusAuthError("StatsPlus returned a login page instead of data.")
    if _looks_like_login_notice(body):
        raise _login_notice_error(body)
    return body


def refresh_token(league_url: str, token: str, timeout: float = 30.0) -> dict:
    """`POST <league>/api/tokenrefresh/`: `{token, expires, rotated}`. A token
    under 7 days old comes back unchanged (`rotated` false); an older one is
    replaced and **stops working at once** - the caller must store the new one
    before any other call. Only a still-valid token can be refreshed: a 401
    (expired / unknown) raises StatsPlusAuthError with StatsPlus's reason."""
    if not (league_url or "").strip():
        raise StatsPlusError("StatsPlus league URL is not configured.")
    headers = _headers(token_auth(token), accept="application/json")

    import httpx

    try:
        resp = httpx.post(
            _api_url(league_url, "tokenrefresh"), headers=headers, timeout=timeout,
            follow_redirects=False,
        )
    except httpx.HTTPError as exc:
        raise StatsPlusError(f"Could not reach StatsPlus: {exc}") from exc
    rejected = _auth_rejected(resp)
    if rejected:
        raise rejected
    if resp.status_code >= 400:
        raise StatsPlusError(f"StatsPlus returned HTTP {resp.status_code} on token refresh.")
    try:
        data = resp.json()
        new_token = str(data["token"]).strip()
    except (ValueError, KeyError, TypeError) as exc:
        raise StatsPlusError(
            f"Unexpected token refresh response: {resp.text.strip()[:160]!r}"
        ) from exc
    return {
        "token": new_token,
        "expires": str(data.get("expires") or ""),
        "rotated": bool(data.get("rotated")),
    }


def start_ratings_job(league_url: str, auth, timeout: float = 60.0) -> str:
    """Fire the async ratings export and return the poll URL parsed out of the
    `GET /api/ratings/` response body, pinned to the league's configured host
    (StatsPlus builds that URL with the apex host baked in even for a per-node
    league, and the apex only 301-redirects back to the node)."""
    body = _get_api_text(_api_url(league_url, "ratings"), auth, timeout=timeout)
    match = _MYCSV_URL_RE.search(body)
    if not match:
        raise StatsPlusError(
            "StatsPlus /api/ratings/ did not return an export URL "
            f"(response began {body[:200]!r})."
        )
    return _pin_to_league_host(league_url, match.group(0))


def poll_ratings_export(
    poll_url: str, auth, timeout: float = 240.0, interval: float = 15.0,
    _sleep=time.sleep,
) -> str:
    """Poll `poll_url` until the export is ready and return the finished CSV text.
    Raises `StatsPlusError` if it is still in progress after `timeout` seconds."""
    deadline = time.monotonic() + timeout
    while True:
        body = _get_api_text(poll_url, auth, timeout=60.0)
        if "in progress" not in body.lower():
            return body
        if time.monotonic() >= deadline:
            raise StatsPlusError(
                f"StatsPlus ratings export was still in progress after {timeout:.0f}s."
            )
        _sleep(interval)


def fetch_ratings(
    league_url: str, auth, timeout: float = 240.0, interval: float = 15.0
) -> str:
    """Convenience: `start_ratings_job` + `poll_ratings_export` in one call."""
    poll_url = start_ratings_job(league_url, auth)
    return poll_ratings_export(poll_url, auth, timeout=timeout, interval=interval)


def fetch_players(league_url: str, auth, timeout: float = 60.0) -> str:
    """Raw CSV text from `GET /api/players/` (one row per player)."""
    return _get_api_text(_api_url(league_url, "players"), auth, timeout=timeout)


def fetch_game_history(league_url: str, auth, year=None, timeout: float = 120.0) -> str:
    """Raw CSV text from `GET /api/gamehistory/`: big-league games played,
    every season or one `year`. No unplayed games (`fetch_schedule` has
    those). One request every 5 minutes per team: an early one
    comes back as "Request too soon" text, which parses to no games.
    `runs0` / `starter0` are the AWAY club's and `runs1` / `starter1` the
    home club's (the wiki agrees; the public client's notes have it
    backwards). Read it through `season.games`, which names the sides."""
    params = {"year": int(year)} if year is not None else None
    return _get_api_text(_api_url(league_url, "gamehistory"), auth, params=params, timeout=timeout)


def fetch_schedule(league_url: str, auth, lid=None, timeout: float = 60.0) -> str:
    """Raw CSV text from `GET /api/schedule/`: every game of the season loaded
    in OOTP, played or not (`played`), in `/gamehistory/`'s columns, spring
    training and the all-star game included (`game_type`). No year parameter
    and no rate limit. `game_id` isn't `/gamehistory/`'s."""
    params = {"lid": int(lid)} if lid is not None else None
    return _get_api_text(_api_url(league_url, "schedule"), auth, params=params, timeout=timeout)


def fetch_contracts(league_url: str, auth, timeout: float = 60.0) -> str:
    """Raw CSV text from `GET /api/contract/` (one row per player, most of
    them blank; see `league_snapshot.contract_terms`)."""
    return _get_api_text(_api_url(league_url, "contract"), auth, timeout=timeout)


def fetch_contract_extensions(league_url: str, auth, timeout: float = 60.0) -> str:
    """Raw CSV text from `GET /api/contractextension/`: signed extensions that
    start in a later season, in `/contract/`'s columns."""
    return _get_api_text(_api_url(league_url, "contractextension"), auth, timeout=timeout)


def fetch_trade_block(league_url: str, auth, timeout: float = 30.0) -> list:
    """Player ids (strings) on the league's trade block, `GET /api/tradeblock/`.
    It can change at any time, not just with the game date; a league with no
    trade block answers the same as an empty one."""
    body = _get_api_text(_api_url(league_url, "tradeblock"), auth, timeout=timeout)
    try:
        return [str(i) for i in json.loads(body)["player_ids"]]
    except (ValueError, KeyError, TypeError) as exc:
        raise StatsPlusError(f"Unexpected trade block response: {body.strip()[:160]!r}") from exc


def fetch_league_date(league_url: str, auth, timeout: float = 30.0) -> str:
    """The league's current in-game date (`GET /api/date/` -> e.g. `2042-05-19`).
    Cheap; used to decide whether a stored snapshot is out of date."""
    return _get_api_text(_api_url(league_url, "date"), auth, timeout=timeout).strip()


def fetch_teams(league_url: str, auth, timeout: float = 60.0) -> str:
    """Raw CSV text from `GET /api/teams/` (id -> name for teams/orgs/leagues)."""
    return _get_api_text(_api_url(league_url, "teams"), auth, timeout=timeout)


def fetch_league_data(league_url: str, auth, timeout: float = 60.0) -> dict:
    """`GET /api/lgdata/` -> `{leagues, subleagues, divisions, teams, standings}`.
    `leagues[]` is the only place league names / levels are exposed:
    `league_id, name, abbr, level, parent_league_id`."""
    return json.loads(_get_api_text(_api_url(league_url, "lgdata"), auth, timeout=timeout))


# Season stats: one row per player-team stint at a level, `split_id` 1 overall /
# 2 vs L / 3 vs R (all three unless `split` is passed), with `war` on batting and
# pitching. Without `lid` StatsPlus answers for the major league only - pass each
# `/api/lgdata/` league id for the minors. Past seasons are served too; during
# the preseason the upcoming year comes back empty.
PLAYER_STAT_ENDPOINTS = {
    "bat": "playerbatstatsv2",
    "pitch": "playerpitchstatsv2",
    "field": "playerfieldstatsv2",
}


def fetch_player_stats(
    league_url: str, auth, kind: str, year: int, lid=None, timeout: float = 60.0
) -> str:
    """Raw CSV text of one season of `kind` ("bat" / "pitch" / "field") stats."""
    params = {"year": year}
    if lid is not None:
        params["lid"] = lid
    return _get_api_text(
        _api_url(league_url, PLAYER_STAT_ENDPOINTS[kind]), auth, params=params, timeout=timeout
    )


def _parse_draft_csv(text: str):
    reader = csv.DictReader(io.StringIO(text))
    picks = []
    for row in reader:
        norm = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
        pick_id = norm.get("id", "")
        if not pick_id:
            continue
        picks.append(
            DraftPick(
                id=pick_id,
                name=norm.get("player name", ""),
                position=norm.get("position", ""),
                round=norm.get("round", ""),
                pick=norm.get("pick in round", ""),
                overall=norm.get("overall", ""),
                team=norm.get("team", ""),
            )
        )
    return picks
