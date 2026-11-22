import { Component, computed, effect, inject, OnDestroy, signal, untracked } from '@angular/core';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import { DecimalPipe } from '@angular/common';

import { ApiService } from '../../core/api';
import { LeagueRosters, RosterRanks, RosterTeam } from '../../core/api.types';
import { LeagueSnapshotStore } from '../../core/league-snapshot-store';
import { LeagueStore } from '../../core/league-store';
import { routeParam } from '../../core/route-param';
import { Viewport } from '../../core/viewport';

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

const PARTS: { part: 'hit' | 'sp' | 'rp'; value: (t: RosterTeam) => number }[] = [
  { part: 'hit', value: (t) => t.hitterWar },
  { part: 'sp', value: (t) => t.starterWar },
  { part: 'rp', value: (t) => t.relieverWar },
];

const above = (x: number) => Math.max(0, x);

/**
 * Roster WAR → Leaderboard: every org's best 26 on current ratings, ranked
 * (plans/league-rosters-plan.md). Roster WAR and its split into hitters,
 * rotation and bullpen, each with its league rank; a stacked bar on one scale
 * for every org. A row opens that org's Roster page.
 *
 * The first visit after a snapshot solves the league (~10s, usually done by
 * the refresh); its progress line shows meanwhile.
 *
 * Phones: nicknames, the four numbers, no bar and no split ranks.
 */
@Component({
  selector: 'app-roster-war',
  imports: [DecimalPipe, RouterLink],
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
  protected readonly columns = COLUMNS;

  protected readonly data = signal<LeagueRosters | null>(null);
  protected readonly loading = signal(false);
  protected readonly error = signal<string | null>(null);
  protected readonly progress = signal<string | null>(null);

  protected readonly sort = signal<{ key: Part; asc: boolean }>({ key: 'war', asc: false });

  protected readonly myOrgId = computed(
    () => this.leagues.leagues().find((lg) => lg.id === this.leagueId())?.myOrgId ?? null,
  );

  protected readonly teams = computed(() => {
    const { key, asc } = this.sort();
    const value = COLUMNS.find((c) => c.key === key)!.value;
    return [...(this.data()?.teams ?? [])].sort(
      (a, b) => (asc ? 1 : -1) * (value(a) - value(b)) || a.ranks.war - b.ranks.war,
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
    let settled = false;
    // a solve in flight: poll its running line
    const poll = async () => {
      await new Promise((r) => setTimeout(r, 1000));
      while (!settled && !this.destroyed) {
        const line = await this.api.leagueScoringProgress(id, 'rosters').catch(() => null);
        if (settled) break;
        if (line) this.progress.set(line);
        await new Promise((r) => setTimeout(r, 1500));
      }
    };
    void poll();
    try {
      const got = await this.api.leagueRosters(id);
      if (id === this.leagueId()) this.data.set(got);
    } catch (e) {
      this.error.set((e as Error).message);
    } finally {
      settled = true;
      this.progress.set(null);
      this.loading.set(false);
    }
  }

  protected setSort(key: Part): void {
    const s = this.sort();
    this.sort.set(s.key === key ? { key, asc: !s.asc } : { key, asc: false });
  }

  protected ariaSort(key: Part): string | null {
    const s = this.sort();
    return s.key === key ? (s.asc ? 'ascending' : 'descending') : null;
  }

  /** The # column: the org's rank in the part it's sorted by. */
  protected rank(t: RosterTeam): number {
    return t.ranks[this.sort().key];
  }

  protected segments(t: RosterTeam) {
    return PARTS.map((p) => ({ part: p.part, width: (above(p.value(t)) / this.scale()) * 100 }));
  }

  protected barTitle(t: RosterTeam): string {
    return `Hit ${t.hitterWar.toFixed(1)} · SP ${t.starterWar.toFixed(1)} · RP ${t.relieverWar.toFixed(1)}`;
  }

  protected orgLink(t: RosterTeam): unknown[] {
    return ['/league', this.leagueId(), 'org', t.orgId, 'roster'];
  }

  /** A tap anywhere on the row opens the org, except on its link or a tip. */
  protected openOrg(t: RosterTeam, ev: Event): void {
    if ((ev.target as HTMLElement).closest('a, button')) return;
    void this.router.navigate(this.orgLink(t));
  }

  /** The org whose holes tooltip is open (tap; phones have no hover). */
  protected readonly tipFor = signal<string | null>(null);

  protected toggleTip(id: string, ev: Event): void {
    ev.stopPropagation();
    this.tipFor.set(this.tipFor() === id ? null : id);
  }

  protected closeTip(): void {
    if (this.tipFor()) this.tipFor.set(null);
  }
}
