# Plan: Move app storage to SQLite + typed score breakdowns

Replace the CSV / JSON files under `$DATA_DIR` with one SQLite database on the
same Fly volume, and replace the flat `components` debug dict with a structured,
type-pruned score breakdown that the frontend reads directly.

## Status (2026-12-30)

| Part | Status |
| --- | --- |
| Phase 1 - database foundation | Done: 3062da3, on `main`, deployed 2026-10-27 |
| Phase 2 - model runs + typed breakdown | Done: same commit and deploy |
| Phase 3 - raw inputs | **Steps 1-4 built and committed 2026-12-30, not deployed.** Step 5: checks 1-3 done, 4-5 (Fly) open. Step 6 open. |
| Rollout step 4 - delete the imported files | Not done in the local data; Fly not checked. Now part of phase 3, step 6. |

Since phase 2, and relevant to phase 3:

- The schema is at migration 13, so phase 3 starts at 14. The Schema section below
  is the original design; [db.py](db.py) is the current one (runs are also keyed by
  `engine`, for example).
- Trade lists are in the DB (7278093).
- The league pickers no longer scan `players.csv` on every request. One pass builds a
  summary stored on the `league_snapshots` row, keyed by the file's mtime + size
  (fdf3e50).
- New readers of the snapshot CSV: the roster solver, batting order and season sim.
  New files built from it: `archive/<season>.csv.gz` and `roster-pages/`.

Phase 3 as built:

- Steps 1 and 3 landed together: `raw_store.py` reads the tables from the start,
  with no version of it on files.
- A failed import stops the app from starting (the migration rolls back), so a bad
  file on the volume has to be fixed or moved before the deploy can run.
- `eval_rankings.py`, the fitting scripts and the roster CLI see only what was last
  exported. The CSVs left in place go stale from the first refresh or upload.
- Checked old code against new on clones of the local and `fly_data` files: 73 classes
  (122,161 rows) row for row; both league rankings for `yfmlb` and `wbf`, stored and
  re-scored; three roster views for two orgs in each league; a batting order in each;
  the `yfmlb` season sim; two draft classes. All identical. Old code on the migrated
  database gave the same league views.
- Local migration: 5.5 s, 103 MB peak memory, `app.db` 75 -> 158 MB, with an 84 MB
  write-ahead log during it.

Where the phase 1-2 build differs from the plan below:

- **Existing rankings are imported, not re-scored.** `db_import` maps each old
  ranked CSV's `components` onto the breakdown, so a deploy serves the same
  rankings straight away. Keys from older scorer versions that have no place in
  the breakdown are kept in a `legacy` list on their side and shown under
  Diagnostics.
- **Rows carry a `source`** (`className`, or `leagueId` + `method`) and the client
  sends it back to `playerBreakdown(source, playerId)`. This replaces the
  separate `className` / `leagueId` / `method` arguments.
- `run_results` score columns are untyped, so values come back exactly as they
  were written (an int stays an int). The CLI output stays byte-identical.
- Deleting a league also deletes its snapshot files. The old app left them
  behind as orphans.
- The database is opened (and the one-time import run) in the app's startup
  hook. Importing the local real data took 29 s.
- Verification: `tests/test_e2e_golden.py`. Goldens were recorded from the
  pre-change code, and the data import is checked against a legacy `$DATA_DIR`
  tarball. On the real local data (62 classes, 1 league, 122k ranked players),
  the old and new API output matched apart from 11 classes that have no
  `config.json` (the old code returned errors for those). Every imported
  breakdown kept every old value that applies to the player's type.

## Decisions

| Question | Decision |
| --- | --- |
| Database | **SQLite** (`sqlite3`, stdlib) at `$DATA_DIR/app.db`, WAL mode. One machine + one volume ([fly.toml](fly.toml)), so no second billable service; Fly's daily volume snapshots cover backups. |
| CLI | Keep the scripts' **output** working (printouts, C+ upload CSV). They read from the DB; no intermediate CSVs. |
| Run history | **Latest run only** per (scope, method). A re-score replaces the old run in one transaction. |
| Wrong-side breakdown | **Not stored.** A Hitter keeps batting values only, a Pitcher pitching only, a Two-way player both. |
| Raw inputs (datasets / snapshot rows) | **Move into the DB** (decided 2026-12-30) - see Phase 3. Season archives stay as files. |
| Existing data | One-time import of state on first boot. Old ranked outputs are **not** imported (their `components` format is obsolete); classes and leagues re-score lazily on first view, as the league view already does today. |

## Baseline (measured 2026-10-27, `yfmlb` snapshot)

- `components` is 92% of the bytes of the potential `ranked_players.csv`
  (10.8 MB / 9,925 rows) and 84% of the overall one. About 25 keys per player.
- About 39% of those keys belong to the side that doesn't match the player's type.
- `write_runtime_component` drops values <= 0, so a missing key could mean
  "zero" or "never computed" (`Pos - Batting Model` is absent on 5,441 rows).
- Each draft class stores `eval_model.csv` and a near-duplicate `ranked_players.csv`
  (~5 MB each).
- Age / Personality modifiers take the side's model score as input, so the
  `Pos Modifier X` and `Pitcher Modifier X` copies **legitimately differ** for
  7-10% of players. They stay per-side, not merged into one "shared" value.

## Schema

```sql
-- PRAGMA user_version tracks the migration level (db.py).
CREATE TABLE app_meta (key TEXT PRIMARY KEY, value TEXT);  -- e.g. files_imported_at

CREATE TABLE leagues (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  league_url TEXT NOT NULL DEFAULT '',
  default_lid INTEGER,
  sessionid TEXT NOT NULL DEFAULT '',     -- secret; never leaves web/leagues.py unprojected
  csrftoken TEXT NOT NULL DEFAULT '',
  game_league_ids TEXT NOT NULL DEFAULT '[]'   -- JSON int array
);

CREATE TABLE draft_classes (
  name TEXT PRIMARY KEY,
  ranking_method TEXT NOT NULL DEFAULT 'draft_class',
  print_method TEXT NOT NULL DEFAULT 'draft_prospects',
  league_id TEXT REFERENCES leagues(id) ON DELETE SET NULL,
  custom_order TEXT,                 -- JSON id array, NULL = model order
  data_version INTEGER NOT NULL DEFAULT 1,   -- bumped on (re)upload
  revision INTEGER NOT NULL DEFAULT 1,       -- bumped on ANY change; cache key
  created_at TEXT NOT NULL
);

CREATE TABLE drafted_picks (
  class_name TEXT NOT NULL REFERENCES draft_classes(name) ON DELETE CASCADE,
  player_id TEXT NOT NULL,
  name TEXT, team TEXT, round INTEGER, round_pick INTEGER, overall_pick INTEGER,
  PRIMARY KEY (class_name, player_id)
);

CREATE TABLE league_snapshots (            -- replaces meta.json
  league_id TEXT PRIMARY KEY REFERENCES leagues(id) ON DELETE CASCADE,
  version INTEGER NOT NULL,                -- bumped on every refresh
  fetched_at TEXT, last_checked_at TEXT, league_date TEXT,
  player_count INTEGER, total_row_count INTEGER
);

CREATE TABLE refresh_jobs (                -- replaces the in-memory _refresh_jobs
  league_id TEXT PRIMARY KEY REFERENCES leagues(id) ON DELETE CASCADE,
  state TEXT NOT NULL, started_at TEXT, finished_at TEXT, error TEXT, progress TEXT
);

-- Phase 2 ---------------------------------------------------------------
CREATE TABLE model_runs (
  scope TEXT NOT NULL CHECK (scope IN ('class', 'league')),
  scope_id TEXT NOT NULL,
  method TEXT NOT NULL,
  source_version INTEGER NOT NULL,   -- draft_classes.data_version / league_snapshots.version
  scored_at TEXT NOT NULL,
  player_count INTEGER NOT NULL,
  PRIMARY KEY (scope, scope_id, method)
);

CREATE TABLE run_results (
  scope TEXT NOT NULL, scope_id TEXT NOT NULL, method TEXT NOT NULL,
  player_id TEXT NOT NULL,
  model_rank INTEGER NOT NULL,             -- 1-based model order
  name TEXT, position TEXT, age INTEGER,
  player_type TEXT NOT NULL,               -- Hitter | Pitcher | Two-way
  model_score REAL, raw_overall_score REAL,
  position_player_score REAL, batting_score REAL, fielding_score REAL,
  running_score REAL, best_position TEXT,
  pitcher_score REAL, starter_score REAL, reliever_score REAL,
  in_game_overall INTEGER, in_game_potential INTEGER, demand TEXT,
  breakdown TEXT NOT NULL,                 -- JSON, pruned to player_type (below)
  PRIMARY KEY (scope, scope_id, method, player_id),
  FOREIGN KEY (scope, scope_id, method)
    REFERENCES model_runs(scope, scope_id, method) ON DELETE CASCADE
);
CREATE INDEX run_results_order ON run_results(scope, scope_id, method, model_rank);
```

A run is fresh when `model_runs.source_version` equals the source's current
version. This replaces every mtime comparison (`ranked_method_is_fresh`,
`ClassIndex.source_mtimes`, the payload-cache mtime, and the
"missing fieldname -> re-score" check). `model_runs.scope` is polymorphic, so
`delete_draft_class` / `delete_league` delete their runs explicitly.

## Score breakdown

`scoring/runtime_components.py` keeps its ContextVar store, but keys become
dotted paths that build a nested dict, and the `> 0` filter goes away (store the
real value, `None` only when nothing was computed).

| Current key | New path |
| --- | --- |
| `Pos - Batting Model` / `Running Model` / `Overall Model Score` | `batting.model.batting` / `.running` / `.overall` |
| `Pos - Best Pos Score (X)` | `batting.model.best_position_score` (position is already a column) |
| `Pos - Utility Bonus` | `batting.model.utility_bonus` |
| `Pos Modifier <Name>` / `Total Pos Modifier` | `batting.modifiers.<Name>` / `batting.modifier_total` |
| `SP Model Score` / `SP Pitcher Pitch Component` / `SP HR component` / `SP Base Modifier` / `Starter Score w/Modifiers` | `pitching.starter.model` / `.pitch_mix` / `.hr_risk` / `.base_modifier` / `.score` |
| `RP Model Score` / `RP Base Modifier` / `Reliever Score w/Modifiers` | `pitching.reliever.model` / `.base_modifier` / `.score` |
| `Pitcher Modifier <Name>` / `Total Pitcher Modifier` | `pitching.modifiers.<Name>` / `pitching.modifier_total` |
| `Rank-adj Modifier <Name>` / `Pre Rank-adj Rank` / `Pre Rank-adj Score` | `rank_adjust.modifiers.<Name>` / `.pre_rank` / `.pre_score` |

Pruning happens once, when results are persisted: `classify()` (moved from
`web/service._classify` into a shared module, e.g. `models/player_type.py`)
picks the type, then `batting` or `pitching` is dropped. `rank_adjust` is
always kept. `BaseRanker._rank_impl` stops doing `str(result.components)`.

## Phase 1 - Database foundation (no behaviour change)

New `db.py` (repo root, used by web + CLI):
- `connect()`: one connection per thread **per db path** (tests swap
  `DATA_DIR`), `journal_mode=WAL`, `foreign_keys=ON`, `busy_timeout=5000`,
  `synchronous=NORMAL`. Work runs on anyio worker threads plus the refresh
  daemon thread, so connections can't be shared across threads.
- `migrate()`: ordered SQL scripts gated on `PRAGMA user_version`, run on first connect.
- `transaction()` context manager.

Move to the DB, keeping each module's public functions:
- [web/leagues.py](web/leagues.py) storage (`load_leagues`, `_write`, class mapping -> `draft_classes.league_id`).
- [context.py](context.py) `load_config` / `save_config` / `ranking_method` / `list_classes` -> `draft_classes`. The upload path ([load_draft_class.py](load_draft_class.py)) inserts the row.
- [custom_ranking.py](custom_ranking.py) -> `draft_classes.custom_order`; `resolve_order` is unchanged.
- [drafted_players.py](drafted_players.py) + `statsplus_api.write_drafted_players_file` -> `drafted_picks`.
- Snapshot `meta.json` (`build_snapshot`, `touch_checked`, `snapshot_age`, `load_meta`) -> `league_snapshots`.
- `_refresh_jobs` -> `refresh_jobs`. On startup, any `running` row becomes
  `error: interrupted` (the process that owned it is gone), which replaces the
  20-minute `_job_is_stale` heuristic.

One-time importer (`db_import.py`, run from `migrate()` when
`app_meta.files_imported_at` is unset): `leagues.json` (incl. cookies and the
legacy `web_config.json` / `STATSPLUS_*` seeding now in
[web/settings.py](web/settings.py)), each class's `config.json` /
`custom_ranking.json` / `drafted_players.csv` (legacy name-format files are
resolved to ids here via the existing `_info_from_legacy_rows`, then that
code path is deleted), and each snapshot's `meta.json`. Source files stay on
disk until a later cleanup commit.

`trade-lists-plan.md` should then use a `trade_lists` / `trade_list_entries`
table instead of `trade_lists.json`.

## Phase 2 - Model runs + typed breakdown

Backend:
- New `results_store.py`: `save_run(scope, scope_id, method, source_version, scored)`
  (DELETE + INSERT in one transaction, pruning applied), `load_results(...)`,
  `load_breakdown(..., player_id)`, `run_is_fresh(...)`.
- [pipeline.py](pipeline.py): `write_player_scores` -> `save_run`. `EVAL_MODEL_FIELDNAMES`,
  `eval_model.csv`, `ranked_players.csv` and `ranking_csv.create_ranking_csv` go away.
- [league_snapshot.py](league_snapshot.py): `_score_and_write` -> `save_run`; delete
  `_disk_rows`, `ranked_method_is_fresh`, and the `_ranked_cache` LRU (it duplicates
  `service._league_payload_cache`).
- [web/service.py](web/service.py) / [web/class_index.py](web/class_index.py): build rows from
  `load_results`. Cache keys become `(class, method, revision, scored_at)` and
  `(league, method, snapshot.version, scored_at)`. Rows no longer carry `components`
  (`ratings` stays; the table's rating columns read it). Delete `_parse_components`
  and `_NP_SCALAR_RE`.
- C+ upload: `upload_csv_bytes` already builds on demand. `write_upload_file` becomes a
  CLI-only export.

GraphQL ([web/schema.graphql](web/schema.graphql)):
- Remove `RankedPlayer.components`; add `playerBreakdown(className, leagueId, method, playerId): ScoreBreakdown`.
- Typed breakdown, with modifier lists as `[NamedValue!]` since names vary by ranker:
  `ScoreBreakdown { playerType, batting: BattingBreakdown, pitching: PitchingBreakdown, rankAdjust }`.
  `batting` / `pitching` are null when pruned.

Frontend:
- Split `PlayerFields` so table, org-rankings and reorder queries don't fetch any
  breakdown. The detail card and compare view run `playerBreakdown` when opened.
- Rewrite the grouping helpers in
  [player-stats.ts](frontend/src/app/core/player-stats.ts) (`battingComponents`,
  `pitchingComponents`, `modifierGroup`, `otherComponents`, most of `KEY_LABELS`)
  against the typed shape. `showBatting` / `showPitching` checks become
  "is the side present".

CLI (output unchanged, reads from the DB):
- `results_store.ranked_rows_compat(ctx)` returns dicts with the keys the printers use
  (`id, name, position, age, model_score, position_player_score, pitcher_score,
  in_game_potential, demand, overall_ranking, components`). `overall_ranking` is the
  resolved custom-order index. `components` is the flattened breakdown for `-v`.
- Swap the CSV reads in `print_evals.py`, `print_pos_distribution.py`,
  `print_org_summaries.py`, `print_draftees.py`; drop the `json.loads(...replace("'", '"'))`
  in both printers.
- `upload_drafted_players.py`: `process_class` + `write_upload_file(ctx)` export.
- `update_config.py`: writes `draft_classes`.

## Phase 3 - Raw inputs

Today `datasets/<class>.csv` and `league_snapshots/<id>/players.csv` / `teams.csv`
are files that the scorers stream through `GamePlayer`. They move into `app.db`;
the app then reads and writes no raw CSV except the season archives.

The original comparison, with the size and query rows updated 2026-12-30:

| | Keep as files | Move into the DB |
| --- | --- | --- |
| Work | None beyond phases 1-2 | Rewrite upload + snapshot ingest, `get_game_players`, scorer input streams |
| Consistency | Two stores per class/league; delete / refresh must touch both | One transaction for "new snapshot + bump version" |
| League side queries | Pickers already use the stored summary (fdf3e50). One-player and one-org reads still scan the whole CSV. | Indexed lookups by player or org |
| Detail ratings | Whole dataset parsed into `GamePlayer`s per cache build | Possible point lookup by id |
| Size | Unchanged (~40 MB datasets + ~4 MB per snapshot locally) | Row-per-dict JSON is ~3.3x CSV. A JSON **array** per row, with the column list kept once on the parent, is ~1.6x: 62 MB for the 73 local datasets, 6.3 MB for the local `yfmlb` snapshot (7.2 MB with its indexes). |
| Inspectability | Open the CSV | Needs an export / `sqlite3` |

Speed is not the main reason to do this. Measured locally on the 14,891-row `yfmlb`
snapshot (single runs):

| Read | CSV | SQLite |
| --- | --- | --- |
| Whole snapshot | 1.2 s | 0.9 s |
| One org | whole-file scan | 0.06 s |
| One player | scan until found | under 1 ms |

The DB rows came back identical to `csv.DictReader`'s.

### Schema (migration 14)

```sql
ALTER TABLE draft_classes ADD COLUMN columns TEXT;       -- JSON header, in file order
ALTER TABLE league_snapshots ADD COLUMN columns TEXT;
ALTER TABLE league_snapshots ADD COLUMN team_columns TEXT;

CREATE TABLE class_players (
  class_name TEXT NOT NULL REFERENCES draft_classes(name) ON DELETE CASCADE,
  row_index INTEGER NOT NULL,
  player_id TEXT NOT NULL,           -- the ID column, '' when blank
  attrs TEXT NOT NULL,               -- JSON array of strings, aligned to `columns`
  PRIMARY KEY (class_name, row_index)
);

CREATE TABLE snapshot_players (
  league_id TEXT NOT NULL REFERENCES leagues(id) ON DELETE CASCADE,
  row_index INTEGER NOT NULL,
  player_id TEXT NOT NULL,
  org_id TEXT NOT NULL,              -- snap_org_id
  attrs TEXT NOT NULL,
  PRIMARY KEY (league_id, row_index)
);
CREATE INDEX snapshot_players_id ON snapshot_players(league_id, player_id);
CREATE INDEX snapshot_players_org ON snapshot_players(league_id, org_id);

CREATE TABLE snapshot_teams (
  league_id TEXT NOT NULL REFERENCES leagues(id) ON DELETE CASCADE,
  row_index INTEGER NOT NULL,
  attrs TEXT NOT NULL,
  PRIMARY KEY (league_id, row_index)
);
```

- Every value stays a string, as `csv.DictReader` gives it, so scores can't move.
- Rows are keyed by position, not player id. That keeps file order and any repeated
  or blank ids, so each reader treats them as it does now.
- Four local datasets repeat a column name. The header is stored as is, and
  `dict(zip(columns, attrs))` keeps the last one, like `DictReader`.
- Only the columns something looks up by are split out. Level, Rule 5 and service
  time stay in `attrs`: the league view reads every row anyway.

### Step 1 - `raw_store.py` and the readers' interface

No behaviour change; still on files.

- New `raw_store.py`: `class_rows(name)`, `class_ids(name)`, `class_count(name)`,
  `snapshot_rows(league_id, org=None)`, `snapshot_row(league_id, player_id)`,
  `team_rows(league_id)`, `has_snapshot(league_id)`. All return the same dicts as
  today. They read the CSVs until step 3.
- The solvers take rows instead of a path: `solve` in [roster/plan.py](roster/plan.py),
  [roster/league.py](roster/league.py) and [season/teams.py](season/teams.py), plus
  `org_rows` and `rows_by_org`. Their CLIs read the CSV themselves and pass rows, and
  [season/fit.py](season/fit.py) reads the `.csv.gz` directly, with no temp file.
- Point every app reader at `raw_store`:

| File | Readers |
| --- | --- |
| [pipeline.py](pipeline.py), [get_game_players.py](get_game_players.py) | `load_player_data`, `get_game_players` |
| [league_snapshot.py](league_snapshot.py) | `_score`, `_build_summary` |
| [web/service.py](web/service.py) | `_dataset_ids`, `_dataset_count`, `_game_players_by_id`, `_snapshot_side_tables`, `_snapshot_row`, `league_snapshot_player`, `_prone_by_id`, `_read_teams_csv`, the roster / batting order / season solves |

Editing `roster/` changes its code version, so stored roster pages may be solved again
after the deploy.

### Step 2 - Tables and import

- Migration 14 creates the tables and imports the files through
  [db_import.py](db_import.py): each registered class's dataset and each league's
  `players.csv` / `teams.csv`, one file at a time to keep memory down.
- Run `normalise_dataset`'s header fix on the way in. After that it runs at upload
  only, not on every scoring.
- The import must not bump `data_version` or the snapshot `version`: the stored
  rankings stay current and nothing re-scores.
- A missing file imports nothing (the class or league shows as having no data, as
  now). An unreadable one stops the migration, which rolls back and leaves the files
  as they were.

### Step 3 - Switch reads and writes

- **Upload** ([load_draft_class.py](load_draft_class.py)): parse, normalise and
  validate the staged file, then replace the class's rows and bump `data_version` in
  one transaction. `create_dataset` (CLI) does the same.
- **Refresh** (`build_snapshot`): replace players and teams, store the summary and
  bump `version` in one transaction. Fetching and joining stay outside it, so the
  write lock is held only for the inserts.
- **Reads:** switch `raw_store` to the tables. A read that needs the header and the
  rows takes both in one read transaction, so a refresh can't land between them.
- **Freshness:** drop the mtime keys. The summary is keyed by snapshot `version`, and
  `ClassIndex.source_mtimes` relies on the run and `revision`.
- **Existence:** `ctx.exists()` and the `data_file.exists()` checks ask the DB.
- **Deletes:** the rows cascade from `draft_classes` / `leagues`. Deleting a league
  still removes its folder, for the archives and roster pages.

### Step 4 - Archives and export

- Season archives stay as `archive/<season>.csv.gz`: written once, never queried by
  the app, and read directly by the fitting code. `archive_season_snapshot` writes
  them from the DB rows in the same format.
- New `python -m raw_store export --out <dir> [--class X] [--league Y]` writes the
  tables back out in today's layout (`datasets/`, `league_snapshots/<id>/`).
- `eval_rankings.py`, `ranking/fitting/*` and the roster CLI keep reading CSVs, from
  an export. Refreshing `fly_data/` becomes: export to a temp folder on the machine,
  then download that.
- Update the app-running skill's `seed.py`, which seeds a data folder with these files.

### Step 5 - Verify and deploy

1. `tests/test_e2e_golden.py` passes with its goldens unchanged.
2. New tests: import then export gives the same rows, including repeated headers and
   ids; a failed refresh or upload leaves the old rows and version in place; the
   import leaves stored runs current; deletes cascade.
3. On a copy of the Fly data, compare old and new output for every class, both league
   rankings, a roster page, a batting order and the season sim. Time the migration
   and watch its memory (the machine has 2 GB).
4. Check free space on the volume: allow about 1.6x the CSVs, plus the same again for
   the write-ahead log during the import.
5. Take a volume snapshot, then deploy. The files stay in place, unused.

**Rolling back:** the old code still runs against the new schema and reads the old
files. Leagues need a refresh; classes uploaded since the deploy have to be exported
first.

### Step 6 - Cleanup (separate commit, after a few refreshes in prod)

- Delete the imported raw files: `datasets/*.csv`, and `players.csv` / `teams.csv` in
  each league folder.
- Delete what phases 1-2 left behind: `leagues.json`, `web_config.json`,
  `trade_lists.json`, `meta.json`, and the `<Ranker>/` folders, `config.json`,
  `custom_ranking.json` and `drafted_players.csv` under `processed_classes/`.
- Keep `archive/`, `forecast/`, `roster-pages/` and `league_stats/`.
- Before deleting local datasets, check that each one was imported; the fitting
  scripts use them.
- Remove `data_file` / `teams_file` and the file-reading code. Keep the importer while
  any pre-phase-3 data folder still needs it.

### Out of scope

`league_stats/` (stats, game logs, schedules, injury logs), `roster-pages/`, the C+
upload export and `training_data/` stay as files.

## Tests

- `conftest.data_dir` also yields a fresh DB under `tmp_path`. `sample_class` inserts a
  `draft_classes` row instead of writing `config.json`.
- Rewrite storage tests in `test_context.py`, `test_custom_ranking.py`, `test_leagues.py`
  (incl. legacy-migration tests -> importer tests), `test_pipeline.py`.
- `test_league_snapshot.py`: replace the mtime disk-cache and LRU tests with
  `source_version` freshness tests.
- Delete the four `_parse_components` tests in `test_service.py`.
- New: breakdown pruning per type, non-positive values kept, importer idempotency,
  `refresh_jobs` startup reset, `playerBreakdown` GraphQL.

## Rollout

Phases 1-2 (steps 1-3 done 2026-10-27; phase 3 has its own steps above):

1. Take a volume snapshot before deploying (`fly volumes snapshots create <vol-id>`).
2. Deploy phase 1; confirm leagues / classes / custom orders / drafted counts match.
3. Deploy phase 2; the first view of each class / league re-scores it (same lazy
   path the league view uses today, under `HEAVY_SCORING_LOCK`).
4. Separate cleanup commit deletes the imported JSON / CSV state and the
   `<Ranker>/` output folders. **Open** - moved to phase 3, step 6.
