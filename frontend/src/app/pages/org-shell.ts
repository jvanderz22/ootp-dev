import { Component, computed, effect, inject, signal, untracked } from '@angular/core';
import { ActivatedRoute, Router, RouterOutlet } from '@angular/router';

import { ApiService } from '../core/api';
import { LeagueTeam } from '../core/api.types';
import { LeagueStore } from '../core/league-store';
import { routeParam } from '../core/route-param';
import { TabItem, TabsComponent } from './tabs';

/**
 * Org: one org's hub - its optimal 26 (Roster), its players on current
 * ratings, and its prospects. Any org, your own by default: another team's
 * roster shows what it needs. The picker switches org and keeps the sub-tab;
 * the star makes the shown org yours (the default for the Org tab and the
 * league's landing page).
 */
@Component({
  selector: 'app-org-shell',
  imports: [RouterOutlet, TabsComponent],
  template: `
    <div class="org-head">
      <select
        class="picker"
        aria-label="Org"
        [value]="orgId()"
        (change)="pick($any($event.target).value)"
      >
        @if (!orgs().length) {
          <option value="">Loading orgs…</option>
        } @else if (!orgId()) {
          <option value="">Pick an org…</option>
        }
        @for (o of orgs(); track o.id) {
          <option [value]="o.id" [selected]="o.id === orgId()">{{ o.name }}</option>
        }
      </select>
      @if (orgId()) {
        <button
          type="button"
          class="star"
          [class.on]="isMine()"
          [disabled]="saving()"
          [attr.aria-pressed]="isMine()"
          [title]="isMine() ? 'Your org' : 'Make this your org'"
          (click)="toggleMine()"
        >
          <i class="pi" [class.pi-star-fill]="isMine()" [class.pi-star]="!isMine()"></i>
          <span class="lbl">{{ isMine() ? 'My org' : 'Set as my org' }}</span>
        </button>
      }
    </div>
    @if (error()) { <p class="error">{{ error() }}</p> }

    @if (orgId()) {
      <app-tabs level="sub" [items]="tabs()" label="Org" />
      <div class="view"><router-outlet /></div>
    } @else if (orgs().length) {
      <p class="muted">Pick an org, then star it to make it yours.</p>
    }
  `,
  styles: `
    .org-head {
      display: flex;
      align-items: center;
      gap: 8px;
      margin-bottom: 10px;
    }
    .picker { min-width: 0; max-width: 320px; flex: 0 1 320px; font-weight: 600; }
    .star { display: inline-flex; align-items: center; gap: 6px; flex: none; }
    .star.on { color: var(--accent); border-color: var(--accent); }
    .star .pi { font-size: 13px; }
    .view { margin-top: 12px; }
    @media (max-width: 640px) {
      .picker { flex: 1 1 auto; max-width: none; min-height: 40px; }
      .star { width: 40px; height: 40px; justify-content: center; padding: 0; }
      .star .lbl { display: none; }
      .view { margin-top: 10px; }
    }
  `,
})
export class OrgShellPage {
  private readonly api = inject(ApiService);
  private readonly route = inject(ActivatedRoute);
  private readonly router = inject(Router);
  private readonly leagues = inject(LeagueStore);

  protected readonly leagueId = routeParam(this.route, 'id');
  protected readonly orgId = routeParam(this.route, 'orgId');
  protected readonly orgs = signal<LeagueTeam[]>([]);
  protected readonly saving = signal(false);
  protected readonly error = signal<string | null>(null);

  private readonly league = computed(() =>
    this.leagues.leagues().find((lg) => lg.id === this.leagueId()),
  );
  protected readonly isMine = computed(
    () => !!this.orgId() && this.league()?.myOrgId === this.orgId(),
  );

  protected readonly tabs = computed<TabItem[]>(() => {
    const base = ['/league', this.leagueId(), 'org', this.orgId()];
    return [
      { label: 'Best 26', short: 'Best', link: [...base, 'roster'] },
      { label: 'Active', link: [...base, 'active'] },
      { label: 'Moves', link: [...base, 'moves'] },
      { label: 'Players', link: [...base, 'players'] },
      { label: 'Prospects', short: 'Farm', link: [...base, 'prospects'] },
    ];
  });

  constructor() {
    effect(() => {
      const id = this.leagueId();
      if (id) untracked(() => void this.loadOrgs(id));
    });
  }

  private async loadOrgs(id: string): Promise<void> {
    try {
      const orgs = await this.api.leagueOrgs(id);
      this.orgs.set([...orgs].sort((a, b) => a.name.localeCompare(b.name)));
    } catch (e) {
      this.error.set((e as Error).message);
    }
  }

  /** Another org, on the same sub-tab. */
  protected pick(orgId: string): void {
    if (!orgId || orgId === this.orgId()) return;
    const tab = this.route.firstChild?.snapshot.url[0]?.path ?? 'roster';
    void this.router.navigate(['/league', this.leagueId(), 'org', orgId, tab]);
  }

  protected async toggleMine(): Promise<void> {
    this.saving.set(true);
    this.error.set(null);
    try {
      await this.leagues.setMyOrg(this.leagueId(), this.isMine() ? null : this.orgId());
    } catch (e) {
      this.error.set((e as Error).message);
    } finally {
      this.saving.set(false);
    }
  }
}
