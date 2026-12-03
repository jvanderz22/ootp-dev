"""Process-wide cache of scorer instances.

The attribute models train lazily from training_data/*.csv on first use and then
cache on the scorer instance. Building a fresh scorer per web request would
retrain ~13 XGBoost models every time, so hand out memoized instances keyed by
their constructor arguments. `warm()` pays the training cost once, up front -
the server runs it on a background thread (`start_background_warm`) so it can
take requests while the models train.
"""
import threading
from functools import lru_cache

from scoring.pitcher_scorer import RP_OVERALL_MODIFIER, PitcherScorer
from scoring.position_player_scorer import PositionPlayerScorer

# Serialises the memory- and CPU-heavy full scoring passes (a class reprocess and
# a league-snapshot ranking each score ~15k players). On the single shared CPU /
# 512MB the app runs on, two of these at once starve the event loop and risk an
# OOM kill; holding this lock keeps peak usage to one pass at a time.
HEAVY_SCORING_LOCK = threading.Lock()

# Clear while a background warm-up runs. A scorer handed out meanwhile would
# train its own copy of every model alongside it, so the lookups wait instead.
_warmed = threading.Event()
_warmed.set()


def get_position_player_scorer(score_type: str = "potential") -> PositionPlayerScorer:
    _warmed.wait()
    return _position_player_scorer(score_type)


def get_pitcher_scorer(
    score_type: str = "potential", rp_multiplier: float = RP_OVERALL_MODIFIER
) -> PitcherScorer:
    _warmed.wait()
    return _pitcher_scorer(score_type, rp_multiplier)


@lru_cache(maxsize=None)
def _position_player_scorer(score_type: str) -> PositionPlayerScorer:
    return PositionPlayerScorer(score_type)


@lru_cache(maxsize=None)
def _pitcher_scorer(score_type: str, rp_multiplier: float) -> PitcherScorer:
    return PitcherScorer(type=score_type, rp_multiplier=rp_multiplier)


def warm() -> None:
    """Train and cache every scorer/model combination the rankers use."""
    from models.game_players import GamePlayers

    # A single synthetic player is enough to force every lazy model to train.
    sample = GamePlayers([_SAMPLE_ROW]).game_players[0]
    for score_type in ("potential", "overall"):
        _position_player_scorer(score_type).score(sample)
    for score_type in ("potential", "overall"):
        for rp_multiplier in (RP_OVERALL_MODIFIER, RP_OVERALL_MODIFIER - 0.1):
            _pitcher_scorer(score_type, rp_multiplier).score(sample)


def start_background_warm(then=None) -> None:
    """Run `warm()` on a background thread, then `then()` if given. Scorer
    lookups block until the warm-up is done; a failed warm-up only means the
    models train on first use instead."""
    _warmed.clear()

    def run():
        try:
            warm()
        except Exception as exc:  # best effort
            print(f"[startup] model warm-up skipped: {exc}", flush=True)
        finally:
            _warmed.set()
        if then is not None:
            then()

    threading.Thread(target=run, daemon=True, name="model-warm").start()


# Minimal row covering the fields the scorers read; values are mid-scale ratings.
_SAMPLE_ROW = {
    "ID": "0", "POS": "SP", "Name": "Warm Up", "Age": "20", "ORG": "-", "Lev": "-",
    "OVR": "40", "POT": "50", "DEM": "$1.0m", "Sign": "Easy", "SctAcc": "Average",
    "T": "Right", "B": "Right", "Prone": "Normal", "AD": "N", "LOY": "N", "FIN": "N",
    "INT": "N", "WE": "N", "LEA": "N",
    "CON P": "40", "GAP P": "40", "POW P": "40", "EYE P": "40", "K P": "40",
    "CON": "40", "GAP": "40", "POW": "40", "EYE": "40", "K's": "40",
    "BBT": "Normal", "GBT": "Normal", "FBT": "Normal",
    "SPE": "40", "STE": "40", "RUN": "40",
    "C ARM": "40", "C ABI": "40", "C FRM": "40",
    "IF RNG": "40", "IF ARM": "40", "IF ERR": "40", "TDP": "40",
    "OF RNG": "40", "OF ARM": "40", "OF ERR": "40",
    "STU P": "40", "MOV P": "40", "CONT P": "40",
    "STU": "40", "MOV": "40", "CONT": "40",
    "STM": "45", "VT": "92-94", "G/F": "NEU",
    "FBP": "45", "CHP": "40", "CBP": "40", "SLP": "40", "SIP": "-", "SPP": "-",
    "CTP": "-", "FOP": "-", "CCP": "-", "SCP": "-", "KNP": "-", "KCP": "-",
}
