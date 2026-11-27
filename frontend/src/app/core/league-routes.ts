import { inject } from '@angular/core';
import { CanActivateFn, Params, Router } from '@angular/router';

import { ClassStore } from './class-store';
import { LeagueStore } from './league-store';

/** The old League page's own query params (its toggles); the rest are the
 *  table's filters and sort, which carry over. */
const OLD_VIEW_PARAMS = ['method', 'group', 'org', 'team'];

function tableParams(params: Params): Params {
  return Object.fromEntries(Object.entries(params).filter(([k]) => !OLD_VIEW_PARAMS.includes(k)));
}

/**
 * `/league/:id`: your org's Roster once you've set one, else Players
 * (decided 2026-11-22). Links from before the tabs land where their toggles
 * pointed: `?org=` on that org's Players or Prospects, `?method=overall` on
 * Players → Current, and any other old query (whole league, a filter) on
 * Players → Prospects, the old default model.
 */
export const leagueLanding: CanActivateFn = async (route) => {
  // inject before any await: the injection context ends there
  const router = inject(Router);
  const leagues = inject(LeagueStore);
  const id = route.parent?.paramMap.get('id') ?? '';
  const base = ['/league', id];
  const q = route.queryParams;
  const keep = tableParams(q);
  const overall = q['method'] === 'overall';
  if (q['org']) {
    return router.createUrlTree([...base, 'org', q['org'], overall ? 'players' : 'prospects'], {
      queryParams: keep,
    });
  }
  if (overall) return router.createUrlTree([...base, 'players'], { queryParams: keep });
  if (Object.keys(q).length) {
    return router.createUrlTree([...base, 'players', 'prospects'], { queryParams: keep });
  }
  const league = (await leagues.ensureLoaded()).find((lg) => lg.id === id);
  return router.createUrlTree(
    league?.myOrgId ? [...base, 'org', league.myOrgId, '40-man'] : [...base, 'players'],
  );
};

/** `/league/:id/org`: your org's Roster, or the picker when you have none. */
export const orgLanding: CanActivateFn = async (route) => {
  const router = inject(Router);
  const leagues = inject(LeagueStore);
  const id = route.parent?.paramMap.get('id') ?? '';
  const league = (await leagues.ensureLoaded()).find((lg) => lg.id === id);
  return league?.myOrgId
    ? router.createUrlTree(['/league', id, 'org', league.myOrgId, '40-man'])
    : true;
};

/** `/class/:name`: inside its league's Draft tab when it has one, so the
 *  league's tabs stay on screen; a class with no league stays standalone. */
export const classInLeague: CanActivateFn = async (route) => {
  const store = inject(ClassStore);
  const router = inject(Router);
  if (!store.classes().length) await store.reload();
  const name = route.paramMap.get('name') ?? '';
  const cls = store.classes().find((c) => c.name === name);
  return cls?.leagueId
    ? router.createUrlTree(['/league', cls.leagueId, 'draft', name], {
        queryParams: route.queryParams,
      })
    : true;
};
