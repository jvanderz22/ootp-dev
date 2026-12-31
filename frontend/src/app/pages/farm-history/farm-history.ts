import { Component, computed, effect, inject, OnDestroy, signal, untracked } from '@angular/core';
import { ActivatedRoute, RouterLink } from '@angular/router';
import { DecimalPipe } from '@angular/common';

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
  scores: (number | null)[];
}

/**
 * League → Farm Systems → History: the farm scores at two snapshots a season
 * (the first refresh from April 1st and from August 1st) and now, all scored
 * by today's model - the best systems of any of them, then every org's score
 * at each. Sorted by the snapshot whose header was clicked, the latest at
 * first.
 *
 * Snapshots not scored by today's model are scored on load, one request each,
 * newest first; the tables fill in as they come.
 */
@Component({
  selector: 'app-farm-history',
  imports: [DecimalPipe, RouterLink, TabsComponent],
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

  /** The date of the snapshot the orgs are sorted by; null = the latest. */
  protected readonly sortDate = signal<string | null>(null);
  protected readonly sortIndex = computed(() => {
    const i = this.snapshots().findIndex((s) => s.date === this.sortDate());
    return i >= 0 ? i : this.snapshots().length - 1;
  });

  protected readonly orgs = computed<OrgRow[]>(() => {
    const snaps = this.snapshots();
    const rows = new Map<string, OrgRow>();
    snaps.forEach((snap, i) => {
      for (const s of snap.systems) {
        let row = rows.get(s.orgId);
        if (!row) {
          row = {
            orgId: s.orgId,
            orgName: s.orgName,
            orgShort: s.orgShort,
            scores: snaps.map(() => null),
          };
          rows.set(s.orgId, row);
        }
        row.scores[i] = s.score;
      }
    });
    const at = this.sortIndex();
    return [...rows.values()].sort((a, b) => (b.scores[at] ?? -1) - (a.scores[at] ?? -1));
  });

  private readonly top = computed(() => this.best()[0]?.system.score ?? 0);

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

  /** The cell's shade: its share of the best score on the page. */
  protected shade(score: number | null): string | null {
    const share = this.top() > 0 ? (score ?? 0) / this.top() : 0;
    return `color-mix(in srgb, var(--accent) ${Math.round(share * 45)}%, transparent)`;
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
