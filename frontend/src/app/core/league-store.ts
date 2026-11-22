import { Injectable, inject, signal } from '@angular/core';
import { ApiService } from './api';
import { League } from './api.types';

@Injectable({ providedIn: 'root' })
export class LeagueStore {
  private readonly api = inject(ApiService);
  readonly leagues = signal<League[]>([]);
  readonly loading = signal(false);
  readonly error = signal<string | null>(null);
  private loaded: Promise<void> | null = null;

  async reload(): Promise<void> {
    this.loading.set(true);
    this.error.set(null);
    const run = (async () => {
      try {
        this.leagues.set(await this.api.leagues());
      } catch (e) {
        this.error.set((e as Error).message);
      } finally {
        this.loading.set(false);
      }
    })();
    this.loaded = run;
    return run;
  }

  /** The leagues, loading them once if nothing has yet (route guards run
   *  before the app shell's first load lands). */
  async ensureLoaded(): Promise<League[]> {
    if (!this.loaded) void this.reload();
    await this.loaded;
    return this.leagues();
  }

  /** Set (or with null, clear) the user's org in a league. */
  async setMyOrg(leagueId: string, orgId: string | null): Promise<void> {
    const updated = await this.api.updateLeague({ id: leagueId, myOrgId: orgId ?? '' });
    this.leagues.update((ls) =>
      ls.map((lg) => (lg.id === leagueId ? { ...lg, myOrgId: updated.myOrgId } : lg)),
    );
  }
}
