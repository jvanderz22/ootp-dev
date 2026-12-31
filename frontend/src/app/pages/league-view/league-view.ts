import {
  Component,
  DestroyRef,
  computed,
  effect,
  inject,
  signal,
  untracked,
} from '@angular/core';
import { ActivatedRoute, Router } from '@angular/router';
import { DecimalPipe } from '@angular/common';

import { ApiService } from '../../core/api';
import { LeagueSnapshotStore } from '../../core/league-snapshot-store';
import { POLL_GRACE_MS, POLL_MS, sleep } from '../../core/poll';
import { TradeListStore } from '../../core/trade-list-store';
import {
  LeagueGroupBy,
  OrgProspectSummary,
  RANKED_PAGE_SIZE,
  RankedPlayer,
  RankedQuery,
} from '../../core/api.types';
import { DEFAULT_SORT, POSITION_ORDER } from '../../core/ranked-columns';
import { paramsToQuery, queryToParams } from '../../core/table-url';
import { routeParam } from '../../core/route-param';
import { RankedTableComponent } from '../class-view/ranked-table';

type Method = 'overall' | 'potential';

const METHOD_LABELS: Record<Method, string> = { overall: 'Current', potential: 'Prospects' };

function defaultQuery(): RankedQuery {
  return {
    view: 'modeled',
    search: '',
    positions: [],
    bestPositions: [],
    batHands: [],
    throwHands: [],
    teams: [],
    levels: [],
    hideDrafted: false,
    rule5Only: false,
    numericFilters: [],
    sortField: DEFAULT_SORT.modeled.field,
    sortOrder: DEFAULT_SORT.modeled.order,
  };
}

/**
 * A ranked table of the league snapshot: the whole league (Players → Current /
 * Prospects) or one org (Org → Players / Prospects). Which model and whose
 * players come from the route (`data.method`, `data.scope`, and `:orgId`), so
 * each view is a tab with its own URL rather than a toggle. Fetch / filter /
 * sort / infinite scroll mirror `class-view.ts`, against
 * `leagueSnapshotPlayers`, reusing the class-view ranked table.
 *
 * Snapshot freshness, the manual refresh, and the progress panel live on the
 * shared `LeagueSnapshotStore` (rendered by `league-shell`); this page reads
 * `store.snapshot()` / `store.refreshing()` and reloads when the snapshot
 * changes under it.
 */
@Component({
  selector: 'app-league-view',
  imports: [RankedTableComponent, DecimalPipe],
  template: `
    @if (scoring(); as line) {
      <p class="notice">{{ line }}…</p>
    } @else if (methodNotReady() && !store.refreshing()) {
      <p class="notice">
        {{ methodLabel() }} hasn't been scored for this snapshot yet — it'll take
        about a minute the first time.
      </p>
    }
    @if (error()) { <p class="error">{{ error() }}</p> }

    @if (system(); as sys) {
      <p class="system muted">
        <strong>#{{ sys.rank }}</strong> system ·
        {{ sys.org.orgScore | number: '1.1-1' }} ·
        {{ sys.org.top100 }} top-100 · {{ sys.org.prospectCount }} prospects
      </p>
    }

    @if (store.snapshot() && !store.refreshing()) {
      <app-ranked-table
        [rows]="rows()"
        [totalRecords]="totalRecords()"
        [positions]="positionOptions"
        [teams]="[]"
        [levels]="levels()"
        [context]="'league'"
        [loading]="loading()"
        [loadingMore]="loadingMore()"
        [hasMore]="hasMore()"
        [resetToken]="resetToken()"
        [classKey]="tableKey()"
        [initialQuery]="queryState()"
        [tradeStore]="tradeStore"
        (queryChange)="onQueryChange($event)"
        (loadMore)="onLoadMore()"
      />
    }
  `,
  styles: `
    .notice { color: var(--ok); }
    .system { margin: 0 0 8px; font-size: 13px; }
    .system strong { color: var(--text); }
  `,
})
export class LeagueViewPage {
  private readonly api = inject(ApiService);
  private readonly route = inject(ActivatedRoute);
  private readonly router = inject(Router);
  protected readonly store = inject(LeagueSnapshotStore);
  protected readonly tradeStore = inject(TradeListStore);

  protected readonly positionOptions = POSITION_ORDER;

  protected readonly leagueId = routeParam(this.route, 'id');
  /** Org → Players / Prospects: the org in the URL; '' on the league's tabs */
  private readonly routeOrg = routeParam(this.route, 'orgId');
  private readonly data = this.route.snapshot.data as { method?: Method; scope?: 'league' | 'org' };
  protected readonly method = signal<Method>(this.data.method ?? 'overall');
  protected readonly scope = this.data.scope ?? 'league';
  protected readonly orgId = computed(() => (this.scope === 'org' ? this.routeOrg() || null : null));

  protected readonly apiGroupBy = computed<LeagueGroupBy>(() =>
    this.scope === 'org' ? 'ORG' : 'LEAGUE',
  );
  protected readonly apiGroupId = computed(() => this.orgId());

  protected readonly levels = signal<string[]>([]);
  /** Org → Prospects: where the org's farm ranks */
  protected readonly system = signal<{ rank: number; org: OrgProspectSummary } | null>(null);

  /** The chosen ranking's model hasn't been scored for this snapshot yet — the
   *  first open will compute it (a minute or so). */
  protected readonly methodNotReady = computed(
    () => !this.store.methodReady(this.method()),
  );
  protected readonly methodLabel = computed(() => METHOD_LABELS[this.method()]);

  /** While a load re-scores the chosen ranking server-side, its running line
   *  ("Scoring Prospects — 3,000 of 10,892 players"). */
  protected readonly scoring = signal<string | null>(null);

  protected readonly rows = signal<RankedPlayer[]>([]);
  protected readonly totalRecords = signal(0);
  protected readonly loading = signal(false);
  protected readonly loadingMore = signal(false);
  protected readonly error = signal<string | null>(null);

  protected readonly queryState = signal<RankedQuery>(defaultQuery());
  protected readonly resetToken = signal(0);

  protected readonly hasMore = computed(() => this.rows().length < this.totalRecords());
  protected readonly tableKey = computed(
    () =>
      `${this.leagueId()}:${this.method()}:${this.apiGroupBy()}:${this.apiGroupId() ?? ''}`,
  );

  private destroyed = false;
  private hydrated = false;
  /** `fetchedAt` of the snapshot the current rows were loaded against — so a
   *  refresh landing under us triggers exactly one reload, not a loop. */
  private loadedFetchedAt: string | null | undefined = undefined;

  constructor() {
    inject(DestroyRef).onDestroy(() => (this.destroyed = true));
    effect(() => {
      const id = this.leagueId();
      this.orgId(); // another org in the picker reloads
      if (id) untracked(() => void this.load(id));
    });
    // Reload when the shared snapshot changes under us (manual/auto refresh
    // finished). The first settle from `store.init()` matches what `load()`
    // already fetched, so it no-ops on the `loadedFetchedAt` guard.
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

  private hydrateFromUrl(): void {
    this.queryState.set(paramsToQuery(this.route.snapshot.queryParamMap));
    this.hydrated = true;
  }

  private syncUrl(replace = true): void {
    void this.router.navigate([], {
      relativeTo: this.route,
      queryParams: queryToParams(this.queryState()),
      replaceUrl: replace,
    });
  }

  /** Full load for a league (route change or after a refresh): org/team facets
   *  and the first batch for the current method/grouping. Snapshot freshness /
   *  re-attach is the shell's `LeagueSnapshotStore`, not this. */
  private async load(id: string): Promise<void> {
    if (!this.hydrated) this.hydrateFromUrl();
    this.loading.set(true);
    this.error.set(null);
    this.system.set(null);
    try {
      const d = await this.whileScoring(
        id,
        this.api.leagueViewDetail(
          id,
          this.method(),
          this.apiGroupBy(),
          this.apiGroupId(),
          this.queryState(),
        ),
      );
      // The server served this against the on-disk snapshot; record its
      // `fetchedAt` so `store.init()`'s priming set no-ops but a later refresh
      // (new `fetchedAt`) triggers exactly one reload.
      this.loadedFetchedAt = d.snapshot?.fetchedAt ?? null;
      this.levels.set(d.levels);
      this.rows.set(d.page.rows);
      this.totalRecords.set(d.page.totalRecords);
      this.resetToken.update((v) => v + 1);
      // that fetch may have lazily computed the model — refresh the ready flags
      if (d.snapshot && !d.snapshot.rankedMethods.includes(this.method())) {
        void this.store.refreshSnapshotMeta();
      }
    } catch (e) {
      this.error.set((e as Error).message);
      this.rows.set([]);
      this.totalRecords.set(0);
    } finally {
      this.loading.set(false);
    }
    // after the table: the farm rank needs every org's rows, a slow build on a
    // cold server that would hold the table up
    void this.loadSystem(id);
  }

  /** Await `request`, and if it's still out after a second (the server is
   *  re-scoring the ranking), poll the scoring progress into `scoring` until
   *  it settles. */
  private async whileScoring<T>(id: string, request: Promise<T>): Promise<T> {
    let settled = false;
    const method = this.method();
    const poll = async () => {
      await sleep(POLL_GRACE_MS);
      while (!settled && !this.destroyed) {
        const line = await this.api.leagueScoringProgress(id, method).catch(() => null);
        if (settled) break;
        if (line) this.scoring.set(line);
        await sleep(POLL_MS);
      }
    };
    void poll();
    try {
      return await request;
    } finally {
      settled = true;
      this.scoring.set(null);
    }
  }

  private async resetAndFetch(): Promise<void> {
    if (!this.store.snapshot()) return;
    this.loading.set(true);
    this.error.set(null);
    try {
      const wasNotReady = this.methodNotReady();
      const batch = await this.whileScoring(
        this.leagueId(),
        this.api.leagueSnapshotPlayersPage(
          this.leagueId(),
          this.method(),
          this.apiGroupBy(),
          this.apiGroupId(),
          this.queryState(),
          0,
        ),
      );
      this.rows.set(batch.rows);
      this.totalRecords.set(batch.totalRecords);
      this.resetToken.update((v) => v + 1);
      if (wasNotReady) {
        // that fetch just computed the model — refresh the "ready" flags
        await this.store.refreshSnapshotMeta();
      }
    } catch (e) {
      this.error.set((e as Error).message);
    } finally {
      this.loading.set(false);
    }
  }

  protected async onLoadMore(): Promise<void> {
    if (this.loading() || this.loadingMore() || !this.hasMore()) return;
    this.loadingMore.set(true);
    this.error.set(null);
    try {
      const nextPage = Math.floor(this.rows().length / RANKED_PAGE_SIZE);
      const batch = await this.api.leagueSnapshotPlayersPage(
        this.leagueId(),
        this.method(),
        this.apiGroupBy(),
        this.apiGroupId(),
        this.queryState(),
        nextPage,
      );
      this.rows.update((rs) => [...rs, ...batch.rows]);
      this.totalRecords.set(batch.totalRecords);
    } catch (e) {
      this.error.set((e as Error).message);
    } finally {
      this.loadingMore.set(false);
    }
  }

  protected async onQueryChange(q: RankedQuery): Promise<void> {
    this.queryState.set(q);
    this.syncUrl();
    await this.resetAndFetch();
  }

  /** Org → Prospects: the org's farm rank, off the System rankings. */
  private async loadSystem(id: string): Promise<void> {
    const org = this.orgId();
    if (this.scope !== 'org' || this.method() !== 'potential' || !org) {
      this.system.set(null);
      return;
    }
    try {
      const orgs = await this.api.leagueOrgRankings(id);
      const i = orgs.findIndex((o) => o.orgId === org);
      this.system.set(i >= 0 ? { rank: i + 1, org: orgs[i] } : null);
    } catch {
      this.system.set(null);
    }
  }
}
