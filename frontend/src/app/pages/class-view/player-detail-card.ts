import { Component, computed, effect, inject, input, output, signal, untracked } from '@angular/core';
import { DecimalPipe, NgTemplateOutlet, PercentPipe } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { TagModule } from 'primeng/tag';
import { PanelModule } from 'primeng/panel';
import { TooltipModule } from 'primeng/tooltip';

import { ApiService } from '../../core/api';
import {
  PlayerSplits,
  RankedPlayerRow,
  ScoreBreakdown,
  TRADE_PRIORITIES,
  TradePriority,
} from '../../core/api.types';
import { LeagueSnapshotStore } from '../../core/league-snapshot-store';
import { TradeListStore } from '../../core/trade-list-store';
import {
  battingComponents,
  battingSkillRows,
  FIELDING_HEADS,
  fieldingMatrix,
  hasModifiers,
  ledgerStat,
  batsThrows,
  contractSummary,
  injuryTag,
  bioRows,
  makeupRows,
  modifierGroup,
  otherComponents,
  pitchArsenal,
  pitchingComponents,
  pitchingMiscRows,
  pitchingSkillRows,
  ratingTier,
  positionFielding,
  showBatting,
  showPitching,
  signedWar,
  speedRows,
  splitRows,
  typeSeverity,
  valueBuild,
} from '../../core/player-stats';
import { TipComponent } from '../tip';
import { CEILING_TITLE } from '../../core/ranked-columns';

/** The expanded-row content (and, on phones, the full-screen panel's). Under
 *  v2 it reads top-down as verdict -> why -> evidence: a band with his value
 *  and the talent behind it, the value build (the ledger, in WAR), then the
 *  ratings. Legacy keeps its model-score column. */
@Component({
  selector: 'app-player-detail-card',
  imports: [DecimalPipe, PercentPipe, NgTemplateOutlet, FormsModule, TagModule, PanelModule, TooltipModule, TipComponent],
  templateUrl: './player-detail-card.html',
  styleUrl: './player-detail-card.scss',
})
export class PlayerDetailCardComponent {
  readonly player = input.required<RankedPlayerRow>();
  /** Total ranked players — upper bound for the rank input. */
  readonly totalRanked = input(0);
  /** Whether the "Edit rank" control is offered — only draft classes have a
   *  hand-editable order; the live-league view hides it. */
  readonly canEditRank = input(true);
  /** Off when a surrounding panel already titles the card with the name. */
  readonly showName = input(true);
  /** New 1-based rank the user committed for this player. */
  readonly setRank = output<number>();

  /** Live-league only: the league's trade-list store (list membership itself is
   *  edited from the table row's star popover). */
  readonly tradeStore = input<TradeListStore | null>(null);
  /** Trade Targets page only: the list currently being viewed, so the priority
   *  / note editors know which entry to patch. */
  readonly tradeListId = input<string | null>(null);

  protected readonly priorities = TRADE_PRIORITIES;

  /** Local, editable copies of the viewed entry's priority / note — seeded from
   *  the row (which carries them only when loaded via `tradeListPlayers`). */
  protected readonly priorityDraft = signal<TradePriority>('MEDIUM');
  protected readonly noteDraft = signal('');

  protected isOnList(listId: string): boolean {
    return this.tradeStore()?.lists().find((l) => l.id === listId)?.entryIds
      .includes(this.player().id) ?? false;
  }

  /** Commit the priority / note editors — only meaningful with a `tradeListId`
   *  in context (the Trade Targets page). */
  protected async commitEntry(): Promise<void> {
    const store = this.tradeStore();
    const listId = this.tradeListId();
    if (!store || !listId) return;
    await store.setEntry(listId, this.player().id, {
      priority: this.priorityDraft(),
      note: this.noteDraft(),
    });
  }

  protected readonly editing = signal(false);
  protected readonly draftRank = signal<number | null>(null);

  private readonly api = inject(ApiService);
  /** The league shell's store; absent outside it. */
  private readonly league = inject(LeagueSnapshotStore, { optional: true });
  protected readonly onBlock = computed(() => this.league?.tradeBlock().has(this.player().id) ?? false);
  /** How the score was built — fetched when the card opens, not shipped with
   *  every table row. Null while loading (those sections just stay hidden). */
  protected readonly breakdown = signal<ScoreBreakdown | null>(null);

  /** Batting / pitching grids show current + potential, or (live league only -
   *  OOTP's draft export has no splits) the current ratings vs L / vs R. The
   *  splits cost a model run, so they're fetched the first time L/R is picked.
   *  `undefined` while loading, null when the snapshot has no splits. */
  protected readonly splitMode = signal(false);
  protected readonly splits = signal<PlayerSplits | null | undefined>(undefined);
  private splitsFor: RankedPlayerRow | null = null;

  /** Colour a split cell against the combined current rating. */
  protected splitTone(v: number | null, combined: number | null): string {
    if (v == null || combined == null || v === combined) return '';
    return v > combined ? 'up' : 'down';
  }

  /** OOTP's colour band for a 20-80 rating. */
  protected readonly tier = ratingTier;

  protected splitValue(v: number | null): string {
    return v == null ? '—' : String(v);
  }

  constructor() {
    effect(() => {
      const p = this.player();
      untracked(() => {
        this.priorityDraft.set((p.priority as TradePriority) ?? 'MEDIUM');
        this.noteDraft.set(p.note ?? '');
      });
    });
    effect(() => {
      const p = this.player();
      this.breakdown.set(null);
      this.api.playerBreakdown(p.source, p.id).then(
        (b) => {
          if (this.player() === p) this.breakdown.set(b);
        },
        () => {}, // the card still shows the scores and ratings without it
      );
    });
    effect(() => {
      const p = this.player();
      if (!this.splitMode() || this.splitsFor === p) return;
      this.splitsFor = p;
      this.splits.set(undefined);
      this.api.playerSplits(p.source, p.id).then(
        (s) => {
          if (this.player() === p) this.splits.set(s);
        },
        () => {
          if (this.player() === p) this.splits.set(null);
        },
      );
    });
  }

  protected readonly rankMax = computed(() => this.totalRanked() || null);

  /** The v2 ledger as the value build (null under legacy, or while loading). */
  protected readonly build = computed(() => valueBuild(this.breakdown()));

  protected readonly isV2 = computed(() => this.player().source.engine === 'v2');

  protected readonly ceilingTitle = CEILING_TITLE;

  /** The draft odds under the verdict band: the likely range of what he
   *  realizes, and the chances he becomes a regular and outgrows his
   *  ceiling. Null off a draft board. */
  protected readonly odds = computed(() => {
    const p = this.player();
    if (p.pRegular == null || p.warLow == null || p.warHigh == null || p.pOutgrows == null) return null;
    const role = this.verdict().role;
    const regular = role === 'RP' ? 'A bullpen spot' : role === 'SP' ? 'A rotation spot' : 'An everyday job';
    const range = `${p.warLow.toFixed(1)}–${p.warHigh.toFixed(1)}`;
    return { range, regular: p.pRegular, regularTitle: regular, outgrows: p.pOutgrows };
  });

  /** A draft board's 1-100 scale: the score he's ranked on, the score before
   *  demand where demand moved it, and his ceiling's. Null off a draft board. */
  protected readonly draftScale = computed(() => {
    const p = this.player();
    if (p.score == null) return null;
    const score = p.score.toFixed(1);
    const pre = p.valueScore == null ? null : p.valueScore.toFixed(1);
    return {
      score,
      pre: pre === score ? null : pre,
      ceiling: p.ceilingScore == null ? null : p.ceilingScore.toFixed(1),
    };
  });

  /** Current ratings: his WAR in a full-time role, beside his value - shown
   *  where the roster gives him a different job: a bullpen slot's leverage,
   *  or the pen over the rotation (or back). A part-time bat's value is
   *  already everyday; his spot takes the playing time off below it. */
  protected readonly fullTime = computed(() => {
    const p = this.player();
    const b = this.breakdown();
    const war = this.build()?.war ?? p.war;
    if (p.fullTimeWar == null || war == null || !b) return null;
    const pen = p.role === 'RP' && Math.abs(p.fullTimeWar - war) >= 0.05;
    if (!pen && p.fullTimeRole === p.role) return null;
    return { war: p.fullTimeWar, label: 'Full-time', note: p.fullTimeRole ?? '', title: 'Not counted' };
  });

  /** The v2 verdict band. It reads the table row, so it's there before the
   *  breakdown lands; the breakdown then adds the role he's valued in and
   *  what it reads (a pitcher's innings inline, his other role in the
   *  tooltip). His WAR is before demand (the model's value); the score
   *  under it is what he's ranked on. */
  protected readonly verdict = computed(() => {
    const p = this.player();
    const b = this.breakdown();
    const pitching = b?.ledger.length
      ? b.ledger.some((l) => l.counted && l.side === 'pitching')
      : p.type === 'Pitcher';
    const role = b?.role ?? p.role ?? (pitching ? p.position : (p.bestPosition ?? p.position));
    const alt = b?.roleWar.find((r) => r.name !== role && r.value != null);
    const altEra = alt && b?.roleEra.find((r) => r.name === alt.name)?.value;
    const roleTip = pitching
      ? alt
        ? `${alt.name} ${altEra != null ? `${altEra.toFixed(2)} ERA · ` : ''}${alt.value!.toFixed(2)} WAR`
        : null
      : ledgerStat(b, 'utility');
    const talentNote = b?.ledger.find(
      (l) => l.counted && l.label === (pitching ? 'pitching' : 'batting'),
    )?.note;
    const roleStat = pitching ? ledgerStat(b, 'innings') : null;
    return {
      war: p.war,
      score: p.modelScore,
      talent: pitching
        ? { value: p.era == null ? null : p.era.toFixed(2), label: 'ERA' }
        : { value: p.wrcPlus == null ? null : p.wrcPlus.toFixed(0), label: 'wRC+' },
      role,
      /** the talent tile's head: "RF", "SP · 191 IP" */
      roleLine: [role ?? (pitching ? 'Pitching' : 'Batting'), roleStat].filter(Boolean).join(' · '),
      /** the talent behind the stat, and (pitchers) the other role's line */
      tip: [talentNote, roleTip].filter(Boolean).join(' · '),
    };
  });

  /** Fielding as an IF / OF / C matrix, his position's group marked. */
  protected readonly fielding = computed(() =>
    fieldingMatrix(this.player(), this.verdict().role ?? null),
  );
  protected readonly fieldingHeads = FIELDING_HEADS;

  /** v2: his fielding by position, the one he's valued at first. */
  protected readonly positions = computed(() =>
    positionFielding(this.breakdown(), this.verdict().role ?? null),
  );

  /** "Org · Team · Level" for live-league rows; empty in the draft-class view. */
  /** "SP · Age 29 · S/L" */
  protected readonly facts = computed(() => {
    const p = this.player();
    return [p.position, `Age ${p.age ?? '—'}`, batsThrows(p)].filter(Boolean).join(' · ');
  });

  /** His org and, in the minors, the club and level ("MLB" goes unsaid). */
  protected readonly orgLine = computed(() => {
    const p = this.player();
    return [p.org, p.team && p.team !== p.org ? p.team : null, p.level === 'MLB' ? null : p.level]
      .filter(Boolean)
      .join(' · ');
  });

  protected startEdit(): void {
    this.draftRank.set(this.player().rank);
    this.editing.set(true);
  }

  protected cancelEdit(): void {
    this.editing.set(false);
  }

  protected commitRank(): void {
    const next = Math.round(Number(this.draftRank()));
    if (!Number.isFinite(next) || next < 1 || next === this.player().rank) {
      this.editing.set(false);
      return;
    }
    this.setRank.emit(next);
    this.editing.set(false);
  }

  protected readonly signedWar = signedWar;

  /** Why a position is closed to him: a lefty at C / 2B / 3B / SS, or a
   *  rating below its floor. */
  protected cantPlay(position: string): string {
    const lefty = this.player().ratings?.throwHand === 'L' && ['C', '2B', '3B', 'SS'].includes(position);
    return lefty ? 'Throws left' : 'A rating below the position’s floor';
  }

  /** "+5" / "−4" / "0": whole runs, signed with a true minus. */
  protected signedRuns(v: number | null): string {
    if (v == null) return '—';
    const r = Math.round(v);
    return r > 0 ? `+${r}` : r < 0 ? `−${-r}` : '0';
  }
  protected readonly showBatting = showBatting;
  protected readonly showPitching = showPitching;
  protected readonly typeSeverity = typeSeverity;

  protected readonly bioRows = bioRows;
  protected readonly contractSummary = contractSummary;
  protected readonly injuryTag = injuryTag;
  protected readonly makeupRows = makeupRows;
  protected readonly battingSkillRows = battingSkillRows;
  protected readonly speedRows = speedRows;
  protected readonly pitchingSkillRows = pitchingSkillRows;
  protected readonly pitchingMiscRows = pitchingMiscRows;
  protected readonly pitchArsenal = pitchArsenal;
  protected readonly battingComponents = battingComponents;
  protected readonly pitchingComponents = pitchingComponents;
  protected readonly hasModifiers = hasModifiers;
  protected readonly modifierGroup = modifierGroup;
  protected readonly otherComponents = otherComponents;
  protected readonly splitRows = splitRows;
}
