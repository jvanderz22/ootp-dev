import json

import pytest

pytestmark = pytest.mark.slow


@pytest.fixture
def client(data_dir, monkeypatch):
    monkeypatch.setenv("APP_PASSWORD", "")  # disable auth for these tests
    from starlette.testclient import TestClient

    from web.app import app

    return TestClient(app)


def gql(client, query, **variables):
    resp = client.post("/graphql", json={"query": query, "variables": variables})
    resp.raise_for_status()
    body = resp.json()
    assert "errors" not in body, body["errors"]
    return body["data"]


def test_schema_parses():
    from web.schema import schema  # noqa: F401  - raises if SDL is invalid


def test_empty_draft_classes(client):
    assert gql(client, "{ draftClasses { name } }")["draftClasses"] == []


def test_upload_then_query_then_reorder(client):
    from tests.conftest import SAMPLE_DATASET

    if not SAMPLE_DATASET.exists():
        pytest.skip("sample dataset not present")

    q = (
        "mutation($file: Upload!) { uploadDraftClass("
        'name: "g", rankingMethod: "draft_class", file: $file) '
        "{ name playerCount rankingMethod } }"
    )
    ops = json.dumps({"query": q, "variables": {"file": None}})
    with open(SAMPLE_DATASET, "rb") as fh:
        resp = client.post(
            "/graphql",
            data={"operations": ops, "map": json.dumps({"0": ["variables.file"]})},
            files={"0": ("g.csv", fh, "text/csv")},
        )
    body = resp.json()
    assert "errors" not in body, body["errors"]
    assert body["data"]["uploadDraftClass"]["playerCount"] > 100

    def ranked_ids(**vars):
        q = (
            "query($all: Boolean) { rankedPlayers(name: \"g\", allRows: $all) "
            "{ totalRecords rows { rank id modelScore drafted } } }"
        )
        return gql(client, q, **vars)["rankedPlayers"]

    page = ranked_ids(all=True)
    players = page["rows"]
    assert page["totalRecords"] == len(players)
    assert players[0]["rank"] == 1
    ids = [p["id"] for p in players]

    reordered = [ids[2]] + ids[:2] + ids[3:]
    saved = gql(
        client,
        "mutation($o: [ID!]!) { saveCustomOrder(name: \"g\", order: $o) { hasCustomOrder } }",
        o=reordered,
    )["saveCustomOrder"]
    assert saved["hasCustomOrder"] is True
    assert [r["id"] for r in ranked_ids(all=True)["rows"][:3]] == [ids[2], ids[0], ids[1]]

    dl = client.get("/download/g/upload.csv")
    assert dl.status_code == 200
    assert dl.text.splitlines()[0].split(",")[0] == ids[2]

    reverted = gql(client, 'mutation { clearCustomOrder(name: "g") { hasCustomOrder } }')[
        "clearCustomOrder"
    ]
    assert reverted["hasCustomOrder"] is False
    assert [r["id"] for r in ranked_ids(all=True)["rows"][:3]] == ids[:3]


def test_handedness_filters(client):
    from tests.conftest import SAMPLE_DATASET

    if not SAMPLE_DATASET.exists():
        pytest.skip("sample dataset not present")

    q = (
        "mutation($file: Upload!) { uploadDraftClass("
        'name: "h", rankingMethod: "draft_class", file: $file) { name } }'
    )
    ops = json.dumps({"query": q, "variables": {"file": None}})
    with open(SAMPLE_DATASET, "rb") as fh:
        resp = client.post(
            "/graphql",
            data={"operations": ops, "map": json.dumps({"0": ["variables.file"]})},
            files={"0": ("h.csv", fh, "text/csv")},
        )
    assert "errors" not in resp.json(), resp.json()

    def rows(**filt):
        q = (
            "query($f: RankedPlayerFilter) { rankedPlayers(name: \"h\", filter: $f, "
            "allRows: true) { totalRecords rows { batHand throwHand } } }"
        )
        return gql(client, q, f=filt)["rankedPlayers"]

    everyone = rows()
    total = everyone["totalRecords"]
    assert total > 100

    lefty_bats = rows(batHands=["Left"])
    assert 0 < lefty_bats["totalRecords"] < total
    assert {r["batHand"] for r in lefty_bats["rows"]} == {"Left"}

    righty_throws = rows(throwHands=["Right"])
    assert {r["throwHand"] for r in righty_throws["rows"]} == {"Right"}

    # both filters AND together
    combo = rows(batHands=["Left", "Switch"], throwHands=["Right"])
    assert all(
        r["batHand"] in {"Left", "Switch"} and r["throwHand"] == "Right"
        for r in combo["rows"]
    )
    assert combo["totalRecords"] <= righty_throws["totalRecords"]


def test_draft_pick_columns_and_team_filter(client):
    from context import DraftClassContext
    from drafted_players import save_picks
    from statsplus_api import _parse_draft_csv
    from tests.conftest import SAMPLE_DATASET
    from tests.test_statsplus_api import DRAFTV2_CSV

    if not SAMPLE_DATASET.exists():
        pytest.skip("sample dataset not present")

    q = (
        "mutation($file: Upload!) { uploadDraftClass("
        'name: "d", rankingMethod: "draft_class", file: $file) { name } }'
    )
    ops = json.dumps({"query": q, "variables": {"file": None}})
    with open(SAMPLE_DATASET, "rb") as fh:
        resp = client.post(
            "/graphql",
            data={"operations": ops, "map": json.dumps({"0": ["variables.file"]})},
            files={"0": ("d.csv", fh, "text/csv")},
        )
    assert "errors" not in resp.json(), resp.json()

    # Mark a player that's known to be in the sample dataset as drafted.
    save_picks(DraftClassContext("d"), _parse_draft_csv(DRAFTV2_CSV))

    assert gql(client, 'query { draftTeams(name: "d") }')["draftTeams"] == ["Expos"]

    def rows(**filt):
        query = (
            'query($f: RankedPlayerFilter) { rankedPlayers(name: "d", filter: $f, '
            "allRows: true) { totalRecords rows { id drafted draftedTeam "
            "draftedPick draftedRound draftedRoundPick } } }"
        )
        return gql(client, query, f=filt)["rankedPlayers"]

    drafted = [r for r in rows()["rows"] if r["drafted"]]
    assert len(drafted) == 1
    assert drafted[0] == {
        "id": "76230",
        "drafted": True,
        "draftedTeam": "Expos",
        "draftedPick": 1,
        "draftedRound": 1,
        "draftedRoundPick": 1,
    }

    only = rows(teams=["Expos"])
    assert only["totalRecords"] == 1 and only["rows"][0]["id"] == "76230"

    # the Pick column is filterable through the generic numeric path
    assert rows(numeric=[{"field": "draftedPick", "min": 2}])["totalRecords"] == 0


def test_league_cookie_is_per_league_and_never_exposed(client):
    made = gql(
        client,
        'mutation { createLeague(name: "Ck", leagueUrl: "yfmlb", '
        'sessionid: "abc", csrftoken: "def") { id hasSessionid hasCsrftoken } }',
    )["createLeague"]
    assert made["hasSessionid"] is True and made["hasCsrftoken"] is True
    lid = made["id"]

    # the values themselves are never in the schema
    listed = gql(client, "{ leagues { hasSessionid hasCsrftoken } }")["leagues"][0]
    assert listed == {"hasSessionid": True, "hasCsrftoken": True}

    from web import leagues

    assert leagues.get_league(lid)["sessionid"] == "abc"

    # a blank value on update keeps what's stored; a non-blank one replaces it
    gql(
        client,
        f'mutation {{ updateLeague(id: "{lid}", csrftoken: "ghi") '
        "{ hasSessionid hasCsrftoken } }",
    )
    stored = leagues.get_league(lid)
    assert stored["sessionid"] == "abc" and stored["csrftoken"] == "ghi"


def test_class_league_is_explicit_only(client):
    from tests.conftest import SAMPLE_DATASET

    if not SAMPLE_DATASET.exists():
        pytest.skip("sample dataset not present")

    lid = gql(client, 'mutation { createLeague(name: "Solo", leagueUrl: "yfmlb") { id } }')[
        "createLeague"
    ]["id"]

    q = (
        "mutation($file: Upload!) { uploadDraftClass("
        'name: "u", rankingMethod: "draft_class", file: $file) { name leagueId leagueName } }'
    )
    ops = json.dumps({"query": q, "variables": {"file": None}})
    with open(SAMPLE_DATASET, "rb") as fh:
        resp = client.post(
            "/graphql",
            data={"operations": ops, "map": json.dumps({"0": ["variables.file"]})},
            files={"0": ("u.csv", fh, "text/csv")},
        )
    body = resp.json()
    assert "errors" not in body, body["errors"]
    # one league exists, but the class was not assigned -> no fallback mapping
    assert body["data"]["uploadDraftClass"]["leagueId"] is None
    assert gql(client, "{ leagues { classNames } }")["leagues"][0]["classNames"] == []

    assigned = gql(
        client, f'mutation {{ setClassLeague(name: "u", leagueId: "{lid}") {{ leagueId leagueName }} }}'
    )["setClassLeague"]
    assert assigned == {"leagueId": lid, "leagueName": "Solo"}
    assert gql(client, "{ leagues { classNames } }")["leagues"][0]["classNames"] == ["u"]


def test_league_crud_and_class_assignment(client):
    made = gql(
        client,
        'mutation { createLeague(name: "YF MLB", leagueUrl: "yfmlb", defaultLid: 12) '
        "{ id name leagueUrl defaultLid classNames } }",
    )["createLeague"]
    assert made["name"] == "YF MLB"
    assert made["leagueUrl"] == "https://statsplus.net/yfmlb/"
    assert made["defaultLid"] == 12
    assert made["classNames"] == []
    league_id = made["id"]

    listed = gql(client, "{ leagues { id name } }")["leagues"]
    assert [lg["id"] for lg in listed] == [league_id]

    gone = gql(
        client, f'mutation {{ deleteLeague(id: "{league_id}") }}'
    )["deleteLeague"]
    assert gone == league_id
    assert gql(client, "{ leagues { id } }")["leagues"] == []


def test_create_league_rejects_foreign_host(client):
    resp = client.post(
        "/graphql",
        json={
            "query": 'mutation { createLeague(name: "x", leagueUrl: "https://evil.example/x") { id } }'
        },
    )
    body = resp.json()
    assert "errors" in body
    assert "statsplus.net" in body["errors"][0]["message"]


def test_league_api_token_is_checked_and_never_exposed(client, monkeypatch):
    from web import leagues, service

    seen = []

    def fake_refresh(url, token):
        seen.append((url, token))
        if token == "bad":
            raise service.StatsPlusAuthError("StatsPlus: Invalid or unknown API token")
        # a token over a week old is swapped on the spot: the new one is stored
        return {"token": "rotated", "expires": "2027-02-26T00:00:00Z", "rotated": True}

    monkeypatch.setattr(service, "refresh_token", fake_refresh)
    made = gql(
        client,
        'mutation { createLeague(name: "Tk", leagueUrl: "yfmlb", apiToken: "Bearer pasted") '
        "{ id hasApiToken tokenExpires } }",
    )["createLeague"]
    assert made["hasApiToken"] is True and made["tokenExpires"] == "2027-02-26T00:00:00Z"
    assert seen == [("https://statsplus.net/yfmlb/", "pasted")]
    assert leagues.get_league(made["id"])["api_token"] == "rotated"

    resp = client.post("/graphql", json={"query": (
        f'mutation {{ updateLeague(id: "{made["id"]}", apiToken: "bad") {{ id }} }}'
    )}).json()
    assert "unknown API token" in resp["errors"][0]["message"]
    assert leagues.get_league(made["id"])["api_token"] == "rotated"  # unchanged


def test_league_cookie_accepts_name_prefixed_paste(client):
    # each field pulls out just its own value, whether you paste `name=value`,
    # a bare value, or a whole cookie blob
    lid = gql(
        client,
        'mutation { createLeague(name: "Paste", leagueUrl: "yfmlb", '
        'sessionid: "sessionid=xyz; csrftoken=qrs", csrftoken: "  qrs ; ") { id } }',
    )["createLeague"]["id"]

    from web import leagues
    from web.settings import cookie_header

    assert cookie_header(leagues.get_league(lid)) == "sessionid=xyz; csrftoken=qrs"


def _seed_snapshot(league_id="yf"):
    """Build a stored snapshot under the test DATA_DIR without hitting StatsPlus."""
    from league_snapshot import LeagueSnapshotContext, build_snapshot
    from tests.test_league_snapshot import make_snapshot_csvs

    ctx = LeagueSnapshotContext(league_id)
    build_snapshot(ctx, *make_snapshot_csvs())
    return ctx


def test_league_snapshot_card_status_and_trade_block(client, monkeypatch):
    """His service time, injury and contract on the row; the trade block pulled
    once an hour, and the stored one kept when StatsPlus is down."""
    from league_snapshot import LeagueSnapshotContext, build_snapshot
    from statsplus_api import StatsPlusError
    from tests.test_league_snapshot import contract_csv, make_snapshot_csvs
    from web import service

    lid = gql(client, 'mutation { createLeague(name: "TB", leagueUrl: "yfmlb", sessionid: "s", csrftoken: "c") { id } }')[
        "createLeague"]["id"]
    ratings, players, teams = make_snapshot_csvs()
    ctx = LeagueSnapshotContext(lid)
    build_snapshot(ctx, ratings, players, teams, contracts_csv=contract_csv(
        dict(player_id="100", is_major="1", season_year="2043", salary0="900000", years="1"),
        dict(player_id="200", years="1")))
    q = """query($l: ID!) { leagueSnapshotPlayers(leagueId: $l, method: "overall", groupBy: LEAGUE) { rows {
        id serviceTime injuryDays onIl
        contract { minor through salary years noTrade options { kind } extension { through } } } } }"""
    rows = {r["id"]: r for r in gql(client, q, l=lid)["leagueSnapshotPlayers"]["rows"]}
    assert rows["100"] == {
        "id": "100", "serviceTime": "0.000", "injuryDays": 4, "onIl": False,
        "contract": {"minor": False, "through": 2043, "salary": 900000, "years": 1, "noTrade": False,
                     "options": [], "extension": None}}
    assert rows["200"]["contract"]["minor"] is True and rows["200"]["injuryDays"] == 0

    pulls = []

    def fetch(url, auth):
        pulls.append(url)
        if len(pulls) > 1:
            raise StatsPlusError("down")
        return ["100"]

    monkeypatch.setattr(service, "fetch_trade_block", fetch)
    block = lambda: gql(client, "query($l: ID!) { leagueTradeBlock(leagueId: $l) }", l=lid)["leagueTradeBlock"]
    assert block() == ["100"] and block() == ["100"] and len(pulls) == 1
    monkeypatch.setattr(service, "_TRADE_BLOCK_AGE", service.timedelta(0))
    assert block() == ["100"] and len(pulls) == 2


def test_league_snapshot_queries(client):
    made = gql(
        client,
        'mutation { createLeague(name: "YF", leagueUrl: "yfmlb") { id } }',
    )["createLeague"]
    lid = made["id"]
    _seed_snapshot(lid)

    snap_q = (
        "query($l: ID!) { leagueSnapshot(leagueId: $l) "
        "{ leagueId fetchedAt playerCount rankedMethods } }"
    )
    snap = gql(client, snap_q, l=lid)["leagueSnapshot"]
    assert snap["leagueId"] == lid
    assert snap["playerCount"] == 2
    assert snap["fetchedAt"]
    assert snap["rankedMethods"] == []  # nothing scored to disk yet

    # pickers only offer clubs that actually roster a player in the snapshot
    orgs = gql(client, 'query($l: ID!) { leagueOrgs(leagueId: $l) { id name parentTeamId } }', l=lid)[
        "leagueOrgs"
    ]
    assert {o["name"] for o in orgs} == {"Milwaukee Brewers", "Pittsburgh Pirates"}
    assert all(o["parentTeamId"] is None for o in orgs)

    teams = gql(
        client,
        'query($l: ID!) { leagueTeams(leagueId: $l) { id name parentTeamId level } }',
        l=lid,
    )["leagueTeams"]
    # id 100 rosters on team 46, id 200 on affiliate 168 -> parent club 52 has
    # no direct roster, so it's absent from the team picker
    assert {t["name"] for t in teams} == {"Milwaukee Brewers", "Indianapolis Indians"}
    indy = next(t for t in teams if t["id"] == "168")
    assert indy["parentTeamId"] == "52"
    # each roster team is tagged with its level, and the list is ordered MLB-first
    assert [(t["name"], t["level"]) for t in teams] == [
        ("Milwaukee Brewers", "MLB"),
        ("Indianapolis Indians", "A"),
    ]

    # the level filter's option set: distinct levels in the snapshot, MLB-first
    levels = gql(client, 'query($l: ID!) { leagueLevels(leagueId: $l) }', l=lid)["leagueLevels"]
    assert levels == ["MLB", "A"]

    def players(method, **kw):
        q = (
            "query($l: ID!, $m: String!, $g: LeagueGroupBy!, $gid: ID) {"
            " leagueSnapshotPlayers(leagueId: $l, method: $m, groupBy: $g, groupId: $gid,"
            " allRows: true) { totalRecords rows { id name rank type modelScore drafted"
            " draftedTeam org team level } } }"
        )
        return gql(client, q, l=lid, m=method, g=kw.get("g", "LEAGUE"), gid=kw.get("gid"))[
            "leagueSnapshotPlayers"
        ]

    whole_overall = players("overall")
    assert whole_overall["totalRecords"] == 2
    assert {r["id"] for r in whole_overall["rows"]} == {"100", "200"}
    assert [r["rank"] for r in whole_overall["rows"]] == [1, 2]
    assert all(r["drafted"] is False and r["draftedTeam"] is None for r in whole_overall["rows"])

    by_id = {r["id"]: r for r in whole_overall["rows"]}
    assert by_id["100"]["org"] == "Milwaukee Brewers"
    assert by_id["100"]["team"] == "Milwaukee Brewers"
    assert by_id["100"]["level"] == "MLB"
    assert by_id["200"]["org"] == "Pittsburgh Pirates"

    # one player's card: the same row, from the warm cache or built alone cold
    one_q = (
        "query($l: ID!, $id: ID!) { leagueSnapshotPlayer(leagueId: $l, method: \"overall\","
        " id: $id) { id name rank type modelScore drafted draftedTeam org team level } }"
    )
    assert gql(client, one_q, l=lid, id="200")["leagueSnapshotPlayer"] == by_id["200"]
    from web import service

    service._league_payload_cache.clear()
    assert gql(client, one_q, l=lid, id="200")["leagueSnapshotPlayer"] == by_id["200"]
    assert not service._league_payload_cache  # built without the whole league
    assert gql(client, one_q, l=lid, id="999")["leagueSnapshotPlayer"] is None
    assert by_id["200"]["team"] == "Indianapolis Indians"
    assert by_id["200"]["level"] == "A"

    whole_potential = players("potential")
    assert whole_potential["totalRecords"] == 2
    # the two methods can order the two players differently or the same; both must score
    assert all(r["modelScore"] is not None for r in whole_potential["rows"])

    # scoring a method writes ranked_players.csv -> it now reports as ready
    ready = gql(client, snap_q, l=lid)["leagueSnapshot"]["rankedMethods"]
    assert set(ready) == {"overall", "potential"}

    by_org = players("overall", g="ORG", gid="52")
    assert [r["id"] for r in by_org["rows"]] == ["200"]
    # the same rows, league-wide rank included, when only the org is built
    service._league_payload_cache.clear()
    assert players("overall", g="ORG", gid="52") == by_org
    assert by_org["rows"][0]["rank"] == by_id["200"]["rank"]
    assert not service._league_payload_cache
    assert [k[-1] for k in service._org_payload_cache] == ["52"]
    assert players("overall", g="ORG", gid="52") == by_org  # off the org cache
    assert players("overall", g="ORG", gid="nope")["rows"] == []

    by_team = players("overall", g="TEAM", gid="46")
    assert [r["id"] for r in by_team["rows"]] == ["100"]

    empty = players("overall", g="ORG", gid="999")
    assert empty["totalRecords"] == 0

    # level filter narrows the whole-league pool to the chosen playing levels
    lvl_q = (
        "query($l: ID!, $lv: [String!]) { leagueSnapshotPlayers(leagueId: $l,"
        ' method: "overall", groupBy: LEAGUE, filter: { levels: $lv }, allRows: true)'
        " { totalRecords rows { id level } } }"
    )
    only_a = gql(client, lvl_q, l=lid, lv=["A"])["leagueSnapshotPlayers"]
    assert [r["id"] for r in only_a["rows"]] == ["200"]
    both = gql(client, lvl_q, l=lid, lv=["MLB", "A"])["leagueSnapshotPlayers"]
    assert {r["id"] for r in both["rows"]} == {"100", "200"}

    # Rule 5 filter: 200 is off the 40-man and past his protection window
    r5_q = (
        "query($l: ID!, $m: String!, $r5: Boolean) { leagueSnapshotPlayers(leagueId: $l,"
        " method: $m, groupBy: LEAGUE, filter: { rule5Eligible: $r5 }, allRows: true)"
        " { totalRecords rows { id rule5Eligible } } }"
    )
    for method in ("overall", "potential"):
        eligible = gql(client, r5_q, l=lid, m=method, r5=True)["leagueSnapshotPlayers"]
        assert eligible["rows"] == [{"id": "200", "rule5Eligible": True}]
        protected = gql(client, r5_q, l=lid, m=method, r5=False)["leagueSnapshotPlayers"]
        assert protected["rows"] == [{"id": "100", "rule5Eligible": False}]
        unfiltered = gql(client, r5_q, l=lid, m=method, r5=None)["leagueSnapshotPlayers"]
        assert unfiltered["totalRecords"] == 2


def test_league_players_compare_both_engines_within_an_org(client):
    lid = gql(client, 'mutation { createLeague(name: "YFc", leagueUrl: "yfmlb") { id } }')[
        "createLeague"
    ]["id"]
    _seed_snapshot(lid)
    q = (
        "query($l: ID!, $m: String!, $g: LeagueGroupBy!, $gid: ID) {"
        " leagueSnapshotPlayers(leagueId: $l, method: $m, groupBy: $g, groupId: $gid,"
        " allRows: true, compare: true) { rows { id rank legacyRank v2Rank rankDiff legacyScore v2Score } } }"
    )
    for method in ("overall", "potential"):
        rows = gql(client, q, l=lid, m=method, g="LEAGUE")["leagueSnapshotPlayers"]["rows"]
        assert sorted(r["legacyRank"] for r in rows) == sorted(r["v2Rank"] for r in rows) == [1, 2]
        assert all(r["rankDiff"] == r["legacyRank"] - r["v2Rank"] for r in rows)
        assert all(r["legacyScore"] is not None and r["v2Score"] is not None for r in rows)
    # within one org the ranks are still the whole league's
    org = gql(client, "query($l: ID!) { leagueOrgs(leagueId: $l) { id } }", l=lid)["leagueOrgs"][0]["id"]
    one = gql(client, q, l=lid, m="overall", g="ORG", gid=org)["leagueSnapshotPlayers"]["rows"]
    assert len(one) == 1 and one[0]["v2Rank"] in (1, 2)


def test_league_scoring_progress_while_a_page_rescores(client, monkeypatch):
    import league_snapshot
    from web import service

    lid = gql(client, 'mutation { createLeague(name: "YFp", leagueUrl: "yfmlb") { id } }')[
        "createLeague"
    ]["id"]
    _seed_snapshot(lid)
    seen, real = [], league_snapshot.ranked_rows

    def watching(ctx, method, progress=None):
        seen.append(service.league_scoring_progress(lid, method))

        def report(done):
            progress(done)
            seen.append(service.league_scoring_progress(lid, method))
        return real(ctx, method, progress=report)

    monkeypatch.setattr(league_snapshot, "ranked_rows", watching)
    q = (
        "query($l: ID!) { leagueSnapshotPlayers(leagueId: $l, method: \"potential\","
        " groupBy: LEAGUE, allRows: true) { totalRecords } }"
    )
    gql(client, q, l=lid)
    assert seen[0] == "Scoring Prospects…"
    assert seen[-1] == "Scoring Prospects — 2 of 2 players"
    progress_q = "query($l: ID!) { leagueScoringProgress(leagueId: $l, method: \"potential\") }"
    assert gql(client, progress_q, l=lid)["leagueScoringProgress"] is None


def test_league_players_no_selection_is_empty_and_skips_scoring(client):
    lid = gql(client, 'mutation { createLeague(name: "YFn", leagueUrl: "yfmlb") { id } }')[
        "createLeague"
    ]["id"]
    _seed_snapshot(lid)
    q = (
        "query($l: ID!) { leagueSnapshotPlayers(leagueId: $l, method: \"overall\","
        " groupBy: ORG) { totalRecords rows { id } } }"
    )
    page = gql(client, q, l=lid)["leagueSnapshotPlayers"]
    assert page == {"totalRecords": 0, "rows": []}
    # and it didn't run the model just to return nothing
    ready = gql(
        client,
        'query($l: ID!) { leagueSnapshot(leagueId: $l) { rankedMethods } }',
        l=lid,
    )["leagueSnapshot"]["rankedMethods"]
    assert ready == []


def test_league_org_rankings(client):
    lid = gql(client, 'mutation { createLeague(name: "YFo", leagueUrl: "yfmlb") { id } }')[
        "createLeague"
    ]["id"]
    _seed_snapshot(lid)

    # no snapshot -> empty (a different league that was never seeded)
    other = gql(client, 'mutation { createLeague(name: "None", leagueUrl: "wbf") { id } }')[
        "createLeague"
    ]["id"]
    assert gql(
        client,
        "query($l: ID!) { leagueOrgRankings(leagueId: $l) { orgId } }",
        l=other,
    )["leagueOrgRankings"] == []

    q = (
        "query($l: ID!) { leagueOrgRankings(leagueId: $l) {"
        " orgId orgName orgScore prospectCount top10 top50 top100 top250 top500"
        " topProspects { id rank modelScore } } }"
    )
    rows = gql(client, q, l=lid)["leagueOrgRankings"]

    # the fixture has one prospect per org (both under a year of MLB service)
    assert {r["orgName"] for r in rows} == {"Milwaukee Brewers", "Pittsburgh Pirates"}
    assert [r["orgScore"] for r in rows] == sorted(
        (r["orgScore"] for r in rows), reverse=True
    )
    for r in rows:
        assert r["prospectCount"] == 1
        assert len(r["topProspects"]) == 1
        assert r["topProspects"][0]["modelScore"] is not None
        # tier counts never exceed the org's prospect count
        assert r["top500"] <= r["prospectCount"]

    # scoring potential here also marks it ready on the snapshot
    ready = gql(
        client,
        'query($l: ID!) { leagueSnapshot(leagueId: $l) { rankedMethods } }',
        l=lid,
    )["leagueSnapshot"]["rankedMethods"]
    assert "potential" in ready


def test_game_league_scoping_of_orgs_and_rankings(client):
    lid = gql(client, 'mutation { createLeague(name: "Scope", leagueUrl: "yfmlb") { id gameLeagueIds } }')[
        "createLeague"
    ]["id"]
    _seed_snapshot(lid)  # fixture: both orgs (Milwaukee, Pittsburgh) in in-game league 153

    # discovery: the in-game leagues present in the snapshot, with sample org names
    opts = gql(
        client,
        "query($l: ID!) { leagueGameLeagues(leagueId: $l) { id orgCount playerCount sampleOrgs } }",
        l=lid,
    )["leagueGameLeagues"]
    assert opts == [
        {
            "id": 153,
            "orgCount": 2,
            "playerCount": 2,
            "sampleOrgs": ["Milwaukee Brewers", "Pittsburgh Pirates"],
        }
    ]

    orgs_q = 'query($l: ID!) { leagueOrgs(leagueId: $l) { name } }'
    rankings_q = "query($l: ID!) { leagueOrgRankings(leagueId: $l) { orgName } }"

    # unscoped (default): every org that rosters a player
    assert {o["name"] for o in gql(client, orgs_q, l=lid)["leagueOrgs"]} == {
        "Milwaukee Brewers",
        "Pittsburgh Pirates",
    }

    # scope to the real in-game league -> unchanged, and echoed back on the League
    updated = gql(
        client,
        "mutation($l: ID!) { updateLeague(id: $l, gameLeagueIds: [153]) { gameLeagueIds } }",
        l=lid,
    )["updateLeague"]
    assert updated["gameLeagueIds"] == [153]
    assert {o["name"] for o in gql(client, orgs_q, l=lid)["leagueOrgs"]} == {
        "Milwaukee Brewers",
        "Pittsburgh Pirates",
    }

    # scope to a league that isn't in the snapshot -> picker and rankings go empty
    gql(client, "mutation($l: ID!) { updateLeague(id: $l, gameLeagueIds: [999]) { id } }", l=lid)
    assert gql(client, orgs_q, l=lid)["leagueOrgs"] == []
    assert gql(client, rankings_q, l=lid)["leagueOrgRankings"] == []

    # clearing the scope restores everything
    gql(client, "mutation($l: ID!) { updateLeague(id: $l, gameLeagueIds: []) { id } }", l=lid)
    assert len(gql(client, orgs_q, l=lid)["leagueOrgs"]) == 2


def test_league_snapshot_players_rejects_bad_method(client):
    lid = gql(client, 'mutation { createLeague(name: "YF2", leagueUrl: "yfmlb") { id } }')[
        "createLeague"
    ]["id"]
    _seed_snapshot(lid)
    resp = client.post(
        "/graphql",
        json={
            "query": "query($l: ID!) { leagueSnapshotPlayers(leagueId: $l, method: "
            '"draft_class", groupBy: LEAGUE) { totalRecords } }',
            "variables": {"l": lid},
        },
    )
    body = resp.json()
    assert "errors" in body
    assert "draft_class" in body["errors"][0]["message"]


def _await_refresh(client, lid, *, timeout=5.0):
    """Poll leagueRefreshStatus until the background thread finishes."""
    import time

    status_q = (
        "query($l: ID!) { leagueRefreshStatus(leagueId: $l) "
        "{ state error snapshot { playerCount } } }"
    )
    deadline = time.time() + timeout
    while time.time() < deadline:
        st = gql(client, status_q, l=lid)["leagueRefreshStatus"]
        if st["state"] != "running":
            return st
        time.sleep(0.05)
    raise AssertionError(f"refresh for {lid!r} never finished: {st}")


def test_refresh_league_snapshot(client, monkeypatch):
    import league_snapshot

    lid = gql(
        client,
        'mutation { createLeague(name: "YF3", leagueUrl: "yfmlb", '
        'sessionid: "s", csrftoken: "c") { id } }',
    )["createLeague"]["id"]

    from tests.test_league_snapshot import make_snapshot_csvs

    calls = {}

    def fake_fetch_and_build(league, *, auth=None, on_phase=None):
        calls["league_id"] = league["id"]
        calls["auth"] = auth
        ctx = league_snapshot.LeagueSnapshotContext(league["id"])
        return league_snapshot.build_snapshot(ctx, *make_snapshot_csvs())

    monkeypatch.setattr(league_snapshot, "fetch_and_build", fake_fetch_and_build)

    # the mutation only kicks the job off - it comes back straight away
    started = gql(
        client,
        'mutation($l: ID!) { refreshLeagueSnapshot(leagueId: $l) { leagueId state } }',
        l=lid,
    )["refreshLeagueSnapshot"]
    assert started["leagueId"] == lid
    assert started["state"] in ("running", "done")

    done = _await_refresh(client, lid)
    assert done["state"] == "done"
    assert done["error"] is None
    assert done["snapshot"]["playerCount"] == 2
    assert calls["league_id"] == lid


def test_league_refresh_status_idle_then_error(client, monkeypatch):
    from web import service

    lid = gql(client, 'mutation { createLeague(name: "YF3b", leagueUrl: "yfmlb") { id } }')[
        "createLeague"
    ]["id"]

    status_q = "query($l: ID!) { leagueRefreshStatus(leagueId: $l) { state error } }"
    assert gql(client, status_q, l=lid)["leagueRefreshStatus"]["state"] == "idle"

    def boom(_league_id):
        raise service.StatsPlusError("statsplus is down")

    monkeypatch.setattr(service, "_refresh_league_snapshot_sync", boom)

    gql(client, 'mutation($l: ID!) { refreshLeagueSnapshot(leagueId: $l) { state } }', l=lid)
    done = _await_refresh(client, lid)
    assert done["state"] == "error"
    assert "statsplus is down" in done["error"]


def test_league_refreshes_share_one_queue(client, monkeypatch):
    """A second league's refresh waits for the first instead of splitting the
    CPU with it: it reads as running, 'Queued…', with no start time yet."""
    import threading

    from web import service

    lids = [
        gql(client, f'mutation {{ createLeague(name: "Q{i}", leagueUrl: "yfmlb", '
                    'sessionid: "s", csrftoken: "c") { id } }')["createLeague"]["id"]
        for i in (1, 2)
    ]
    release = threading.Event()
    order = []

    def slow(league_id):
        order.append(league_id)
        if league_id == lids[0]:
            assert release.wait(5)

    monkeypatch.setattr(service, "_refresh_league_snapshot_sync", slow)
    start = 'mutation($l: ID!) { refreshLeagueSnapshot(leagueId: $l) { state progress } }'
    status_q = "query($l: ID!) { leagueRefreshStatus(leagueId: $l) { state progress startedAt } }"

    gql(client, start, l=lids[0])
    queued = gql(client, start, l=lids[1])["refreshLeagueSnapshot"]
    assert queued == {"state": "running", "progress": "Queued…"}
    # a second ask for the queued one doesn't queue it twice
    gql(client, start, l=lids[1])
    st = gql(client, status_q, l=lids[1])["leagueRefreshStatus"]
    assert st["state"] == "running" and st["startedAt"] is None
    assert order == [lids[0]]

    release.set()
    assert _await_refresh(client, lids[0])["state"] == "done"
    assert _await_refresh(client, lids[1])["state"] == "done"
    assert order == lids


def test_check_league_snapshot_freshness(client, monkeypatch):
    import league_snapshot
    from web import service

    lid = gql(
        client,
        'mutation { createLeague(name: "YF4", leagueUrl: "yfmlb", '
        'sessionid: "s", csrftoken: "c") { id } }',
    )["createLeague"]["id"]
    ctx = _seed_snapshot(lid)

    check = "mutation($l: ID!) { checkLeagueSnapshotFreshness(leagueId: $l) { stale checked leagueDate snapshot { playerCount } } }"

    # 1. just-built snapshot -> under a day old, no external date call
    out = gql(client, check, l=lid)["checkLeagueSnapshotFreshness"]
    assert out == {"stale": False, "checked": False, "leagueDate": None,
                   "snapshot": {"playerCount": 2}}

    dates = iter(["2042-05-19", "2042-06-02"])
    monkeypatch.setattr(service, "fetch_league_date", lambda *a, **k: next(dates))

    def age_snapshot(league_date):
        import db

        db.execute(
            "UPDATE league_snapshots SET fetched_at = ?, last_checked_at = ?, "
            "league_date = ? WHERE league_id = ?",
            ("2000-01-01T00:00:00+00:00", "2000-01-01T00:00:00+00:00", league_date, lid),
        )

    # 2. old snapshot, sim date unchanged -> checked, not stale, and the check
    #    stamps last_checked_at so it goes quiet again
    age_snapshot("2042-05-19")
    out = gql(client, check, l=lid)["checkLeagueSnapshotFreshness"]
    assert out["checked"] is True and out["stale"] is False
    assert out["leagueDate"] == "2042-05-19"
    assert ctx.load_meta()["last_checked_at"] > "2001"

    # 3. old snapshot, sim advanced -> stale (page will auto-refresh)
    age_snapshot("2042-05-19")
    out = gql(client, check, l=lid)["checkLeagueSnapshotFreshness"]
    assert out["checked"] is True and out["stale"] is True
    assert out["leagueDate"] == "2042-06-02"


def test_check_freshness_no_snapshot(client):
    lid = gql(client, 'mutation { createLeague(name: "YF5", leagueUrl: "yfmlb") { id } }')[
        "createLeague"
    ]["id"]
    out = gql(
        client,
        "mutation($l: ID!) { checkLeagueSnapshotFreshness(leagueId: $l) { stale checked snapshot { playerCount } } }",
        l=lid,
    )["checkLeagueSnapshotFreshness"]
    assert out == {"stale": False, "checked": False, "snapshot": None}


def test_trade_lists_crud_and_resolution(client):
    lid = gql(client, 'mutation { createLeague(name: "TL", leagueUrl: "yfmlb") { id } }')[
        "createLeague"
    ]["id"]
    _seed_snapshot(lid)

    assert gql(client, "query($l: ID!) { tradeLists(leagueId: $l) { id } }", l=lid)[
        "tradeLists"
    ] == []

    made = gql(
        client,
        'mutation($l: ID!) { createTradeList(leagueId: $l, name: "SP Targets") '
        "{ id name entryCount createdAt } }",
        l=lid,
    )["createTradeList"]
    assert made["id"] == "sp-targets" and made["name"] == "SP Targets"
    assert made["entryCount"] == 0 and made["createdAt"]
    tl = made["id"]

    add_q = (
        "mutation($l: ID!, $t: ID!, $p: ID!, $pr: String, $n: String) {"
        " addToTradeList(leagueId: $l, listId: $t, playerId: $p, priority: $pr, note: $n)"
        " { entryCount } }"
    )
    gql(client, add_q, l=lid, t=tl, p="100", pr="HIGH", n="ace, would move Keller")
    added = gql(client, add_q, l=lid, t=tl, p="200", pr="LOW", n=None)
    assert added["addToTradeList"]["entryCount"] == 2

    # re-adding a player upserts rather than duplicating
    again = gql(client, add_q, l=lid, t=tl, p="100", pr="MEDIUM", n=None)
    assert again["addToTradeList"]["entryCount"] == 2

    # entryIds backs the row "on a list" marker, no row resolution needed
    ids = gql(client, "query($l: ID!) { tradeLists(leagueId: $l) { entryIds } }", l=lid)[
        "tradeLists"
    ][0]["entryIds"]
    assert ids == ["100", "200"]

    players_q = (
        "query($l: ID!, $t: ID!) { tradeListPlayers(leagueId: $l, listId: $t) {"
        " totalRecords rows { id name priority note stale modelScore org ratings } } }"
    )
    page = gql(client, players_q, l=lid, t=tl)["tradeListPlayers"]
    assert page["totalRecords"] == 2
    by_id = {r["id"]: r for r in page["rows"]}
    # 100 is MEDIUM now, 200 is LOW -> 100 sorts first
    assert [r["id"] for r in page["rows"]] == ["100", "200"]
    assert by_id["100"]["priority"] == "MEDIUM"
    assert by_id["100"]["note"] == "ace, would move Keller"
    assert by_id["100"]["stale"] is False
    assert by_id["100"]["modelScore"] is not None
    assert by_id["100"]["org"] == "Milwaukee Brewers"
    assert by_id["200"]["note"] == ""

    # patch an entry's priority / note in place
    set_q = (
        "mutation($l: ID!, $t: ID!, $p: ID!) { setTradeListEntry(leagueId: $l,"
        ' listId: $t, playerId: $p, priority: "HIGH", note: "bumped") { entryCount } }'
    )
    gql(client, set_q, l=lid, t=tl, p="200")
    after = {r["id"]: r for r in gql(client, players_q, l=lid, t=tl)["tradeListPlayers"]["rows"]}
    assert after["200"]["priority"] == "HIGH" and after["200"]["note"] == "bumped"

    gql(
        client,
        "mutation($l: ID!, $t: ID!, $p: ID!) { removeFromTradeList(leagueId: $l,"
        " listId: $t, playerId: $p) { entryCount } }",
        l=lid,
        t=tl,
        p="100",
    )
    renamed = gql(
        client,
        'mutation($l: ID!, $t: ID!) { renameTradeList(leagueId: $l, listId: $t, '
        'name: "Deadline") { id name entryCount } }',
        l=lid,
        t=tl,
    )["renameTradeList"]
    assert renamed == {"id": "sp-targets", "name": "Deadline", "entryCount": 1}

    gql(
        client,
        "mutation($l: ID!, $t: ID!) { deleteTradeList(leagueId: $l, listId: $t) }",
        l=lid,
        t=tl,
    )
    assert gql(client, "query($l: ID!) { tradeLists(leagueId: $l) { id } }", l=lid)[
        "tradeLists"
    ] == []


def test_delete_league_drops_its_trade_lists(client):
    from web import trade_lists

    lid = gql(client, 'mutation { createLeague(name: "TLd", leagueUrl: "yfmlb") { id } }')[
        "createLeague"
    ]["id"]
    gql(
        client,
        'mutation($l: ID!) { createTradeList(leagueId: $l, name: "x") { id } }',
        l=lid,
    )
    assert trade_lists.lists_for_league(lid)
    gql(client, f'mutation {{ deleteLeague(id: "{lid}") }}')
    assert trade_lists.lists_for_league(lid) == []


def test_trade_list_bad_priority_is_an_error(client):
    lid = gql(client, 'mutation { createLeague(name: "TLp", leagueUrl: "yfmlb") { id } }')[
        "createLeague"
    ]["id"]
    tl = gql(
        client,
        'mutation($l: ID!) { createTradeList(leagueId: $l, name: "x") { id } }',
        l=lid,
    )["createTradeList"]["id"]
    resp = client.post(
        "/graphql",
        json={
            "query": "mutation($l: ID!, $t: ID!) { addToTradeList(leagueId: $l,"
            ' listId: $t, playerId: "1", priority: "URGENT") { id } }',
            "variables": {"l": lid, "t": tl},
        },
    )
    body = resp.json()
    assert "errors" in body
    assert "URGENT" in body["errors"][0]["message"]


def test_league_accepts_bare_slug_and_alt_host(client):
    out = gql(
        client,
        'mutation { createLeague(name: "a", leagueUrl: "yfmlb") { leagueUrl } }',
    )["createLeague"]
    assert out["leagueUrl"] == "https://statsplus.net/yfmlb/"

    out = gql(
        client,
        'mutation { createLeague(name: "b", leagueUrl: "atl-01.statsplus.net/wbf") { leagueUrl } }',
    )["createLeague"]
    assert out["leagueUrl"] == "https://atl-01.statsplus.net/wbf/"


def test_player_splits_query(client):
    from league_snapshot import LeagueSnapshotContext, build_snapshot
    from tests.test_league_snapshot import _split_csvs

    lid = gql(client, 'mutation { createLeague(name: "YF", leagueUrl: "yfmlb") { id } }')[
        "createLeague"
    ]["id"]
    build_snapshot(LeagueSnapshotContext(lid), *_split_csvs())

    q = (
        "query($s: RankingSourceInput!, $p: ID!) { playerSplits(source: $s, playerId: $p) "
        "{ combined { contact wrcPlus } vsL { contact wrcPlus } vsR { contact wrcPlus } } }"
    )
    splits = gql(client, q, s={"leagueId": lid, "method": "overall"}, p="200")["playerSplits"]
    assert [splits[k]["contact"] for k in ("combined", "vsL", "vsR")] == [55, 70, 45]
    assert splits["vsL"]["wrcPlus"] > splits["vsR"]["wrcPlus"]

    draft = gql(client, q, s={"className": "nope", "method": "overall"}, p="200")
    assert draft["playerSplits"] is None


def test_my_org_round_trips_and_clears(client):
    lid = gql(client, 'mutation { createLeague(name: "YF", leagueUrl: "yfmlb") { id myOrgId } }')["createLeague"]
    assert lid["myOrgId"] is None
    q = "mutation($l: ID!, $o: ID) { updateLeague(id: $l, myOrgId: $o) { myOrgId } }"
    assert gql(client, q, l=lid["id"], o="46")["updateLeague"]["myOrgId"] == "46"
    # leaving it out keeps it
    gql(client, 'mutation($l: ID!) { updateLeague(id: $l, name: "YF2") { id } }', l=lid["id"])
    assert gql(client, "{ leagues { myOrgId } }")["leagues"][0]["myOrgId"] == "46"
    assert gql(client, q, l=lid["id"], o="")["updateLeague"]["myOrgId"] is None


def test_roster_solves_an_org_and_reports_its_holes(client):
    lid = gql(client, 'mutation { createLeague(name: "YF", leagueUrl: "yfmlb") { id } }')["createLeague"]["id"]
    q = """query($l: ID!, $o: ID!) { roster(leagueId: $l, orgId: $o) {
        orgId orgName war hitterWar pitcherWar notes hitters pitchers
        lineups { hand spots { order position wrc war player { id name level statsPlusUrl } } }
        bench { role days } rotation { role war stamina player { id throws } }
        bullpen { role spot } nextUp { hitters { position bench { war } callUp { war } }
        rotation { promoted net player { id } } bullpen { war } } } }"""
    assert gql(client, q, l=lid, o="46")["roster"] is None   # no snapshot yet
    _seed_snapshot(lid)
    # the fixture's org 46 is one starter; 52 one right fielder in A-ball
    staff = gql(client, q, l=lid, o="46")["roster"]
    assert staff["orgId"] == "46" and staff["pitchers"] == 1
    assert [r["player"]["id"] for r in staff["rotation"]] == ["100"]
    assert staff["rotation"][0]["role"] == "SP1" and staff["bullpen"] == []
    # one starter, no rotation behind him: no next man up there
    assert staff["nextUp"]["rotation"] == [] and staff["nextUp"]["bullpen"] == []
    bats = gql(client, q, l=lid, o="52")["roster"]
    vr = next(x for x in bats["lineups"] if x["hand"] == "vR")["spots"]
    assert [s["player"]["id"] for s in vr] == ["200"]
    assert vr[0]["player"]["statsPlusUrl"].endswith("/player/200")
    # the org's only hitter starts everywhere he can: nobody left to take over
    assert all(n["bench"] is None and n["callUp"] is None for n in bats["nextUp"]["hitters"])
    assert "No backup C" in bats["notes"] and any(n.startswith("No C vs") for n in bats["notes"])


def test_roster_orders_search_a_lineup_on_request(client):
    lid = gql(client, 'mutation { createLeague(name: "YF", leagueUrl: "yfmlb") { id } }')["createLeague"]["id"]
    q = """query($l: ID!, $o: ID!, $h: String!) { rosterOrders(leagueId: $l, orgId: $o, hand: $h) {
        runs delta shown spots { order position player { id name } } } }"""
    assert gql(client, q, l=lid, o="52", h="vR")["rosterOrders"] is None   # no snapshot yet
    _seed_snapshot(lid)
    # the fixture's org 52 is one right fielder: one order, the page's
    got = gql(client, q, l=lid, o="52", h="vR")["rosterOrders"]
    assert len(got) == 1 and got[0]["shown"] and got[0]["delta"] == 0
    assert [s["player"]["id"] for s in got[0]["spots"]] == ["200"] and got[0]["runs"] > 0
    resp = client.post("/graphql", json={"query": '{ rosterOrders(leagueId: "%s", orgId: "52", hand: "R") { runs } }' % lid})
    assert "isn't one of" in resp.json()["errors"][0]["message"]


def test_roster_rejects_an_unknown_org(client):
    lid = gql(client, 'mutation { createLeague(name: "YF", leagueUrl: "yfmlb") { id } }')["createLeague"]["id"]
    _seed_snapshot(lid)
    resp = client.post("/graphql", json={"query": '{ roster(leagueId: "%s", orgId: "999") { war } }' % lid})
    assert "isn't in the league" in resp.json()["errors"][0]["message"]


_SOLVE_ROSTERS = """mutation($l: ID!, $v: String) { solveLeagueRosters(leagueId: $l, view: $v) {
    stale teams { orgId } } }"""


def _solve_rosters(client, lid, view="best"):
    got = gql(client, _SOLVE_ROSTERS, l=lid, v=view)["solveLeagueRosters"]
    assert got["stale"] is False and got["teams"]
    return got


def test_league_rosters_ranks_every_org_and_keeps_the_solve(client, monkeypatch):
    from web import service
    from roster import league as league_program

    lid = gql(client, 'mutation { createLeague(name: "YF", leagueUrl: "yfmlb") { id } }')["createLeague"]["id"]
    q = """query($l: ID!) { leagueRosters(leagueId: $l) { fetchedAt stale teams {
        orgId orgName orgShort war hitterWar starterWar relieverWar holes notes
        ranks { war hitter starter reliever }
        positions { position war rank players { share war hand player { id } } } } } }"""
    assert gql(client, q, l=lid)["leagueRosters"] is None   # no snapshot yet
    _seed_snapshot(lid)
    # asking doesn't solve: that waits for the button
    assert gql(client, q, l=lid)["leagueRosters"] == {"fetchedAt": None, "stale": True, "teams": []}
    _solve_rosters(client, lid)
    got = gql(client, q, l=lid)["leagueRosters"]
    assert got["stale"] is False
    teams = got["teams"]
    assert got["fetchedAt"] and {t["orgId"] for t in teams} >= {"46", "52"}
    assert [t["ranks"]["war"] for t in teams] == list(range(1, len(teams) + 1))
    for t in teams:
        assert t["war"] == pytest.approx(t["hitterWar"] + t["starterWar"] + t["relieverWar"], abs=0.02)
        assert sum(x["war"] for x in t["positions"]) == pytest.approx(t["hitterWar"], abs=0.1)
    # org 52's lone hitter starts at one position, all of its games but the
    # rest days nobody can cover
    bats = next(t for t in teams if t["orgId"] == "52")
    played = [x for x in bats["positions"] if x["players"]]
    assert len(played) == 1 and [p["player"]["id"] for p in played[0]["players"]] == ["200"]
    assert played[0]["players"][0]["share"] <= 1 and played[0]["players"][0]["hand"] is None
    assert "No backup C" in bats["holes"]
    assert all(t["orgShort"] for t in teams)
    # one solve a snapshot: a restart reads rosters.json back
    service._league_rosters.clear()
    monkeypatch.setattr(league_program, "solve", lambda *a, **k: pytest.fail("re-solved"))
    assert gql(client, q, l=lid)["leagueRosters"]["teams"] == teams
    # and a second press is a no-op
    _solve_rosters(client, lid)


def test_league_rosters_keep_the_last_solve_stale_after_a_new_snapshot(client, monkeypatch):
    from league_snapshot import LeagueSnapshotContext

    lid = gql(client, 'mutation { createLeague(name: "YF", leagueUrl: "yfmlb") { id } }')["createLeague"]["id"]
    _seed_snapshot(lid)
    _solve_rosters(client, lid)
    q = """query($l: ID!) { leagueRosters(leagueId: $l) { fetchedAt stale teams { orgId } } }"""
    solved = gql(client, q, l=lid)["leagueRosters"]
    load_meta = LeagueSnapshotContext.load_meta
    monkeypatch.setattr(LeagueSnapshotContext, "load_meta",
                        lambda self: {**(load_meta(self) or {}), "fetched_at": "2099-01-01T00:00:00Z"})
    got = gql(client, q, l=lid)["leagueRosters"]
    assert got == {**solved, "stale": True}
    # the button solves it for the new snapshot
    _solve_rosters(client, lid)
    assert gql(client, q, l=lid)["leagueRosters"]["fetchedAt"] == "2099-01-01T00:00:00Z"


def test_league_rosters_active_ranks_the_active_rosters_against_their_best(client):
    lid = gql(client, 'mutation { createLeague(name: "YF", leagueUrl: "yfmlb") { id } }')["createLeague"]["id"]
    _seed_snapshot(lid)
    q = """query($l: ID!, $v: String) { leagueRosters(leagueId: $l, view: $v) { teams {
        orgId war hitterWar starterWar relieverWar ranks { war }
        vsBest { war hitter starter reliever } } } }"""
    _solve_rosters(client, lid, "active")   # solves the best 26 too
    best = {t["orgId"]: t for t in gql(client, q, l=lid, v="best")["leagueRosters"]["teams"]}
    assert all(t["vsBest"] is None for t in best.values())
    teams = gql(client, q, l=lid, v="active")["leagueRosters"]["teams"]
    assert [t["ranks"]["war"] for t in teams] == list(range(1, len(teams) + 1))
    for t in teams:
        b = best[t["orgId"]]
        assert t["vsBest"]["war"] == pytest.approx(t["war"] - b["war"], abs=0.01)
        assert t["vsBest"]["hitter"] == pytest.approx(t["hitterWar"] - b["hitterWar"], abs=0.01)
    resp = client.post("/graphql/", json={"query": q, "variables": {"l": lid, "v": "worst"}})
    assert "isn't one of" in resp.json()["errors"][0]["message"]
    resp = client.post("/graphql/", json={"query": _SOLVE_ROSTERS, "variables": {"l": lid, "v": "worst"}})
    assert "isn't one of" in resp.json()["errors"][0]["message"]


def test_the_roster_carries_its_league_ranks_once_the_league_is_solved(client):
    lid = gql(client, 'mutation { createLeague(name: "YF", leagueUrl: "yfmlb") { id } }')["createLeague"]["id"]
    _seed_snapshot(lid)
    q = """query($l: ID!, $o: ID!, $v: String) { roster(leagueId: $l, orgId: $o, view: $v) {
        war ranks { war hitter starter reliever } } }"""
    # not solved yet: no ranks, and asking doesn't solve the league
    assert gql(client, q, l=lid, o="46")["roster"]["ranks"] is None
    _solve_rosters(client, lid)
    teams = gql(client, """query($l: ID!) { leagueRosters(leagueId: $l) {
        teams { orgId ranks { war hitter starter reliever } } } }""", l=lid)["leagueRosters"]["teams"]
    want = next(t["ranks"] for t in teams if t["orgId"] == "46")
    assert gql(client, q, l=lid, o="46")["roster"]["ranks"] == want
    # ranks are of the best 26
    assert gql(client, q, l=lid, o="46", v="active")["roster"]["ranks"] is None


def test_the_league_solve_stores_each_org_s_roster_page(client, monkeypatch):
    from web import service

    monkeypatch.setattr(service, "_in_background", lambda fn, *args: fn(*args))
    lid = gql(client, 'mutation { createLeague(name: "YF", leagueUrl: "yfmlb") { id } }')["createLeague"]["id"]
    _seed_snapshot(lid)
    _solve_rosters(client, lid)
    teams = gql(client, """query($l: ID!) { leagueRosters(leagueId: $l) { teams { orgId war } } }""",
                l=lid)["leagueRosters"]["teams"]
    want = next(t["war"] for t in teams if t["orgId"] == "46")
    # a restart: nothing in memory, and the page comes from disk, unsolved
    service._roster_cache.clear()

    def no_solve(*_):
        raise AssertionError("solved again")

    monkeypatch.setattr(service, "_roster_plan", no_solve)
    got = gql(client, """query($l: ID!, $o: ID!) { roster(leagueId: $l, orgId: $o) {
        orgId war lineups { spots { player { id } } } } }""", l=lid, o="46")["roster"]
    assert got["orgId"] == "46" and got["war"] == pytest.approx(want, abs=0.01)


def test_the_active_roster_and_its_moves(client):
    lid = gql(client, 'mutation { createLeague(name: "YF", leagueUrl: "yfmlb") { id } }')["createLeague"]["id"]
    _seed_snapshot(lid)
    q = """query($l: ID!, $o: ID!) { roster(leagueId: $l, orgId: $o, view: "active") {
        view carried offseason war injured { days il player { id } }
        rotation { player { id role injuryDays onFortyMan } } lineups { spots { player { id } } } } }"""
    # org 46: the active starter, with a 4-day knock (still available)
    staff = gql(client, q, l=lid, o="46")["roster"]
    assert staff["view"] == "active" and staff["carried"] == 1 and not staff["offseason"]
    assert staff["rotation"][0]["player"] == {"id": "100", "role": "SP", "injuryDays": 4, "onFortyMan": True}
    assert [i["player"]["id"] for i in staff["injured"]] == ["100"]
    # org 52: its one hitter is in the minors, so the active roster is empty;
    # he's below replacement, so calling him up isn't a move
    bats = gql(client, q, l=lid, o="52")["roster"]
    assert bats["carried"] == 0 and all(not l["spots"] for l in bats["lineups"])
    mq = """query($l: ID!, $o: ID!) { rosterMoves(leagueId: $l, orgId: $o) {
        war bestWar offseason moves { side war total needsFortyMan player { id } out { id } } } }"""
    got = gql(client, mq, l=lid, o="52")["rosterMoves"]
    assert got["war"] == 0 and got["moves"] == [] and not got["offseason"]
    assert got["bestWar"] < 0
    resp = client.post("/graphql", json={"query": '{ roster(leagueId: "%s", orgId: "46", view: "x") { war } }' % lid})
    assert "isn't one of" in resp.json()["errors"][0]["message"]


def test_a_league_lists_the_models_it_scores_on(client, monkeypatch):
    from ranking import artifacts

    monkeypatch.setattr(artifacts, "own_files", lambda league: ["hitter_talent_v1"] if league == "wbf" else [])
    for name in ("wbf", "other"):
        gql(client, f'mutation {{ createLeague(name: "{name}", leagueUrl: "{name}") {{ id }} }}')
    models = {lg["id"]: {m["key"]: m["own"] for m in lg["models"]}
              for lg in gql(client, "{ leagues { id models { key own } } }")["leagues"]}
    assert models["wbf"]["hitting"] is True and models["wbf"]["fielding"] is False
    assert models["wbf"]["replacement"] is True  # its own prices
    assert not any(models["other"].values())
    assert list(models["other"]) == ["hitting", "pitching", "running", "fielding", "value", "draft",
                                     "prospect", "replacement"]


def _season_league(lid):
    """A four-club league for the season sim: two leagues of one division,
    three seasons of games (10 a pair), and run profiles for each club."""
    import random

    from season import games as G
    from season.teams import Starter, Team

    clubs = {46: (0, "Alpha"), 52: (0, "Beta"), 47: (1, "Gamma"), 53: (1, "Delta")}
    G.write_lgdata(lid, {
        "leagues": [{"league_id": 1, "name": "MLB", "level": 1}],
        "subleagues": [{"league_id": 1, "sub_league_id": 0, "name": "American League", "abbr": "AL"},
                       {"league_id": 1, "sub_league_id": 1, "name": "National League", "abbr": "NL"}],
        "divisions": [{"league_id": 1, "sub_league_id": s, "division_id": 0, "name": "East Division"} for s in (0, 1)],
        "teams": [{"team_id": c, "name": n, "nickname": n + "s", "abbr": n[:3].upper(), "league_id": 1,
                   "sub_league_id": s, "division_id": 0, "parent_team_id": 0} for c, (s, n) in clubs.items()],
        "standings": []})
    rng = random.Random(1)
    games = []
    for season in (2040, 2041, 2042):
        day = 0
        for h in clubs:
            for a in clubs:
                if h == a:
                    continue
                for _ in range(5):
                    day += 1
                    hr, ar = rng.randint(0, 9), rng.randint(0, 9)
                    hr += hr == ar
                    games.append(G.Game(f"{season}-{day}", f"{season}-04-{1 + day % 28:02d}", G.REGULAR,
                                        h, a, hr, ar, "", "", 9))
        games.append(G.Game(f"{season}-po", f"{season}-10-10", G.PLAYOFF, 46, 47, 3, 2, "", "", 9))
    G.write(lid, games)
    teams = {}
    for k, (c, (s, n)) in enumerate(clubs.items()):
        rotation = [Starter(f"{c}{i}", f"SP {i}", "vR", 3.8 + 0.2 * k, 5.5) for i in range(5)]
        teams[c] = Team(c, n, {"vR": 4.2 + 0.3 * k, "vL": 4.3 + 0.3 * k}, rotation, 4.0, 0.0)
    return teams


def test_season_sim_runs_on_the_button_and_keeps_its_run(client, monkeypatch):
    from league_snapshot import LeagueSnapshotContext
    from season import sim
    from web import service

    lid = gql(client, 'mutation { createLeague(name: "YF", leagueUrl: "yfmlb") { id } }')["createLeague"]["id"]
    q = """query($l: ID!) { leagueSeason(leagueId: $l) { stale season played schedule sims
        format { perLeague byes series reseed }
        teams { orgId orgShort league division w l wins losses low high rs ra
                winDivision playoffs bye pennant title } } }"""
    assert gql(client, q, l=lid)["leagueSeason"] is None   # no snapshot yet
    _seed_snapshot(lid)
    load_meta = LeagueSnapshotContext.load_meta
    monkeypatch.setattr(LeagueSnapshotContext, "load_meta",
                        lambda self: {**(load_meta(self) or {}), "league_date": "2043-04-06"})
    teams = _season_league(lid)
    monkeypatch.setattr(service, "_season_teams", lambda *a, **k: teams)
    monkeypatch.setattr(service, "_pull_season_games", lambda *a, **k: None)
    monkeypatch.setattr(service, "_pull_schedule", lambda *a, **k: None)
    monkeypatch.setattr(sim, "SIMS", 2000)
    # asking doesn't run it
    assert gql(client, q, l=lid)["leagueSeason"]["stale"] is True

    # the playoff format is a league setting: two clubs a league here
    upd = """mutation($l: ID!, $f: PlayoffFormatInput) { updateLeague(id: $l, playoffFormat: $f) {
        playoffFormat { perLeague byes series reseed } playoffFormatCustom } }"""
    got = gql(client, upd, l=lid, f={"perLeague": 2, "byes": 0, "series": [3, 3], "reseed": True})["updateLeague"]
    assert got == {"playoffFormat": {"perLeague": 2, "byes": 0, "series": [3, 3], "reseed": True},
                   "playoffFormatCustom": True}
    bad = client.post("/graphql", json={"query": upd, "variables": {
        "l": lid, "f": {"perLeague": 6, "byes": 0, "series": [3, 5, 7, 7], "reseed": True}}}).json()
    assert "doesn't make a bracket" in bad["errors"][0]["message"]

    run = gql(client, 'mutation($l: ID!) { simulateSeason(leagueId: $l) { stale season played schedule sims } }',
              l=lid)["simulateSeason"]
    assert run == {"stale": False, "season": 2043, "played": 0, "schedule": "last season", "sims": 2000}
    got = gql(client, q, l=lid)["leagueSeason"]
    rows = got["teams"]
    assert got["format"]["series"] == [3, 3] and len(rows) == 4
    assert sum(r["wins"] for r in rows) == pytest.approx(sum(r["losses"] for r in rows), abs=0.3)
    assert sum(r["playoffs"] for r in rows) == pytest.approx(4.0)     # two a league
    assert sum(r["title"] for r in rows) == pytest.approx(1.0)
    assert sum(r["pennant"] for r in rows) == pytest.approx(2.0)
    # by league and division, most projected wins first within each
    assert [r["league"] for r in rows] == ["AL", "AL", "NL", "NL"]
    assert rows[0]["wins"] >= rows[1]["wins"] and rows[2]["wins"] >= rows[3]["wins"]
    assert {r["league"] for r in rows} == {"AL", "NL"} and {r["division"] for r in rows} == {"East"}
    assert all(r["low"] <= r["wins"] <= r["high"] for r in rows)

    # best 26 WAR from the league solve the run was on; none without it
    wq = 'query($l: ID!) { leagueSeason(leagueId: $l) { teams { orgId war hitterWar pitcherWar } } }'
    assert all(r["war"] is None for r in gql(client, wq, l=lid)["leagueSeason"]["teams"])
    ctx = LeagueSnapshotContext(lid)
    stamp = json.loads((ctx.snapshot_dir / "season.json").read_text())["stamp"]

    def store_rosters(rosters_stamp):
        (ctx.snapshot_dir / "rosters.json").write_text(json.dumps({"stamp": rosters_stamp, "teams": [
            {"org_id": r["orgId"], "war": 40.5, "hitter_war": 25.0, "starter_war": 10.25, "reliever_war": 5.25}
            for r in rows]}))

    store_rosters(stamp[:4])
    got_war = gql(client, wq, l=lid)["leagueSeason"]["teams"]
    assert all((r["war"], r["hitterWar"], r["pitcherWar"]) == (40.5, 25.0, 15.5) for r in got_war)
    store_rosters([*stamp[:3], "other code"])   # a later solve: not the one the run was on
    assert all(r["war"] is None for r in gql(client, wq, l=lid)["leagueSeason"]["teams"])

    # kept: a restart reads season.json back, and a second press is a no-op
    service._season_cache.clear()
    monkeypatch.setattr(sim, "run", lambda *a, **k: pytest.fail("re-ran"))
    assert gql(client, q, l=lid)["leagueSeason"]["teams"] == rows
    gql(client, 'mutation($l: ID!) { simulateSeason(leagueId: $l) { stale } }', l=lid)
    # back to the built-in format: the run is stale
    gql(client, 'mutation($l: ID!) { updateLeague(id: $l, resetPlayoffFormat: true) { playoffFormatCustom } }', l=lid)
    assert gql(client, q, l=lid)["leagueSeason"]["stale"] is True


def test_best_26_solve_writes_the_season_profiles_with_its_pages(client):
    from league_snapshot import LeagueSnapshotContext
    from web import service

    lid = gql(client, 'mutation { createLeague(name: "YF", leagueUrl: "yfmlb") { id } }')["createLeague"]["id"]
    _seed_snapshot(lid)
    _solve_rosters(client, lid)
    assert service._roster_pages_done[(lid, "best")].wait(60)
    ctx = LeagueSnapshotContext(lid)
    stamp = service._season_teams_stamp(service._rosters_stamp(service.leagues.get_league(lid), ctx.load_meta()))
    teams = service._read_season_teams(ctx, stamp)
    assert set(teams) >= {46, 52}
    # org 52's lineup is its one hitter, his offense read off the page's best order
    page = service._stored_roster_page(ctx, "best", "52", service._rosters_stamp(service.leagues.get_league(lid), ctx.load_meta()))
    assert teams[52].offense["vR"] == next(l["runs"] for l in page["lineups"] if l["hand"] == "vR")
    assert len(teams[46].rotation) == 5   # one starter and four holes
