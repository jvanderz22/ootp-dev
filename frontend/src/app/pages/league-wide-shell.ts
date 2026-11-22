import { Component, computed, inject } from '@angular/core';
import { ActivatedRoute, RouterOutlet } from '@angular/router';

import { routeParam } from '../core/route-param';
import { TabItem, TabsComponent } from './tabs';

/** League: the orgs ranked against each other - on their best 26 (Roster WAR)
 *  and on their farm systems - one sub-tab each. */
@Component({
  selector: 'app-league-wide-shell',
  imports: [RouterOutlet, TabsComponent],
  template: `
    <app-tabs level="sub" [items]="tabs()" label="League" />
    <div class="view"><router-outlet /></div>
  `,
  styles: `.view { margin-top: 10px; }`,
})
export class LeagueWideShellPage {
  private readonly route = inject(ActivatedRoute);
  private readonly leagueId = routeParam(this.route, 'id');

  protected readonly tabs = computed<TabItem[]>(() => {
    const base = ['/league', this.leagueId(), 'league'];
    return [
      { label: 'Roster WAR', link: [...base, 'roster-war'] },
      { label: 'Farm Systems', link: [...base, 'systems'] },
    ];
  });
}
