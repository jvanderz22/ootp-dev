"""The farm systems over time: every org's farm score at two snapshots a season
(`league_snapshot.FARM_SNAPSHOT_DATES`) and now.

An org's score is a plain sum over its prospects (web/org_rankings.py), so
systems compare across seasons - when one model scored them all. The history
therefore keeps each snapshot's ratings, not its scores: scores are stored in
farm-history.json per engine, stamped with the model and the formula, and a
change to either has the snapshots scored again. A snapshot takes most of a
minute on the server, so `score_next` does one a call and the History page
calls it until none are pending.
"""
import csv
import gzip
import json
import threading

import league_snapshot
import ranking_engine
import raw_store
import results_store
from ranking.manifest import model_version
from ranking.value import DISPLAY_OFFSET, DISPLAY_SCALE
from web import org_rankings, service

FILE = "farm-history.json"
PROGRESS = "farm-history"   # leagueScoringProgress's method
PROSPECTS = 5
_FORMAT = 1                 # bump when what's stored per snapshot changes

_locks: dict = {}
_locks_guard = threading.Lock()


def _stamp() -> list:
    return [_FORMAT, model_version(), org_rankings.ORG_WAR_FLOOR, org_rankings.ORG_WAR_POWER]


def _read(ctx) -> dict:
    """{slot: {date, systems}} scored under the current engine by the model
    scoring now."""
    try:
        hit = json.loads((ctx.snapshot_dir / FILE).read_text())[ranking_engine.current()]
        return hit["snapshots"] if hit["stamp"] == _stamp() else {}
    except (OSError, ValueError, KeyError):
        return {}


def _write(ctx, snapshots: dict) -> None:
    path = ctx.snapshot_dir / FILE
    try:
        out = json.loads(path.read_text())
    except (OSError, ValueError):
        out = {}
    out[ranking_engine.current()] = {"stamp": _stamp(), "snapshots": snapshots}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(out))
    tmp.replace(path)


def _systems(results, orgs: dict) -> list:
    """The orgs' farm systems, best first, from a potential ranking's result
    rows (best first) and `orgs`, {player id: (org id, org name)}."""
    engine = ranking_engine.current()
    rows = []
    for rank, r in enumerate(results, 1):
        org_id, org = orgs.get(str(r["id"]), ("", ""))
        rows.append({"org_id": org_id, "org": org, "rank": rank, "id": str(r["id"]), "name": r["name"],
                     "position": r["position"], "age": r["age"], "model_score": r["model_score"]})
    return [{
        "org_id": s["org_id"], "org_name": s["org_name"], "score": round(s["org_score"], 2), "top100": s["top100"],
        "prospects": [{
            "id": p["id"], "name": p["name"] or "", "position": p["position"], "age": league_snapshot._int(p["age"]),
            "war": round((p["model_score"] - DISPLAY_OFFSET) / DISPLAY_SCALE, 1)
            if engine == "v2" and p["model_score"] is not None else None,
        } for p in s["top_prospects"]],
    } for s in org_rankings.summarize_orgs(rows, top_n=PROSPECTS, engine=engine)]


def _org(row) -> tuple:
    return (row.get("snap_org_id") or "").strip(), row.get("ORG") or ""


def _score_file(league_id, path, progress) -> list:
    """The farm systems of one kept snapshot."""
    from scoring.model_cache import HEAVY_SCORING_LOCK

    orgs = {}

    def rows(f):
        for row in csv.DictReader(f):
            orgs[row["ID"]] = _org(row)
            yield row

    with HEAVY_SCORING_LOCK, gzip.open(path, "rt", newline="", encoding="utf-8") as f:
        ranker = ranking_engine.get_ranker("potential", league=league_id)
        scored = ranker.rank(league_snapshot.ranked_players(rows(f), "potential"),
                             batch_size=league_snapshot.DEFAULT_BATCH_SIZE, progress=progress)
        return _systems([results_store.result_from_scored(s) for s in scored], orgs)


def _current(ctx, kept) -> "dict | None":
    """The league's snapshot now, off its stored ranking. None when that is
    stale, or when the snapshot is the last one kept."""
    date = (ctx.load_meta() or {}).get("league_date")
    if not date or date in (d for _, d in kept.values()):
        return None
    if not league_snapshot.ranked_method_is_fresh(ctx, "potential"):
        return None
    orgs = {r["ID"]: _org(r) for r in raw_store.snapshot_rows(ctx.league_id)}
    results = results_store.load_results(results_store.LEAGUE, ctx.league_id, "potential")
    return {"date": date, "systems": _systems(results, orgs)}


def league_farm_history(league_id: str) -> dict:
    """`{snapshots, pending}`: each scored snapshot's farm systems, oldest
    first, the current one last. Scoped to the league's `game_league_ids` like
    the farm rankings, under the orgs' names now. Never scores."""
    lg, ctx = service._league_ctx(league_id)
    kept, scored = ctx.farm_snapshots(), _read(ctx)
    # a season archive can lose its slot to a later file: match the date too
    done = {slot: scored[slot] for slot, (_, date) in kept.items()
            if slot in scored and scored[slot]["date"] == date}
    found = [{**s, "current": False} for s in done.values()]
    if ctx.exists():
        now = _current(ctx, kept)
        if now:
            found.append({**now, "current": True})
    allowed = service._allowed_org_ids(lg, ctx) if ctx.exists() else None
    names = service._team_display_names(ctx)
    short = service.org_short_names(ctx)
    return {
        "pending": len(kept) - len(done),
        "snapshots": [{**snap, "systems": [
            {**s, "org_name": names.get(s["org_id"]) or s["org_name"],
             "org_short": short.get(s["org_id"]) or s["org_name"]}
            for s in snap["systems"] if allowed is None or s["org_id"] in allowed
        ]} for snap in found],
    }


def score_next(league_id: str) -> dict:
    """Score the newest pending snapshot, if any, and return
    `league_farm_history`. Progress under
    `leagueScoringProgress(method: "farm-history")`."""
    _, ctx = service._league_ctx(league_id)
    with _locks_guard:
        lock = _locks.setdefault(league_id, threading.Lock())
    key = (league_id, PROGRESS)
    with lock:
        scored = _read(ctx)
        pending = [(slot, path, date) for slot, (path, date) in ctx.farm_snapshots().items()
                   if scored.get(slot, {}).get("date") != date]
        if pending:
            slot, path, date = pending[-1]
            line = f"Scoring {date}" + (f" ({len(pending)} left)" if len(pending) > 1 else "")

            def progress(done):
                service._scoring_progress[key] = f"{line} · {done:,}"

            service._scoring_progress[key] = f"{line}…"
            try:
                scored[slot] = {"date": date, "systems": _score_file(league_id, path, progress)}
                _write(ctx, scored)
            except (OSError, EOFError, ValueError, KeyError) as exc:
                raise service.InvalidInput(f"Couldn't score the {date} snapshot: {exc}") from exc
            finally:
                service._scoring_progress.pop(key, None)
    return league_farm_history(league_id)
