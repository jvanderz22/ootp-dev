import { Component, computed, effect, inject, OnDestroy, signal, untracked } from '@angular/core';
import { ActivatedRoute, RouterLink } from '@angular/router';
import { DecimalPipe } from '@angular/common';

import { ApiService } from '../../core/api';
import { LeagueSeason, SeasonTeam } from '../../core/api.types';
import { LeagueSnapshotStore } from '../../core/league-snapshot-store';
import { LeagueStore } from '../../core/league-store';
import { POLL_GRACE_MS, POLL_MS, sleep } from '../../core/poll';
import { routeParam } from '../../core/route-param';
import { Viewport } from '../../core/viewport';

interface Division {
  league: string;
  name: string;
  teams: SeasonTeam[];
}

/** "43.2", "<0.1" (a chance, not none), "—" (none in any sim) */
const pct = (p: number) => (p <= 0 ? '—' : p < 0.001 ? '<0.1' : (p * 100).toFixed(1));

/**
 * League → Standings: the season sim (plans/season-sim-plan.md). Each club's
 * record so far, its projected final record with a 10th-90th percentile
 * range of wins, its runs, its best 26 WAR (total, hitters, pitchers; the
 * Roster WAR page's solve the run was on), and its odds of the division, the playoffs, a
 * bye (formats with byes), the pennant and the title - by league and
 * division, most projected wins first.
 *
 * It runs on the Simulate button (it may solve the league's best 26 first,
 * and pulls the season's games and schedule from StatsPlus): until then the
 * last run shows, stale, or nothing. A run in flight is picked up on load.
 *
 * Phones: nicknames; the record so far, the range and WAR under the club;
 * no runs, WAR split, bye or pennant.
 */
@Component({
  selector: 'app-standings',
  imports: [DecimalPipe, RouterLink],
  templateUrl: './standings.html',
  styleUrl: './standings.scss',
})
export class StandingsPage implements OnDestroy {
  private readonly api = inject(ApiService);
  private readonly route = inject(ActivatedRoute);
  private readonly leagues = inject(LeagueStore);
  protected readonly store = inject(LeagueSnapshotStore);
  protected readonly narrow = inject(Viewport).narrow;

  protected readonly leagueId = routeParam(this.route, 'id');

  protected readonly data = signal<LeagueSeason | null>(null);
  protected readonly loading = signal(false);
  protected readonly running = signal(false);
  protected readonly error = signal<string | null>(null);
  protected readonly progress = signal<string | null>(null);

  protected readonly myOrgId = computed(
    () => this.leagues.leagues().find((lg) => lg.id === this.leagueId())?.myOrgId ?? null,
  );

  /** The clubs by division, in the server's (OOTP's) order. */
  protected readonly divisions = computed<Division[]>(() => {
    const out: Division[] = [];
    for (const t of this.data()?.teams ?? []) {
      const last = out[out.length - 1];
      if (last && last.league === t.league && last.name === t.division) last.teams.push(t);
      else out.push({ league: t.league, name: t.division, teams: [t] });
    }
    return out;
  });

  /** Games banked: the record so far is worth a column. */
  protected readonly started = computed(() => (this.data()?.played ?? 0) > 0);
  protected readonly byes = computed(() => (this.data()?.format?.byes ?? 0) > 0);
  /** The best 26 WAR the run was on is stored: its columns show. */
  protected readonly war = computed(() => (this.data()?.teams ?? []).some((t) => t.war != null));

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
      const got = await this.api.leagueSeason(id);
      if (id !== this.leagueId()) return;
      this.data.set(got);
      // a run already going: wait on it with its progress line
      if (got?.stale && !this.running()) {
        const line = await this.api.leagueScoringProgress(id, 'season').catch(() => null);
        if (line && id === this.leagueId()) void this.simulate();
      }
    } catch (e) {
      this.error.set((e as Error).message);
    } finally {
      this.loading.set(false);
    }
  }

  protected async simulate(): Promise<void> {
    const id = this.leagueId();
    if (this.running()) return;
    this.running.set(true);
    this.error.set(null);
    let settled = false;
    const poll = async () => {
      await sleep(POLL_GRACE_MS);
      while (!settled && !this.destroyed) {
        const line = await this.api.leagueScoringProgress(id, 'season').catch(() => null);
        if (settled) break;
        if (line) this.progress.set(line);
        await sleep(POLL_MS);
      }
    };
    void poll();
    try {
      const got = await this.api.simulateSeason(id);
      if (id === this.leagueId()) this.data.set(got);
    } catch (e) {
      this.error.set((e as Error).message);
    } finally {
      settled = true;
      this.progress.set(null);
      this.running.set(false);
    }
  }

  protected readonly pct = pct;

  protected orgLink(t: SeasonTeam): unknown[] {
    return ['/league', this.leagueId(), 'org', t.orgId, 'roster', 'org'];
  }
}
