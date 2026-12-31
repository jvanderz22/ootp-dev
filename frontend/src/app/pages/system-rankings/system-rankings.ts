import {
  Component,
  computed,
  effect,
  inject,
  signal,
  untracked,
} from '@angular/core';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import { DecimalPipe } from '@angular/common';

import { ApiService } from '../../core/api';
import { EngineService } from '../../core/engine';
import { LeagueSnapshotStore } from '../../core/league-snapshot-store';
import { LeagueStore } from '../../core/league-store';
import { OrgProspectSummary } from '../../core/api.types';
import { routeParam } from '../../core/route-param';
import { Viewport } from '../../core/viewport';
import { farmTabs } from '../farm-history/farm-tabs';
import { PlayerModalComponent } from '../player-modal';
import { TabsComponent } from '../tabs';

type SortKey = 'orgScore' | 'top10' | 'top50' | 'top100' | 'top250';

const COLUMNS: { key: SortKey; label: string }[] = [
  { key: 'orgScore', label: 'Score' },
  { key: 'top10', label: 'Top 10' },
  { key: 'top50', label: 'Top 50' },
  { key: 'top100', label: 'Top 100' },
  { key: 'top250', label: 'Top 250' },
];

/**
 * League → Farm Systems: every org's farm system ranked against each other by
 * the potential model, on its score or its count of top prospects. A row opens
 * to the org's best prospects (capped at 25 server-side), kept in
 * `?expanded=`; a prospect's name opens his card.
 *
 * Phones: the counts sit under the org, a prospect's position, age and level
 * under his name.
 *
 * Snapshot freshness + refresh live on the shared `LeagueSnapshotStore`
 * (rendered by `league-shell`); this page reads `store.snapshot()` and reloads
 * when it changes under it.
 */
@Component({
  selector: 'app-system-rankings',
  imports: [RouterLink, DecimalPipe, PlayerModalComponent, TabsComponent],
  templateUrl: './system-rankings.html',
  styleUrl: './system-rankings.scss',
})
export class SystemRankingsPage {
  private readonly api = inject(ApiService);
  private readonly route = inject(ActivatedRoute);
  private readonly router = inject(Router);
  private readonly leagues = inject(LeagueStore);
  protected readonly store = inject(LeagueSnapshotStore);
  protected readonly narrow = inject(Viewport).narrow;
  /** legacy scores in points, with no WAR to show */
  protected readonly v2 = inject(EngineService).engine() === 'v2';
  protected readonly columns = COLUMNS;

  protected readonly leagueId = routeParam(this.route, 'id');

  protected readonly tabs = computed(() => farmTabs(this.leagueId()));

  protected readonly orgs = signal<OrgProspectSummary[]>([]);
  protected readonly loading = signal(false);
  protected readonly error = signal<string | null>(null);

  /** Expanded org ids: in the URL, so back / reload keeps position. */
  protected readonly expanded = signal<Set<string>>(new Set());

  protected readonly myOrgId = computed(
    () => this.leagues.leagues().find((lg) => lg.id === this.leagueId())?.myOrgId ?? null,
  );

  protected readonly sort = signal<{ key: SortKey; asc: boolean }>({ key: 'orgScore', asc: false });

  /** The orgs as sorted, each with its rank by score. */
  protected readonly rows = computed(() => {
    const { key, asc } = this.sort();
    return this.orgs()
      .map((org, i) => ({ org, rank: i + 1 }))
      .sort((a, b) => (a.org[key] - b.org[key]) * (asc ? 1 : -1) || a.rank - b.rank);
  });

  private readonly topScore = computed(() => this.orgs()[0]?.orgScore ?? 0);

  private hydrated = false;
  private loadedFetchedAt: string | null | undefined = undefined;

  constructor() {
    effect(() => {
      const id = this.leagueId();
      if (id) untracked(() => void this.load(id));
    });
    effect(() => {
      const snap = this.store.snapshot();
      const refreshing = this.store.refreshing();
      if (refreshing) return;
      const id = untracked(() => this.leagueId());
      if (!id || untracked(() => this.loading())) return;
      if ((snap?.fetchedAt ?? null) === (this.loadedFetchedAt ?? null)) return;
      untracked(() => void this.load(id));
    });
  }

  protected isOpen(orgId: string): boolean {
    return this.expanded().has(orgId);
  }

  protected setSort(key: SortKey): void {
    const s = this.sort();
    this.sort.set(s.key === key ? { key, asc: !s.asc } : { key, asc: false });
  }

  protected ariaSort(key: SortKey): string | null {
    const s = this.sort();
    return s.key === key ? (s.asc ? 'ascending' : 'descending') : null;
  }

  protected barWidth(o: OrgProspectSummary): number {
    const top = this.topScore();
    return top > 0 ? (o.orgScore / top) * 100 : 0;
  }

  protected toggle(orgId: string): void {
    this.expanded.update((s) => {
      const next = new Set(s);
      next.has(orgId) ? next.delete(orgId) : next.add(orgId);
      return next;
    });
    this.syncUrl();
  }

  private hydrateFromUrl(): void {
    const p = this.route.snapshot.queryParamMap;
    this.expanded.set(new Set((p.get('expanded') ?? '').split(',').filter(Boolean)));
    this.hydrated = true;
  }

  private syncUrl(): void {
    void this.router.navigate([], {
      relativeTo: this.route,
      queryParams: { expanded: [...this.expanded()].join(',') || null },
      queryParamsHandling: 'merge',
      replaceUrl: true,
    });
  }

  private async load(id: string): Promise<void> {
    if (!this.hydrated) this.hydrateFromUrl();
    this.loading.set(true);
    this.error.set(null);
    try {
      const rows = await this.api.leagueOrgRankings(id);
      this.orgs.set(rows);
      this.loadedFetchedAt = this.store.snapshot()?.fetchedAt ?? null;
      // the fetch may have lazily computed the potential model — refresh flags
      if (!this.store.methodReady('potential')) {
        void this.store.refreshSnapshotMeta();
      }
      // drop expanded ids that are no longer present
      const orgIds = new Set(rows.map((o) => o.orgId));
      this.expanded.update((s) => new Set([...s].filter((x) => orgIds.has(x))));
    } catch (e) {
      this.error.set((e as Error).message);
      this.orgs.set([]);
    } finally {
      this.loading.set(false);
    }
  }
}
