import { Component, computed, effect, inject, OnDestroy, signal, untracked } from '@angular/core';
import { ActivatedRoute, RouterLink } from '@angular/router';
import { DecimalPipe, NgTemplateOutlet } from '@angular/common';

import { ApiService } from '../../core/api';
import { FarmHistory, FarmSnapshot, FarmSystem } from '../../core/api.types';
import { LeagueSnapshotStore } from '../../core/league-snapshot-store';
import { LeagueStore } from '../../core/league-store';
import { POLL_GRACE_MS, POLL_MS, sleep } from '../../core/poll';
import { routeParam } from '../../core/route-param';
import { Viewport } from '../../core/viewport';
import { TabsComponent } from '../tabs';
import { farmTabs } from './farm-tabs';

const BEST = 25;
const DELTA = 'delta';
/** The trend line's box. */
const TREND = { width: 96, height: 24, pad: 3 };
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

/** "Aug 2042" */
const month = (date: string) => `${MONTHS[+date.slice(5, 7) - 1]} ${date.slice(0, 4)}`;

interface BestRow {
  when: string;
  current: boolean;
  system: FarmSystem;
}

interface OrgRow {
  orgId: string;
  orgName: string;
  orgShort: string;
  /** by snapshot; null when the org had no farm then */
  cells: ({ score: number; rank: number } | null)[];
  /** the latest score less the one before */
  delta: number | null;
  /** its scores as an SVG polyline, and where the last one is */
  trend: string;
  end: [number, number] | null;
}

/**
 * League → Farm Systems → History: the farm scores at two snapshots a season
 * (the first refresh from April 1st and from August 1st) and now, all scored
 * by today's model. Every org's score and league rank at each, tinted on one
 * scale across all of them (a score is the same color whenever it was), its
 * change since the last one and, from five snapshots, its trend; then the best systems of any.
 *
 * Phones: nicknames; no ranks beside the scores and no trend.
 *
 * Snapshots not scored by today's model are scored on load, one request each,
 * newest first; the tables fill in as they come.
 */
@Component({
  selector: 'app-farm-history',
  imports: [DecimalPipe, NgTemplateOutlet, RouterLink, TabsComponent],
  templateUrl: './farm-history.html',
  styleUrl: './farm-history.scss',
})
export class FarmHistoryPage implements OnDestroy {
  private readonly api = inject(ApiService);
  private readonly route = inject(ActivatedRoute);
  private readonly leagues = inject(LeagueStore);
  protected readonly store = inject(LeagueSnapshotStore);
  protected readonly narrow = inject(Viewport).narrow;

  protected readonly leagueId = routeParam(this.route, 'id');
  protected readonly tabs = computed(() => farmTabs(this.leagueId()));

  protected readonly data = signal<FarmHistory | null>(null);
  protected readonly loading = signal(false);
  protected readonly scoring = signal(false);
  protected readonly progress = signal<string | null>(null);
  protected readonly error = signal<string | null>(null);

  protected readonly myOrgId = computed(
    () => this.leagues.leagues().find((lg) => lg.id === this.leagueId())?.myOrgId ?? null,
  );

  protected readonly snapshots = computed<FarmSnapshot[]>(() => this.data()?.snapshots ?? []);

  protected readonly best = computed<BestRow[]>(() =>
    this.snapshots()
      .flatMap((s) =>
        s.systems.map((system) => ({ when: this.when(s), current: s.current, system })),
      )
      .sort((a, b) => b.system.score - a.system.score)
      .slice(0, BEST),
  );

  /** Sorted by a snapshot's date or DELTA; null = the latest snapshot. */
  protected readonly sort = signal<{ key: string | null; asc: boolean }>({ key: null, asc: false });
  protected readonly sortKey = computed(() => {
    const { key } = this.sort();
    const snaps = this.snapshots();
    const known = key === DELTA || snaps.some((s) => s.date === key);
    return known ? key : (snaps[snaps.length - 1]?.date ?? null);
  });
  protected readonly DELTA = DELTA;
  protected readonly trendBox = TREND;
  /** Two points make a change; fewer than five draw a near-flat trend. */
  protected readonly hasDelta = computed(() => this.snapshots().length > 1);
  protected readonly hasTrend = computed(() => this.snapshots().length > 4 && !this.narrow());

  protected readonly orgs = computed<OrgRow[]>(() => {
    const snaps = this.snapshots();
    const rows = new Map<string, OrgRow>();
    snaps.forEach((snap, i) => {
      for (const [r, s] of snap.systems.entries()) {
        let row = rows.get(s.orgId);
        if (!row) {
          row = {
            orgId: s.orgId,
            orgName: s.orgName,
            orgShort: s.orgShort,
            cells: snaps.map(() => null),
            delta: null,
            trend: '',
            end: null,
          };
          rows.set(s.orgId, row);
        }
        row.cells[i] = { score: s.score, rank: r + 1 };
      }
    });
    const last = snaps.length - 1;
    for (const row of rows.values()) {
      const [now, before] = [row.cells[last], row.cells[last - 1]];
      row.delta = now && before ? now.score - before.score : null;
      const points = this.points(row, last);
      row.trend = points.map((p) => p.join(',')).join(' ');
      row.end = points[points.length - 1] ?? null;
    }
    const key = this.sortKey();
    const at = snaps.findIndex((s) => s.date === key);
    const value = (r: OrgRow) => (key === DELTA ? r.delta : r.cells[at]?.score) ?? null;
    const dir = this.sort().asc ? 1 : -1;
    // an org without a value goes last either way
    return [...rows.values()].sort((a, b) => {
      const [x, y] = [value(a), value(b)];
      return x == null || y == null ? +(x == null) - +(y == null) : (x - y) * dir;
    });
  });

  /** Every score on the page, low to high: what a tint is judged against. */
  private readonly pool = computed(() =>
    this.snapshots()
      .flatMap((s) => s.systems.map((x) => x.score))
      .sort((a, b) => a - b),
  );

  /** The trend line's points, on one scale for every org. */
  private points(row: OrgRow, last: number): [number, number][] {
    const { width, height, pad } = TREND;
    const pool = this.pool();
    const top = pool[pool.length - 1] || 1;
    return row.cells.flatMap((c, i): [number, number][] =>
      c
        ? [[
            +(pad + (last ? i / last : 0) * (width - 2 * pad)).toFixed(1),
            +(height - pad - (c.score / top) * (height - 2 * pad)).toFixed(1),
          ]]
        : [],
    );
  }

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

  protected when(s: FarmSnapshot): string {
    return s.current ? 'Now' : month(s.date);
  }

  /** A score's tint: green toward the best on the page, orange toward the
   *  worst, clear in the middle (Roster WAR's position cells). */
  protected tint(score: number): string {
    const pool = this.pool();
    const below = pool.filter((x) => x < score).length;
    const f = pool.length > 1 ? below / (pool.length - 1) : 0.5;
    const [tone, depth] = f > 0.5 ? ['--ok', (f - 0.5) * 2 * 34] : ['--tone-weak', (0.5 - f) * 2 * 30];
    return `color-mix(in srgb, var(${tone}) ${depth.toFixed(0)}%, transparent)`;
  }

  protected signed(x: number): string {
    const text = Math.abs(x).toFixed(1);
    return text === '0.0' ? text : (x > 0 ? '+' : '−') + text;
  }

  protected setSort(key: string): void {
    this.sort.set({ key, asc: this.sortKey() === key ? !this.sort().asc : false });
  }

  protected ariaSort(key: string): string | null {
    return this.sortKey() === key ? (this.sort().asc ? 'ascending' : 'descending') : null;
  }

  protected names(s: FarmSystem): string {
    return s.prospects
      .slice(0, 3)
      .map((p) => p.name)
      .join(', ');
  }

  protected orgLink(orgId: string): unknown[] {
    return ['/league', this.leagueId(), 'org', orgId, 'prospects'];
  }

  private async load(): Promise<void> {
    const id = this.leagueId();
    this.loading.set(true);
    this.error.set(null);
    try {
      const got = await this.api.leagueFarmHistory(id);
      if (this.destroyed || id !== this.leagueId()) return;
      this.data.set(got);
      if (got.pending) void this.score(id);
    } catch (e) {
      this.error.set((e as Error).message);
    } finally {
      this.loading.set(false);
    }
  }

  private async score(id: string): Promise<void> {
    if (this.scoring()) return;
    this.scoring.set(true);
    let settled = false;
    const poll = async () => {
      await sleep(POLL_GRACE_MS);
      while (!settled && !this.destroyed) {
        const line = await this.api.leagueScoringProgress(id, 'farm-history').catch(() => null);
        if (settled) break;
        if (line) this.progress.set(line);
        await sleep(POLL_MS);
      }
    };
    void poll();
    try {
      let pending = this.data()?.pending ?? 0;
      while (pending && !this.destroyed && id === this.leagueId()) {
        const got = await this.api.scoreFarmHistory(id);
        if (id !== this.leagueId()) break;
        this.data.set(got);
        pending = got.pending;
      }
    } catch (e) {
      this.error.set((e as Error).message);
    } finally {
      settled = true;
      this.progress.set(null);
      this.scoring.set(false);
    }
    // the league changed under the run: its own snapshots still need scoring
    if (!this.destroyed && id !== this.leagueId() && this.data()?.pending) {
      void this.score(this.leagueId());
    }
  }
}
