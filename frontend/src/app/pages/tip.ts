import { Component, DestroyRef, ElementRef, inject, input, signal, viewChild } from '@angular/core';

/** Space kept between the tip, its trigger and the screen's edges. */
const GAP_PX = 6;

/**
 * Content with a tip behind it: hover or keyboard focus on desktop, a tap on
 * a phone, closed by a tap elsewhere or a scroll. The tip is a native popover,
 * in the top layer, so a dialog or a scrolling table never clips it; it opens
 * above its trigger, below when there's no room, and stays on screen.
 * `text` keeps its line breaks.
 */
@Component({
  selector: 'app-tip',
  host: {
    '(document:pointerdown)': 'onOutside($event)',
    '(document:keydown.escape)': 'hide()',
    '(window:resize)': 'hide()',
  },
  template: `
    <button
      #trigger
      type="button"
      [attr.aria-expanded]="open()"
      (pointerenter)="$event.pointerType === 'mouse' && show()"
      (pointerleave)="$event.pointerType === 'mouse' && hide()"
      (pointerdown)="byTouch = $event.pointerType !== 'mouse'"
      (focus)="onFocus()"
      (blur)="hide()"
      (click)="onClick($event)"
    ><ng-content /></button>
    <span #tip class="tip" popover="manual" role="tooltip">{{ text() }}</span>
  `,
  styles: `
    :host { display: inline-flex; }
    button {
      position: relative;
      padding: 0;
      border: none;
      background: none;
      color: inherit;
      font: inherit;
      line-height: inherit;
      cursor: help;
    }
    button:hover:not(:disabled) { background: none; }
    /* a finger-sized target around a small label */
    button::after { content: ''; position: absolute; inset: -8px; }
    .tip {
      position: fixed;
      inset: auto;
      margin: 0;
      width: max-content;
      max-width: min(300px, calc(100vw - 12px));
      padding: 6px 9px;
      border: 1px solid var(--border);
      border-radius: 6px;
      background: var(--bg);
      box-shadow: 0 4px 14px rgb(0 0 0 / 0.15);
      color: var(--text);
      font-size: 12px;
      font-weight: 500;
      line-height: 1.5;
      text-align: left;
      white-space: pre-line;
      pointer-events: none;
    }
  `,
})
export class TipComponent {
  readonly text = input.required<string>();
  protected readonly open = signal(false);
  /** The last press was a finger's: its tap toggles. */
  protected byTouch = false;

  private readonly host = inject<ElementRef<HTMLElement>>(ElementRef);
  private readonly trigger = viewChild.required<ElementRef<HTMLElement>>('trigger');
  private readonly tip = viewChild.required<ElementRef<HTMLElement>>('tip');

  constructor() {
    // scroll doesn't bubble, so catch any scroller's on the way down
    const onScroll = () => this.hide();
    document.addEventListener('scroll', onScroll, { capture: true, passive: true });
    inject(DestroyRef).onDestroy(() => document.removeEventListener('scroll', onScroll, { capture: true }));
  }

  protected show(): void {
    if (this.open()) return;
    const tip = this.tip().nativeElement;
    tip.showPopover();
    this.open.set(true);
    const at = this.trigger().nativeElement.getBoundingClientRect();
    const { width, height } = tip.getBoundingClientRect();
    const left = at.left + at.width / 2 - width / 2;
    const above = at.top - height - GAP_PX;
    tip.style.left = `${Math.max(GAP_PX, Math.min(left, document.documentElement.clientWidth - width - GAP_PX))}px`;
    tip.style.top = `${above >= GAP_PX ? above : at.bottom + GAP_PX}px`;
  }

  protected hide(): void {
    if (!this.open()) return;
    this.tip().nativeElement.hidePopover();
    this.open.set(false);
  }

  /** Keyboard focus only: a dialog focuses its first button as it opens. */
  protected onFocus(): void {
    if (this.trigger().nativeElement.matches(':focus-visible')) this.show();
  }

  /** A tap toggles; a mouse already has it open on hover. */
  protected onClick(ev: Event): void {
    ev.stopPropagation(); // the card sits in a table row that toggles on click
    if (this.byTouch && this.open()) this.hide();
    else this.show();
  }

  protected onOutside(ev: Event): void {
    if (!this.host.nativeElement.contains(ev.target as Node)) this.hide();
  }
}
