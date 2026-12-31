import anyio
from ariadne import MutationType

from web import farm_history, service

mutation = MutationType()


@mutation.field("uploadDraftClass")
async def resolve_upload(_, __, name, ranking_method, file):
    return await service.upload_draft_class(name, ranking_method, file)


@mutation.field("setRankingMethod")
async def resolve_set_ranking_method(_, __, name, ranking_method):
    return await service.set_ranking_method(name, ranking_method)


@mutation.field("reprocessDraftClass")
async def resolve_reprocess(_, __, name):
    return await service.reprocess(name)


@mutation.field("deleteDraftClass")
def resolve_delete(_, __, name):
    return service.delete_draft_class(name)


@mutation.field("saveCustomOrder")
def resolve_save_custom_order(_, __, name, order):
    return service.save_custom_order(name, order)


@mutation.field("setPlayerRank")
def resolve_set_player_rank(_, __, name, id, rank):
    return service.set_player_rank(name, id, rank)


@mutation.field("clearCustomOrder")
def resolve_clear_custom_order(_, __, name):
    return service.clear_custom_order(name)


@mutation.field("refreshDraftedFromStatsPlus")
async def resolve_refresh_drafted(_, __, name):
    return await service.refresh_drafted(name)


@mutation.field("createLeague")
def resolve_create_league(
    _,
    __,
    name,
    league_url=None,
    default_lid=None,
    class_names=None,
    sessionid=None,
    csrftoken=None,
    game_league_ids=None,
    api_token=None,
):
    return service.create_league(
        name, league_url, default_lid, class_names, sessionid, csrftoken,
        game_league_ids=game_league_ids, api_token=api_token,
    )


@mutation.field("updateLeague")
def resolve_update_league(
    _,
    __,
    id,
    name=None,
    league_url=None,
    default_lid=None,
    class_names=None,
    sessionid=None,
    csrftoken=None,
    game_league_ids=None,
    my_org_id=None,
    api_token=None,
    playoff_format=None,
    reset_playoff_format=None,
):
    return service.update_league(
        id, name, league_url, default_lid, class_names, sessionid, csrftoken,
        game_league_ids=game_league_ids, my_org_id=my_org_id, api_token=api_token,
        playoff_format={} if reset_playoff_format else playoff_format,
    )


@mutation.field("deleteLeague")
def resolve_delete_league(_, __, id):
    return service.delete_league(id)


@mutation.field("setClassLeague")
def resolve_set_class_league(_, __, name, league_id=None):
    return service.set_class_league(name, league_id)


@mutation.field("refreshLeagueSnapshot")
async def resolve_refresh_league_snapshot(_, __, league_id):
    """Starts a background refresh and returns its status right away; the client
    polls `leagueRefreshStatus` for progress."""
    return await service.refresh_league_snapshot(league_id)


@mutation.field("solveLeagueRosters")
async def resolve_solve_league_rosters(_, __, league_id, view="best"):
    """Solves the league's rosters on a worker thread (~50s a view); the
    client polls `leagueScoringProgress(method: "rosters")` meanwhile."""
    return await anyio.to_thread.run_sync(service.solve_league_rosters, league_id, view)


@mutation.field("simulateSeason")
async def resolve_simulate_season(_, __, league_id):
    """Simulates the season on a worker thread (the league's roster solve
    first when needed); the client polls `leagueScoringProgress(method:
    "season")` meanwhile."""
    return await anyio.to_thread.run_sync(service.simulate_season, league_id)


@mutation.field("scoreFarmHistory")
async def resolve_score_farm_history(_, __, league_id):
    """Scores one snapshot on a worker thread; the client polls
    `leagueScoringProgress(method: "farm-history")` meanwhile."""
    return await anyio.to_thread.run_sync(farm_history.score_next, league_id)


@mutation.field("checkLeagueSnapshotFreshness")
async def resolve_check_league_snapshot_freshness(_, __, league_id):
    return await service.check_league_snapshot_freshness(league_id)


@mutation.field("createTradeList")
def resolve_create_trade_list(_, __, league_id, name):
    return service.create_trade_list(league_id, name)


@mutation.field("renameTradeList")
def resolve_rename_trade_list(_, __, league_id, list_id, name):
    return service.rename_trade_list(league_id, list_id, name)


@mutation.field("deleteTradeList")
def resolve_delete_trade_list(_, __, league_id, list_id):
    return service.delete_trade_list(league_id, list_id)


@mutation.field("addToTradeList")
def resolve_add_to_trade_list(_, __, league_id, list_id, player_id, priority=None, note=None):
    return service.add_to_trade_list(league_id, list_id, player_id, priority, note)


@mutation.field("removeFromTradeList")
def resolve_remove_from_trade_list(_, __, league_id, list_id, player_id):
    return service.remove_from_trade_list(league_id, list_id, player_id)


@mutation.field("setTradeListEntry")
def resolve_set_trade_list_entry(_, __, league_id, list_id, player_id, priority=None, note=None):
    return service.set_trade_list_entry(league_id, list_id, player_id, priority, note)
