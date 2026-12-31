"""End-to-end processing for one draft class, importable and context-driven.

    process_class(ctx)
      -> load GamePlayer rows from the stored dataset (raw_store)
      -> rank with the class's method under every engine and store the runs
         (results_store; see ranking_engine.py)
"""
import ranking_engine
import raw_store
import results_store
from context import DraftClassContext
from models.game_players import GamePlayer


def load_player_data(ctx):
    """Yield GamePlayers lazily so the ranker can score in batches."""
    return (GamePlayer(row) for row in raw_store.class_rows(ctx.name))


def write_player_scores(ctx, players, engine=None) -> None:
    from scoring.model_cache import HEAVY_SCORING_LOCK

    with HEAVY_SCORING_LOCK:
        _write_player_scores(ctx, players, engine or ranking_engine.current())


def _write_player_scores(ctx, players, engine) -> None:
    print(f"Ranking using ranking method {ctx.ranking_method} ({engine})")
    ranker = ranking_engine.get_ranker(ctx.ranking_method, engine, league=ctx.config.get("league_id"))
    scored = ranker.rank(players)
    results_store.save_run(
        results_store.CLASS,
        ctx.name,
        ctx.ranking_method,
        ctx.data_version,
        [results_store.result_from_scored(s) for s in scored],
        engine=engine,
        manifest=ranker.manifest(ctx.data_version) if hasattr(ranker, "manifest") else None,
    )


def _run(ctx, engine):
    return results_store.run_info(results_store.CLASS, ctx.name, ctx.ranking_method, engine)


def _has_current_run(ctx, engine) -> bool:
    return results_store.is_current(_run(ctx, engine), ctx.data_version)


def _is_processed(ctx) -> bool:
    """Some engine scored the class's current dataset, by whatever model."""
    return any(
        (info := _run(ctx, e)) is not None and info["source_version"] == ctx.data_version
        for e in ranking_engine.ENGINES
    )


def class_results(ctx, with_breakdown=False):
    """The class's ranking under the current engine (`results_store.class_results`),
    scored now if the class is processed but not by this engine's current model
    yet - say, it was processed before the engine existed, or before a deploy
    changed the model. None if it isn't processed."""
    engine = ranking_engine.current()
    results = results_store.class_results(ctx, with_breakdown, engine)
    if results is not None:
        return results
    score_if_stale(ctx, engine)
    return results_store.class_results(ctx, with_breakdown, engine)


def score_if_stale(ctx, engine) -> bool:
    """Score a processed class whose stored `engine` run is missing or stale -
    say a deploy changed the model. Whether it scored."""
    from scoring.model_cache import HEAVY_SCORING_LOCK

    if not _is_processed(ctx) or _has_current_run(ctx, engine):
        return False
    with HEAVY_SCORING_LOCK:
        # re-check: a concurrent request may have scored it while we waited
        if _has_current_run(ctx, engine):
            return False
        _write_player_scores(ctx, load_player_data(ctx), engine)
    return True


def process_class(ctx) -> None:
    """Score the class under every engine - a class is small, and this keeps
    the engine toggle instant."""
    ctx.ensure_dirs()
    for engine in ranking_engine.ENGINES:
        write_player_scores(ctx, load_player_data(ctx), engine)


if __name__ == "__main__":
    from constants import DRAFT_CLASS_NAME

    ctx = DraftClassContext(DRAFT_CLASS_NAME)
    print(f"Running evals for {DRAFT_CLASS_NAME}!")
    process_class(ctx)
