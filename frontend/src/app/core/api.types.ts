export interface DraftClass {
  name: string;
  rankingMethod: string;
  playerCount: number;
  hasCustomOrder: boolean;
  lastProcessed: string | null;
  draftedCount: number;
  leagueId: string | null;
  leagueName: string | null;
}

export interface LeagueModel {
  key: 'hitting' | 'pitching' | 'running' | 'fielding' | 'value' | 'draft' | 'prospect' | 'replacement';
  own: boolean;
}

export interface League {
  id: string;
  name: string;
  leagueUrl: string | null;
  defaultLid: number | null;
  classNames: string[];
  /** ISO timestamp of the last snapshot pull; null if never refreshed. */
  updatedAt: string | null;
  /** Whether the league has a stored StatsPlus cookie. Values are never returned. */
  hasSessionid: boolean;
  hasCsrftoken: boolean;
  /** Whether the league has a stored StatsPlus API token (never returned). */
  hasApiToken: boolean;
  /** When StatsPlus last said the token expires (ISO); null if unknown. */
  tokenExpires: string | null;
  /** OOTP in-game league id(s) this league is scoped to. When non-empty, the
   *  by-org picker and farm-system rankings only show orgs in these leagues.
   *  Empty = every org in the snapshot. */
  gameLeagueIds: number[];
  /** The user's own org here (the Org tab's default); null when unset. */
  myOrgId: string | null;
  /** Each fitted model the league scores on; `own` when it's the league's
   *  own fit, else the default league's. */
  models: LeagueModel[];
  /** The playoffs the season sim plays: the league's own setting when
   *  `playoffFormatCustom`, else the built-in one. */
  playoffFormat: PlayoffFormat;
  playoffFormatCustom: boolean;
}

/** Clubs in from each of the two leagues, the top seeds that skip round 1,
 *  each round's series length (the final last), and whether the bracket
 *  reseeds after round 1. */
export interface PlayoffFormat {
  perLeague: number;
  byes: number;
  series: number[];
  reseed: boolean;
}

/** One OOTP in-game league found in a stored snapshot — an option for a
 *  league's `gameLeagueIds`. `sampleOrgs` helps a user recognise which id is
 *  which without opening OOTP. */
export interface GameLeagueOption {
  id: number;
  orgCount: number;
  playerCount: number;
  sampleOrgs: string[];
}

export type LeagueRefreshState = 'idle' | 'running' | 'done' | 'error';

/** Progress of a background league-snapshot refresh. Survives navigation: the
 *  job runs server-side, the page polls `leagueRefreshStatus` to re-attach. */
export interface LeagueRefreshStatus {
  leagueId: string;
  state: LeagueRefreshState;
  startedAt: string | null;
  finishedAt: string | null;
  error: string | null;
  /** what the refresh is doing right now; set only while `state` is `running` */
  progress: string | null;
  snapshot: LeagueSnapshot | null;
}

export interface LeagueSnapshot {
  leagueId: string;
  fetchedAt: string | null;
  playerCount: number;
  /** ranking methods already scored to disk for this snapshot */
  rankedMethods: string[];
}

/** The farm systems at two snapshots a season and now, oldest first, all
 *  scored by today's model. `pending` snapshots aren't scored yet. */
export interface FarmHistory {
  snapshots: FarmSnapshot[];
  pending: number;
}

export interface FarmSnapshot {
  /** the in-game date it was taken */
  date: string;
  current: boolean;
  /** best first */
  systems: FarmSystem[];
}

export interface FarmSystem {
  orgId: string;
  orgName: string;
  orgShort: string;
  score: number;
  top100: number;
  /** its best, at most 5 */
  prospects: {
    id: string;
    name: string;
    position: string | null;
    age: number | null;
    war: number | null;
  }[];
}

/** One org's farm system rolled up for the System Rankings page (potential
 *  model). `orgScore` sums WAR above 1 to the 1.5 power;
 *  `top10..top500` count this org's players inside that global rank. */
export interface OrgProspectSummary {
  orgId: string;
  orgName: string;
  orgScore: number;
  prospectCount: number;
  top10: number;
  top50: number;
  top100: number;
  top250: number;
  top500: number;
  /** best prospects, best-first, capped at 25 server-side */
  topProspects: RankedPlayer[];
}

export interface LeagueTeam {
  id: string;
  name: string;
  parentTeamId: string | null;
  /** playing level of this club in the snapshot (MLB, AAA, AA, A, A-, R); null
   *  for an org row or a club with no ranked players */
  level: string | null;
}

export interface LeagueFreshness {
  snapshot: LeagueSnapshot | null;
  /** the sim advanced past the snapshot's date — the page should refresh */
  stale: boolean;
  /** the league's in-game date was actually fetched this call */
  checked: boolean;
  leagueDate: string | null;
}

/** How `leagueSnapshotPlayers` narrows the pool. `LEAGUE` ignores `groupId`. */
export type LeagueGroupBy = 'LEAGUE' | 'ORG' | 'TEAM';

/** The two ranking methods the league view offers (no `draft_class`). */
export const LEAGUE_RANKING_METHODS = ['overall', 'potential'] as const;
export type LeagueRankingMethod = (typeof LEAGUE_RANKING_METHODS)[number];

export interface ContractTerms {
  /** a minor-league deal: nothing else is set */
  minor: boolean;
  start: number | null;
  through: number | null;
  salary: number | null;
  /** seasons left, option years included, and the salary over them */
  years: number | null;
  total: number | null;
  noTrade: boolean;
  options: { season: number | null; kind: 'TEAM' | 'PLAYER' | 'VESTING'; buyout: number | null }[];
}

export interface Contract extends ContractTerms {
  extension: ContractTerms | null;
}

export interface RankedPlayer {
  rank: number;
  id: string;
  name: string;
  position: string;
  /** the model's best-fit fielding position; null for pitchers */
  bestPosition: string | null;
  type: PlayerType;
  age: number | null;
  batHand: string | null;
  throwHand: string | null;
  /** live-league snapshot only: parent org name, roster team name, level */
  org: string | null;
  team: string | null;
  level: string | null;
  /** live-league snapshot only: link to the player's StatsPlus page */
  statsPlusUrl: string | null;
  /** live-league snapshot only: exposed in the upcoming Rule 5 draft */
  rule5Eligible: boolean | null;
  /** live-league snapshot only: MLB service, years.days ("4.140") */
  serviceTime: string | null;
  /** live-league snapshot only: days until he's back (0 healthy), and
   *  whether he's on the injured list */
  injuryDays: number | null;
  onIl: boolean | null;
  /** live-league snapshot only: null without one */
  contract: Contract | null;
  modelScore: number | null;
  inGameOverall: number | null;
  inGamePotential: number | null;
  demand: string | null;
  drafted: boolean;
  draftedTeam: string | null;
  draftedPick: number | null;
  draftedRound: number | null;
  draftedRoundPick: number | null;
  positionPlayerScore: number | null;
  pitcherScore: number | null;
  battingScoreComponent: number | null;
  fieldingScoreComponent: number | null;
  starterComponent: number | null;
  relieverComponent: number | null;
  runningScoreComponent: number | null;
  rawOverallScore: number | null;
  /** v2 engine only: the score and rank before the draft demand step */
  preDemandScore: number | null;
  preDemandRank: number | null;
  /** draft classes: the model's rank, by score (a custom order moves `rank`) */
  modelRank: number | null;
  /** v2 engine only: the fitted model's wRC+ (hitters) and ERA (pitchers) */
  wrcPlus: number | null;
  era: number | null;
  /** v2 hitters: wRC+ vs LHP / RHP (his splits, or the expected ones for
   *  his batting hand) */
  wrcVl: number | null;
  wrcVr: number | null;
  /** v2 hitters: fielding value at each position (runs, with the position's
   *  adjustment); empty elsewhere */
  positionValues: { position: string; value: number | null }[];
  /** v2 engine only: where he's valued (best position, or SP / RP), his value
   *  in WAR before demand, and its parts - each side's null where he isn't
   *  judged on it */
  role: string | null;
  war: number | null;
  /** v2 on current ratings: WAR above the league's own replacement for his
   *  spot, what the rank is on (war minus the spot's price); null elsewhere */
  surplusWar: number | null;
  /** v2 on the league's boards: his WAR as an everyday player if he reaches
   *  his potential ratings; null elsewhere */
  ceilingWar: number | null;
  /** v2 on current ratings: his WAR in a full-time role, before the roster
   *  sets his spot, and that role (a position, SP or RP); null elsewhere */
  fullTimeWar: number | null;
  fullTimeRole: string | null;
  /** v2 draft boards, the draft odds: the likely range of what he realizes
   *  (WAR), and the chances he becomes a regular and outgrows his ceiling */
  warLow: number | null;
  warHigh: number | null;
  pRegular: number | null;
  pOutgrows: number | null;
  /** v2 draft boards, the board's 1-100 scale: the score the rank is on
   *  (after demand), before demand, and his ceiling */
  score: number | null;
  valueScore: number | null;
  ceilingScore: number | null;
  battingWar: number | null;
  fieldingWar: number | null;
  runningWar: number | null;
  starterWar: number | null;
  relieverWar: number | null;
  /** v2 pitchers: ERA as a starter (null when he can't start) and a reliever */
  spEra: number | null;
  rpEra: number | null;
  /** v2 pitchers: ERA vs LHB / RHB in each role (his splits, or estimated
   *  from his hand, slot and pitches); SP null when he can't start */
  spEraVl: number | null;
  spEraVr: number | null;
  rpEraVl: number | null;
  rpEraVr: number | null;
  /** v2 pitchers: innings in the role he's valued in */
  ip: number | null;
  /** the Compare view only (null otherwise): overall score and rank under
   *  each engine — ranks are each engine's model order; the units differ
   *  (legacy points vs v2's 50 + 10 × WAR), so the score diff is rough */
  legacyScore?: number | null;
  legacyRank?: number | null;
  v2Score?: number | null;
  v2Rank?: number | null;
  scoreDiff?: number | null;
  /** legacy rank minus v2 rank: positive when v2 ranks him higher */
  rankDiff?: number | null;
  ratings: PlayerRatings | null;
  /** which stored ranking this row came from — pass it to `playerBreakdown` */
  source: RankingSource;
  /** trade-list view only: the entry's free-text note */
  note?: string | null;
  /** trade-list view only: HIGH | MEDIUM | LOW */
  priority?: TradePriority | null;
  /** trade-list view only: player is no longer in the current snapshot */
  stale?: boolean | null;
}

/** A stored ranking: a draft class (its current method), or a league + method,
 *  as scored by one engine. */
export interface RankingSource {
  className: string | null;
  leagueId: string | null;
  method: string;
  /** v2 | legacy — the engine the row was served by */
  engine: string;
}

/** One step of a v2 score. The `counted` lines sum to the model score; the
 *  rest are the side the player isn't judged on. */
export interface LedgerLine {
  stage: string;
  label: string;
  delta: number;
  /** batting | pitching, or null for a whole-player line */
  side: string | null;
  counted: boolean;
  /** the headline of what the line read ("105 wRC+", "x1.04") */
  stat: string | null;
  /** the context behind it ("vL 92 / vR 112, +3.5 runs") */
  note: string | null;
}

/** v2: a hitter's fielding at one position, as the value stage reads it -
 *  runs there, the value with its adjustment, and the floor factor (0-1)
 *  where one of its floors cuts in. */
export interface PositionFielding {
  position: string;
  runs: number | null;
  value: number | null;
  floor: number | null;
  covers: boolean;
}

/** A named model value — modifier names vary by ranking method. */
export interface NamedValue {
  name: string;
  value: number | null;
}

export interface ModifierBreakdown {
  modifiers: NamedValue[];
  /** product of the modifiers */
  total: number | null;
}

export interface PitchingRoleBreakdown {
  model: number | null;
  baseModifier: number | null;
  /** starters only */
  pitchMix: number | null;
  /** starters only */
  hrRisk: number | null;
  score: number | null;
}

/**
 * How a player's model score was built, fetched on demand for the detail and
 * compare views. Only the side(s) `playerType` is judged on are present:
 * `pitching` is null for a Hitter, `batting` for a Pitcher.
 */
export interface ScoreBreakdown {
  playerType: PlayerType;
  engine: string;
  /** the ledger's unit ("points" until the v2 value layer); null for legacy */
  unit: string | null;
  /** the score step by step — v2 only, empty for legacy */
  ledger: LedgerLine[];
  /** v2: where he's valued — his best position, or SP / RP */
  role: string | null;
  /** v2 pitchers: WAR as a starter (SP) and a reliever (RP) */
  roleWar: NamedValue[];
  /** v2 pitchers: ERA as a starter (SP, when he can start) and a reliever (RP) */
  roleEra: NamedValue[];
  /** v2: the judged side against each hand (vs LHP / RHP, or vs LHB / RHB in his role) */
  splits: NamedValue[];
  /** 'wRC+' or 'ERA': what `splits` are in */
  splitStat: string | null;
  /** not his own: a hitter's expected for his hand, a pitcher's estimated from hand, slot and pitches */
  splitsExpected: boolean;
  batting: {
    battingModel: number | null;
    runningModel: number | null;
    positionModel: number | null;
    bestPositionScore: number | null;
    utilityBonus: number | null;
    modifiers: ModifierBreakdown;
    /** v2: his fielding at every position */
    positions: PositionFielding[];
  } | null;
  pitching: {
    starter: PitchingRoleBreakdown;
    reliever: PitchingRoleBreakdown;
    modifiers: ModifierBreakdown;
  } | null;
  rankAdjust: {
    preRank: number | null;
    preScore: number | null;
    modifiers: NamedValue[];
  } | null;
  /** values from an older scoring pipeline (imported rankings only) */
  legacy: NamedValue[];
}

/** The current-ratings model on one side of a platoon split, plus the
 *  ratings it scored. A batter's split is vs LHP / RHP, a pitcher's vs LHB / RHB. */
export interface SplitScores {
  /** engine v2's wRC+ on this side (null without a fit on his splits) */
  wrcPlus: number | null;
  contact: number | null;
  gap: number | null;
  power: number | null;
  eye: number | null;
  avoidK: number | null;
  babip: number | null;
  stuff: number | null;
  movement: number | null;
  control: number | null;
  hra: number | null;
  pbabip: number | null;
}

/** vs-L / vs-R ratings and v2's read of each side (live-league players only),
 *  with `combined` for comparison. */
export interface PlayerSplits {
  combined: SplitScores;
  vsL: SplitScores;
  vsR: SplitScores;
}

/** Priority tier on a trade-list entry. Sorts HIGH → MEDIUM → LOW. */
export type TradePriority = 'HIGH' | 'MEDIUM' | 'LOW';
export const TRADE_PRIORITIES: TradePriority[] = ['HIGH', 'MEDIUM', 'LOW'];

/** A named, per-league list of trade targets. Entry-level detail (per-player
 *  note / priority) is fetched separately via `tradeListPlayers`. */
export interface TradeList {
  id: string;
  name: string;
  entryCount: number;
  /** OOTP player ids on the list, in add order */
  entryIds: string[];
  createdAt: string | null;
}

export interface PitchRating {
  name: string;
  potential: number | null;
  current: number | null;
}

export interface PlayerRatings {
  batHand: string | null;
  throwHand: string | null;
  injuryProne: string | null;
  workEthic: string | null;
  intelligence: string | null;
  leadership: string | null;
  loyalty: string | null;
  greed: string | null;
  adaptability: string | null;
  scoutingAccuracy: string | null;
  batting: Record<string, number | null>;
  fielding: Record<string, number | null>;
  pitching: {
    stuff: number | null;
    movement: number | null;
    control: number | null;
    stuffCur: number | null;
    movementCur: number | null;
    controlCur: number | null;
    hra: number | null;
    hraCur: number | null;
    pbabip: number | null;
    pbabipCur: number | null;
    stamina: number | null;
    velocity: string | null;
    groundballType: string | null;
    armSlot: string | null;
    pitches: PitchRating[];
  };
}

export type PlayerType = 'Hitter' | 'Pitcher' | 'Two-way';

/** Alias kept for call sites; `type` is now supplied by the backend. */
export type RankedPlayerRow = RankedPlayer;

/** One filter/sort/page slice of a class, matching `RankedPlayerPage` in the schema. */
export interface RankedPlayerPage {
  rows: RankedPlayer[];
  totalRecords: number;
}

/** The column presets the class / league table can show. */
export type ClassView = 'modeled' | 'batting' | 'pitching' | 'compare';

/** One greater-than / less-than bound on a sortable column. `label` is for the
 *  UI only; `field` + `min` + `max` are what the backend filter consumes. */
export interface NumericFilter {
  field: string;
  label: string;
  min: number | null;
  max: number | null;
}

/** Everything the table UI feeds back to the container to identify what to
 *  fetch — and round-trips through the URL so a filtered view is reloadable /
 *  shareable. Doesn't carry pagination state: the table loads infinitely, in
 *  fixed-size batches (see `RANKED_PAGE_SIZE`), driven by the container. */
export interface RankedQuery {
  view: ClassView;
  search: string;
  positions: string[];
  bestPositions: string[];
  batHands: string[];
  throwHands: string[];
  teams: string[];
  /** live-league view only: keep only these playing levels (MLB, AAA, …) */
  levels: string[];
  hideDrafted: boolean;
  /** live-league view only: keep only Rule 5 eligible players */
  rule5Only: boolean;
  numericFilters: NumericFilter[];
  sortField: string | null;
  sortOrder: 1 | -1;
}

/** Infinite-scroll batch size: how many rows a single fetch pulls. */
export const RANKED_PAGE_SIZE = 50;

export interface DraftedRefreshResult {
  draftedCount: number;
  matchedById: number;
  matchedByName: number;
  unmatched: number;
}

export const RANKING_METHODS = ['draft_class', 'potential', 'overall'] as const;
export type RankingMethod = (typeof RANKING_METHODS)[number];

// --- the Roster page (one org's optimal 26) ---------------------------------

export interface RosterPlayer {
  id: string;
  name: string;
  level: string | null;
  age: number | null;
  bats: string | null;
  throws: string | null;
  position: string | null;
  statsPlusUrl: string | null;
  /** days until he's back from injury (0 healthy) */
  injuryDays: number;
  onFortyMan: boolean;
  /** OOTP's staff role: SP | RP | CL */
  role: string | null;
}

export interface RosterInjury {
  player: RosterPlayer;
  days: number;
  /** on the injured list */
  il: boolean;
}

/** One suggested move: who comes up, who he displaces, what it adds. */
export interface RosterMove {
  side: 'hitters' | 'pitchers';
  player: RosterPlayer;
  /** goes down (in season) or out of the best 26 (offseason); null for an open spot */
  out: RosterPlayer | null;
  war: number;
  /** the active roster's WAR after this move and the ones before it */
  total: number;
  needsFortyMan: boolean;
}

export interface RosterMoves {
  orgId: string;
  orgName: string;
  /** the active roster as it stands */
  war: number;
  /** the org's best 26, the injured left off as in the active view */
  bestWar: number;
  offseason: boolean;
  moves: RosterMove[];
}

export interface RosterBat {
  order: number;
  position: string;
  wrc: number;
  /** on-base percentage against the hand, from his ratings */
  obp: number | null;
  war: number;
  player: RosterPlayer;
}

export interface RosterLineup {
  /** vR | vL: the opposing starter's hand */
  hand: 'vR' | 'vL';
  /** in its best order */
  spots: RosterBat[];
  /** runs a game in this order */
  runs: number;
  /** runs a season the order gains over best to worst by wRC+ */
  gain: number;
  /** runs a season the opponent's matchup relievers take from it */
  exposure: number;
}

/** One of a lineup's best batting orders, searched on request. */
export interface RosterOrder {
  /** runs a game */
  runs: number;
  /** runs a season over the order on the page */
  delta: number;
  /** the order on the page */
  shown: boolean;
  spots: { order: number; position: string; player: { id: string; name: string } }[];
}

export interface RosterBench {
  role: string;
  /** IF | OF | UT: covers 2+ of 2B/3B/SS, of the outfield, or both */
  utility: 'IF' | 'OF' | 'UT' | null;
  /** every position he can cover, C to RF */
  covers: string[];
  /** the starters' rest days he covers, most first */
  backups: { position: string; days: number }[];
  wrcVr: number;
  wrcVl: number;
  days: number;
  /** pinch hitting against relievers, WAR a season */
  pinchWar: number;
  player: RosterPlayer;
}

export interface RosterArm {
  role: string;
  spot: number | null;
  war: number;
  stamina: number | null;
  leverage: number | null;
  lhbShare: number | null;
  /** ERA in the role (a reliever's at the spot's share of lefties) */
  era: number | null;
  eraVl: number | null;
  eraVr: number | null;
  player: RosterPlayer;
}

export interface RosterPick {
  player: RosterPlayer;
  war: number;
}

/** Who takes over at a position: the best bench player and the best hitter
 *  off the 26, each at a full season there. */
export interface RosterNextHitter {
  position: string;
  bench: RosterPick | null;
  callUp: RosterPick | null;
}

/** The rotation's depth past its five, best first: a reliever moving up or
 *  a call-up, each from re-solving the staff a starter short. */
export interface RosterRotationOption {
  /** 1-3: his place among the rotation's next men up */
  order: number;
  player: RosterPlayer;
  /** from the bullpen, else a call-up */
  promoted: boolean;
  penRole: string | null;
  /** his WAR as a starter */
  war: number;
  /** what the move adds to the staff over leaving the spot empty */
  net: number;
  backfill: RosterPlayer | null;
  /** his ERA as a starter, and vs LHB / RHB */
  era: number | null;
  eraVl: number | null;
  eraVr: number | null;
}

/** A reliever off the 26 in a middle-relief spot. */
export interface RosterNextArm {
  player: RosterPlayer;
  war: number;
  era: number | null;
  eraVl: number | null;
  eraVr: number | null;
}

export interface RosterNextUp {
  hitters: RosterNextHitter[];
  rotation: RosterRotationOption[];
  bullpen: RosterNextArm[];
}

/** An org's league rank (1 = best) in each part of its 26. */
export interface RosterRanks {
  war: number;
  hitter: number;
  starter: number;
  reliever: number;
}

/** One player's share of an org's games at a position. */
export interface RosterPositionPlayer {
  player: Pick<RosterPlayer, 'id' | 'name' | 'level'>;
  share: number;
  war: number;
  /** vR | vL for a platoon starter */
  hand: string | null;
}

/** An org's WAR at one lineup position, from who plays it. */
export interface RosterPositionWar {
  position: string;
  war: number;
  rank: number;
  /** most games first */
  players: RosterPositionPlayer[];
}

/** One org's best 26, summed (the Roster WAR page). */
export interface RosterTeam {
  orgId: string;
  orgName: string;
  /** the nickname, for a phone */
  orgShort: string;
  war: number;
  hitterWar: number;
  starterWar: number;
  relieverWar: number;
  ranks: RosterRanks;
  /** lineup or backup spots nobody can fill */
  holes: string[];
  /** C 1B 2B 3B SS LF CF RF DH; they add up to hitterWar */
  positions: RosterPositionWar[];
  /** active: its WAR less the org's best 26, in total and by part */
  vsBest: RosterRanksWar | null;
}

/** WAR in total and by part. */
export type RosterRanksWar = Record<keyof RosterRanks, number>;

export interface LeagueRosters {
  /** the snapshot it was solved on */
  fetchedAt: string | null;
  /** best WAR first; none before the league's first solve */
  teams: RosterTeam[];
  /** not solved for the current snapshot: the last solve, or no teams */
  stale: boolean;
}

export interface Roster {
  orgId: string;
  orgName: string;
  war: number;
  hitterWar: number;
  pitcherWar: number;
  notes: string[];
  hitters: number;
  pitchers: number;
  view: 'forty' | 'best' | 'active';
  /** active: the players on the MLB roster (over 26 in the offseason) */
  carried: number | null;
  offseason: boolean;
  /** active: the club's injured, longest out first */
  injured: RosterInjury[];
  /** best: its league ranks, once the league's rosters are solved */
  ranks: RosterRanks | null;
  lineups: RosterLineup[];
  bench: RosterBench[];
  rotation: RosterArm[];
  bullpen: RosterArm[];
  nextUp: RosterNextUp;
}

/** One club's projected season (plans/season-sim-plan.md). */
export interface SeasonTeam {
  orgId: string;
  orgName: string;
  orgShort: string;
  league: string;
  division: string;
  /** the record so far */
  w: number;
  l: number;
  /** projected final record (mean) */
  wins: number;
  losses: number;
  /** 10th and 90th percentile wins */
  low: number;
  high: number;
  rs: number;
  ra: number;
  winDivision: number;
  playoffs: number;
  bye: number;
  pennant: number;
  title: number;
  /** best 26 WAR: total, hitters, pitchers (SP + RP); null when that solve isn't stored */
  war: number | null;
  hitterWar: number | null;
  pitcherWar: number | null;
}

export interface LeagueSeason {
  fetchedAt: string | null;
  leagueDate: string | null;
  season: number | null;
  played: number;
  /** 'schedule' (the season's own) or 'last season' */
  schedule: string | null;
  sims: number;
  format: PlayoffFormat | null;
  teams: SeasonTeam[];
  /** not run on the current snapshot, code and format */
  stale: boolean;
}
