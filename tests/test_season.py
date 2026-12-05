"""season/: the game log, the schedule, the calibration fits and the playoff
bracket (plans/season-sim-plan.md)."""
import numpy as np
import pytest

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


# ------------------------------------------------------------------ injuries

def test_injury_log_keeps_playing_levels_and_round_trips(data_dir):
    from datetime import date

    from season import injuries as I

    rows = [{"ID": "1", "POS": "SP", "Lev": "AAA", "Prone": "Fragile", "injury_days": "12"},
            {"ID": "2", "POS": "SS", "Lev": "MLB", "Prone": "Durable", "injury_days": "0"},
            {"ID": "3", "POS": "CF", "Lev": "FA", "Prone": "Normal", "injury_days": "40"}]
    I.write_log("lg", "2122-06-20", rows)
    [(day, got)] = I.read_logs("lg")
    assert day == date(2122, 6, 20)
    assert got == {"1": ("P", I.PRONE.index("Fragile"), 12), "2": ("H", I.PRONE.index("Durable"), 0)}
    # a snapshot from before the injury columns: no log
    assert I.write_log("lg", "2122-06-21", [{"ID": "1", "POS": "C", "Lev": "MLB", "Prone": "Normal"}]) is None


def _season_logs(lam, mu, sigma, players=12_000, seed=3):
    """Two logs of a league whose players all get hurt at `lam` a day, for 1
    + lognormal(mu, sigma) days, from opening day (4/6): on 6/20 and 7/20."""
    from datetime import date

    rng = np.random.default_rng(seed)
    days = np.zeros((players, 120), dtype=int)       # days left, each day from opening day
    for i in range(players):
        t = rng.exponential(1 / lam)
        while t < 120:
            length = int(round(1 + np.exp(mu + sigma * rng.standard_normal())))
            a = int(t)
            for d in range(a, min(120, a + length)):
                days[i, d] = a + length - d
            t = a + length + rng.exponential(1 / lam)
    opening = date(2122, 4, 6)
    logs = []
    for day in (date(2122, 6, 20), date(2122, 7, 20)):
        k = (day - opening).days
        logs.append((day, {str(i): ("H" if i % 2 else "P", 2, int(days[i, k])) for i in range(players)}))
    return logs, {2122: opening}


def test_injury_fit_recovers_the_hazard_and_lengths():
    from season import injuries as I

    lam, mu, sigma = 0.004, np.log(5.0), 1.3
    logs, opening = _season_logs(lam, mu, sigma)
    rates = I.fit(logs, opening, "lg")
    for s in I.SIDES:
        assert rates.hazard[s][2] == pytest.approx(lam, rel=0.2)
        assert rates.median(s, 2) == pytest.approx(1 + np.exp(mu), rel=0.3)
    # the 6/20 -> 7/20 check: new injuries as the rates expect
    for s, prone, healthy, seen, expected in I.check(logs, opening, rates):
        assert seen == pytest.approx(expected, rel=0.25)


def test_outages_start_with_todays_injured_and_never_overlap():
    from season import injuries as I

    rates = I.Rates({"H": [0.01] * 5, "P": [0.01] * 5}, {"H": 1.5, "P": 1.5}, {"H": 1.0, "P": 1.0}, 0.0, "t")
    rng = np.random.default_rng(4)
    sims, days = 200, 150
    s, p, a, b = I.outages(rng, sims, ["H", "P"], [2, 2], [10, 0], days, rates)
    assert (a >= 0).all() and (b <= days).all() and (b > a).all()
    first = (p == 0) & (a == 0)
    assert first.sum() == sims and (b[first] >= 10).all()
    for sim in range(20):
        for player in (0, 1):
            k = (s == sim) & (p == player)
            order = np.argsort(a[k])
            assert (a[k][order][1:] >= b[k][order][:-1]).all()


def _hurt_league():
    from season.teams import Injury, Starter, Team

    rot = lambda era: [Starter(f"s{era}{n}", "S", "vR", era, 6.0) for n in range(5)]
    depth = [Starter("d1", "D", "vR", 6.0, 5.0)] * 3

    def team(org, star_days=0, back=None):
        t = Team(org, f"T{org}", {"vR": 4.5, "vL": 4.5}, rot(4.0), 4.0, 0.0, depth=depth)
        t.players = [Injury(f"{org}-bat", "Bat", "H", 2, star_days, off={"vR": 0.3, "vL": 0.3}, field=0.05),
                     *[Injury(s.id, s.name, "P", 2, 0, slot=n) for n, s in enumerate(t.rotation)]]
        if back:
            t.players.append(back)
        return t

    from season.teams import Injury as Inj

    return {1: team(1, star_days=200), 2: team(2), 3: team(3, back=Inj("x", "Back", "H", 2, 0, back=True,
                                                                       off={"vR": 0.2, "vL": 0.2}))}


def test_injury_effects_hurt_the_club_missing_its_star_and_center_the_rest():
    from datetime import date

    from season import injuries as I

    teams = _hurt_league()
    games = [G.Game(f"g{n}", f"2043-05-{1 + n // 3:02d}", G.REGULAR, h, a, 0, 0, "", "", 9)
             for n, (h, a) in enumerate([(1, 2), (2, 3), (3, 1)] * 30)]
    rates = I.Rates({"H": [0.002] * 5, "P": [0.002] * 5}, {"H": 1.5, "P": 1.5}, {"H": 1.0, "P": 1.0}, 0.0, "t")
    coef = {"off": 1.0, "pitch": 1.0, "fielding": -1.0, "home": 0.3}
    eff = I.Effects([1, 2, 3], teams, games, date(2043, 5, 1), rates, coef)
    dh, da = eff.draw(np.random.default_rng(5), 400)
    runs = {c: [] for c in (1, 2, 3)}
    for n, g in enumerate(games):
        runs[g.home].append(dh[:, n].mean())
        runs[g.away].append(da[:, n].mean())
    scored = {c: np.mean(v) for c, v in runs.items()}
    # club 1's star is out all season: it scores the least; club 3's bat back
    # from day 0 scores the most
    assert scored[1] < scored[2] < scored[3]
    assert scored[1] == pytest.approx(scored[2] - 0.3, abs=0.03)
    # a season's injuries from opening day: centered on the league
    spread = eff.spread(np.random.default_rng(6), sims=400, season=150)
    assert abs(spread.mean()) < 0.01 and spread.std() > 0
