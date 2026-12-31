from functools import partial

import anyio
from ariadne import ObjectType, QueryType

from web import farm_history, service

query = QueryType()

# Ariadne would look up `v2Rank` as `v_2_rank`
# the Compare view's fields; Ariadne's name conversion would read v_2_rank
ranked_player = ObjectType("RankedPlayer")
ranked_player.set_alias("v2Rank", "v2_rank")
ranked_player.set_alias("v2Score", "v2_score")


async def _off_loop(fn, *args, **kwargs):
    """Run a blocking service call on a worker thread so the event loop stays
    free. The ranking/snapshot calls parse 15k-row CSVs (and sometimes re-score
    the whole pool); left on the loop they freeze every other request, /healthz
    included."""
    return await anyio.to_thread.run_sync(partial(fn, *args, **kwargs))


@query.field("draftClasses")
async def resolve_draft_classes(*_):
    return await _off_loop(service.list_draft_classes)


@query.field("draftClass")
async def resolve_draft_class(_, __, name):
    return await _off_loop(service.draft_class_payload, name)


@query.field("rankedPlayers")
async def resolve_ranked_players(
    _, __, name, filter=None, sort=None, page=0, page_size=50, all_rows=False, compare=False
):
    return await _off_loop(
        service.ranked_players_page,
        name,
        filter=filter,
        sort=sort,
        page=page,
        page_size=page_size,
        all_rows=all_rows,
        compare=compare,
    )


@query.field("classPositions")
async def resolve_class_positions(_, __, name):
    return await _off_loop(service.class_positions, name)


@query.field("draftTeams")
async def resolve_draft_teams(_, __, name):
    return await _off_loop(service.draft_teams, name)


@query.field("leagues")
async def resolve_leagues(*_):
    return await _off_loop(service.list_leagues)


@query.field("leagueSnapshot")
async def resolve_league_snapshot(_, __, league_id):
    return await _off_loop(service.league_snapshot_payload, league_id)


@query.field("leagueSnapshotPlayer")
async def resolve_league_snapshot_player(_, __, league_id, method, id):
    return await _off_loop(service.league_snapshot_player, league_id, method, id)


@query.field("leagueSnapshotPlayers")
async def resolve_league_snapshot_players(
    _,
    __,
    league_id,
    method,
    group_by,
    group_id=None,
    filter=None,
    sort=None,
    page=0,
    page_size=50,
    all_rows=False,
    compare=False,
):
    return await _off_loop(
        service.league_snapshot_players_page,
        league_id,
        method,
        group_by=group_by,
        group_id=group_id,
        filter=filter,
        sort=sort,
        page=page,
        page_size=page_size,
        all_rows=all_rows,
        compare=compare,
    )


@query.field("leagueOrgs")
async def resolve_league_orgs(_, __, league_id):
    return await _off_loop(service.list_league_orgs, league_id)


@query.field("leagueTeams")
async def resolve_league_teams(_, __, league_id):
    return await _off_loop(service.list_league_teams, league_id)


@query.field("leagueOrgRankings")
async def resolve_league_org_rankings(_, __, league_id):
    return await _off_loop(service.league_org_rankings, league_id)


@query.field("leagueFarmHistory")
async def resolve_league_farm_history(_, __, league_id):
    return await _off_loop(farm_history.league_farm_history, league_id)


@query.field("leagueLevels")
async def resolve_league_levels(_, __, league_id):
    return await _off_loop(service.list_league_levels, league_id)


@query.field("leagueTradeBlock")
async def resolve_league_trade_block(_, __, league_id):
    return await _off_loop(service.league_trade_block, league_id)


@query.field("leagueGameLeagues")
async def resolve_league_game_leagues(_, __, league_id):
    return await _off_loop(service.list_league_game_leagues, league_id)


@query.field("leagueRefreshStatus")
async def resolve_league_refresh_status(_, __, league_id):
    return await _off_loop(service.league_refresh_status, league_id)


@query.field("leagueScoringProgress")
async def resolve_league_scoring_progress(_, __, league_id, method):
    return service.league_scoring_progress(league_id, method)


@query.field("playerBreakdown")
async def resolve_player_breakdown(_, __, source, player_id):
    return await _off_loop(service.player_breakdown, source, player_id)


@query.field("playerSplits")
async def resolve_player_splits(_, __, source, player_id):
    return await _off_loop(service.player_splits, source, player_id)


@query.field("tradeLists")
async def resolve_trade_lists(_, __, league_id):
    return await _off_loop(service.list_trade_lists, league_id)


@query.field("tradeListPlayers")
async def resolve_trade_list_players(_, __, league_id, list_id):
    # can lazily compute a model over the whole snapshot - keep it off the loop
    return await _off_loop(service.trade_list_players, league_id, list_id)


@query.field("roster")
async def resolve_roster(_, __, league_id, org_id, view="best"):
    out = await _off_loop(service.league_roster, league_id, org_id, view)
    if out is not None and (view or "best").lower() == "best":
        out = {**out, "ranks": await _off_loop(service.league_ranks, league_id, out["org_id"])}
    return out


@query.field("rosterOrders")
async def resolve_roster_orders(_, __, league_id, org_id, hand, view="best"):
    return await _off_loop(service.roster_orders, league_id, org_id, view, hand)


@query.field("rosterMoves")
async def resolve_roster_moves(_, __, league_id, org_id):
    return await _off_loop(service.roster_moves, league_id, org_id)


@query.field("leagueRosters")
async def resolve_league_rosters(_, __, league_id, view="best"):
    return await _off_loop(service.league_rosters, league_id, view)


@query.field("leagueSeason")
async def resolve_league_season(_, __, league_id):
    return await _off_loop(service.league_season, league_id)
