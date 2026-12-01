import { Component, computed, effect, inject, signal, untracked } from '@angular/core';
import { ActivatedRoute, RouterLink } from '@angular/router';
import { DecimalPipe, NgTemplateOutlet, PercentPipe } from '@angular/common';
import { DrawerModule } from 'primeng/drawer';

import { ApiService } from '../../core/api';
import { RankedPlayer, Roster, RosterArm, RosterBench, RosterLineup, RosterOrder, RosterPlayer } from '../../core/api.types';
import { LeagueSnapshotStore } from '../../core/league-snapshot-store';
import { routeParam } from '../../core/route-param';
import { abbreviatePlayerName } from '../../core/player-stats';
import { TradeListStore } from '../../core/trade-list-store';
import { Viewport } from '../../core/viewport';
import { PlayerDetailCardComponent } from '../class-view/player-detail-card';
import { PlayerCompareComponent } from '../player-compare';
import { TabItem, TabsComponent } from '../tabs';

const HAND_TABS: TabItem[] = [
  { label: 'vs RHP', value: 'vR' },
  { label: 'vs LHP', value: 'vL' },
];

/**
 * Org → Best 26: the org's best 26 on current ratings, its whole org (minors
 * included) as the pool (plans/roster-optimizer-plan.md, "The Roster page").
 * Org → Active: the active roster as it stands, deployed the same way, with
 * the club's injured; the call-ups are the org's other available players
 * (plans/roster-moves-plan.md).
 * The two lineups, a bench covering the rest days, the rotation, the bullpen
 * by leverage, and the next man up at each spot. A minor leaguer carries his
 * level as a badge, so a call-up stands out; a row opens the player's card.
 *
 * Phones: the lineups are two tabs, and each table keeps its key columns with
 * the rest on a line under the name.
 *
 * Each lineup expands to its top five orders, searched when it's opened
 * (never ahead of time, never cached): runs a season against the lineup's
 * order, each slot that differs from it marked.
 */
@Component({
  selector: 'app-roster',
  imports: [DecimalPipe, PercentPipe, NgTemplateOutlet, RouterLink, DrawerModule, PlayerDetailCardComponent, PlayerCompareComponent, TabsComponent],
  host: { '(document:click)': 'closeTip()' },
  templateUrl: './roster.html',
  styleUrl: './roster.scss',
})
export class RosterPage {
  private readonly api = inject(ApiService);
  private readonly route = inject(ActivatedRoute);
  protected readonly store = inject(LeagueSnapshotStore);
  protected readonly tradeStore = inject(TradeListStore);
  protected readonly narrow = inject(Viewport).narrow;

  protected readonly leagueId = routeParam(this.route, 'id');
  protected readonly orgId = routeParam(this.route, 'orgId');
  /** Best 26 (the whole org, the injured left off) or Active (the active roster), by route */
  protected readonly view: 'forty' | 'best' | 'active' = this.route.snapshot.data['view'] ?? 'best';

  protected readonly roster = signal<Roster | null>(null);
  protected readonly loading = signal(false);
  protected readonly error = signal<string | null>(null);

  protected readonly handTabs = HAND_TABS;
  protected readonly hand = signal<'vR' | 'vL'>('vR');
  /** Both lineups side by side, or the picked one on a phone. */
  protected readonly lineups = computed(() => {
    const all = this.roster()?.lineups ?? [];
    return this.narrow() ? all.filter((l) => l.hand === this.hand()) : all;
  });

  /** Each open lineup's top five orders: null while they're searched. */
  protected readonly topOrders = signal<Partial<Record<'vR' | 'vL', RosterOrder[] | null>>>({});

  protected ordersFor(hand: 'vR' | 'vL'): RosterOrder[] | null | undefined {
    return this.topOrders()[hand];
  }

  protected topOpen(hand: 'vR' | 'vL'): boolean {
    return hand in this.topOrders();
  }

  /** Open a lineup's top five (searched afresh each time), or close it. */
  protected async toggleTop(hand: 'vR' | 'vL'): Promise<void> {
    const { [hand]: _, ...rest } = this.topOrders();
    if (this.topOpen(hand)) {
      this.topOrders.set(rest);
      return;
    }
    this.error.set(null);
    this.topOrders.set({ ...rest, [hand]: null });
    const org = this.orgId();
    try {
      const got = await this.api.rosterOrders(this.leagueId(), org, this.view, hand);
      if (org === this.orgId() && this.topOpen(hand)) this.topOrders.update((t) => ({ ...t, [hand]: got ?? [] }));
    } catch (e) {
      this.error.set((e as Error).message);
      this.topOrders.update(({ [hand]: _, ...t }) => t);
    }
  }

  /** Whether an order puts someone else in this slot than the lineup does. */
  protected moved(l: RosterLineup, s: RosterOrder['spots'][number]): boolean {
    return l.spots[s.order - 1]?.player.id !== s.player.id;
  }

  /** Runs a season against the lineup's order: +0.4, −0.2, 0.0. */
  protected signed(x: number): string {
    return x > 0.05 ? `+${x.toFixed(1)}` : x < -0.05 ? `−${(-x).toFixed(1)}` : '0.0';
  }

  protected lastName(name: string): string {
    return name.split(' ').slice(-1)[0];
  }

  /** The card's player, and the one being looked up for it. */
  protected readonly panelPlayer = signal<RankedPlayer | null>(null);
  protected readonly opening = signal<string | null>(null);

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
    if (this.roster()?.orgId !== org) this.roster.set(null);
    this.topOrders.set({});
    try {
      const r = await this.api.roster(league, org, this.view);
      if (org === this.orgId()) this.roster.set(r);
    } catch (e) {
      this.error.set((e as Error).message);
    } finally {
      this.loading.set(false);
    }
  }

  /** A reliever's leverage and lefty share, under his name on a phone. */
  protected penLine(a: RosterArm): string {
    return `LI ${(a.leverage ?? 0).toFixed(2)} · ${Math.round((a.lhbShare ?? 0) * 100)}% LHB · ${this.eraSplit(a)}`;
  }

  /** ERA vR/vL, "3.63/4.16"; empty without one. */
  protected eraSplit(a: { eraVr: number | null; eraVl: number | null }): string {
    return a.eraVr == null || a.eraVl == null ? '' : `${a.eraVr.toFixed(2)}/${a.eraVl.toFixed(2)}`;
  }

  /** A phone's line under the name: its parts that are there, joined. */
  protected subLine(...parts: (string | null | undefined)[]): string | null {
    return parts.filter(Boolean).join(' · ') || null;
  }

  /** A bench role's tooltip: the positions he covers, then the rest days he
   *  takes at each. */
  protected coverage(b: RosterBench): string {
    const lines = [b.covers.join(' ') || '—'];
    if (b.backups.length) {
      lines.push(`Rest: ${b.backups.map((x) => `${x.position} ${x.days}`).join(', ')}`);
    }
    return lines.join('\n');
  }

  /** The bench role whose tooltip is open (tap; phones have no hover). */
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

  /** A rate stat the baseball way: .364, not 0.364. */
  protected rate(x: number | null): string {
    return x == null ? '' : x.toFixed(3).replace(/^0(?=\.)/, '');
  }

  protected isMinors(p: RosterPlayer): boolean {
    return !!p.level && p.level !== 'MLB';
  }

  /** Open a player's card: his row in the org's current ranking. */
  protected async open(p: RosterPlayer): Promise<void> {
    if (this.opening()) return;
    this.opening.set(p.id);
    this.error.set(null);
    try {
      const row = await this.api.leagueSnapshotPlayer(this.leagueId(), 'overall', p.id);
      if (row) this.panelPlayer.set(row);
      else this.error.set(`${p.name} isn't in the current ranking.`);
    } catch (e) {
      this.error.set((e as Error).message);
    } finally {
      this.opening.set(null);
    }
  }

  protected closePanel(): void {
    this.panelPlayer.set(null);
  }

  // ------------------------------------------------------------------ compare
  /** The panel's compare picks: the first waits in the bar while another
   *  player's card is opened; picking him opens the comparison. */
  protected readonly compareSel = signal<RankedPlayer[]>([]);
  protected readonly compareOpen = signal(false);

  protected isPicked(p: RankedPlayer): boolean {
    return this.compareSel().some((x) => x.id === p.id);
  }

  protected compareFromPanel(p: RankedPlayer): void {
    if (this.isPicked(p)) {
      this.unpick(p);
      return;
    }
    const pending = this.compareSel().length === 1;
    this.compareSel.set([...this.compareSel(), p].slice(-2));
    this.closePanel();
    if (pending) this.compareOpen.set(true);
  }

  protected unpick(p: RankedPlayer): void {
    this.compareSel.set(this.compareSel().filter((x) => x.id !== p.id));
  }

  protected clearCompare(): void {
    this.compareSel.set([]);
    this.compareOpen.set(false);
  }

  protected shortName(p: RankedPlayer): string {
    return abbreviatePlayerName(p.name);
  }
}
