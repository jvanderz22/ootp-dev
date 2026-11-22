import { Component, computed, effect, inject, untracked } from '@angular/core';
import { ActivatedRoute, NavigationEnd, Router, RouterOutlet } from '@angular/router';
import { DatePipe } from '@angular/common';
import { toSignal } from '@angular/core/rxjs-interop';
import { filter, map, startWith } from 'rxjs';

import { LeagueStore } from '../core/league-store';
import { LeagueSnapshotStore } from '../core/league-snapshot-store';
import { TradeListStore } from '../core/trade-list-store';
import { TabItem, TabsComponent } from './tabs';

@Component({
  selector: 'app-league-shell',
  imports: [RouterOutlet, DatePipe, TabsComponent],
  providers: [LeagueSnapshotStore, TradeListStore],
  template: `
    <header class="shell-head">
      <h1>{{ league()?.name ?? id() }}</h1>
      @if (snapshotChrome()) {
        <div class="bar">
          @if (store.snapshot(); as s) {
            @if (s.fetchedAt) {
              <span class="muted stamp" [title]="s.playerCount + ' players'"
                ><span class="long">Refreshed </span>{{ s.fetchedAt | date: 'MMM d, h:mm a' }}</span
              >
            }
          } @else if (!store.refreshing()) {
            <span class="muted">No snapshot yet</span>
          }
          <button
            class="primary refresh-btn"
            [disabled]="store.refreshing()"
            (click)="store.refresh()"
            aria-label="Refresh from StatsPlus"
            title="Refresh from StatsPlus"
          >
            <i class="pi pi-refresh" [class.pi-spin]="store.refreshing()"></i>
            <span class="lbl">{{ store.refreshing() ? 'Refreshing…' : 'Refresh' }}</span>
          </button>
        </div>
      }
    </header>

    <app-tabs [items]="tabs()" label="League" />

    @if (snapshotChrome()) {
      @if (store.notice()) { <p class="notice">{{ store.notice() }}</p> }

      @if (store.refreshing()) {
        <section class="refresh">
          <span class="spin" aria-hidden="true"></span>
          <div>
            <p class="phase">{{ store.phase() ?? 'Refreshing from StatsPlus…' }}</p>
            <p class="muted">
              Pulling the whole player pool and ranking it — a minute or two. This
              keeps running if you leave the page.
            </p>
          </div>
        </section>
      }

      @if (store.error()) { <p class="error">{{ store.error() }}</p> }
    }

    <div class="view"><router-outlet /></div>
  `,
  styles: `
    .shell-head {
      display: flex;
      align-items: center;
      gap: 12px;
      margin-bottom: 8px;
    }
    h1 {
      margin: 0;
      font-size: 20px;
      flex: 1 1 auto;
      min-width: 0;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }
    .bar {
      display: flex;
      align-items: center;
      gap: 10px;
      flex: none;
    }
    .stamp { white-space: nowrap; }
    .refresh-btn { display: inline-flex; align-items: center; gap: 8px; }
    .refresh-btn .pi { font-size: 13px; }
    .notice { color: var(--ok); }
    .view { margin-top: 14px; }
    /* phones: the timestamp drops its label and Refresh shrinks to its icon */
    @media (max-width: 640px) {
      .shell-head { gap: 8px; margin-bottom: 2px; }
      h1 { font-size: 18px; }
      .bar { gap: 8px; font-size: 13px; }
      .bar .long { display: none; }
      .refresh-btn { width: 40px; height: 36px; justify-content: center; padding: 0; }
      .refresh-btn .lbl { display: none; }
      .view { margin-top: 10px; }
    }
    .refresh {
      display: flex;
      gap: 12px;
      align-items: flex-start;
      padding: 14px 16px;
      margin: 12px 0;
      border: 1px solid var(--border);
      border-radius: 8px;
      background: var(--bg-elev, #f6f6f6);
    }
    .refresh .phase { margin: 0 0 4px; font-weight: 600; }
    .refresh .muted { margin: 0; }
    .spin {
      flex: none;
      width: 16px;
      height: 16px;
      margin-top: 2px;
      border: 2px solid var(--border);
      border-top-color: var(--accent);
      border-radius: 50%;
      animation: spin 0.8s linear infinite;
    }
    @keyframes spin { to { transform: rotate(360deg); } }
  `,
})
export class LeagueShellPage {
  private readonly route = inject(ActivatedRoute);
  private readonly router = inject(Router);
  private readonly leagues = inject(LeagueStore);
  protected readonly store = inject(LeagueSnapshotStore);
  private readonly tradeLists = inject(TradeListStore);

  protected readonly id = toSignal(
    this.route.paramMap.pipe(map((p) => p.get('id') ?? '')),
    { initialValue: this.route.snapshot.paramMap.get('id') ?? '' },
  );

  /** The snapshot bar / refresh panel belong to the snapshot-backed tabs -
   *  not Draft, whose classes are uploaded files. */
  private readonly onClassesTab = () =>
    /^\/league\/[^/]+\/(draft|classes)(\/|$)/.test(this.router.url.split('?')[0]);
  protected readonly snapshotChrome = toSignal(
    this.router.events.pipe(
      filter((e) => e instanceof NavigationEnd),
      startWith(null),
      map(() => !this.onClassesTab()),
    ),
    { initialValue: !this.onClassesTab() },
  );

  protected readonly league = computed(() =>
    this.leagues.leagues().find((lg) => lg.id === this.id()),
  );

  /** A league's sections (decided 2026-11-22, plans/roster-optimizer-plan.md
   *  "UI"): your org first, then the orgs ranked against each other (Roster
   *  WAR, plans/league-rosters-plan.md, and farm systems), the league's
   *  players, your trade lists and its draft classes. */
  protected readonly tabs = computed<TabItem[]>(() => {
    const base = ['/league', this.id()];
    return [
      { label: 'Org', link: [...base, 'org'] },
      { label: 'League', link: [...base, 'league'] },
      { label: 'Players', link: [...base, 'players'] },
      { label: 'Targets', link: [...base, 'targets'] },
      { label: 'Draft', link: [...base, 'draft'] },
    ];
  });

  constructor() {
    effect(() => {
      const id = this.id();
      if (id)
        untracked(() => {
          void this.store.init(id);
          void this.tradeLists.init(id);
        });
    });
  }
}
