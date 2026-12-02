import { Component, computed, effect, inject, OnDestroy, signal, untracked } from '@angular/core';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import { DecimalPipe, NgTemplateOutlet } from '@angular/common';

import { ApiService } from '../../core/api';
import { LeagueRosters, RosterPositionWar, RosterRanks, RosterTeam } from '../../core/api.types';
import { LeagueSnapshotStore } from '../../core/league-snapshot-store';
import { LeagueStore } from '../../core/league-store';
import { POLL_GRACE_MS, POLL_MS, sleep } from '../../core/poll';
import { routeParam } from '../../core/route-param';
import { Viewport } from '../../core/viewport';
import { TabItem, TabsComponent } from '../tabs';

type Part = keyof RosterRanks;

interface Column {
  key: Part;
  label: string;
  title: string;
  value: (t: RosterTeam) => number;
}

const COLUMNS: Column[] = [
  { key: 'war', label: 'WAR', title: 'Roster WAR', value: (t) => t.war },
  { key: 'hitter', label: 'Hit', title: 'Hitters', value: (t) => t.hitterWar },
  { key: 'starter', label: 'SP', title: 'Rotation', value: (t) => t.starterWar },
  { key: 'reliever', label: 'RP', title: 'Bullpen', value: (t) => t.relieverWar },
];

/** The lineup positions, then pinch hitting, in the order the server sends them. */
const POSITIONS = ['C', '1B', '2B', '3B', 'SS', 'LF', 'CF', 'RF', 'DH', 'PH'];

/** A phone shows one of these at a time: the parts, or one position. */
const VIEW_TABS: TabItem[] = [
  { label: 'WAR', value: 'war' },
  ...POSITIONS.map((p) => ({ label: p, value: p })),
];

const PARTS: { part: 'hit' | 'sp' | 'rp'; value: (t: RosterTeam) => number }[] = [
  { part: 'hit', value: (t) => t.hitterWar },
  { part: 'sp', value: (t) => t.starterWar },
  { part: 'rp', value: (t) => t.relieverWar },
];

/** Active: the sort key for Δ, the active roster less the best 26. */
const DELTA = 'delta';

const above = (x: number) => Math.max(0, x);
/** "+0.4", "−1.2" (a true minus), "0.0" */
const signed = (x: number) => {
  const v = Math.round(x * 10) / 10;
  return v > 0 ? `+${v.toFixed(1)}` : v < 0 ? `−${(-v).toFixed(1)}` : '0.0';
};
const surname = (name: string) => name.split(' ').slice(1).join(' ') || name;

/**
 * League → Roster WAR: every org's best 26 on current ratings, ranked
 * (plans/league-rosters-plan.md); or, on the Active tab, its active roster,
 * with Δ, what it leaves short of its best 26. Roster WAR and its split into hitters,
 * rotation and bullpen, each with its league rank; then the hitting by
 * lineup position, each cell tinted by its rank in that column, with who
 * plays it (and how much) on hover or tap. A stacked bar on one scale for
 * every org on a wide screen. The org's name opens its Roster page.
 *
 * The league solves on the Solve button (~50s a view, so not on every
 * refresh): until then the last solve shows, stale, or nothing. A solve in
 * flight (another tab, or before a reload) is picked up on load.
 *
 * Phones: tabs for the parts or one position at a time; nicknames, no bar
 * and no split ranks; a position's players sit under the org.
 */
@Component({
  selector: 'app-roster-war',
  imports: [DecimalPipe, NgTemplateOutlet, RouterLink, TabsComponent],
  host: { '(document:click)': 'closeTip()' },
  templateUrl: './roster-war.html',
  styleUrl: './roster-war.scss',
})
export class RosterWarPage implements OnDestroy {
  private readonly api = inject(ApiService);
  private readonly route = inject(ActivatedRoute);
  private readonly router = inject(Router);
  private readonly leagues = inject(LeagueStore);
  protected readonly store = inject(LeagueSnapshotStore);
  protected readonly narrow = inject(Viewport).narrow;

  protected readonly leagueId = routeParam(this.route, 'id');
  protected readonly rosterView: 'best' | 'active' = this.route.snapshot.data['view'] ?? 'best';
  protected readonly rosterTabs = computed<TabItem[]>(() => {
    const base = ['/league', this.leagueId(), 'league', 'roster-war'];
    return [
      { label: 'Best 26', short: 'Best', link: base, exact: true },
      { label: 'Active', link: [...base, 'active'] },
    ];
  });
  protected readonly columns = COLUMNS;
  protected readonly positions = POSITIONS;
  protected readonly viewTabs = VIEW_TABS;

  protected readonly data = signal<LeagueRosters | null>(null);
  protected readonly loading = signal(false);
  protected readonly solving = signal(false);
  protected readonly error = signal<string | null>(null);
  protected readonly progress = signal<string | null>(null);

  /** The sort: a part ("war", "hitter", ...) or a position ("SS"). */
  protected readonly sort = signal<{ key: string; asc: boolean }>({ key: 'war', asc: false });
  /** Phones: the parts ("war") or one position, kept in `?pos=`. */
  protected readonly view = signal<string>(this.route.snapshot.queryParamMap.get('pos') ?? 'war');
  /** The position a phone is showing, or null for the parts. */
  protected readonly phonePosition = computed(() =>
    this.narrow() && POSITIONS.includes(this.view()) ? this.view() : null,
  );

  protected readonly myOrgId = computed(
    () => this.leagues.leagues().find((lg) => lg.id === this.leagueId())?.myOrgId ?? null,
  );

  protected readonly teams = computed(() => {
    const pos = this.phonePosition();
    const { key, asc } = pos ? { key: pos, asc: false } : this.sort();
    return [...(this.data()?.teams ?? [])].sort(
      (a, b) => (asc ? 1 : -1) * (this.value(a, key) - this.value(b, key)) || a.ranks.war - b.ranks.war,
    );
  });

  /** The longest bar: every org's bar is on this one scale. */
  private readonly scale = computed(() =>
    Math.max(1e-9, ...(this.data()?.teams ?? []).map((t) => PARTS.reduce((s, p) => s + above(p.value(t)), 0))),
  );

  private loadedKey: string | null = null;
  private destroyed = false;

  constructor() {
    effect(() => {
      const key = `${this.leagueId()}:${this.store.snapshot()?.fetchedAt ?? ''}`;
      if (this.store.refreshing() || !this.leagueId()) return;
      if (key === this.loadedKey) return;
      this.loadedKey = key;
      untracked(() => void this.load());
    });
  }

  ngOnDestroy(): void {
    this.destroyed = true;
  }

  private async load(): Promise<void> {
    const id = this.leagueId();
    this.loading.set(true);
    this.error.set(null);
    try {
      const got = await this.api.leagueRosters(id, this.rosterView);
      if (id !== this.leagueId()) return;
      this.data.set(got);
      // a solve already running: wait on it with its progress line
      if (got?.stale && !this.solving()) {
        const line = await this.api.leagueScoringProgress(id, 'rosters').catch(() => null);
        if (line && id === this.leagueId()) void this.solve();
      }
    } catch (e) {
      this.error.set((e as Error).message);
    } finally {
      this.loading.set(false);
    }
  }

  protected async solve(): Promise<void> {
    const id = this.leagueId();
    if (this.solving()) return;
    this.solving.set(true);
    this.error.set(null);
    let settled = false;
    const poll = async () => {
      await sleep(POLL_GRACE_MS);
      while (!settled && !this.destroyed) {
        const line = await this.api.leagueScoringProgress(id, 'rosters').catch(() => null);
        if (settled) break;
        if (line) this.progress.set(line);
        await sleep(POLL_MS);
      }
    };
    void poll();
    try {
      const got = await this.api.solveLeagueRosters(id, this.rosterView);
      if (id === this.leagueId()) this.data.set(got);
    } catch (e) {
      this.error.set((e as Error).message);
    } finally {
      settled = true;
      this.progress.set(null);
      this.solving.set(false);
    }
  }

  protected at(t: RosterTeam, pos: string): RosterPositionWar {
    return t.positions[POSITIONS.indexOf(pos)];
  }

  private value(t: RosterTeam, key: string): number {
    if (key === DELTA) return t.vsBest?.war ?? 0;
    const c = COLUMNS.find((c) => c.key === key);
    return c ? c.value(t) : this.at(t, key).war;
  }

  protected setSort(key: string): void {
    const s = this.sort();
    this.sort.set(s.key === key ? { key, asc: !s.asc } : { key, asc: false });
  }

  protected setView(v: string): void {
    this.view.set(v);
    void this.router.navigate([], {
      relativeTo: this.route,
      queryParams: { pos: v === 'war' ? null : v },
      queryParamsHandling: 'merge',
      replaceUrl: true,
    });
  }

  protected ariaSort(key: string): string | null {
    const s = this.sort();
    return s.key === key ? (s.asc ? 'ascending' : 'descending') : null;
  }

  /** The # column: the org's rank in what it's sorted by. */
  protected rank(t: RosterTeam, row: number): number {
    const key = this.phonePosition() ?? this.sort().key;
    if (key === DELTA) return row + 1;
    return POSITIONS.includes(key) ? this.at(t, key).rank : t.ranks[key as Part];
  }

  /** A position cell's tint: green toward the top of its column, orange
   *  toward the bottom, clear in the middle. */
  protected tint(cell: RosterPositionWar): string {
    const n = this.data()?.teams.length ?? 1;
    const f = n > 1 ? (cell.rank - 1) / (n - 1) : 0.5;
    const [tone, depth] = f < 0.5 ? ['--ok', (0.5 - f) * 2 * 34] : ['--tone-weak', (f - 0.5) * 2 * 30];
    return `color-mix(in srgb, var(${tone}) ${depth.toFixed(0)}%, transparent)`;
  }

  /** Who plays the position: surname, share of its games, WAR. */
  protected players(cell: RosterPositionWar, min = 0.005): string[] {
    return cell.players
      .filter((p) => p.share >= min)
      .map((p) => `${surname(p.player.name)} ${Math.round(p.share * 100)}%${p.hand ? ' ' + p.hand : ''}`);
  }

  protected cellTip(cell: RosterPositionWar): string {
    const rows = cell.players
      .filter((p) => p.share >= 0.005)
      .map((p) => `${this.players({ ...cell, players: [p] })[0]}  ${p.war.toFixed(1)}`);
    return [`${cell.position} #${cell.rank}`, ...(rows.length ? rows : ['None'])].join('\n');
  }

  /** Active: Δ by part, for its tooltip. */
  protected deltaTip(t: RosterTeam): string {
    const d = t.vsBest;
    return d ? `Hit ${signed(d.hitter)} · SP ${signed(d.starter)} · RP ${signed(d.reliever)}` : '';
  }

  protected readonly signed = signed;

  protected segments(t: RosterTeam) {
    return PARTS.map((p) => ({ part: p.part, width: (above(p.value(t)) / this.scale()) * 100 }));
  }

  protected orgLink(t: RosterTeam): unknown[] {
    return ['/league', this.leagueId(), 'org', t.orgId, 'roster', 'org'];
  }

  /** The open tooltip (tap; phones have no hover): an org's holes (its id),
   *  or one of its position cells ("id:SS"). */
  protected readonly tipFor = signal<string | null>(null);

  protected toggleTip(id: string, ev: Event): void {
    ev.stopPropagation();
    // desktop opens it on hover, so a click there leaves it open
    this.tipFor.set(this.tipFor() === id && this.narrow() ? null : id);
  }

  /** Desktop: the tooltip follows the pointer. */
  protected hoverTip(id: string, on: boolean): void {
    if (this.narrow()) return;
    if (on) this.tipFor.set(id);
    else if (this.tipFor() === id) this.tipFor.set(null);
  }

  protected closeTip(): void {
    if (this.tipFor()) this.tipFor.set(null);
  }
}
