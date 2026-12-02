import { Component, computed, inject } from '@angular/core';
import { ActivatedRoute, RouterOutlet } from '@angular/router';

import { routeParam } from '../../core/route-param';
import { TabItem, TabsComponent } from '../tabs';

/** Org → Roster: the roster optimizer's views of one org - its 40-man, its
 *  active 26, its best 26 from the whole org, and the moves between them -
 *  one sub-tab each. */
@Component({
  selector: 'app-roster-shell',
  imports: [RouterOutlet, TabsComponent],
  template: `
    <app-tabs level="sub" [items]="tabs()" label="Roster" />
    <div class="view"><router-outlet /></div>
  `,
  styles: `
    .view { margin-top: 12px; }
    @media (max-width: 640px) { .view { margin-top: 10px; } }
  `,
})
export class RosterShellPage {
  private readonly route = inject(ActivatedRoute);
  private readonly leagueId = routeParam(this.route, 'id');
  private readonly orgId = routeParam(this.route, 'orgId');

  protected readonly tabs = computed<TabItem[]>(() => {
    const base = ['/league', this.leagueId(), 'org', this.orgId(), 'roster'];
    return [
      { label: '40 Man', link: [...base, '40-man'] },
      { label: 'Active', link: [...base, 'active'] },
      { label: 'Org', link: [...base, 'org'] },
      { label: 'Moves', link: [...base, 'moves'] },
    ];
  });
}
