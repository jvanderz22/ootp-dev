"""season/: the game log, the schedule, the calibration fits and the playoff
bracket (plans/season-sim-plan.md)."""
import numpy as np

from season import fit as F
from season import games as G
from season import playoffs as P
from season import sim

HEADER = "game_id,league_id,home_team,away_team,date,game_type,played,innings,runs0,runs1,starter0,starter1\n"


def test_game_log_names_the_sides():
    # StatsPlus puts the away club in runs0 / starter0
    text = HEADER + "1,153,10,20,2042-04-01,0,1,9,2,5,700,800\n" + "2,153,20,10,2042-04-02,3,1,9,4,1,701,801\n"
    first, second = G.parse(text)
    assert (first.home, first.away, first.home_runs, first.away_runs) == (10, 20, 5, 2)
    assert (first.home_starter, first.away_starter) == ("800", "700")
    assert first.home_won and not second.home_won
    assert second.game_type == G.PLAYOFF


def test_game_log_round_trips(data_dir):
    games = G.parse(HEADER + "1,153,10,20,2042-04-01,0,1,9,2,5,700,800\n" + "2,153,10,20,2043-04-01,0,1,10,3,3,1,2\n")
    G.write("lg", games)
    assert G.seasons("lg") == [2042, 2043]
    assert G.read("lg", 2042) == [games[0]]


def _game(home, away, date="2042-05-01"):
    return G.Game("x", date, G.REGULAR, home, away, 1, 0, "", "", 9)


def test_rest_of_schedule_keeps_each_clubs_count():
    template = [_game(1, 2), _game(2, 1), _game(3, 4), _game(4, 3), _game(1, 3), _game(2, 4)]
    # 1-2 as last season, 4-1 reversed, and 3 v 2: a pair last season didn't have
    banked = [_game(1, 2), _game(4, 1), _game(3, 2)]
    rest = sim._rest(template, banked, 2043)
    count = lambda games: np.bincount([c for g in games for c in (g.home, g.away)], minlength=5)[1:]
    assert list(count(template)) == [3, 3, 3, 3]
    assert list(count(banked) + count(rest)) == [3, 3, 3, 3]


def test_bracket_order():
    assert P.bracket(8) == [1, 8, 4, 5, 2, 7, 3, 6]
    assert P.bracket(4) == [1, 4, 2, 3]


def _strength_odds(n):
    """The lower club index always wins."""
    p = np.zeros((n, n))
    for i in range(n):
        for j in range(n):
            p[i, j] = 1.0 if i < j else 0.0
    return np.clip(p, 1e-9, 1 - 1e-9)


def test_reseeded_bracket_with_byes():
    rng = np.random.default_rng(0)
    fmt = P.FORMATS["yfmlb"]
    # seeds 1-6 are clubs 5, 4, 3, 2, 1, 0: the worst seed is the best club
    seeded = np.tile(np.array([5, 4, 3, 2, 1, 0]), (50, 1))
    champ, reached = P.league_bracket(seeded, fmt, _strength_odds(6), rng)
    assert (champ == 0).all()
    # round 2 holds the two byes and the round-1 winners (clubs 0 and 1)
    assert sorted(reached[1][0]) == [0, 1, 4, 5]


def test_fixed_bracket_pairs_one_and_eight_side():
    rng = np.random.default_rng(0)
    fmt = P.FORMATS["wbf"]
    # club k is seed k+1, and club 7 (seed 8) can't lose; it meets 4v5's winner next
    p = _strength_odds(8)[::-1, ::-1].copy()
    seeded = np.tile(np.arange(8), (20, 1))
    champ, reached = P.league_bracket(seeded, fmt, p, rng)
    assert (champ == 7).all()
    assert list(reached[1][0]) == [7, 4, 6, 5]


def test_win_fit_recovers_its_slope():
    rng = np.random.default_rng(1)
    p0 = rng.uniform(0.3, 0.7, 40_000)
    true = F.WinsFit(home=0.1, slope=1.3)
    won = (rng.random(p0.size) < true.prob(p0)).astype(float)
    got = F.fit_wins(p0, won)
    assert abs(got.slope - 1.3) < 0.08 and abs(got.home - 0.1) < 0.04


def test_talent_spread_nets_out_luck():
    rng = np.random.default_rng(2)
    clubs, per = 30, 160
    games, keys, p, won = [], [], [], []
    for k in range(clubs * per // 2):
        h, a = rng.choice(clubs, 2, replace=False)
        games.append(_game(int(h), int(a)))
    case = F.Case("lg", "2042-01-01", {}, games, 4.5, {})
    q = np.full(len(games), 0.5)
    w = (rng.random(len(games)) < q).astype(float)
    talent, resid, luck = F.talent_sd(case, list(range(len(games))), q, w)
    # coin flips: whatever spread shows is luck
    assert talent < 0.02 and abs(resid - luck) < 0.02


GRID = """<table><tr>
<td class="gt" align="center">M</td><td class="gt" align="center">D</td>
<td class="gt" align="center">AAA</td><td class="gt" align="center">BBB</td>
<td class="gt" align="center">CCC</td><td class="gt" align="center">DDD</td>
</tr>
<tr><td class="ge">3</td><td class="ge">30</td>
<td class="gh"><a href="../teams/team_2.html">BBB</a></td><td class="ga"><a href="../teams/team_1.html">AAA</a></td>
<td class="go"></td><td class="go"></td></tr>
<tr><td class="ge">4</td><td class="ge">6</td>
<td class="ga"><a href="../teams/team_3.html">CCC</a></td><td class="gh"><a href="../teams/team_4.html">DDD</a></td>
<td class="gh"><a href="../teams/team_1.html">AAA</a></td><td class="ga"><a href="../teams/team_2.html">BBB</a></td></tr>
<tr><td class="ge">7</td><td class="ge">14</td>
<td class="gh"><a href="../teams/team_4.html">DDD</a></td><td class="go"></td>
<td class="go"></td><td class="ga"><a href="../teams/team_1.html">AAA</a></td></tr>
</table>"""


def test_schedule_grid_reads_home_and_spring_training():
    from season import schedule as SC

    games = SC.parse(GRID, 2043)
    got = [(g.date, g.home, g.away, g.game_type) for g in games]
    # a gh cell: the column's club is home; 3/30 is before the break, so spring
    assert got == [("2043-03-30", 1, 2, SC.SPRING),
                   ("2043-04-06", 2, 4, G.REGULAR), ("2043-04-06", 3, 1, G.REGULAR),
                   ("2043-07-14", 1, 4, G.REGULAR)]


def test_regular_season_starts_after_the_spring_break_not_the_all_star_break():
    from datetime import date

    from season import schedule as SC

    days = [date(2043, 3, 30), date(2043, 3, 31), date(2043, 4, 6), date(2043, 7, 10), date(2043, 7, 15)]
    assert SC.regular_start(days) == date(2043, 4, 6)
    # no spring training on the grid: everything is the regular season
    assert SC.regular_start([date(2043, 4, 6), date(2043, 4, 7), date(2043, 7, 15)]) == date(2043, 4, 6)
