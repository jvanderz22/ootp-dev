/** How often a page polls a running job (a league refresh, a re-score, a
 *  roster solve). Prod runs on one shared vCPU: every poll is a request that
 *  competes with the scorer for it, and a progress line moving every few
 *  seconds reads just as well. */
export const POLL_MS = 5000;

/** How long a request may run before the page starts polling its progress -
 *  a cached read comes back well inside this and never polls. */
export const POLL_GRACE_MS = 1000;

export const sleep = (ms: number) => new Promise<void>((r) => setTimeout(r, ms));
