import {
  Component,
  WritableSignal,
  computed,
  effect,
  inject,
  input,
  output,
  signal,
} from '@angular/core';
import { DialogModule } from 'primeng/dialog';
import { TagModule } from 'primeng/tag';

import { ApiService } from '../core/api';
import { RankedPlayerRow, ScoreBreakdown } from '../core/api.types';
import {
  RatingRow,
  battingSkillRows,
  fieldingRows,
  bioRows,
  makeupRows,
  modifierGroup,
  otherComponents,
  pitchArsenal,
  pitchingMiscRows,
  pitchingSkillRows,
  showBatting,
  showPitching,
  signedWar,
  speedRows,
  typeSeverity,
  valueBuild,
} from '../core/player-stats';

export interface CompareRow {
  label: string;
  a: string;
  b: string;
  /** which side is numerically ahead (blank = tie / not comparable) */
  win: 'a' | 'b' | null;
}

export interface CompareSection {
  title: string;
  rows: CompareRow[];
}

type Num = number | null | undefined;

/** Merge two label-keyed lists, keeping A's order then B-only extras. */
function align<T>(
  aRows: readonly [string, T][],
  bRows: readonly [string, T][],
): { label: string; a: T | null; b: T | null }[] {
  const map = new Map<string, { label: string; a: T | null; b: T | null }>();
  const order: string[] = [];
  for (const [k, v] of aRows) {
    map.set(k, { label: k, a: v, b: null });
    order.push(k);
  }
  for (const [k, v] of bRows) {
    const e = map.get(k);
    if (e) e.b = v;
    else {
      map.set(k, { label: k, a: null, b: v });
      order.push(k);
    }
  }
  return order.map((k) => map.get(k)!);
}

function fmtNum(v: Num, decimals: number): string {
  return v == null || Number.isNaN(Number(v)) ? '—' : Number(v).toFixed(decimals);
}

function numericRow(
  label: string,
  a: Num,
  b: Num,
  decimals = 2,
  higherBetter = true,
): CompareRow {
  let win: 'a' | 'b' | null = null;
  if (a != null && b != null && Number.isFinite(+a) && Number.isFinite(+b) && +a !== +b) {
    win = higherBetter === +a > +b ? 'a' : 'b';
  }
  return { label, a: fmtNum(a, decimals), b: fmtNum(b, decimals), win };
}

function textRow(label: string, a: string | null, b: string | null): CompareRow {
  return { label, a: a ?? '—', b: b ?? '—', win: null };
}

/** "current · potential" pair, compared on the current (overall) rating. */
function ratingRow(label: string, a: RatingRow | null, b: RatingRow | null): CompareRow {
  const show = (r: RatingRow | null) =>
    r ? `${r.current ?? '—'} · ${r.potential ?? '—'}` : '—';
  let win: 'a' | 'b' | null = null;
  const ac = a?.current;
  const bc = b?.current;
  if (ac != null && bc != null && ac !== bc) win = ac > bc ? 'a' : 'b';
  return { label, a: show(a), b: show(b), win };
}

function dropEmpty(rows: CompareRow[]): CompareRow[] {
  return rows.filter((r) => !(r.a === '—' && r.b === '—'));
}

/**
 * Row for a value of unknown shape: numeric when both sides parse, else text.
 * `judge` off keeps the raw diagnostic numbers unhighlighted — higher isn't
 * necessarily "better" for pipeline internals.
 */
function valueRow(label: string, a: unknown, b: unknown, judge = true): CompareRow {
  const parse = (v: unknown) => (v == null || v === '' ? null : Number(v));
  const an = parse(a);
  const bn = parse(b);
  const aOk = a == null || (an != null && Number.isFinite(an));
  const bOk = b == null || (bn != null && Number.isFinite(bn));
  if (aOk && bOk && (an != null || bn != null)) {
    const row = numericRow(label, an, bn, 2);
    return judge ? row : { ...row, win: null };
  }
  return textRow(label, a == null ? null : String(a), b == null ? null : String(b));
}

function pctRow(label: string, a: Num, b: Num): CompareRow {
  const show = (v: Num) => (v == null ? '—' : `${Math.round(v * 100)}%`);
  const row = { ...numericRow(label, a, b), a: show(a), b: show(b) };
  return row.a === row.b ? { ...row, win: null } : row;
}

/** A ledger step's WAR, signed as the card shows it. */
function stepRow(label: string, a: Num, b: Num): CompareRow {
  const show = (v: Num) => (v == null ? '—' : signedWar(v));
  return { ...numericRow(label, a, b), a: show(a), b: show(b) };
}

/** The draft odds' P10–P90 range, "0.5–5.1". */
function warRange(p: RankedPlayerRow): string | null {
  return p.warLow == null || p.warHigh == null
    ? null
    : `${p.warLow.toFixed(1)}–${p.warHigh.toFixed(1)}`;
}

/** v2's value build as label -> WAR, in the card's order: the talent and
 *  adjustment steps, his spot, then demand. Keyed by stage so a label that
 *  recurs in another stage stays its own row. */
function buildSteps(bd: ScoreBreakdown | null): [string, { label: string; war: number }][] {
  const vb = valueBuild(bd);
  if (!vb) return [];
  return [
    ...vb.groups.flatMap((g) => g.steps.map((s) => [g.stage, s] as const)),
    ...vb.replacement.map((s) => ['spot', s] as const),
    ...vb.demand.map((s) => ['demand', s] as const),
  ].map(([stage, s]) => {
    // "Age 22.5" -> "Age": the line's value is in its label, so pair on the name
    const label = s.label.replace(/\s+[\d.]+$/, '');
    return [`${stage}:${label}`, { label, war: s.war }];
  });
}

@Component({
  selector: 'app-player-compare',
  imports: [DialogModule, TagModule],
  templateUrl: './player-compare.html',
  styleUrl: './player-compare.scss',
})
export class PlayerCompareComponent {
  readonly a = input<RankedPlayerRow | null>(null);
  readonly b = input<RankedPlayerRow | null>(null);
  readonly visible = input(false);
  readonly closed = output<void>();

  protected readonly typeSeverity = typeSeverity;

  private readonly api = inject(ApiService);
  /** Each side's score breakdown, fetched when the pair changes; the model /
   *  modifier sections fill in once they arrive. */
  private readonly breakdownA = signal<ScoreBreakdown | null>(null);
  private readonly breakdownB = signal<ScoreBreakdown | null>(null);

  constructor() {
    this.fetchBreakdown(this.a, this.breakdownA);
    this.fetchBreakdown(this.b, this.breakdownB);
  }

  private fetchBreakdown(
    player: () => RankedPlayerRow | null,
    into: WritableSignal<ScoreBreakdown | null>,
  ): void {
    effect(() => {
      const p = player();
      into.set(null);
      if (!p) return;
      this.api.playerBreakdown(p.source, p.id).then(
        (b) => {
          if (player() === p) into.set(b);
        },
        () => {}, // compare still works on the scores and ratings
      );
    });
  }

  protected readonly sections = computed<CompareSection[]>(() => {
    const A = this.a();
    const B = this.b();
    if (!A || !B) return [];
    const bdA = this.breakdownA();
    const bdB = this.breakdownB();

    const anyBat = showBatting(A.type) || showBatting(B.type);
    const anyPitch = showPitching(A.type) || showPitching(B.type);
    const out: CompareSection[] = [];

    out.push({
      title: 'Player',
      rows: [
        textRow('Type', A.type, B.type),
        textRow('Position', A.position, B.position),
        textRow('Age', A.age?.toString() ?? null, B.age?.toString() ?? null),
        numericRow('Rank', A.rank, B.rank, 0, false),
        textRow('Demand', A.demand, B.demand),
      ],
    });

    out.push({
      title: 'Overview',
      rows: [
        numericRow('In-game OVR', A.inGameOverall, B.inGameOverall, 0),
        numericRow('In-game POT', A.inGamePotential, B.inGamePotential, 0),
        ...align(bioRows(A), bioRows(B)).map((r) => textRow(r.label, r.a, r.b)),
        ...align(makeupRows(A), makeupRows(B)).map((r) => textRow(r.label, r.a, r.b)),
      ],
    });

    if (anyBat) {
      const skills = align(
        battingSkillRows(A).map((r) => [r.label, r] as [string, RatingRow]),
        battingSkillRows(B).map((r) => [r.label, r] as [string, RatingRow]),
      ).map((r) => ratingRow(r.label, r.a, r.b));
      const speed = align(speedRows(A), speedRows(B)).map((r) =>
        numericRow(r.label, r.a, r.b, 0),
      );
      const rows = dropEmpty([...skills, ...speed]);
      if (rows.length) out.push({ title: 'Batting & speed', rows });

      const field = dropEmpty(
        align(fieldingRows(A), fieldingRows(B)).map((r) =>
          numericRow(r.label, r.a, r.b, 0),
        ),
      );
      if (field.length) out.push({ title: 'Fielding', rows: field });
    }

    if (anyPitch) {
      const skills = align(
        pitchingSkillRows(A).map((r) => [r.label, r] as [string, RatingRow]),
        pitchingSkillRows(B).map((r) => [r.label, r] as [string, RatingRow]),
      ).map((r) => ratingRow(r.label, r.a, r.b));
      const misc = align(pitchingMiscRows(A), pitchingMiscRows(B)).map((r) =>
        textRow(r.label, r.a, r.b),
      );
      const rows = dropEmpty([...skills, ...misc]);
      if (rows.length) out.push({ title: 'Pitching', rows });

      // Pitches only carry a potential rating, so compare on that alone.
      const arsenal = dropEmpty(
        align(
          pitchArsenal(A).map((p) => [p.name, p.potential] as [string, number | null]),
          pitchArsenal(B).map((p) => [p.name, p.potential] as [string, number | null]),
        ).map((r) => numericRow(r.label, r.a, r.b, 0)),
      );
      if (arsenal.length) out.push({ title: 'Arsenal (pot)', rows: arsenal });
    }

    if (A.source.engine === 'v2') {
      // the verdict first, as on the card: his value, then the ratings behind it
      out.splice(1, 0, ...this.v2Sections(A, B, bdA, bdB, anyBat, anyPitch));
    } else {
      out.push(...this.legacySections(A, B, bdA, bdB, anyBat, anyPitch));
    }

    return out;
  });

  /** v2: his value in WAR and the talent behind it, then the value build. */
  private v2Sections(
    A: RankedPlayerRow,
    B: RankedPlayerRow,
    bdA: ScoreBreakdown | null,
    bdB: ScoreBreakdown | null,
    anyBat: boolean,
    anyPitch: boolean,
  ): CompareSection[] {
    const out: CompareSection[] = [];
    const board = A.score != null || B.score != null;
    const value = board
      ? [
          numericRow('Score', A.score, B.score, 1),
          numericRow('Pre-dem', A.valueScore, B.valueScore, 1),
          numericRow('Peak WAR', A.war, B.war),
          numericRow('Ceiling', A.ceilingWar, B.ceilingWar),
          textRow('Range', warRange(A), warRange(B)),
          pctRow('Regular', A.pRegular, B.pRegular),
          pctRow('Breakout', A.pOutgrows, B.pOutgrows),
        ]
      : [
          numericRow('WAR', A.war, B.war),
          numericRow('Surplus', A.surplusWar, B.surplusWar),
          numericRow('Ceiling', A.ceilingWar, B.ceilingWar),
          numericRow('Full-time', A.fullTimeWar, B.fullTimeWar),
        ];
    const talent = [
      textRow('Role', A.role, B.role),
      ...(anyBat
        ? [
            numericRow('wRC+', A.wrcPlus, B.wrcPlus, 0),
            numericRow('vR', A.wrcVr, B.wrcVr, 0),
            numericRow('vL', A.wrcVl, B.wrcVl, 0),
          ]
        : []),
      ...(anyPitch
        ? [
            numericRow('ERA', A.era, B.era, 2, false),
            numericRow('SP ERA', A.spEra, B.spEra, 2, false),
            numericRow('RP ERA', A.rpEra, B.rpEra, 2, false),
            numericRow('IP', A.ip, B.ip, 0),
          ]
        : []),
    ];
    out.push({ title: 'Value', rows: dropEmpty([...value, ...talent]) });

    const build = dropEmpty(
      align(buildSteps(bdA), buildSteps(bdB)).map((r) =>
        stepRow((r.a ?? r.b)!.label, r.a?.war, r.b?.war),
      ),
    );
    if (build.length) out.push({ title: 'Value build', rows: build });
    return out;
  }

  /** Legacy: the model's scores, its modifiers and the pipeline internals. */
  private legacySections(
    A: RankedPlayerRow,
    B: RankedPlayerRow,
    bdA: ScoreBreakdown | null,
    bdB: ScoreBreakdown | null,
    anyBat: boolean,
    anyPitch: boolean,
  ): CompareSection[] {
    const out: CompareSection[] = [];
      out.push({
        title: 'Model',
        rows: dropEmpty([
          numericRow('Overall', A.modelScore, B.modelScore),
          numericRow('Raw overall', A.rawOverallScore, B.rawOverallScore),
          numericRow('Batter score', A.positionPlayerScore, B.positionPlayerScore),
          numericRow('Pitcher score', A.pitcherScore, B.pitcherScore),
          numericRow('Batting model', A.battingScoreComponent, B.battingScoreComponent),
          numericRow('Fielding model', A.fieldingScoreComponent, B.fieldingScoreComponent),
          numericRow('Running model', A.runningScoreComponent, B.runningScoreComponent),
          numericRow('SP model', A.starterComponent, B.starterComponent),
          numericRow('RP model', A.relieverComponent, B.relieverComponent),
        ]),
      });

      // Score multipliers. When a two-way player brings both groups, prefix the
      // per-modifier rows so "Pos" and "Pitcher" entries stay distinguishable.
      const posA = anyBat ? modifierGroup(bdA, 'pos') : null;
      const posB = anyBat ? modifierGroup(bdB, 'pos') : null;
      const pitA = anyPitch ? modifierGroup(bdA, 'pitcher') : null;
      const pitB = anyPitch ? modifierGroup(bdB, 'pitcher') : null;
      const bothGroups = !!(posA || posB) && !!(pitA || pitB);
      const modRows: CompareRow[] = [];

      if (posA || posB) {
        const pre = bothGroups ? 'Pos: ' : '';
        modRows.push(
          ...align(
            (posA?.rows ?? []).map((m) => [m.label, m.value] as [string, number]),
            (posB?.rows ?? []).map((m) => [m.label, m.value] as [string, number]),
          ).map((r) => numericRow(pre + r.label, r.a, r.b, 3)),
          numericRow('Position modifiers ×', posA?.total, posB?.total, 3),
        );
      }
      if (pitA || pitB) {
        const pre = bothGroups ? 'Pitcher: ' : '';
        modRows.push(
          ...align(
            (pitA?.rows ?? []).map((m) => [m.label, m.value] as [string, number]),
            (pitB?.rows ?? []).map((m) => [m.label, m.value] as [string, number]),
          ).map((r) => numericRow(pre + r.label, r.a, r.b, 3)),
          numericRow('Pitcher modifiers ×', pitA?.total, pitB?.total, 3),
        );
      }
      const mods = dropEmpty(modRows);
      if (mods.length) out.push({ title: 'Modifiers', rows: mods });

      // The "Diagnostics" panel from the detail view: raw pipeline internals.
      const diag = dropEmpty(
        align<unknown>(otherComponents(bdA), otherComponents(bdB)).map((r) =>
          valueRow(r.label, r.a, r.b, false),
        ),
      );
      if (diag.length) out.push({ title: 'Diagnostics', rows: diag });
    return out;
  }

  protected onVisibleChange(v: boolean): void {
    if (!v) this.closed.emit();
  }
}
