"""What a bonus demand costs a draftee: smooth in his rank and his ask."""
from types import SimpleNamespace

import pytest

from modifiers.draft_demand_modifier import (
    FLOOR, PAR_ASK, PAR_RANK, DraftDemandModifier, demand_factor, parse_demand,
)

ASKS = [3e5, 6.5e5, 1.8e6, 4.5e6, 6.5e6, 11.5e6]


def _factor(demand, rank):
    return DraftDemandModifier.calculate_modified_score(SimpleNamespace(demand=demand), rank)


def test_demands_parse():
    assert parse_demand("$650k") == pytest.approx(650_000)
    assert parse_demand("$1.8m") == pytest.approx(1_800_000)
    assert parse_demand("$10m") == pytest.approx(10_000_000)
    with pytest.raises(ValueError):
        parse_demand("lots")


def test_slot_is_free_and_impossible_costs_the_most():
    assert _factor("Slot", 200) == 1 and _factor("Impossible", 1) == FLOOR


def test_an_ask_at_par_costs_half_the_most():
    assert demand_factor(PAR_ASK, PAR_RANK) == pytest.approx((1 + FLOOR) / 2)


@pytest.mark.parametrize("ask", ASKS)
def test_one_spot_never_costs_much_and_never_helps(ask):
    by_rank = [demand_factor(ask, r) for r in range(1, 501)]
    drops = [a - b for a, b in zip(by_rank, by_rank[1:])]
    assert min(drops) >= 0 and max(drops[14:]) < 0.05
    assert FLOOR <= by_rank[-1] <= by_rank[0] <= 1


def test_a_bigger_ask_costs_more():
    for rank in (10, 50, 200):
        by_ask = [demand_factor(a, rank) for a in ASKS]
        assert by_ask == sorted(by_ask, reverse=True)


def test_the_biggest_asks_cost_something_near_the_top():
    assert 0.80 < demand_factor(11.5e6, 15) < 0.90
    assert demand_factor(11.5e6, 1) > 0.97
