import { Component, ElementRef, inject, input, output } from '@angular/core';
import { IsActiveMatchOptions, RouterLink, RouterLinkActive } from '@angular/router';

/** One tab: a route (`link`) or, for an in-page view, a `value`. `short` is
 *  the label on a phone. */
export interface TabItem {
  label: string;
  short?: string;
  link?: unknown[];
  /** match the route exactly (a parent route's own tab) */
  exact?: boolean;
  value?: string;
}

/**
 * The app's nav tabs, at two levels: `top` (a league's sections) and `sub`
 * (the views inside one). Route tabs are plain links with `routerLinkActive`,
 * so every view has a URL and Back works; in-page tabs (`value` items) set
 * `active` and emit `select`. Views are tabs; filters and pickers stay
 * controls.
 *
 * Phones: top tabs show their short labels and scroll sideways rather than
 * wrap, keeping the active one in view; sub tabs share the width evenly.
 */
@Component({
  selector: 'app-tabs',
  imports: [RouterLink, RouterLinkActive],
  template: `
    <nav class="tabs" [class.sub]="level() === 'sub'" role="tablist" [attr.aria-label]="label()">
      @for (t of items(); track t.label) {
        @if (t.link) {
          <a
            role="tab"
            [routerLink]="t.link"
            routerLinkActive="active"
            [routerLinkActiveOptions]="t.exact ? exactPath : { exact: false }"
            #rla="routerLinkActive"
            [attr.aria-selected]="rla.isActive"
            (isActiveChange)="$event && reveal()"
            ><span [class.long]="!!t.short">{{ t.label }}</span
            >@if (t.short) {<span class="short">{{ t.short }}</span>}</a
          >
        } @else {
          <button
            type="button"
            role="tab"
            [class.active]="active() === t.value"
            [attr.aria-selected]="active() === t.value"
            (click)="select.emit(t.value!)"
          ><span [class.long]="!!t.short">{{ t.label }}</span
            >@if (t.short) {<span class="short">{{ t.short }}</span>}</button>
        }
      }
    </nav>
  `,
  styles: `
    :host { display: block; }
    .tabs {
      display: flex;
      gap: 4px;
      border-bottom: 1px solid var(--border);
      overflow-x: auto;
      scrollbar-width: none;
      -webkit-overflow-scrolling: touch;
    }
    .tabs::-webkit-scrollbar { display: none; }
    a, button {
      flex: none;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      padding: 9px 14px;
      margin-bottom: -1px;
      border: none;
      border-bottom: 2px solid transparent;
      border-radius: 0;
      background: none;
      color: var(--text-dim);
      font: inherit;
      font-weight: 500;
      text-decoration: none;
      white-space: nowrap;
      cursor: pointer;
    }
    a:hover, button:hover:not(:disabled) { color: var(--text); background: none; }
    a.active, button.active {
      color: var(--text);
      border-bottom-color: var(--accent);
      font-weight: 600;
    }
    .short { display: none; }
    .sub { gap: 2px; }
    .sub a, .sub button { padding: 7px 12px; font-size: 13px; }
    @media (max-width: 640px) {
      .tabs { gap: 0; }
      a, button { padding: 11px 12px; min-height: 44px; }
      .long { display: none; }
      .short { display: inline; }
      .sub a, .sub button { flex: 1 1 0; padding: 9px 6px; min-height: 40px; }
    }
  `,
})
export class TabsComponent {
  readonly items = input.required<TabItem[]>();
  readonly level = input<'top' | 'sub'>('top');
  readonly label = input<string | null>(null);
  /** in-page tabs: the active item's `value` */
  readonly active = input<string | null>(null);
  readonly select = output<string>();

  /** An exact tab matches its path alone: a view keeps its state in the query. */
  protected readonly exactPath: IsActiveMatchOptions = {
    paths: 'exact',
    queryParams: 'ignored',
    matrixParams: 'ignored',
    fragment: 'ignored',
  };

  private readonly host = inject<ElementRef<HTMLElement>>(ElementRef);

  /** Keep the active tab in view when the row scrolls (phones). */
  protected reveal(): void {
    queueMicrotask(() => {
      const el = this.host.nativeElement.querySelector<HTMLElement>('a.active');
      el?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' });
    });
  }
}
