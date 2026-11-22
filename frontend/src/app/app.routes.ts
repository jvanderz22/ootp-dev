import { Routes } from '@angular/router';
import { authGuard } from './core/auth';
import { classInLeague, leagueLanding, orgLanding } from './core/league-routes';

const leagueView = () =>
  import('./pages/league-view/league-view').then((m) => m.LeagueViewPage);

export const routes: Routes = [
  {
    path: 'login',
    loadComponent: () => import('./pages/login').then((m) => m.LoginPage),
  },
  {
    path: '',
    canActivate: [authGuard],
    children: [
      {
        path: '',
        pathMatch: 'full',
        loadComponent: () =>
          import('./pages/leagues-home').then((m) => m.LeaguesHomePage),
      },
      {
        path: 'upload',
        loadComponent: () => import('./pages/upload').then((m) => m.UploadPage),
      },
      {
        path: 'settings',
        loadComponent: () => import('./pages/settings').then((m) => m.SettingsPage),
      },
      {
        path: 'league/:id',
        loadComponent: () =>
          import('./pages/league-shell').then((m) => m.LeagueShellPage),
        // the league's tabs (plans/roster-optimizer-plan.md, "UI"): Org ·
        // Players · Prospects · Targets · Draft
        children: [
          { path: '', pathMatch: 'full', canActivate: [leagueLanding], children: [] },
          {
            path: 'org',
            pathMatch: 'full',
            canActivate: [orgLanding],
            loadComponent: () => import('./pages/org-shell').then((m) => m.OrgShellPage),
          },
          {
            path: 'org/:orgId',
            loadComponent: () => import('./pages/org-shell').then((m) => m.OrgShellPage),
            children: [
              { path: '', pathMatch: 'full', redirectTo: 'roster' },
              {
                path: 'roster',
                loadComponent: () => import('./pages/roster/roster').then((m) => m.RosterPage),
              },
              {
                path: 'players',
                data: { method: 'overall', scope: 'org' },
                loadComponent: leagueView,
              },
              {
                path: 'prospects',
                data: { method: 'potential', scope: 'org' },
                loadComponent: leagueView,
              },
            ],
          },
          {
            path: 'players',
            loadComponent: () =>
              import('./pages/players-shell').then((m) => m.PlayersShellPage),
            children: [
              { path: '', pathMatch: 'full', data: { method: 'overall' }, loadComponent: leagueView },
              { path: 'prospects', data: { method: 'potential' }, loadComponent: leagueView },
            ],
          },
          {
            path: 'prospects',
            loadComponent: () =>
              import('./pages/system-rankings/system-rankings').then(
                (m) => m.SystemRankingsPage,
              ),
          },
          {
            path: 'targets',
            loadComponent: () =>
              import('./pages/trade-targets/trade-targets').then((m) => m.TradeTargetsPage),
          },
          {
            path: 'draft',
            loadComponent: () =>
              import('./pages/league-classes').then((m) => m.LeagueClassesPage),
          },
          {
            path: 'draft/:name',
            loadComponent: () =>
              import('./pages/class-view/class-view').then((m) => m.ClassViewPage),
          },
          // the tabs' old names
          { path: 'system', redirectTo: 'prospects' },
          { path: 'classes', redirectTo: 'draft' },
        ],
      },
      {
        path: 'class/:name',
        canActivate: [classInLeague],
        loadComponent: () =>
          import('./pages/class-view/class-view').then((m) => m.ClassViewPage),
      },
    ],
  },
  { path: '**', redirectTo: '' },
];
