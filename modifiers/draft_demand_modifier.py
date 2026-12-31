"""What a draftee's bonus demand costs him: one curve of his ask against what a
pick at his rank absorbs (2026-12-30; eight tables by rank bucket before it,
whose edges could cost a player 40% of his value for one spot).

    par(rank) = PAR_ASK x ((PAR_RANK + OFFSET) / (rank + OFFSET)) ^ RANK_POWER
    factor    = FLOOR + (1 - FLOOR) / (1 + (ask / par) ^ STEEPNESS)

An ask at `par` costs half of the most a demand can. The numbers are a
least-squares fit to the old tables over the real asks of four classes (yfmlb
2042-43, WBF 2121-22), so the penalties are about as harsh as they were (rms
0.07, mostly the old steps); the old tables were judgment, and so is this.
OFFSET is set, not fit: without it par runs away at the top of the board and
$11.5m at rank 15 costs 3%, where the old tables took 15%.
"""
import re

from modifiers.base_rank_modifier import BaseRankModifier

FLOOR = 0.4                      # the most a demand costs, and "Impossible"
PAR_ASK, PAR_RANK = 4.97e6, 50
OFFSET = 20                      # judgment (2026-12-30)
RANK_POWER = 1.57
STEEPNESS = 3.94


def parse_demand(demand) -> float:
    """"$650k" / "$1.8m" in dollars."""
    scale = {"k": 1e3, "m": 1e6}.get(demand[-1])
    if scale is None:
        raise ValueError("Invalid Demand", demand)
    return float(re.sub(r"[^0-9.]", "", demand)) * scale


def demand_factor(ask, rank) -> float:
    """The share of his value a player ranked `rank` keeps asking `ask`."""
    par = PAR_ASK * ((PAR_RANK + OFFSET) / (rank + OFFSET)) ** RANK_POWER
    return FLOOR + (1 - FLOOR) / (1 + (ask / par) ** STEEPNESS)


class DraftDemandModifier(BaseRankModifier):
    @classmethod
    def calculate_player_modifier(cls, player, rank):
        if player.demand == "Slot":
            return 1
        if player.demand == "Impossible":
            return FLOOR
        return demand_factor(parse_demand(player.demand), rank)
