import { Component, computed, inject } from '@angular/core';
import { ActivatedRoute, RouterOutlet } from '@angular/router';

import { routeParam } from '../core/route-param';
import { TabItem, TabsComponent } from './tabs';

/** Players: the whole league's ranked table, on current ratings or as the
 *  prospect board, one sub-tab each. */
@Component({
  selector: 'app-players-shell',
  imports: [RouterOutlet, TabsComponent],
  template: `
    <app-tabs level="sub" [items]="tabs()" label="Players" />
    <div class="view"><router-outlet /></div>
  `,
  styles: `.view { margin-top: 10px; }`,
})
export class PlayersShellPage {
  private readonly route = inject(ActivatedRoute);
  private readonly leagueId = routeParam(this.route, 'id');

  protected readonly tabs = computed<TabItem[]>(() => {
    const base = ['/league', this.leagueId(), 'players'];
    return [
      { label: 'Current', link: base, exact: true },
      { label: 'Prospects', link: [...base, 'prospects'] },
    ];
  });
}
