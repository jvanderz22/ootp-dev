import { Signal } from '@angular/core';
import { ActivatedRoute } from '@angular/router';
import { toSignal } from '@angular/core/rxjs-interop';
import { map } from 'rxjs';

/** A route param as a signal, read off whichever ancestor route declares it
 *  (`id` on `league/:id`, `orgId` on `org/:orgId`), so a page nested a few
 *  levels deep doesn't count `parent`s. '' when no ancestor has it. Call in an
 *  injection context. */
export function routeParam(route: ActivatedRoute, name: string): Signal<string> {
  const owner =
    [...route.pathFromRoot].reverse().find((r) => r.snapshot.paramMap.has(name)) ?? route;
  return toSignal(owner.paramMap.pipe(map((p) => p.get(name) ?? '')), {
    initialValue: owner.snapshot.paramMap.get(name) ?? '',
  });
}
