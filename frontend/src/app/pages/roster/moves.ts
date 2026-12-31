import { Component, computed, effect, inject, signal, untracked } from '@angular/core';
import { ActivatedRoute } from '@angular/router';
import { DecimalPipe, NgTemplateOutlet } from '@angular/common';

import { ApiService } from '../../core/api';
import { RosterMove, RosterMoves, RosterPlayer } from '../../core/api.types';
import { LeagueSnapshotStore } from '../../core/league-snapshot-store';
import { routeParam } from '../../core/route-param';
import { Viewport } from '../../core/viewport';
import { PlayerModalComponent } from '../player-modal';

const SIDES: { side: RosterMove['side']; label: string }[] = [
  { side: 'hitters', label: 'Hitters' },
  { side: 'pitchers', label: 'Pitchers' },
];

/**
 * Org → Moves: the call-ups worth the most WAR to the active roster, one at
 * a time, each on top of the ones before (plans/roster-moves-plan.md). A
 * call-up displaces one of his own side - sent down in season, or out of the
 * best 26 in the offseason, when the MLB roster runs past 26.
 *
 * Phones: who he displaces sits under his name.
 */
@Component({
  selector: 'app-roster-moves',
  imports: [DecimalPipe, NgTemplateOutlet, PlayerModalComponent],
  template: `
    @if (error()) { <p class="error">{{ error() }}</p> }
    <app-player-modal #card [leagueId]="leagueId()" />

    <ng-template #outCell let-m>
      @if (m.out; as o) {
        <button type="button" class="name" [class.busy]="card.opening() === o.id" (click)="card.open(o)">{{ o.name }}</button>
      } @else { open spot }
    </ng-template>

    @if (loading() && !data()) { <p class="muted">Finding moves…</p> }
    @if (!loading() && !data() && !error() && !store.refreshing()) {
      <p class="muted">No snapshot yet — refresh from StatsPlus.</p>
    }

    @if (data(); as d) {
      <section class="summary" [class.stale]="loading()">
        <div class="total">
          <span class="war">{{ d.war | number: '1.1-1' }}</span>
          @if (d.moves.length) {
            <i class="pi pi-arrow-right arrow" aria-hidden="true"></i>
            <span class="war gain">{{ after() | number: '1.1-1' }}</span>
          }
          <span class="unit">WAR</span>
        </div>
        <span class="muted">Best 26 {{ d.bestWar | number: '1.1-1' }}</span>
      </section>
      @if (!d.moves.length) { <p class="muted">No moves</p> }
      @for (s of sides; track s.side) {
        @if (bySide()[s.side].length) {
          <section class="card">
            <header class="sec-head"><h3>{{ s.label }}</h3></header>
            <table class="rt">
              <thead>
                <tr>
                  <th class="n">#</th><th>In</th>
                  @if (!narrow()) { <th>Out</th> }
                  <th class="num">WAR</th>
                  @if (!narrow()) { <th class="num">Total</th> }
                </tr>
              </thead>
              <tbody>
                @for (m of bySide()[s.side]; track m.player.id; let i = $index) {
                  <tr>
                    <td class="n muted">{{ i + 1 }}</td>
                    <td class="player">
                      <span class="who">
                        <button type="button" class="name" [class.busy]="card.opening() === m.player.id" (click)="card.open(m.player)">{{ m.player.name }}</button>
                        @if (isMinors(m.player)) { <span class="lev">{{ m.player.level }}</span> }
                        @if (m.needsFortyMan) { <span class="chip" title="Needs a 40-man spot">40-man</span> }
                      </span>
                      @if (narrow()) { <span class="sub">for <ng-container *ngTemplateOutlet="outCell; context: { $implicit: m }" /></span> }
                    </td>
                    @if (!narrow()) { <td class="out"><ng-container *ngTemplateOutlet="outCell; context: { $implicit: m }" /></td> }
                    <td class="num net">+{{ m.war | number: '1.1-1' }}</td>
                    @if (!narrow()) { <td class="num muted">{{ m.total | number: '1.1-1' }}</td> }
                  </tr>
                }
              </tbody>
            </table>
          </section>
        }
      }
    }
  `,
  styles: `
    :host { display: block; max-width: 760px; }
    .summary { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 16px; margin-bottom: 6px; }
    .summary.stale { opacity: 0.6; }
    .total { display: flex; align-items: baseline; gap: 6px; }
    .war { font-size: 28px; font-weight: 700; font-variant-numeric: tabular-nums; }
    .war.gain { color: var(--ok); }
    .unit { font-weight: 600; color: var(--text-dim); }
    .arrow { align-self: center; color: var(--text-dim); font-size: 14px; }
    .card { padding: 12px 14px; margin-top: 14px; }
    .sec-head { margin-bottom: 6px; }
    h3 { margin: 0; font-size: 14px; font-weight: 600; }
    .rt { width: 100%; border-collapse: collapse; font-size: 13px; }
    .rt th { padding: 4px 6px; color: var(--text-dim); font-weight: 500; font-size: 12px; text-align: left; white-space: nowrap; }
    .rt td { padding: 6px; border-top: 1px solid var(--border); white-space: nowrap; vertical-align: middle; }
    .num { text-align: right !important; font-variant-numeric: tabular-nums; width: 1%; }
    .n { width: 1.5em; text-align: right !important; }
    .player { width: 60%; max-width: 0; }
    .out { width: 40%; max-width: 0; overflow: hidden; text-overflow: ellipsis; color: var(--text-dim); }
    .who { display: inline-flex; align-items: center; gap: 6px; max-width: 100%; }
    .name {
      max-width: 100%;
      padding: 0;
      border: none;
      background: none;
      color: inherit;
      font: inherit;
      text-align: left;
      overflow: hidden;
      text-overflow: ellipsis;
    }
    .name:hover:not(:disabled) { background: none; color: var(--accent); text-decoration: underline; }
    .name.busy { opacity: 0.5; }
    .lev, .chip {
      flex: none;
      padding: 0 5px;
      border-radius: 4px;
      font-size: 10px;
      font-weight: 700;
      line-height: 16px;
    }
    .lev { background: var(--accent); color: var(--accent-contrast); }
    .chip { border: 1px solid var(--tone-mid); color: var(--tone-mid); line-height: 14px; }
    .sub { display: block; color: var(--text-dim); font-size: 11px; line-height: 1.3; overflow: hidden; text-overflow: ellipsis; }
    td.net { color: var(--ok); font-weight: 600; }
    @media (max-width: 640px) {
      .war { font-size: 24px; }
      .card { padding: 10px 10px 6px; border-radius: 8px; }
      .rt { font-size: 14px; }
      .rt td { padding: 8px 4px; }
      .player { width: auto; }
    }
  `,
})
export class MovesPage {
  private readonly api = inject(ApiService);
  private readonly route = inject(ActivatedRoute);
  protected readonly store = inject(LeagueSnapshotStore);
  protected readonly narrow = inject(Viewport).narrow;

  protected readonly leagueId = routeParam(this.route, 'id');
  protected readonly orgId = routeParam(this.route, 'orgId');
  protected readonly sides = SIDES;

  protected readonly data = signal<RosterMoves | null>(null);
  protected readonly loading = signal(false);
  protected readonly error = signal<string | null>(null);

  protected readonly bySide = computed(() => {
    const moves = this.data()?.moves ?? [];
    return {
      hitters: moves.filter((m) => m.side === 'hitters'),
      pitchers: moves.filter((m) => m.side === 'pitchers'),
    };
  });

  /** The active roster's WAR with every move made. */
  protected readonly after = computed(() => {
    const d = this.data();
    return d ? d.war + d.moves.reduce((s, m) => s + m.war, 0) : 0;
  });

  private loadedKey: string | null = null;

  constructor() {
    effect(() => {
      const key = `${this.leagueId()}:${this.orgId()}:${this.store.snapshot()?.fetchedAt ?? ''}`;
      if (this.store.refreshing() || !this.leagueId() || !this.orgId()) return;
      if (key === this.loadedKey) return;
      this.loadedKey = key;
      untracked(() => void this.load());
    });
  }

  private async load(): Promise<void> {
    const [league, org] = [this.leagueId(), this.orgId()];
    this.loading.set(true);
    this.error.set(null);
    if (this.data()?.orgId !== org) this.data.set(null);
    try {
      const got = await this.api.rosterMoves(league, org);
      if (org === this.orgId()) this.data.set(got);
    } catch (e) {
      this.error.set((e as Error).message);
    } finally {
      this.loading.set(false);
    }
  }

  protected isMinors(p: RosterPlayer): boolean {
    return !!p.level && p.level !== 'MLB';
  }
}
