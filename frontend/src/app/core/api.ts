import { COMPARE_FIELDS } from './ranked-columns';
import { Injectable, inject } from '@angular/core';
import { HttpClient } from '@angular/common/http';
import { Apollo } from 'apollo-angular';
import { firstValueFrom } from 'rxjs';
import { ENGINE_HEADER, EngineService } from './engine';
import {
  ADD_TO_TRADE_LIST,
  CLASS_DETAIL,
  CLEAR_CUSTOM_ORDER,
  CREATE_LEAGUE,
  CREATE_TRADE_LIST,
  DELETE_DRAFT_CLASS,
  DELETE_LEAGUE,
  DELETE_TRADE_LIST,
  CHECK_LEAGUE_SNAPSHOT_FRESHNESS,
  DRAFT_CLASSES,
  LEAGUE_GAME_LEAGUES,
  LEAGUE_ORGS,
  LEAGUE_FARM_HISTORY,
  LEAGUE_ORG_RANKINGS,
  SCORE_FARM_HISTORY,
  LEAGUE_REFRESH_STATUS,
  LEAGUE_SCORING_PROGRESS,
  LEAGUE_SEASON,
  SIMULATE_SEASON,
  LEAGUE_SNAPSHOT,
  LEAGUE_SNAPSHOT_PLAYER,
  LEAGUE_SNAPSHOT_PLAYERS,
  LEAGUE_TRADE_BLOCK,
  LEAGUE_VIEW_DETAIL,
  LEAGUES,
  PLAYER_BREAKDOWN,
  PLAYER_SPLITS,
  RANKED_PAGE,
  REFRESH_DRAFTED,
  REFRESH_LEAGUE_SNAPSHOT,
  REMOVE_FROM_TRADE_LIST,
  RENAME_TRADE_LIST,
  REORDER_PLAYERS,
  ROSTER,
  ROSTER_MOVES,
  ROSTER_ORDERS,
  LEAGUE_ROSTERS,
  SOLVE_LEAGUE_ROSTERS,
  REPROCESS_DRAFT_CLASS,
  SAVE_CUSTOM_ORDER,
  SET_CLASS_LEAGUE,
  SET_PLAYER_RANK,
  SET_RANKING_METHOD,
  SET_TRADE_LIST_ENTRY,
  TRADE_LIST_PLAYERS,
  TRADE_LISTS,
  UPDATE_LEAGUE,
  UPLOAD_DRAFT_CLASS,
} from './gql';
import {
  DraftClass,
  DraftedRefreshResult,
  GameLeagueOption,
  League,
  LeagueFreshness,
  LeagueGroupBy,
  LeagueRefreshStatus,
  LeagueSeason,
  PlayoffFormat,
  LeagueSnapshot,
  LeagueTeam,
  FarmHistory,
  OrgProspectSummary,
  RANKED_PAGE_SIZE,
  RankedPlayer,
  RankedPlayerPage,
  RankedQuery,
  PlayerSplits,
  RankingSource,
  Roster,
  RosterMoves,
  RosterOrder,
  LeagueRosters,
  ScoreBreakdown,
  TradeList,
  TradePriority,
} from './api.types';

type ReorderPlayer = Pick<
  RankedPlayer,
  'id' | 'name' | 'position' | 'age' | 'modelScore' | 'drafted'
>;

/** Map the flat UI query onto the GraphQL `filter` / `sort` input objects,
 *  plus the batch window (`page` / `pageSize`) the caller wants fetched. */
function queryVars(name: string, q: RankedQuery, page: number, pageSize: number) {
  const numeric = q.numericFilters
    .filter((f) => f.field && (f.min != null || f.max != null))
    .map((f) => ({ field: f.field, min: f.min, max: f.max }));
  return {
    name,
    filter: {
      search: q.search.trim() || null,
      positions: q.positions.length ? q.positions : null,
      bestPositions: q.bestPositions.length ? q.bestPositions : null,
      batHands: q.batHands.length ? q.batHands : null,
      throwHands: q.throwHands.length ? q.throwHands : null,
      teams: q.teams.length ? q.teams : null,
      levels: q.levels.length ? q.levels : null,
      hideDrafted: q.hideDrafted,
      rule5Eligible: q.rule5Only ? true : null,
      numeric: numeric.length ? numeric : null,
    },
    sort: q.sortField ? { field: q.sortField, order: q.sortOrder } : null,
    page,
    pageSize,
    compare: wantsComparison(q),
  };
}

/** The comparison fields are only built (both engines' rankings loaded) for
 *  the Compare view, or a sort / filter on one of them in another view. */
function wantsComparison(q: RankedQuery): boolean {
  return (
    q.view === 'compare' ||
    COMPARE_FIELDS.has(q.sortField ?? '') ||
    q.numericFilters.some((f) => COMPARE_FIELDS.has(f.field))
  );
}

/** Same as `queryVars` but for the league snapshot: keyed by `leagueId` +
 *  `method` + the org/team grouping rather than a class `name`. */
function leagueQueryVars(
  leagueId: string,
  method: string,
  groupBy: LeagueGroupBy,
  groupId: string | null,
  q: RankedQuery,
  page: number,
  pageSize: number,
) {
  const vars = queryVars('', q, page, pageSize);
  return {
    leagueId,
    method,
    groupBy,
    groupId: groupId || null,
    filter: vars.filter,
    sort: vars.sort,
    page: vars.page,
    pageSize: vars.pageSize,
    compare: vars.compare,
  };
}

function unwrap(err: unknown): never {
  const e = err as { graphQLErrors?: { message: string }[]; message?: string };
  throw new Error(e?.graphQLErrors?.[0]?.message ?? e?.message ?? 'Request failed');
}

@Injectable({ providedIn: 'root' })
export class ApiService {
  private readonly apollo = inject(Apollo);
  private readonly http = inject(HttpClient);
  private readonly engine = inject(EngineService);

  async draftClasses(): Promise<DraftClass[]> {
    try {
      const res = await firstValueFrom(
        this.apollo.query<{ draftClasses: DraftClass[] }>({
          query: DRAFT_CLASSES,
          fetchPolicy: 'network-only',
        }),
      );
      return res.data!.draftClasses;
    } catch (e) {
      unwrap(e);
    }
  }

  /** Initial load for a class: metadata + facets + the first batch of rows. */
  async classDetail(
    name: string,
    q: RankedQuery,
    pageSize: number = RANKED_PAGE_SIZE,
  ): Promise<{
    draftClass: DraftClass | null;
    positions: string[];
    teams: string[];
    page: RankedPlayerPage;
  }> {
    try {
      const res = await firstValueFrom(
        this.apollo.query<{
          draftClass: DraftClass | null;
          classPositions: string[];
          draftTeams: string[];
          rankedPlayers: RankedPlayerPage;
        }>({
          query: CLASS_DETAIL,
          variables: queryVars(name, q, 0, pageSize),
          fetchPolicy: 'network-only',
        }),
      );
      return {
        draftClass: res.data!.draftClass,
        positions: res.data!.classPositions,
        teams: res.data!.draftTeams,
        page: res.data!.rankedPlayers,
      };
    } catch (e) {
      unwrap(e);
    }
  }

  /** One batch of rows for `page` (0-based, `pageSize` rows each) — the
   *  initial batch on a filter/sort reset, or the next one an infinite-scroll
   *  load-more asks for. */
  async rankedPlayersPage(
    name: string,
    q: RankedQuery,
    page: number,
    pageSize: number = RANKED_PAGE_SIZE,
  ): Promise<RankedPlayerPage> {
    try {
      const res = await firstValueFrom(
        this.apollo.query<{ rankedPlayers: RankedPlayerPage }>({
          query: RANKED_PAGE,
          variables: queryVars(name, q, page, pageSize),
          fetchPolicy: 'network-only',
        }),
      );
      return res.data!.rankedPlayers;
    } catch (e) {
      unwrap(e);
    }
  }

  async reorderPlayers(name: string): Promise<ReorderPlayer[]> {
    try {
      const res = await firstValueFrom(
        this.apollo.query<{ rankedPlayers: { rows: ReorderPlayer[] } }>({
          query: REORDER_PLAYERS,
          variables: { name },
          fetchPolicy: 'network-only',
        }),
      );
      return res.data!.rankedPlayers.rows;
    } catch (e) {
      unwrap(e);
    }
  }

  async uploadDraftClass(
    name: string,
    rankingMethod: string,
    file: File,
  ): Promise<DraftClass> {
    try {
      const res = await firstValueFrom(
        this.apollo.mutate<{ uploadDraftClass: DraftClass }>({
          mutation: UPLOAD_DRAFT_CLASS,
          variables: { name, rankingMethod, file },
          context: { useMultipart: true },
        }),
      );
      return res.data!.uploadDraftClass;
    } catch (e) {
      unwrap(e);
    }
  }

  async setRankingMethod(name: string, rankingMethod: string): Promise<DraftClass> {
    try {
      const res = await firstValueFrom(
        this.apollo.mutate<{ setRankingMethod: DraftClass }>({
          mutation: SET_RANKING_METHOD,
          variables: { name, rankingMethod },
        }),
      );
      return res.data!.setRankingMethod;
    } catch (e) {
      unwrap(e);
    }
  }

  async reprocess(name: string): Promise<DraftClass> {
    try {
      const res = await firstValueFrom(
        this.apollo.mutate<{ reprocessDraftClass: DraftClass }>({
          mutation: REPROCESS_DRAFT_CLASS,
          variables: { name },
        }),
      );
      return res.data!.reprocessDraftClass;
    } catch (e) {
      unwrap(e);
    }
  }

  async deleteClass(name: string): Promise<void> {
    try {
      await firstValueFrom(
        this.apollo.mutate({ mutation: DELETE_DRAFT_CLASS, variables: { name } }),
      );
    } catch (e) {
      unwrap(e);
    }
  }

  async saveCustomOrder(name: string, order: string[]): Promise<DraftClass> {
    try {
      const res = await firstValueFrom(
        this.apollo.mutate<{ saveCustomOrder: DraftClass }>({
          mutation: SAVE_CUSTOM_ORDER,
          variables: { name, order },
        }),
      );
      return res.data!.saveCustomOrder;
    } catch (e) {
      unwrap(e);
    }
  }

  async setPlayerRank(name: string, id: string, rank: number): Promise<DraftClass> {
    try {
      const res = await firstValueFrom(
        this.apollo.mutate<{ setPlayerRank: DraftClass }>({
          mutation: SET_PLAYER_RANK,
          variables: { name, id, rank },
        }),
      );
      return res.data!.setPlayerRank;
    } catch (e) {
      unwrap(e);
    }
  }

  async clearCustomOrder(name: string): Promise<DraftClass> {
    try {
      const res = await firstValueFrom(
        this.apollo.mutate<{ clearCustomOrder: DraftClass }>({
          mutation: CLEAR_CUSTOM_ORDER,
          variables: { name },
        }),
      );
      return res.data!.clearCustomOrder;
    } catch (e) {
      unwrap(e);
    }
  }

  async refreshDrafted(name: string): Promise<DraftedRefreshResult> {
    try {
      const res = await firstValueFrom(
        this.apollo.mutate<{ refreshDraftedFromStatsPlus: DraftedRefreshResult }>({
          mutation: REFRESH_DRAFTED,
          variables: { name },
        }),
      );
      return res.data!.refreshDraftedFromStatsPlus;
    } catch (e) {
      unwrap(e);
    }
  }

  // --- live league snapshot ------------------------------------------------
  async leagueSnapshot(leagueId: string): Promise<LeagueSnapshot | null> {
    try {
      const res = await firstValueFrom(
        this.apollo.query<{ leagueSnapshot: LeagueSnapshot | null }>({
          query: LEAGUE_SNAPSHOT,
          variables: { leagueId },
          fetchPolicy: 'network-only',
        }),
      );
      return res.data!.leagueSnapshot;
    } catch (e) {
      unwrap(e);
    }
  }

  /** Initial league-view load: snapshot meta + org/team facets + first batch. */
  async leagueViewDetail(
    leagueId: string,
    method: string,
    groupBy: LeagueGroupBy,
    groupId: string | null,
    q: RankedQuery,
    pageSize: number = RANKED_PAGE_SIZE,
  ): Promise<{
    snapshot: LeagueSnapshot | null;
    orgs: LeagueTeam[];
    teams: LeagueTeam[];
    levels: string[];
    page: RankedPlayerPage;
  }> {
    try {
      const res = await firstValueFrom(
        this.apollo.query<{
          leagueSnapshot: LeagueSnapshot | null;
          leagueOrgs: LeagueTeam[];
          leagueTeams: LeagueTeam[];
          leagueLevels: string[];
          leagueSnapshotPlayers: RankedPlayerPage;
        }>({
          query: LEAGUE_VIEW_DETAIL,
          variables: leagueQueryVars(leagueId, method, groupBy, groupId, q, 0, pageSize),
          fetchPolicy: 'network-only',
        }),
      );
      return {
        snapshot: res.data!.leagueSnapshot,
        orgs: res.data!.leagueOrgs,
        teams: res.data!.leagueTeams,
        levels: res.data!.leagueLevels,
        page: res.data!.leagueSnapshotPlayers,
      };
    } catch (e) {
      unwrap(e);
    }
  }

  /** How one player's score was built in the ranking `source` (a row's own
   *  `source`). Fetched when a detail / compare view opens rather than shipped
   *  with every table row. */
  async playerBreakdown(source: RankingSource, playerId: string): Promise<ScoreBreakdown | null> {
    try {
      const res = await firstValueFrom(
        this.apollo.query<{ playerBreakdown: ScoreBreakdown | null }>({
          query: PLAYER_BREAKDOWN,
          variables: {
            source: {
              className: source.className,
              leagueId: source.leagueId,
              method: source.method,
              engine: source.engine,
            },
            playerId,
          },
          fetchPolicy: 'network-only',
        }),
      );
      return res.data!.playerBreakdown;
    } catch (e) {
      unwrap(e);
    }
  }

  /** vs-L / vs-R overalls for a live-league player; null for a draft class or
   *  a snapshot pulled before splits were kept. */
  async playerSplits(source: RankingSource, playerId: string): Promise<PlayerSplits | null> {
    try {
      const res = await firstValueFrom(
        this.apollo.query<{ playerSplits: PlayerSplits | null }>({
          query: PLAYER_SPLITS,
          variables: {
            source: {
              className: source.className,
              leagueId: source.leagueId,
              method: source.method,
            },
            playerId,
          },
          fetchPolicy: 'network-only',
        }),
      );
      return res.data!.playerSplits;
    } catch (e) {
      unwrap(e);
    }
  }

  /** The league's orgs (the ~30 parent clubs), for the Org picker. */
  async leagueOrgs(leagueId: string): Promise<LeagueTeam[]> {
    try {
      const res = await firstValueFrom(
        this.apollo.query<{ leagueOrgs: LeagueTeam[] }>({
          query: LEAGUE_ORGS,
          variables: { leagueId },
          fetchPolicy: 'network-only',
        }),
      );
      return res.data!.leagueOrgs;
    } catch (e) {
      unwrap(e);
    }
  }

  /** One org's 26 on current ratings: `best` (the whole org, the injured left off) or
   *  `active` (the active roster); null before the first snapshot. */
  async roster(leagueId: string, orgId: string, view: 'forty' | 'best' | 'active' = 'forty'): Promise<Roster | null> {
    try {
      const res = await firstValueFrom(
        this.apollo.query<{ roster: Roster | null }>({
          query: ROSTER,
          variables: { leagueId, orgId, view },
          fetchPolicy: 'network-only',
        }),
      );
      return res.data!.roster;
    } catch (e) {
      unwrap(e);
    }
  }

  /** A lineup's best five batting orders, searched on each call (never cached). */
  async rosterOrders(
    leagueId: string,
    orgId: string,
    view: 'forty' | 'best' | 'active',
    hand: 'vR' | 'vL',
  ): Promise<RosterOrder[] | null> {
    try {
      const res = await firstValueFrom(
        this.apollo.query<{ rosterOrders: RosterOrder[] | null }>({
          query: ROSTER_ORDERS,
          variables: { leagueId, orgId, view, hand },
          fetchPolicy: 'no-cache',
        }),
      );
      return res.data!.rosterOrders;
    } catch (e) {
      unwrap(e);
    }
  }

  /** The moves that add the most WAR to an org's active roster. */
  async rosterMoves(leagueId: string, orgId: string): Promise<RosterMoves | null> {
    try {
      const res = await firstValueFrom(
        this.apollo.query<{ rosterMoves: RosterMoves | null }>({
          query: ROSTER_MOVES,
          variables: { leagueId, orgId },
          fetchPolicy: 'network-only',
        }),
      );
      return res.data!.rosterMoves;
    } catch (e) {
      unwrap(e);
    }
  }

  /** Every org's best 26 (or active roster), ranked; null before the first
   *  snapshot. Never solves: `stale` until `solveLeagueRosters`. */
  async leagueRosters(leagueId: string, view: 'best' | 'active' = 'best'): Promise<LeagueRosters | null> {
    try {
      const res = await firstValueFrom(
        this.apollo.query<{ leagueRosters: LeagueRosters | null }>({
          query: LEAGUE_ROSTERS,
          variables: { leagueId, view },
          fetchPolicy: 'network-only',
        }),
      );
      return res.data!.leagueRosters;
    } catch (e) {
      unwrap(e);
    }
  }

  /** Solve every org's best 26 (or active roster) for the current snapshot
   *  (~50s a view; progress under "rosters"). */
  async solveLeagueRosters(leagueId: string, view: 'best' | 'active' = 'best'): Promise<LeagueRosters | null> {
    try {
      const res = await firstValueFrom(
        this.apollo.mutate<{ solveLeagueRosters: LeagueRosters | null }>({
          mutation: SOLVE_LEAGUE_ROSTERS,
          variables: { leagueId, view },
        }),
      );
      return res.data!.solveLeagueRosters;
    } catch (e) {
      unwrap(e);
    }
  }

  /** The last season sim; null before the first snapshot. Never runs:
   *  `stale` until `simulateSeason`. */
  async leagueSeason(leagueId: string): Promise<LeagueSeason | null> {
    try {
      const res = await firstValueFrom(
        this.apollo.query<{ leagueSeason: LeagueSeason | null }>({
          query: LEAGUE_SEASON,
          variables: { leagueId },
          fetchPolicy: 'network-only',
        }),
      );
      return res.data!.leagueSeason;
    } catch (e) {
      unwrap(e);
    }
  }

  /** Simulate the rest of the season (progress under "season"). */
  async simulateSeason(leagueId: string): Promise<LeagueSeason | null> {
    try {
      const res = await firstValueFrom(
        this.apollo.mutate<{ simulateSeason: LeagueSeason | null }>({
          mutation: SIMULATE_SEASON,
          variables: { leagueId },
        }),
      );
      return res.data!.simulateSeason;
    } catch (e) {
      unwrap(e);
    }
  }

  /** Farm systems ranked against each other by the potential model, best first.
   *  Backs the System Rankings page. */
  async leagueOrgRankings(leagueId: string): Promise<OrgProspectSummary[]> {
    try {
      const res = await firstValueFrom(
        this.apollo.query<{ leagueOrgRankings: OrgProspectSummary[] }>({
          query: LEAGUE_ORG_RANKINGS,
          variables: { leagueId },
          fetchPolicy: 'network-only',
        }),
      );
      return res.data!.leagueOrgRankings;
    } catch (e) {
      unwrap(e);
    }
  }

  /** The farm systems over time. Never scores: `pending` until
   *  `scoreFarmHistory`. */
  async leagueFarmHistory(leagueId: string): Promise<FarmHistory> {
    try {
      const res = await firstValueFrom(
        this.apollo.query<{ leagueFarmHistory: FarmHistory }>({
          query: LEAGUE_FARM_HISTORY,
          variables: { leagueId },
          fetchPolicy: 'network-only',
        }),
      );
      return res.data!.leagueFarmHistory;
    } catch (e) {
      unwrap(e);
    }
  }

  /** Score the next pending snapshot (progress under "farm-history"). */
  async scoreFarmHistory(leagueId: string): Promise<FarmHistory> {
    try {
      const res = await firstValueFrom(
        this.apollo.mutate<{ scoreFarmHistory: FarmHistory }>({
          mutation: SCORE_FARM_HISTORY,
          variables: { leagueId },
        }),
      );
      return res.data!.scoreFarmHistory;
    } catch (e) {
      unwrap(e);
    }
  }

  /** One infinite-scroll batch for the league view. */
  async leagueSnapshotPlayersPage(
    leagueId: string,
    method: string,
    groupBy: LeagueGroupBy,
    groupId: string | null,
    q: RankedQuery,
    page: number,
    pageSize: number = RANKED_PAGE_SIZE,
  ): Promise<RankedPlayerPage> {
    try {
      const res = await firstValueFrom(
        this.apollo.query<{ leagueSnapshotPlayers: RankedPlayerPage }>({
          query: LEAGUE_SNAPSHOT_PLAYERS,
          variables: leagueQueryVars(leagueId, method, groupBy, groupId, q, page, pageSize),
          fetchPolicy: 'network-only',
        }),
      );
      return res.data!.leagueSnapshotPlayers;
    } catch (e) {
      unwrap(e);
    }
  }

  /** One player's row of the league ranking, or null if he isn't ranked. */
  async leagueSnapshotPlayer(leagueId: string, method: string, id: string): Promise<RankedPlayer | null> {
    try {
      const res = await firstValueFrom(
        this.apollo.query<{ leagueSnapshotPlayer: RankedPlayer | null }>({
          query: LEAGUE_SNAPSHOT_PLAYER,
          variables: { leagueId, method, id },
          fetchPolicy: 'network-only',
        }),
      );
      return res.data!.leagueSnapshotPlayer;
    } catch (e) {
      unwrap(e);
    }
  }

  /** Ids of the players on the league's trade block. */
  async leagueTradeBlock(leagueId: string): Promise<string[]> {
    try {
      const res = await firstValueFrom(
        this.apollo.query<{ leagueTradeBlock: string[] }>({
          query: LEAGUE_TRADE_BLOCK,
          variables: { leagueId },
          fetchPolicy: 'network-only',
        }),
      );
      return res.data!.leagueTradeBlock;
    } catch (e) {
      unwrap(e);
    }
  }

  /** Kick off a background snapshot refresh. Returns immediately with
   *  `state: 'running'`; poll `leagueRefreshStatus` for progress. */
  async refreshLeagueSnapshot(leagueId: string): Promise<LeagueRefreshStatus> {
    try {
      const res = await firstValueFrom(
        this.apollo.mutate<{ refreshLeagueSnapshot: LeagueRefreshStatus }>({
          mutation: REFRESH_LEAGUE_SNAPSHOT,
          variables: { leagueId },
        }),
      );
      return res.data!.refreshLeagueSnapshot;
    } catch (e) {
      unwrap(e);
    }
  }

  /** Current status of the in-flight (or last) background refresh for a league.
   *  Used to re-attach the progress indicator after navigating back to the page. */
  async leagueRefreshStatus(leagueId: string): Promise<LeagueRefreshStatus> {
    try {
      const res = await firstValueFrom(
        this.apollo.query<{ leagueRefreshStatus: LeagueRefreshStatus }>({
          query: LEAGUE_REFRESH_STATUS,
          variables: { leagueId },
          fetchPolicy: 'network-only',
        }),
      );
      return res.data!.leagueRefreshStatus;
    } catch (e) {
      unwrap(e);
    }
  }

  /** While a page load re-scores the league's `method` ranking, its running
   *  line ("Scoring Prospects — 3,000 of 10,892 players"); null otherwise. */
  async leagueScoringProgress(leagueId: string, method: string): Promise<string | null> {
    try {
      const res = await firstValueFrom(
        this.apollo.query<{ leagueScoringProgress: string | null }>({
          query: LEAGUE_SCORING_PROGRESS,
          variables: { leagueId, method },
          fetchPolicy: 'network-only',
        }),
      );
      return res.data!.leagueScoringProgress;
    } catch (e) {
      unwrap(e);
    }
  }

  /** On league-page load: is the stored snapshot still current? Only hits
   *  StatsPlus (for the in-game date) when the snapshot is over a day old. */
  async checkLeagueSnapshotFreshness(leagueId: string): Promise<LeagueFreshness> {
    try {
      const res = await firstValueFrom(
        this.apollo.mutate<{ checkLeagueSnapshotFreshness: LeagueFreshness }>({
          mutation: CHECK_LEAGUE_SNAPSHOT_FRESHNESS,
          variables: { leagueId },
        }),
      );
      return res.data!.checkLeagueSnapshotFreshness;
    } catch (e) {
      unwrap(e);
    }
  }

  async leagues(): Promise<League[]> {
    try {
      const res = await firstValueFrom(
        this.apollo.query<{ leagues: League[] }>({
          query: LEAGUES,
          fetchPolicy: 'network-only',
        }),
      );
      return res.data!.leagues;
    } catch (e) {
      unwrap(e);
    }
  }

  async createLeague(input: {
    name: string;
    leagueUrl?: string | null;
    defaultLid?: number | null;
    classNames?: string[];
    sessionid?: string;
    csrftoken?: string;
    gameLeagueIds?: number[];
    apiToken?: string;
  }): Promise<League> {
    try {
      const res = await firstValueFrom(
        this.apollo.mutate<{ createLeague: League }>({
          mutation: CREATE_LEAGUE,
          variables: input,
        }),
      );
      return res.data!.createLeague;
    } catch (e) {
      unwrap(e);
    }
  }

  async updateLeague(input: {
    id: string;
    name?: string;
    leagueUrl?: string | null;
    defaultLid?: number | null;
    classNames?: string[];
    sessionid?: string;
    csrftoken?: string;
    gameLeagueIds?: number[];
    apiToken?: string;
    /** '' clears it; omitted leaves it */
    myOrgId?: string;
    playoffFormat?: PlayoffFormat;
    /** back to the built-in playoff format */
    resetPlayoffFormat?: boolean;
  }): Promise<League> {
    try {
      const res = await firstValueFrom(
        this.apollo.mutate<{ updateLeague: League }>({
          mutation: UPDATE_LEAGUE,
          variables: input,
        }),
      );
      return res.data!.updateLeague;
    } catch (e) {
      unwrap(e);
    }
  }

  /** In-game leagues found in a league's stored snapshot — the option set for
   *  its `gameLeagueIds` scope. Empty until the league has a snapshot. */
  async leagueGameLeagues(leagueId: string): Promise<GameLeagueOption[]> {
    try {
      const res = await firstValueFrom(
        this.apollo.query<{ leagueGameLeagues: GameLeagueOption[] }>({
          query: LEAGUE_GAME_LEAGUES,
          variables: { leagueId },
          fetchPolicy: 'network-only',
        }),
      );
      return res.data!.leagueGameLeagues;
    } catch (e) {
      unwrap(e);
    }
  }

  async deleteLeague(id: string): Promise<void> {
    try {
      await firstValueFrom(
        this.apollo.mutate({ mutation: DELETE_LEAGUE, variables: { id } }),
      );
    } catch (e) {
      unwrap(e);
    }
  }

  async setClassLeague(name: string, leagueId: string | null): Promise<DraftClass> {
    try {
      const res = await firstValueFrom(
        this.apollo.mutate<{ setClassLeague: DraftClass }>({
          mutation: SET_CLASS_LEAGUE,
          variables: { name, leagueId },
        }),
      );
      return res.data!.setClassLeague;
    } catch (e) {
      unwrap(e);
    }
  }

  // --- custom trade lists ------------------------------------------------
  async tradeLists(leagueId: string): Promise<TradeList[]> {
    try {
      const res = await firstValueFrom(
        this.apollo.query<{ tradeLists: TradeList[] }>({
          query: TRADE_LISTS,
          variables: { leagueId },
          fetchPolicy: 'network-only',
        }),
      );
      return res.data!.tradeLists;
    } catch (e) {
      unwrap(e);
    }
  }

  /** A list's entries resolved against the current snapshot for live scores /
   *  ratings, plus each entry's `note` / `priority` / `stale`. */
  async tradeListPlayers(leagueId: string, listId: string): Promise<RankedPlayerPage> {
    try {
      const res = await firstValueFrom(
        this.apollo.query<{ tradeListPlayers: RankedPlayerPage }>({
          query: TRADE_LIST_PLAYERS,
          variables: { leagueId, listId },
          fetchPolicy: 'network-only',
        }),
      );
      return res.data!.tradeListPlayers;
    } catch (e) {
      unwrap(e);
    }
  }

  async createTradeList(leagueId: string, name: string): Promise<TradeList> {
    try {
      const res = await firstValueFrom(
        this.apollo.mutate<{ createTradeList: TradeList }>({
          mutation: CREATE_TRADE_LIST,
          variables: { leagueId, name },
        }),
      );
      return res.data!.createTradeList;
    } catch (e) {
      unwrap(e);
    }
  }

  async renameTradeList(leagueId: string, listId: string, name: string): Promise<TradeList> {
    try {
      const res = await firstValueFrom(
        this.apollo.mutate<{ renameTradeList: TradeList }>({
          mutation: RENAME_TRADE_LIST,
          variables: { leagueId, listId, name },
        }),
      );
      return res.data!.renameTradeList;
    } catch (e) {
      unwrap(e);
    }
  }

  async deleteTradeList(leagueId: string, listId: string): Promise<void> {
    try {
      await firstValueFrom(
        this.apollo.mutate({
          mutation: DELETE_TRADE_LIST,
          variables: { leagueId, listId },
        }),
      );
    } catch (e) {
      unwrap(e);
    }
  }

  async addToTradeList(
    leagueId: string,
    listId: string,
    playerId: string,
    priority?: TradePriority | null,
    note?: string | null,
  ): Promise<TradeList> {
    try {
      const res = await firstValueFrom(
        this.apollo.mutate<{ addToTradeList: TradeList }>({
          mutation: ADD_TO_TRADE_LIST,
          variables: { leagueId, listId, playerId, priority: priority ?? null, note: note ?? null },
        }),
      );
      return res.data!.addToTradeList;
    } catch (e) {
      unwrap(e);
    }
  }

  async removeFromTradeList(
    leagueId: string,
    listId: string,
    playerId: string,
  ): Promise<TradeList> {
    try {
      const res = await firstValueFrom(
        this.apollo.mutate<{ removeFromTradeList: TradeList }>({
          mutation: REMOVE_FROM_TRADE_LIST,
          variables: { leagueId, listId, playerId },
        }),
      );
      return res.data!.removeFromTradeList;
    } catch (e) {
      unwrap(e);
    }
  }

  async setTradeListEntry(
    leagueId: string,
    listId: string,
    playerId: string,
    patch: { priority?: TradePriority | null; note?: string | null },
  ): Promise<TradeList> {
    try {
      const res = await firstValueFrom(
        this.apollo.mutate<{ setTradeListEntry: TradeList }>({
          mutation: SET_TRADE_LIST_ENTRY,
          variables: {
            leagueId,
            listId,
            playerId,
            priority: patch.priority ?? null,
            note: patch.note ?? null,
          },
        }),
      );
      return res.data!.setTradeListEntry;
    } catch (e) {
      unwrap(e);
    }
  }

  async downloadUploadCsv(name: string): Promise<void> {
    const blob = await firstValueFrom(
      this.http.get(`/download/${encodeURIComponent(name)}/upload.csv`, {
        responseType: 'blob',
        headers: { [ENGINE_HEADER]: this.engine.engine() },
      }),
    );
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `${name}-c-plus.csv`;
    a.click();
    URL.revokeObjectURL(url);
  }
}
