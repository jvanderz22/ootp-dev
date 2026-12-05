import { Component, OnInit, computed, inject, signal } from '@angular/core';
import { DatePipe } from '@angular/common';
import { FormsModule } from '@angular/forms';

import { ApiService } from '../core/api';
import { ClassStore } from '../core/class-store';
import { LeagueStore } from '../core/league-store';
import { GameLeagueOption, League, LeagueModel, LeagueTeam, PlayoffFormat } from '../core/api.types';

const MODEL_LABELS: Record<LeagueModel['key'], string> = {
  hitting: 'Hitting',
  pitching: 'Pitching',
  running: 'Running',
  fielding: 'Fielding',
  value: 'WAR',
  draft: 'Draft',
  prospect: 'Prospect',
  replacement: 'Replacement',
};

/** The models whose `own` is `own`, as one line; '' for none. */
function modelLine(league: League, own: boolean): string {
  return (league.models ?? [])
    .filter((m) => m.own === own)
    .map((m) => MODEL_LABELS[m.key] ?? m.key)
    .join(' · ');
}

interface LeagueDraft {
  id: string | null;
  name: string;
  leagueUrl: string;
  defaultLid: number | null;
  classNames: Set<string>;
  apiToken: string;
  hasApiToken: boolean;
  /** OOTP in-game league ids to scope this league to, as the user typed them
   *  (comma/space separated). Parsed to `number[]` on save. Empty = no scope. */
  gameLeagueIdsText: string;
  /** The user's org here ('' = none): the Org tab's default. */
  myOrgId: string;
  /** The season sim's playoffs: the built-in format, or these fields. */
  playoffs: PlayoffDraft;
}

interface PlayoffDraft {
  builtIn: boolean;
  perLeague: number;
  byes: number;
  /** "3/5/7/7": each round's series length, the final last */
  series: string;
  reseed: boolean;
  /** as loaded: save sends the format only when it changed */
  loaded: string;
}

function playoffDraft(f: PlayoffFormat | null | undefined, custom: boolean): PlayoffDraft {
  const fmt = f ?? { perLeague: 6, byes: 2, series: [3, 5, 7, 7], reseed: true };
  const d = { builtIn: !custom, perLeague: fmt.perLeague, byes: fmt.byes, series: fmt.series.join('/'), reseed: fmt.reseed, loaded: '' };
  d.loaded = playoffKey(d);
  return d;
}

function playoffKey(d: PlayoffDraft): string {
  return d.builtIn ? 'built-in' : JSON.stringify(playoffFormat(d));
}

function playoffFormat(d: PlayoffDraft): PlayoffFormat {
  return {
    perLeague: Number(d.perLeague),
    byes: Number(d.byes),
    series: (d.series || '').split(/[^\d]+/).filter(Boolean).map(Number),
    reseed: !!d.reseed,
  };
}

function emptyDraft(): LeagueDraft {
  return {
    id: null,
    name: '',
    leagueUrl: '',
    defaultLid: null,
    classNames: new Set(),
    apiToken: '',
    hasApiToken: false,
    gameLeagueIdsText: '',
    myOrgId: '',
    playoffs: playoffDraft(null, false),
  };
}

/** `"153, 7"` / `"153 7"` -> `[7, 153]`; junk and 0 dropped, deduped, sorted. */
function parseLeagueIds(text: string): number[] {
  const ids = new Set<number>();
  for (const chunk of (text || '').split(/[^\d-]+/)) {
    const n = Number.parseInt(chunk, 10);
    if (Number.isFinite(n) && n !== 0) ids.add(Math.abs(n));
  }
  return [...ids].sort((a, b) => a - b);
}

type SettingsTab = 'leagues' | 'classes';

@Component({
  selector: 'app-settings',
  imports: [DatePipe, FormsModule],
  template: `
    <h1>Settings</h1>

    <nav class="tabs">
      <button type="button" [class.active]="tab() === 'leagues'" (click)="tab.set('leagues')">
        Leagues
      </button>
      <button type="button" [class.active]="tab() === 'classes'" (click)="tab.set('classes')">
        Draft classes
        @if (unmappedCount() > 0) { <span class="badge">{{ unmappedCount() }}</span> }
      </button>
    </nav>

    @if (tab() === 'leagues') {
      <section class="block">
        <h2>Leagues</h2>
        <p class="muted">
          Each league has its own StatsPlus home URL and its own session cookie.
          “Refresh drafted” for a class calls
          <code>&lt;that league’s URL&gt;/api/draftv2/</code> with that league’s cookie.
          Assign classes to a league here, on the Draft classes tab, or from the
          class menu.
        </p>

        @if (leagueStore.leagues().length === 0) {
          <p class="muted">No leagues yet.</p>
        }
        <div class="leagues">
          @for (l of leagueStore.leagues(); track l.id) {
            <div class="card league">
              <div class="league-head">
                <b>{{ l.name }}</b>
                <span class="spacer"></span>
                <button type="button" (click)="edit(l)" [disabled]="busy()">Edit</button>
                <button type="button" class="danger" (click)="remove(l)" [disabled]="busy()">
                  Delete
                </button>
              </div>
              <div class="muted small">
                {{ l.leagueUrl || 'no URL set' }}
                @if (l.defaultLid != null) { · lid {{ l.defaultLid }} }
                ·
                @if (l.hasApiToken) {
                  token{{ l.tokenExpires ? ' · expires ' + (l.tokenExpires | date: 'MMM d') : '' }}
                } @else if (l.hasSessionid && l.hasCsrftoken) {
                  cookie
                } @else {
                  <span class="warn">no token</span>
                }
              </div>
              @if (ownModels(l); as own) {
                <div class="muted small">Own models: {{ own }}</div>
                @if (defaultModels(l); as rest) {
                  <div class="muted small">yfmlb: {{ rest }}</div>
                }
              }
              <div class="chips">
                @for (c of l.classNames; track c) { <span class="chip">{{ c }}</span> }
                @if (l.classNames.length === 0) { <span class="muted small">no classes</span> }
              </div>
            </div>
          }
        </div>

        @if (draft(); as d) {
          <form class="card" (submit)="saveLeague($event)">
            <h3>{{ d.id ? 'Edit league' : 'New league' }}</h3>
            <label>
              Name
              <input name="lname" [(ngModel)]="d.name" required autocomplete="off" />
            </label>
            <label>
              League URL
              <input
                name="lurl"
                [(ngModel)]="d.leagueUrl"
                placeholder="https://statsplus.net/yfmlb/"
              />
              <small class="muted">
                A full URL (<code>https://statsplus.net/yfmlb/</code>,
                <code>https://atl-01.statsplus.net/wbf/</code>) or a bare slug
                (<code>yfmlb</code>).
              </small>
            </label>
            <label>
              Default league id — <code>lid</code>, only for associations with multiple drafts (optional)
              <input name="llid" type="number" [(ngModel)]="d.defaultLid" />
            </label>
            <label>
              API token {{ d.hasApiToken ? '— stored' : '' }}
              <input
                name="ltoken"
                [(ngModel)]="d.apiToken"
                autocomplete="off"
                placeholder="StatsPlus → Preferences"
              />
            </label>
            @if (d.id) {
              <fieldset>
                <legend>My org</legend>
                <small class="muted">The Org tab opens on it, and so does the league.</small>
                @if (orgs().length) {
                  <select name="lmyorg" [(ngModel)]="d.myOrgId" aria-label="My org">
                    <option value="">None</option>
                    @for (o of orgs(); track o.id) {
                      <option [value]="o.id">{{ o.name }}</option>
                    }
                  </select>
                } @else {
                  <small class="muted">Refresh this league from StatsPlus to pick one.</small>
                }
              </fieldset>
            }
            <fieldset>
              <legend>Organisation scope</legend>
              <small class="muted">
                When a StatsPlus export covers several OOTP in-game leagues, pin
                the one(s) that make up this league. The Org picker and the
                farm-system rankings then only show those orgs; free agents stay
                available. Leave empty to include every org in the snapshot.
              </small>
              @if (loadingGameLeagues()) {
                <small class="muted">Loading leagues from the snapshot…</small>
              } @else if (gameLeagues().length > 0) {
                @for (g of gameLeagues(); track g.id) {
                  <label class="row">
                    <input
                      type="checkbox"
                      [checked]="gameLeagueChecked(d, g.id)"
                      (change)="toggleGameLeague(d, g.id, $any($event.target).checked)"
                    />
                    <span>
                      #{{ g.id }} — {{ g.orgCount }} orgs, {{ g.playerCount }} players
                      @if (g.sampleOrgs.length) {
                        <span class="muted small">· e.g. {{ g.sampleOrgs.join(', ') }}</span>
                      }
                    </span>
                  </label>
                }
              } @else if (d.id) {
                <small class="muted">
                  No snapshot yet — refresh this league from StatsPlus to pick
                  from a list, or type the id(s) below.
                </small>
              }
              <label>
                League IDs (comma-separated)
                <input
                  name="lglids"
                  [(ngModel)]="d.gameLeagueIdsText"
                  autocomplete="off"
                  placeholder="e.g. 153"
                />
              </label>
            </fieldset>
            @if (d.id) {
              <fieldset class="playoffs">
                <legend>Playoffs</legend>
                <label class="row">
                  <input type="checkbox" name="lpbuiltin" [(ngModel)]="d.playoffs.builtIn" />
                  Built-in
                </label>
                @if (!d.playoffs.builtIn) {
                  <div class="row">
                    <label>
                      Clubs a league
                      <input name="lpper" type="number" min="2" max="16" [(ngModel)]="d.playoffs.perLeague" />
                    </label>
                    <label>
                      Byes
                      <input name="lpbyes" type="number" min="0" max="8" [(ngModel)]="d.playoffs.byes" />
                    </label>
                    <label>
                      Series
                      <input name="lpseries" [(ngModel)]="d.playoffs.series" placeholder="3/5/7/7" autocomplete="off" />
                    </label>
                  </div>
                  <label class="row">
                    <input type="checkbox" name="lpreseed" [(ngModel)]="d.playoffs.reseed" />
                    Reseed
                  </label>
                }
              </fieldset>
            }
            <fieldset>
              <legend>Classes in this league</legend>
              @if (classStore.classes().length === 0) {
                <small class="muted">No classes uploaded yet.</small>
              }
              @for (c of classStore.classes(); track c.name) {
                <label class="row">
                  <input
                    type="checkbox"
                    [checked]="d.classNames.has(c.name)"
                    (change)="toggleClass(d, c.name, $any($event.target).checked)"
                  />
                  {{ c.name }}
                </label>
              }
            </fieldset>

            @if (leagueMsg()) { <p [class.error]="leagueErr()">{{ leagueMsg() }}</p> }
            <div class="row">
              <button class="primary" type="submit" [disabled]="busy() || !d.name.trim()">
                {{ busy() ? 'Saving…' : 'Save league' }}
              </button>
              <button type="button" (click)="draft.set(null)" [disabled]="busy()">Cancel</button>
            </div>
          </form>
        } @else {
          <button type="button" (click)="startNew()">Add league</button>
        }
      </section>
    }

    @if (tab() === 'classes') {
      <section class="block">
        <h2>Draft classes</h2>
        <p class="muted">
          Pick which league each uploaded draft class belongs to. Unassigned
          classes don’t appear under any league and can’t use “Refresh drafted”.
        </p>

        @if (classStore.classes().length === 0) {
          <p class="muted">No draft classes uploaded yet.</p>
        } @else if (leagueStore.leagues().length === 0) {
          <p class="muted">Add a league first, then map classes to it.</p>
        } @else {
          @if (unmappedCount() === 0) {
            <p class="muted small">Every draft class is assigned to a league.</p>
          }
          <div class="maprows">
            @for (c of sortedClasses(); track c.name) {
              <div class="maprow" [class.unmapped]="!c.leagueId">
                <span class="cname">{{ c.name }}</span>
                <span class="muted small">{{ c.playerCount }} players</span>
                <span class="spacer"></span>
                <select
                  [value]="c.leagueId ?? ''"
                  [disabled]="assigning() === c.name"
                  (change)="mapClass(c.name, $any($event.target).value)"
                >
                  <option value="">— unassigned —</option>
                  @for (l of leagueStore.leagues(); track l.id) {
                    <option [value]="l.id">{{ l.name }}</option>
                  }
                </select>
              </div>
            }
          </div>
          @if (classMsg()) { <p [class.error]="classErr()">{{ classMsg() }}</p> }
        }
      </section>
    }
  `,
  styles: `
    .tabs {
      display: flex;
      gap: 4px;
      margin: 12px 0 20px;
      border-bottom: 1px solid var(--border);
    }
    .tabs button {
      background: none;
      border: none;
      border-bottom: 2px solid transparent;
      padding: 8px 14px;
      cursor: pointer;
      color: var(--muted, #666);
      font: inherit;
    }
    .tabs button.active {
      color: var(--text);
      border-bottom-color: var(--accent);
      font-weight: 600;
    }
    .badge {
      display: inline-block;
      margin-left: 6px;
      min-width: 18px;
      padding: 0 5px;
      border-radius: 9px;
      background: var(--accent);
      color: #fff;
      font-size: 11px;
      line-height: 18px;
      text-align: center;
    }
    .block { max-width: 620px; margin-bottom: 32px; }
    form { display: flex; flex-direction: column; gap: 14px; }
    label { display: flex; flex-direction: column; gap: 5px; }
    label.row { flex-direction: row; align-items: center; gap: 8px; }
    .row { display: flex; align-items: center; gap: 10px; }
    .spacer { flex: 1; }
    .small { font-size: 12px; }
    fieldset {
      display: flex;
      flex-direction: column;
      gap: 8px;
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 12px 14px;
    }
    legend { padding: 0 6px; font-weight: 600; }
    .playoffs .row { flex-wrap: wrap; align-items: flex-end; }
    .playoffs .row input:not([type='checkbox']) { width: 90px; }
    small { line-height: 1.4; }
    code { background: var(--bg-elev-2); padding: 1px 4px; border-radius: 4px; }
    .leagues { display: flex; flex-direction: column; gap: 10px; margin: 10px 0; }
    .league-head { display: flex; align-items: center; gap: 8px; }
    .chips { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }
    .chip {
      background: var(--bg-elev-2);
      border-radius: 12px;
      padding: 2px 10px;
      font-size: 12px;
    }
    .maprows { display: flex; flex-direction: column; gap: 6px; margin: 10px 0; }
    .maprow {
      display: flex;
      align-items: center;
      gap: 10px;
      padding: 8px 12px;
      border: 1px solid var(--border);
      border-radius: 8px;
    }
    .maprow.unmapped { border-color: var(--accent); }
    .maprow .cname { font-weight: 600; }
    .warn { color: var(--danger, #c0392b); }
  `,
})
export class SettingsPage implements OnInit {
  private readonly api = inject(ApiService);
  protected readonly leagueStore = inject(LeagueStore);
  protected readonly classStore = inject(ClassStore);

  protected readonly tab = signal<SettingsTab>('leagues');

  /** The league's own fits ('' when it scores on the default league's alone,
   *  so the card shows nothing), and the rest. */
  protected ownModels(l: League): string {
    return modelLine(l, true);
  }

  protected defaultModels(l: League): string {
    return modelLine(l, false);
  }

  protected readonly busy = signal(false);

  protected readonly draft = signal<LeagueDraft | null>(null);
  protected readonly leagueMsg = signal<string | null>(null);
  protected readonly leagueErr = signal(false);

  protected readonly assigning = signal<string | null>(null);
  protected readonly classMsg = signal<string | null>(null);
  protected readonly classErr = signal(false);

  /** In-game leagues discovered in the league being edited (from its snapshot);
   *  the checkbox options for the organisation-scope fieldset. */
  protected readonly gameLeagues = signal<GameLeagueOption[]>([]);
  protected readonly loadingGameLeagues = signal(false);
  protected readonly orgs = signal<LeagueTeam[]>([]);

  protected readonly unmappedCount = computed(
    () => this.classStore.classes().filter((c) => !c.leagueId).length,
  );

  /** Unmapped classes first, then alphabetical. */
  protected readonly sortedClasses = computed(() =>
    [...this.classStore.classes()].sort((a, b) => {
      const am = a.leagueId ? 1 : 0;
      const bm = b.leagueId ? 1 : 0;
      return am - bm || a.name.localeCompare(b.name);
    }),
  );

  ngOnInit(): void {
    void this.leagueStore.reload();
    void this.classStore.reload();
  }

  // -------------------------------------------------------------- leagues
  protected startNew(): void {
    this.leagueMsg.set(null);
    this.gameLeagues.set([]);
    this.draft.set(emptyDraft());
  }

  protected edit(l: League): void {
    this.leagueMsg.set(null);
    this.gameLeagues.set([]);
    this.draft.set({
      id: l.id,
      name: l.name,
      leagueUrl: l.leagueUrl ?? '',
      defaultLid: l.defaultLid,
      classNames: new Set(l.classNames),
      apiToken: '',
      hasApiToken: l.hasApiToken,
      gameLeagueIdsText: (l.gameLeagueIds ?? []).join(', '),
      myOrgId: l.myOrgId ?? '',
      playoffs: playoffDraft(l.playoffFormat, l.playoffFormatCustom),
    });
    void this.loadGameLeagues(l.id);
    void this.loadOrgs(l.id);
  }

  private async loadOrgs(leagueId: string): Promise<void> {
    this.orgs.set([]);
    try {
      const orgs = await this.api.leagueOrgs(leagueId);
      if (this.draft()?.id === leagueId) {
        this.orgs.set([...orgs].sort((a, b) => a.name.localeCompare(b.name)));
      }
    } catch {
      // no snapshot yet: nothing to pick from
    }
  }

  private async loadGameLeagues(leagueId: string): Promise<void> {
    this.loadingGameLeagues.set(true);
    try {
      const opts = await this.api.leagueGameLeagues(leagueId);
      // ignore a stale response if the user already switched drafts
      if (this.draft()?.id === leagueId) this.gameLeagues.set(opts);
    } catch {
      // a missing snapshot just means no options to offer — the manual field stays
    } finally {
      this.loadingGameLeagues.set(false);
    }
  }

  protected gameLeagueChecked(d: LeagueDraft, id: number): boolean {
    return parseLeagueIds(d.gameLeagueIdsText).includes(id);
  }

  protected toggleGameLeague(d: LeagueDraft, id: number, on: boolean): void {
    const ids = new Set(parseLeagueIds(d.gameLeagueIdsText));
    if (on) ids.add(id);
    else ids.delete(id);
    d.gameLeagueIdsText = [...ids].sort((a, b) => a - b).join(', ');
  }

  protected toggleClass(d: LeagueDraft, name: string, on: boolean): void {
    if (on) d.classNames.add(name);
    else d.classNames.delete(name);
  }

  protected async saveLeague(ev: Event): Promise<void> {
    ev.preventDefault();
    const d = this.draft();
    if (!d || !d.name.trim()) return;
    this.busy.set(true);
    this.leagueMsg.set(null);
    this.leagueErr.set(false);
    const input = {
      name: d.name.trim(),
      leagueUrl: d.leagueUrl.trim(),
      defaultLid: d.defaultLid ? Number(d.defaultLid) : null,
      classNames: [...d.classNames],
      apiToken: d.apiToken.trim() || undefined,
      gameLeagueIds: parseLeagueIds(d.gameLeagueIdsText),
    };
    try {
      if (d.id) {
        const p = d.playoffs;
        const changed = playoffKey(p) !== p.loaded;
        await this.api.updateLeague({
          id: d.id,
          ...input,
          myOrgId: d.myOrgId,
          ...(changed && p.builtIn ? { resetPlayoffFormat: true } : {}),
          ...(changed && !p.builtIn ? { playoffFormat: playoffFormat(p) } : {}),
        });
      }
      else await this.api.createLeague(input);
      await Promise.all([this.leagueStore.reload(), this.classStore.reload()]);
      this.draft.set(null);
    } catch (e) {
      this.leagueErr.set(true);
      this.leagueMsg.set((e as Error).message);
    } finally {
      this.busy.set(false);
    }
  }

  protected async remove(l: League): Promise<void> {
    if (!confirm(`Delete league "${l.name}"? Its classes are kept but unassigned.`)) return;
    this.busy.set(true);
    this.leagueMsg.set(null);
    this.leagueErr.set(false);
    try {
      await this.api.deleteLeague(l.id);
      await Promise.all([this.leagueStore.reload(), this.classStore.reload()]);
      if (this.draft()?.id === l.id) this.draft.set(null);
    } catch (e) {
      this.leagueErr.set(true);
      this.leagueMsg.set((e as Error).message);
    } finally {
      this.busy.set(false);
    }
  }

  // -------------------------------------------------------------- class mapping
  protected async mapClass(name: string, leagueId: string): Promise<void> {
    this.assigning.set(name);
    this.classMsg.set(null);
    this.classErr.set(false);
    try {
      await this.api.setClassLeague(name, leagueId || null);
      await Promise.all([this.classStore.reload(), this.leagueStore.reload()]);
    } catch (e) {
      this.classErr.set(true);
      this.classMsg.set((e as Error).message);
    } finally {
      this.assigning.set(null);
    }
  }
}
