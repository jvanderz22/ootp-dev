import { Component, inject, input, signal } from '@angular/core';
import { DialogModule } from 'primeng/dialog';

import { ApiService } from '../core/api';
import { RankedPlayer } from '../core/api.types';
import { abbreviatePlayerName } from '../core/player-stats';
import { TradeListStore } from '../core/trade-list-store';
import { PlayerDetailCardComponent } from './class-view/player-detail-card';
import { PlayerCompareComponent } from './player-compare';

/**
 * A player's card in a modal (full screen on a phone), for the pages that
 * list players without ranking them: `card.open({ id, name })` looks up his
 * row in the current ranking, and `card.show(player)` opens a ranking row the
 * page already holds. Its Compare button holds a first pick in a bar
 * at the bottom while a second player's card is opened.
 */
@Component({
  selector: 'app-player-modal',
  imports: [DialogModule, PlayerDetailCardComponent, PlayerCompareComponent],
  template: `
    @if (error()) { <p class="error">{{ error() }}</p> }

    <p-dialog
      [visible]="!!player()"
      (visibleChange)="!$event && close()"
      [modal]="true"
      [dismissableMask]="true"
      [draggable]="false"
      [resizable]="false"
      [blockScroll]="true"
      [header]="player()?.name ?? ''"
      styleClass="player-dialog"
    >
      @if (player(); as p) {
        <app-player-detail-card
          [player]="p"
          [showName]="false"
          [canEditRank]="false"
          [tradeStore]="tradeStore"
        />
      }
      <ng-template #footer>
        @if (player(); as p) {
          <div class="panel-actions">
            @if (isPicked(p)) {
              <button type="button" (click)="compareFrom(p)">Remove from compare</button>
            } @else if (picks().length === 1) {
              <button type="button" class="primary" (click)="compareFrom(p)">
                Compare with {{ shortName(picks()[0]) }}
              </button>
            } @else {
              <button type="button" (click)="compareFrom(p)">⇄ Compare…</button>
            }
          </div>
        }
      </ng-template>
    </p-dialog>

    @if (picks().length) {
      <div class="compare-bar">
        @for (p of picks(); track p.id) {
          <span class="chip">
            {{ shortName(p) }}
            <button type="button" class="chip-x" (click)="unpick(p)" title="Remove">×</button>
          </span>
        }
        @if (picks().length === 2) {
          <button type="button" class="primary" (click)="comparing.set(true)">Compare</button>
        } @else {
          <span class="muted">+ another player</span>
        }
        <button type="button" (click)="clear()">Clear</button>
      </div>
    }

    <app-player-compare
      [a]="picks()[0] ?? null"
      [b]="picks()[1] ?? null"
      [visible]="comparing()"
      (closed)="comparing.set(false)"
    />
  `,
  styleUrl: './player-modal.scss',
})
export class PlayerModalComponent {
  private readonly api = inject(ApiService);
  protected readonly tradeStore = inject(TradeListStore);

  readonly leagueId = input.required<string>();

  /** The id being looked up, for its name to show as busy. */
  readonly opening = signal<string | null>(null);
  protected readonly player = signal<RankedPlayer | null>(null);
  protected readonly error = signal<string | null>(null);

  async open(p: { id: string; name: string }): Promise<void> {
    if (this.opening()) return;
    this.opening.set(p.id);
    this.error.set(null);
    try {
      const row = await this.api.leagueSnapshotPlayer(this.leagueId(), 'overall', p.id);
      if (row) this.player.set(row);
      else this.error.set(`${p.name} isn't in the current ranking.`);
    } catch (e) {
      this.error.set((e as Error).message);
    } finally {
      this.opening.set(null);
    }
  }

  show(p: RankedPlayer): void {
    this.error.set(null);
    this.player.set(p);
  }

  protected close(): void {
    this.player.set(null);
  }

  // ------------------------------------------------------------------ compare
  protected readonly picks = signal<RankedPlayer[]>([]);
  protected readonly comparing = signal(false);

  protected isPicked(p: RankedPlayer): boolean {
    return this.picks().some((x) => x.id === p.id);
  }

  protected compareFrom(p: RankedPlayer): void {
    if (this.isPicked(p)) {
      this.unpick(p);
      return;
    }
    const second = this.picks().length === 1;
    this.picks.set([...this.picks(), p].slice(-2));
    this.close();
    if (second) this.comparing.set(true);
  }

  protected unpick(p: RankedPlayer): void {
    this.picks.set(this.picks().filter((x) => x.id !== p.id));
  }

  protected clear(): void {
    this.picks.set([]);
    this.comparing.set(false);
  }

  protected shortName(p: RankedPlayer): string {
    return abbreviatePlayerName(p.name);
  }
}
