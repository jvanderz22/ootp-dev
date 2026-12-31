import { gql } from '@apollo/client';

const PLAYER_FIELDS = gql`
  fragment ContractTerms on Contract {
    minor
    start
    through
    salary
    years
    total
    noTrade
    options {
      season
      kind
      buyout
    }
  }
  fragment PlayerFields on RankedPlayer {
    rank
    id
    name
    position
    bestPosition
    type
    age
    batHand
    throwHand
    org
    team
    level
    statsPlusUrl
    rule5Eligible
    serviceTime
    injuryDays
    onIl
    contract {
      ...ContractTerms
      extension {
        ...ContractTerms
      }
    }
    modelScore
    inGameOverall
    inGamePotential
    demand
    drafted
    draftedTeam
    draftedPick
    draftedRound
    draftedRoundPick
    positionPlayerScore
    pitcherScore
    battingScoreComponent
    fieldingScoreComponent
    starterComponent
    relieverComponent
    runningScoreComponent
    rawOverallScore
    preDemandScore
    preDemandRank
    modelRank
    wrcPlus
    era
    wrcVl
    wrcVr
    positionValues {
      position
      value
    }
    role
    war
    surplusWar
    ceilingWar
    fullTimeWar
    fullTimeRole
    warLow
    warHigh
    pRegular
    pOutgrows
    score
    valueScore
    ceilingScore
    battingWar
    fieldingWar
    runningWar
    starterWar
    relieverWar
    spEra
    rpEra
    spEraVl
    spEraVr
    rpEraVl
    rpEraVr
    ip
    legacyScore
    legacyRank
    v2Score
    v2Rank
    scoreDiff
    rankDiff
    ratings
    source {
      className
      leagueId
      method
      engine
    }
  }
`;

const CLASS_FIELDS = gql`
  fragment ClassFields on DraftClass {
    name
    rankingMethod
    playerCount
    hasCustomOrder
    lastProcessed
    draftedCount
    leagueId
    leagueName
  }
`;

const LEAGUE_FIELDS = gql`
  fragment LeagueFields on League {
    id
    name
    leagueUrl
    defaultLid
    classNames
    updatedAt
    hasSessionid
    hasCsrftoken
    hasApiToken
    tokenExpires
    gameLeagueIds
    myOrgId
    models {
      key
      own
    }
    playoffFormat {
      perLeague
      byes
      series
      reseed
    }
    playoffFormatCustom
  }
`;

export const DRAFT_CLASSES = gql`
  ${CLASS_FIELDS}
  query DraftClasses {
    draftClasses {
      ...ClassFields
    }
  }
`;

/** Initial class load: metadata + position facet + first page of players. */
export const CLASS_DETAIL = gql`
  ${CLASS_FIELDS}
  ${PLAYER_FIELDS}
  query ClassDetail(
    $name: String!
    $filter: RankedPlayerFilter
    $sort: RankedPlayerSort
    $page: Int
    $pageSize: Int
    $compare: Boolean
  ) {
    draftClass(name: $name) {
      ...ClassFields
    }
    classPositions(name: $name)
    draftTeams(name: $name)
    rankedPlayers(
      name: $name
      filter: $filter
      sort: $sort
      page: $page
      pageSize: $pageSize
      compare: $compare
    ) {
      totalRecords
      rows {
        ...PlayerFields
      }
    }
  }
`;

/** Subsequent filter/sort/page fetches — just the player slice. */
export const RANKED_PAGE = gql`
  ${PLAYER_FIELDS}
  query RankedPage(
    $name: String!
    $filter: RankedPlayerFilter
    $sort: RankedPlayerSort
    $page: Int
    $pageSize: Int
    $compare: Boolean
  ) {
    rankedPlayers(
      name: $name
      filter: $filter
      sort: $sort
      page: $page
      pageSize: $pageSize
      compare: $compare
    ) {
      totalRecords
      rows {
        ...PlayerFields
      }
    }
  }
`;

/** Full ordered list, slim fields — backs reorder mode. */
export const REORDER_PLAYERS = gql`
  query ReorderPlayers($name: String!) {
    rankedPlayers(name: $name, allRows: true) {
      rows {
        id
        name
        position
        age
        modelScore
        drafted
      }
    }
  }
`;

export const LEAGUES = gql`
  ${LEAGUE_FIELDS}
  query Leagues {
    leagues {
      ...LeagueFields
    }
  }
`;

const LEAGUE_SNAPSHOT_FIELDS = gql`
  fragment LeagueSnapshotFields on LeagueSnapshot {
    leagueId
    fetchedAt
    playerCount
    rankedMethods
  }
`;

const LEAGUE_TEAM_FIELDS = gql`
  fragment LeagueTeamFields on LeagueTeam {
    id
    name
    parentTeamId
    level
  }
`;

export const LEAGUE_SNAPSHOT = gql`
  ${LEAGUE_SNAPSHOT_FIELDS}
  query LeagueSnapshot($leagueId: ID!) {
    leagueSnapshot(leagueId: $leagueId) {
      ...LeagueSnapshotFields
    }
  }
`;

/** Initial league-view load: snapshot meta + org/team facets + first page. */
export const LEAGUE_VIEW_DETAIL = gql`
  ${LEAGUE_SNAPSHOT_FIELDS}
  ${LEAGUE_TEAM_FIELDS}
  ${PLAYER_FIELDS}
  query LeagueViewDetail(
    $leagueId: ID!
    $method: String!
    $groupBy: LeagueGroupBy!
    $groupId: ID
    $filter: RankedPlayerFilter
    $sort: RankedPlayerSort
    $page: Int
    $pageSize: Int
    $compare: Boolean
  ) {
    leagueSnapshot(leagueId: $leagueId) {
      ...LeagueSnapshotFields
    }
    leagueOrgs(leagueId: $leagueId) {
      ...LeagueTeamFields
    }
    leagueTeams(leagueId: $leagueId) {
      ...LeagueTeamFields
    }
    leagueLevels(leagueId: $leagueId)
    leagueSnapshotPlayers(
      leagueId: $leagueId
      method: $method
      groupBy: $groupBy
      groupId: $groupId
      filter: $filter
      sort: $sort
      page: $page
      pageSize: $pageSize
      compare: $compare
    ) {
      totalRecords
      rows {
        ...PlayerFields
      }
    }
  }
`;

/** Subsequent filter/sort/page fetches for the league view — just the slice. */
export const LEAGUE_SNAPSHOT_PLAYERS = gql`
  ${PLAYER_FIELDS}
  query LeagueSnapshotPlayers(
    $leagueId: ID!
    $method: String!
    $groupBy: LeagueGroupBy!
    $groupId: ID
    $filter: RankedPlayerFilter
    $sort: RankedPlayerSort
    $page: Int
    $pageSize: Int
    $compare: Boolean
  ) {
    leagueSnapshotPlayers(
      leagueId: $leagueId
      method: $method
      groupBy: $groupBy
      groupId: $groupId
      filter: $filter
      sort: $sort
      page: $page
      pageSize: $pageSize
      compare: $compare
    ) {
      totalRecords
      rows {
        ...PlayerFields
      }
    }
  }
`;

export const LEAGUE_TRADE_BLOCK = gql`
  query LeagueTradeBlock($leagueId: ID!) {
    leagueTradeBlock(leagueId: $leagueId)
  }
`;

export const LEAGUE_SNAPSHOT_PLAYER = gql`
  ${PLAYER_FIELDS}
  query LeagueSnapshotPlayer($leagueId: ID!, $method: String!, $id: ID!) {
    leagueSnapshotPlayer(leagueId: $leagueId, method: $method, id: $id) {
      ...PlayerFields
    }
  }
`;

const FARM_HISTORY_FIELDS = gql`
  fragment FarmHistoryFields on FarmHistory {
    pending
    snapshots {
      date
      current
      systems {
        orgId
        orgName
        orgShort
        score
        top100
        prospects { id name position age war }
      }
    }
  }
`;

export const LEAGUE_FARM_HISTORY = gql`
  ${FARM_HISTORY_FIELDS}
  query LeagueFarmHistory($leagueId: ID!) {
    leagueFarmHistory(leagueId: $leagueId) { ...FarmHistoryFields }
  }
`;

export const SCORE_FARM_HISTORY = gql`
  ${FARM_HISTORY_FIELDS}
  mutation ScoreFarmHistory($leagueId: ID!) {
    scoreFarmHistory(leagueId: $leagueId) { ...FarmHistoryFields }
  }
`;

export const LEAGUE_ORG_RANKINGS = gql`
  ${PLAYER_FIELDS}
  query LeagueOrgRankings($leagueId: ID!) {
    leagueOrgRankings(leagueId: $leagueId) {
      orgId
      orgName
      orgScore
      prospectCount
      top10
      top50
      top100
      top250
      top500
      topProspects {
        ...PlayerFields
      }
    }
  }
`;

const LEAGUE_REFRESH_STATUS_FIELDS = gql`
  ${LEAGUE_SNAPSHOT_FIELDS}
  fragment LeagueRefreshStatusFields on LeagueRefreshStatus {
    leagueId
    state
    startedAt
    finishedAt
    error
    progress
    snapshot {
      ...LeagueSnapshotFields
    }
  }
`;

export const REFRESH_LEAGUE_SNAPSHOT = gql`
  ${LEAGUE_REFRESH_STATUS_FIELDS}
  mutation RefreshLeagueSnapshot($leagueId: ID!) {
    refreshLeagueSnapshot(leagueId: $leagueId) {
      ...LeagueRefreshStatusFields
    }
  }
`;

export const LEAGUE_REFRESH_STATUS = gql`
  ${LEAGUE_REFRESH_STATUS_FIELDS}
  query LeagueRefreshStatus($leagueId: ID!) {
    leagueRefreshStatus(leagueId: $leagueId) {
      ...LeagueRefreshStatusFields
    }
  }
`;

export const LEAGUE_SCORING_PROGRESS = gql`
  query LeagueScoringProgress($leagueId: ID!, $method: String!) {
    leagueScoringProgress(leagueId: $leagueId, method: $method)
  }
`;

export const CHECK_LEAGUE_SNAPSHOT_FRESHNESS = gql`
  ${LEAGUE_SNAPSHOT_FIELDS}
  mutation CheckLeagueSnapshotFreshness($leagueId: ID!) {
    checkLeagueSnapshotFreshness(leagueId: $leagueId) {
      snapshot {
        ...LeagueSnapshotFields
      }
      stale
      checked
      leagueDate
    }
  }
`;

export const CREATE_LEAGUE = gql`
  ${LEAGUE_FIELDS}
  mutation CreateLeague(
    $name: String!
    $leagueUrl: String
    $defaultLid: Int
    $classNames: [String!]
    $sessionid: String
    $csrftoken: String
    $gameLeagueIds: [Int!]
    $apiToken: String
  ) {
    createLeague(
      name: $name
      leagueUrl: $leagueUrl
      defaultLid: $defaultLid
      classNames: $classNames
      sessionid: $sessionid
      csrftoken: $csrftoken
      gameLeagueIds: $gameLeagueIds
      apiToken: $apiToken
    ) {
      ...LeagueFields
    }
  }
`;

export const UPDATE_LEAGUE = gql`
  ${LEAGUE_FIELDS}
  mutation UpdateLeague(
    $id: ID!
    $name: String
    $leagueUrl: String
    $defaultLid: Int
    $classNames: [String!]
    $sessionid: String
    $csrftoken: String
    $gameLeagueIds: [Int!]
    $myOrgId: ID
    $apiToken: String
    $playoffFormat: PlayoffFormatInput
    $resetPlayoffFormat: Boolean
  ) {
    updateLeague(
      id: $id
      name: $name
      leagueUrl: $leagueUrl
      defaultLid: $defaultLid
      classNames: $classNames
      sessionid: $sessionid
      csrftoken: $csrftoken
      gameLeagueIds: $gameLeagueIds
      myOrgId: $myOrgId
      apiToken: $apiToken
      playoffFormat: $playoffFormat
      resetPlayoffFormat: $resetPlayoffFormat
    ) {
      ...LeagueFields
    }
  }
`;

export const LEAGUE_GAME_LEAGUES = gql`
  query LeagueGameLeagues($leagueId: ID!) {
    leagueGameLeagues(leagueId: $leagueId) {
      id
      orgCount
      playerCount
      sampleOrgs
    }
  }
`;

export const DELETE_LEAGUE = gql`
  mutation DeleteLeague($id: ID!) {
    deleteLeague(id: $id)
  }
`;

export const SET_CLASS_LEAGUE = gql`
  ${CLASS_FIELDS}
  mutation SetClassLeague($name: String!, $leagueId: String) {
    setClassLeague(name: $name, leagueId: $leagueId) {
      ...ClassFields
    }
  }
`;

export const UPLOAD_DRAFT_CLASS = gql`
  ${CLASS_FIELDS}
  mutation UploadDraftClass($name: String!, $rankingMethod: String!, $file: Upload!) {
    uploadDraftClass(name: $name, rankingMethod: $rankingMethod, file: $file) {
      ...ClassFields
    }
  }
`;

export const SET_RANKING_METHOD = gql`
  ${CLASS_FIELDS}
  mutation SetRankingMethod($name: String!, $rankingMethod: String!) {
    setRankingMethod(name: $name, rankingMethod: $rankingMethod) {
      ...ClassFields
    }
  }
`;

export const REPROCESS_DRAFT_CLASS = gql`
  ${CLASS_FIELDS}
  mutation ReprocessDraftClass($name: String!) {
    reprocessDraftClass(name: $name) {
      ...ClassFields
    }
  }
`;

export const DELETE_DRAFT_CLASS = gql`
  mutation DeleteDraftClass($name: String!) {
    deleteDraftClass(name: $name)
  }
`;

export const SAVE_CUSTOM_ORDER = gql`
  ${CLASS_FIELDS}
  mutation SaveCustomOrder($name: String!, $order: [ID!]!) {
    saveCustomOrder(name: $name, order: $order) {
      ...ClassFields
    }
  }
`;

export const SET_PLAYER_RANK = gql`
  ${CLASS_FIELDS}
  mutation SetPlayerRank($name: String!, $id: ID!, $rank: Int!) {
    setPlayerRank(name: $name, id: $id, rank: $rank) {
      ...ClassFields
    }
  }
`;

export const CLEAR_CUSTOM_ORDER = gql`
  ${CLASS_FIELDS}
  mutation ClearCustomOrder($name: String!) {
    clearCustomOrder(name: $name) {
      ...ClassFields
    }
  }
`;

export const REFRESH_DRAFTED = gql`
  mutation RefreshDrafted($name: String!) {
    refreshDraftedFromStatsPlus(name: $name) {
      draftedCount
      matchedById
      matchedByName
      unmatched
    }
  }
`;


export const PLAYER_BREAKDOWN = gql`
  query PlayerBreakdown($source: RankingSourceInput!, $playerId: ID!) {
    playerBreakdown(source: $source, playerId: $playerId) {
      playerType
      engine
      unit
      role
      roleWar {
        name
        value
      }
      roleEra {
        name
        value
      }
      splits {
        name
        value
      }
      splitStat
      splitsExpected
      ledger {
        stage
        label
        delta
        side
        counted
        stat
        note
      }
      batting {
        battingModel
        runningModel
        positionModel
        bestPositionScore
        utilityBonus
        positions {
          position
          runs
          value
          floor
          covers
        }
        modifiers {
          modifiers {
            name
            value
          }
          total
        }
      }
      pitching {
        starter {
          model
          baseModifier
          pitchMix
          hrRisk
          score
        }
        reliever {
          model
          baseModifier
          pitchMix
          hrRisk
          score
        }
        modifiers {
          modifiers {
            name
            value
          }
          total
        }
      }
      rankAdjust {
        preRank
        preScore
        modifiers {
          name
          value
        }
      }
      legacy {
        name
        value
      }
    }
  }
`;

const SPLIT_SCORES_FIELDS = gql`
  fragment SplitScoresFields on SplitScores {
    wrcPlus
    contact
    gap
    power
    eye
    avoidK
    babip
    stuff
    movement
    control
    hra
    pbabip
  }
`;

export const PLAYER_SPLITS = gql`
  ${SPLIT_SCORES_FIELDS}
  query PlayerSplits($source: RankingSourceInput!, $playerId: ID!) {
    playerSplits(source: $source, playerId: $playerId) {
      combined {
        ...SplitScoresFields
      }
      vsL {
        ...SplitScoresFields
      }
      vsR {
        ...SplitScoresFields
      }
    }
  }
`;

// --- custom trade lists ----------------------------------------------------
const TRADE_LIST_FIELDS = gql`
  fragment TradeListFields on TradeList {
    id
    name
    entryCount
    entryIds
    createdAt
  }
`;

export const TRADE_LISTS = gql`
  ${TRADE_LIST_FIELDS}
  query TradeLists($leagueId: ID!) {
    tradeLists(leagueId: $leagueId) {
      ...TradeListFields
    }
  }
`;

export const TRADE_LIST_PLAYERS = gql`
  ${PLAYER_FIELDS}
  query TradeListPlayers($leagueId: ID!, $listId: ID!) {
    tradeListPlayers(leagueId: $leagueId, listId: $listId) {
      totalRecords
      rows {
        ...PlayerFields
        note
        priority
        stale
      }
    }
  }
`;

export const CREATE_TRADE_LIST = gql`
  ${TRADE_LIST_FIELDS}
  mutation CreateTradeList($leagueId: ID!, $name: String!) {
    createTradeList(leagueId: $leagueId, name: $name) {
      ...TradeListFields
    }
  }
`;

export const RENAME_TRADE_LIST = gql`
  ${TRADE_LIST_FIELDS}
  mutation RenameTradeList($leagueId: ID!, $listId: ID!, $name: String!) {
    renameTradeList(leagueId: $leagueId, listId: $listId, name: $name) {
      ...TradeListFields
    }
  }
`;

export const DELETE_TRADE_LIST = gql`
  mutation DeleteTradeList($leagueId: ID!, $listId: ID!) {
    deleteTradeList(leagueId: $leagueId, listId: $listId)
  }
`;

export const ADD_TO_TRADE_LIST = gql`
  ${TRADE_LIST_FIELDS}
  mutation AddToTradeList(
    $leagueId: ID!
    $listId: ID!
    $playerId: ID!
    $priority: String
    $note: String
  ) {
    addToTradeList(
      leagueId: $leagueId
      listId: $listId
      playerId: $playerId
      priority: $priority
      note: $note
    ) {
      ...TradeListFields
    }
  }
`;

export const REMOVE_FROM_TRADE_LIST = gql`
  ${TRADE_LIST_FIELDS}
  mutation RemoveFromTradeList($leagueId: ID!, $listId: ID!, $playerId: ID!) {
    removeFromTradeList(leagueId: $leagueId, listId: $listId, playerId: $playerId) {
      ...TradeListFields
    }
  }
`;

export const SET_TRADE_LIST_ENTRY = gql`
  ${TRADE_LIST_FIELDS}
  mutation SetTradeListEntry(
    $leagueId: ID!
    $listId: ID!
    $playerId: ID!
    $priority: String
    $note: String
  ) {
    setTradeListEntry(
      leagueId: $leagueId
      listId: $listId
      playerId: $playerId
      priority: $priority
      note: $note
    ) {
      ...TradeListFields
    }
  }
`;

export const LEAGUE_ORGS = gql`
  ${LEAGUE_TEAM_FIELDS}
  query LeagueOrgs($leagueId: ID!) {
    leagueOrgs(leagueId: $leagueId) {
      ...LeagueTeamFields
    }
  }
`;

const ROSTER_PLAYER_FIELDS = gql`
  fragment RosterPlayerFields on RosterPlayer {
    id
    name
    level
    age
    bats
    throws
    position
    statsPlusUrl
    injuryDays
    onFortyMan
    role
  }
`;

export const ROSTER = gql`
  ${ROSTER_PLAYER_FIELDS}
  query Roster($leagueId: ID!, $orgId: ID!, $view: String) {
    roster(leagueId: $leagueId, orgId: $orgId, view: $view) {
      orgId
      orgName
      view
      carried
      offseason
      injured { days il player { ...RosterPlayerFields } }
      ranks { war hitter starter reliever }
      war
      hitterWar
      pitcherWar
      notes
      hitters
      pitchers
      lineups {
        hand
        runs
        gain
        exposure
        spots {
          order
          position
          wrc
          obp
          war
          player { ...RosterPlayerFields }
        }
      }
      bench {
        role
        utility
        covers
        backups { position days }
        wrcVr
        wrcVl
        days
        pinchWar
        player { ...RosterPlayerFields }
      }
      rotation {
        role
        war
        stamina
        era
        eraVl
        eraVr
        player { ...RosterPlayerFields }
      }
      bullpen {
        role
        spot
        war
        leverage
        lhbShare
        era
        eraVl
        eraVr
        player { ...RosterPlayerFields }
      }
      nextUp {
        hitters {
          position
          bench { war player { ...RosterPlayerFields } }
          callUp { war player { ...RosterPlayerFields } }
        }
        rotation {
          order
          promoted
          penRole
          war
          net
          era
          eraVl
          eraVr
          player { ...RosterPlayerFields }
          backfill { ...RosterPlayerFields }
        }
        bullpen { war era eraVl eraVr player { ...RosterPlayerFields } }
      }
    }
  }
`;

const LEAGUE_ROSTERS_FIELDS = gql`
  fragment LeagueRostersFields on LeagueRosters {
    fetchedAt
    stale
    teams {
      orgId
      orgName
      orgShort
      war
      hitterWar
      starterWar
      relieverWar
      holes
      ranks { war hitter starter reliever }
      vsBest { war hitter starter reliever }
      positions {
        position
        war
        rank
        players { share war hand player { id name level } }
      }
    }
  }
`;

export const LEAGUE_ROSTERS = gql`
  ${LEAGUE_ROSTERS_FIELDS}
  query LeagueRosters($leagueId: ID!, $view: String) {
    leagueRosters(leagueId: $leagueId, view: $view) { ...LeagueRostersFields }
  }
`;

export const SOLVE_LEAGUE_ROSTERS = gql`
  ${LEAGUE_ROSTERS_FIELDS}
  mutation SolveLeagueRosters($leagueId: ID!, $view: String) {
    solveLeagueRosters(leagueId: $leagueId, view: $view) { ...LeagueRostersFields }
  }
`;

export const ROSTER_ORDERS = gql`
  query RosterOrders($leagueId: ID!, $orgId: ID!, $view: String, $hand: String!) {
    rosterOrders(leagueId: $leagueId, orgId: $orgId, view: $view, hand: $hand) {
      runs
      delta
      shown
      spots { order position player { id name } }
    }
  }
`;

export const ROSTER_MOVES = gql`
  ${ROSTER_PLAYER_FIELDS}
  query RosterMoves($leagueId: ID!, $orgId: ID!) {
    rosterMoves(leagueId: $leagueId, orgId: $orgId) {
      orgId
      orgName
      war
      bestWar
      offseason
      moves {
        side
        war
        total
        needsFortyMan
        player { ...RosterPlayerFields }
        out { ...RosterPlayerFields }
      }
    }
  }
`;

const LEAGUE_SEASON_FIELDS = gql`
  fragment LeagueSeasonFields on LeagueSeason {
    fetchedAt
    leagueDate
    season
    played
    schedule
    sims
    format {
      perLeague
      byes
      series
      reseed
    }
    teams {
      orgId
      orgName
      orgShort
      league
      division
      w
      l
      wins
      losses
      low
      high
      rs
      ra
      winDivision
      playoffs
      bye
      pennant
      title
      war
      hitterWar
      pitcherWar
    }
    stale
  }
`;

export const LEAGUE_SEASON = gql`
  ${LEAGUE_SEASON_FIELDS}
  query LeagueSeason($leagueId: ID!) {
    leagueSeason(leagueId: $leagueId) { ...LeagueSeasonFields }
  }
`;

export const SIMULATE_SEASON = gql`
  ${LEAGUE_SEASON_FIELDS}
  mutation SimulateSeason($leagueId: ID!) {
    simulateSeason(leagueId: $leagueId) { ...LeagueSeasonFields }
  }
`;
