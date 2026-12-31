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
        // League · Players · Targets · Draft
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
                // the roster optimizer's views (plans/roster-optimizer-plan.md)
                path: 'roster',
                loadComponent: () =>
                  import('./pages/roster/roster-shell').then((m) => m.RosterShellPage),
                children: [
                  { path: '', pathMatch: 'full', redirectTo: '40-man' },
                  {
                    path: '40-man',
                    data: { view: 'forty' },
                    loadComponent: () => import('./pages/roster/roster').then((m) => m.RosterPage),
                  },
                  {
                    path: 'active',
                    data: { view: 'active' },
                    loadComponent: () => import('./pages/roster/roster').then((m) => m.RosterPage),
                  },
                  {
                    path: 'org',
                    data: { view: 'best' },
                    loadComponent: () => import('./pages/roster/roster').then((m) => m.RosterPage),
                  },
                  {
                    path: 'moves',
                    loadComponent: () => import('./pages/roster/moves').then((m) => m.MovesPage),
                  },
                ],
              },
              // the roster views' paths before they moved under Roster
              { path: '40-man', redirectTo: 'roster/40-man' },
              { path: 'active', redirectTo: 'roster/active' },
              { path: 'moves', redirectTo: 'roster/moves' },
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
            path: 'league',
            loadComponent: () =>
              import('./pages/league-wide-shell').then((m) => m.LeagueWideShellPage),
            children: [
              { path: '', pathMatch: 'full', redirectTo: 'roster-war' },
              {
                path: 'roster-war',
                loadComponent: () =>
                  import('./pages/roster-war/roster-war').then((m) => m.RosterWarPage),
              },
              {
                path: 'roster-war/active',
                data: { view: 'active' },
                loadComponent: () =>
                  import('./pages/roster-war/roster-war').then((m) => m.RosterWarPage),
              },
              {
                path: 'standings',
                loadComponent: () =>
                  import('./pages/standings/standings').then((m) => m.StandingsPage),
              },
              {
                path: 'systems',
                loadComponent: () =>
                  import('./pages/system-rankings/system-rankings').then(
                    (m) => m.SystemRankingsPage,
                  ),
              },
              {
                path: 'systems/history',
                loadComponent: () =>
                  import('./pages/farm-history/farm-history').then((m) => m.FarmHistoryPage),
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
          { path: 'prospects', redirectTo: 'league/systems' },
          { path: 'system', redirectTo: 'league/systems' },
          { path: 'roster-war', redirectTo: 'league/roster-war' },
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
