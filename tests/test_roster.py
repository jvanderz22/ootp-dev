"""The roster optimizer (plans/roster-optimizer-plan.md): per-player inputs off
the value stage, the hitter program (two lineups, rest days, backups) and the
pitcher program (rotation, bullpen, the left-handed pockets, the lefty nudge)."""
import pytest

from league_snapshot import join_rows
from models.game_players import GamePlayer
from ranking import fielding_talent
from ranking.profiles import FULL_TIME
from ranking.stages.talent import Talent
from ranking.stages.value import Value
from ranking.state import PlayerState
from roster import hitters as H
from roster import pitchers as P
from roster.inputs import POSITIONS, Hitter, Pitcher, read
from scoring.runtime_components import runtime_components_scope
from tests.test_league_snapshot import make_snapshot_csvs

FIELD = [p for p in POSITIONS if p != "DH"]


def hitter(name, at, vr=1.0, vl=None, covers=(), on_base=100, glove=0.0):
    """A hitter worth `vr` / `vl` WAR at each position in `at` (and DH), who
    backs up `covers`."""
    vl = vr if vl is None else vl
    fielding = {p: glove for p in (*at, "DH")}
    fielding.update({p: 0.0 for p in covers})
    return Hitter(name, name, "MLB", 27, "R", at[0] if at else "DH",
                  {"vR": 100 + 10 * vr, "vL": 100 + 10 * vl}, {"vR": vr, "vL": vl}, fielding,
                  0.0, 0.0, frozenset((*at, *covers)) - {"DH"}, {"vR": on_base, "vL": on_base})


def team(**overrides):
    """A regular at every position, a DH, and a utility man and backup
    catcher worth nothing."""
    players = {p: hitter(f"{p} regular", [p], 2.0) for p in FIELD}
    players["DH"] = hitter("DH regular", [], 2.0)
    players["UT1"] = hitter("UT1", ["2B"], 0.0, covers=[p for p in FIELD if p != "C"])
    players["UT2"] = hitter("UT2", ["SS"], 0.0, covers=[p for p in FIELD if p != "C"])
    players["C2"] = hitter("C2", ["C"], 0.0)
    players.update(overrides)
    return [x for x in players.values() if x is not None]


# -- hitters --------------------------------------------------------------------

def test_a_platoon_bat_starts_only_against_the_hand_he_hits():
    masher = hitter("masher", ["1B"], vr=3.0, vl=-1.0)
    partner = hitter("partner", ["1B"], vr=-1.0, vl=3.0)
    got = H.solve(team(masher=masher, partner=partner))
    starts = {hand: {x.name for _, x in got.lineups[hand]} for hand in H.HAND_WEIGHT}
    assert "masher" in starts["vR"] and "masher" not in starts["vL"]
    assert "partner" in starts["vL"] and "partner" not in starts["vR"]
    assert len(got.roster) == H.HITTERS


def test_every_lineup_has_one_starter_a_position_and_a_player_once():
    got = H.solve(team())
    for hand in H.HAND_WEIGHT:
        positions = [p for p, _ in got.lineups[hand]]
        names = [x.name for _, x in got.lineups[hand]]
        assert sorted(positions) == sorted(POSITIONS)
        assert len(set(names)) == len(names)
    assert not got.holes


def test_the_bench_carries_a_second_catcher_over_a_better_bat():
    bat = hitter("bench bat", ["1B"], 1.5)
    got = H.solve(team(bat=bat, UT3=hitter("UT3", ["3B"], 0.0, covers=FIELD[1:])))
    names = {x.name for x in got.roster}
    assert "C2" in names
    assert [x.name for x, _ in got.backups["C"]] == ["C2"]
    assert sum(share for _, share in got.backups["C"]) == pytest.approx(1.0)


def test_backups_never_start_against_right_handers_and_keep_to_their_cap():
    got = H.solve(team())
    regulars = {x.id for _, x in got.lineups["vR"]}
    sliding = {(x.id, p) for x, _, p, _ in got.slides}
    load = {}
    for p, shares in got.backups.items():
        for x, share in shares:
            assert p in x.covers
            if (x.id, p) in sliding:
                continue
            assert x.id not in regulars
            load[x.id] = load.get(x.id, 0.0) + share * H.rest(p)
    for rows in got.fills.values():
        for x, games in rows:
            assert x.id not in regulars
            load[x.id] = load.get(x.id, 0.0) + games
    assert all(days <= H.BACKUP_CAP + 1e-6 for days in load.values())


def test_a_position_nobody_else_covers_is_a_hole_not_a_failure():
    no_ss = [p for p in FIELD if p not in ("C", "SS")]
    got = H.solve(team(UT1=hitter("UT1", ["2B"], 0.0, covers=no_ss),
                       UT2=hitter("UT2", ["3B"], 0.0, covers=no_ss)))
    assert ("backup", "SS") in got.holes
    assert H.rest("SS") * H.HOLE_WAR > 0


def test_a_regular_who_covers_slides_over_and_the_bench_takes_his_spot():
    # nobody on the bench plays SS, but the 3B regular does: on the SS's
    # rest days he moves over and a utility man plays 3B
    no_ss = [p for p in FIELD if p not in ("C", "SS")]
    got = H.solve(team(**{"3B": hitter("3B regular", ["3B"], 2.0, covers=["SS"])},
                       UT1=hitter("UT1", ["2B"], 0.0, covers=no_ss),
                       UT2=hitter("UT2", ["3B"], 0.0, covers=no_ss)))
    assert ("backup", "SS") not in got.holes
    assert [(x.name, q, p) for x, q, p, _ in got.slides] == [("3B regular", "3B", "SS")]
    assert [x.name for x, _ in got.backups["SS"]] == ["3B regular"]
    assert sum(games for _, games in got.fills["3B"]) == pytest.approx(H.rest("SS"))
    from roster.plan import positions
    assert got.war == pytest.approx(sum(w for _, w, _ in positions(got)))


def test_rest_days_go_to_the_better_backup():
    good = hitter("good glove", ["SS"], 0.8, covers=["2B", "3B"])
    got = H.solve(team(good=good))
    assert "good glove" in {x.name for x, _ in got.backups["SS"]}


def test_batting_order_puts_the_best_two_2nd_and_4th_and_the_best_eye_first():
    lineup = [(p, hitter(f"h{i}", [p], vr=5 - i * 0.5, on_base=150 if i == 2 else 100))
              for i, p in enumerate(POSITIONS)]
    order = [x.name for _, x in H.order(lineup, "vR")]
    # top three by wRC+ are h0, h1, h2; h2 has the best Eye + Contact
    assert order[:5] == ["h2", "h0", "h3", "h1", "h4"]
    assert order[5:] == ["h5", "h6", "h7", "h8"]


# -- pitchers -------------------------------------------------------------------

def pitcher(name, throws="R", starter_war=0.0, lhb=3.5, rhb=3.5, stamina=None):
    return Pitcher(name, name, "MLB", 28, throws, stamina or (60 if starter_war else 25),
                   starter_war, {"LHB": lhb, "RHB": rhb})


def staff(*extra):
    """Six starters and nine even-split right-handed relievers."""
    starters = [pitcher(f"SP{i}", starter_war=3.0 - 0.3 * i) for i in range(6)]
    relievers = [pitcher(f"RP{i}", rhb=3.3 + 0.05 * i, lhb=3.3 + 0.05 * i) for i in range(9)]
    return starters + relievers + list(extra)


@pytest.fixture(scope="module")
def pen():
    return P.Pen()


def test_the_rotation_is_the_best_five_starters(pen):
    got = P.solve(staff(), pen, penalty=0.0)
    assert [p.name for p in got.rotation] == [f"SP{i}" for i in range(5)]
    assert len(got.bullpen) == P.BULLPEN
    assert not {p.id for p in got.rotation} & {p.id for _, p, _ in got.bullpen}


def test_each_leverage_group_faces_its_share_of_left_handers(pen):
    lefty = pitcher("LOOGY", "L", lhb=2.5, rhb=4.5)
    got = P.solve(staff(lefty), pen, penalty=0.0)
    for g in P.LHB_SHARE:
        shares = [q for k, _, q in got.bullpen if g[0] <= k <= g[1]]
        assert sum(shares) == pytest.approx(P.LHB_SHARE[g] * len(shares))
    k, _, q = next(t for t in got.bullpen if t[1].name == "LOOGY")
    # he takes the most left-handers his spot allows
    assert q == pytest.approx(P.LHB_SHARE[P.group(k)] + P.TILT[k - 1])


def test_a_close_lefty_gets_the_nudge_and_its_cost_is_shown(pen):
    close = pitcher("close lefty", "L", lhb=3.72, rhb=3.72)
    got = P.solve(staff(close), pen)
    assert "close lefty" in {p.name for _, p, _ in got.bullpen}
    assert 0 < got.lefty_cost < P.NO_LEFTY_PENALTY
    assert got.nudged[0].name == "close lefty"


def test_a_bad_lefty_doesnt_make_the_pen(pen):
    bad = pitcher("bad lefty", "L", lhb=5.0, rhb=5.0)
    got = P.solve(staff(bad), pen)
    assert "bad lefty" not in {p.name for _, p, _ in got.bullpen}
    assert got.lefty_cost == 0.0 and got.nudged is None


def test_min_lefties_forces_one(pen):
    bad = pitcher("bad lefty", "L", lhb=5.0, rhb=5.0)
    got = P.solve(staff(bad), pen, min_lefties=1)
    assert "bad lefty" in {p.name for _, p, _ in got.bullpen}


def test_a_low_stamina_reliever_is_worth_less_of_the_same_era(pen):
    short, full = pitcher("short", stamina=20), pitcher("full", stamina=40)
    share = pen.innings(20) / pen.innings(40)
    assert share < 1 and pen.usual(short) == pytest.approx(share * pen.usual(full))


def test_the_control_floor_shrinks_value_only_above_replacement(pen):
    good, bad = pitcher("good", lhb=3.0, rhb=3.0), pitcher("bad", lhb=11.0, rhb=11.0)
    for p in (good, bad):
        p.floor = 0.5
    full = lambda p: Pitcher(p.id, p.name, p.level, p.age, p.throws, p.stamina, p.starter_war, p.era)
    assert pen.usual(good, 5) == pytest.approx(0.5 * pen.usual(full(good), 5))
    assert pen.usual(bad, 5) < 0
    assert pen.usual(bad, 5) == pytest.approx(pen.usual(full(bad), 5))


def test_a_wild_arm_doesnt_take_the_last_pen_spot_from_a_fringe_one(pen):
    # five starters and seven relievers leave one spot: a 5.00 ERA with
    # Control, or an 11.00 ERA without it (floor 0)
    starters = [pitcher(f"SP{i}", starter_war=3.0 - 0.3 * i) for i in range(5)]
    relievers = [pitcher(f"RP{i}", rhb=3.3 + 0.05 * i, lhb=3.3 + 0.05 * i) for i in range(7)]
    fringe, wild = pitcher("fringe", lhb=5.0, rhb=5.0), pitcher("wild", lhb=11.0, rhb=11.0)
    wild.floor = 0.0
    got = P.solve(starters + relievers + [fringe, wild], pen, penalty=0.0)
    names = {p.name for _, p, _ in got.bullpen}
    assert "fringe" in names and "wild" not in names


def test_the_best_reliever_gets_the_most_leverage(pen):
    ace = pitcher("ace", lhb=2.0, rhb=2.0)
    got = P.solve(staff(ace), pen, penalty=0.0)
    assert got.bullpen[0][1].name == "ace"


# -- inputs ---------------------------------------------------------------------

@pytest.fixture(scope="module")
def fixture_rows():
    return list(join_rows(*make_snapshot_csvs()))


def test_inputs_split_the_league_by_listed_side(fixture_rows):
    hitters, pitchers = read(fixture_rows)
    assert [h.id for h in hitters] == ["200"]
    assert [p.id for p in pitchers] == ["100"]
    h, p = hitters[0], pitchers[0]
    assert "DH" in h.fielding and h.position in h.fielding
    assert h.covers <= set(h.fielding) - {"DH"}
    assert set(h.wrc) == {"vR", "vL"}
    assert p.starter_war > 0 and set(p.era) == {"LHB", "RHB"}


def test_a_hitters_inputs_add_up_to_the_value_stages_full_time_war(fixture_rows):
    """Batting by side blended at his platoon mix, plus fielding at his best
    position, baserunning and the allowance, are the card's lines."""
    hitters, _ = read(fixture_rows)
    h = hitters[0]
    stage = Value(FULL_TIME)
    with runtime_components_scope():
        state = PlayerState(GamePlayer(dict(next(r for r in fixture_rows if r["ID"] == "200"))))
        Talent(FULL_TIME).run([state], FULL_TIME)
        stage.run([state], FULL_TIME)
    lines = {line.label: line.delta for line in state.ledger.lines}
    mix = stage.hitting_model.platoon_mix[h.bats]
    war = mix * h.war(h.position, "vL") + (1 - mix) * h.war(h.position, "vR")
    card = (lines["batting"] + lines["fielding"] + lines["baserunning"]) / 10
    assert war == pytest.approx(card, abs=0.02)
    assert h.position == state.batting.best_position
    assert fielding_talent.DH in h.fielding


def test_the_rotations_next_man_up_can_come_from_the_pen(pen):
    """A reliever who'd start well moves up, the pen backfilled; a call-up
    who can barely start is the other option, worth less."""
    swing = pitcher("swingman", starter_war=1.8, rhb=3.4, lhb=3.4, stamina=60)
    spot = pitcher("spot starter", starter_war=0.4, rhb=5.5, lhb=5.5, stamina=60)
    arms = staff(swing, spot)
    got = P.solve(arms, pen, penalty=0.0)
    assert "swingman" in {p.name for _, p, _ in got.bullpen}
    options = P.rotation_next(arms, got, pen, penalty=0.0)
    assert len(options) == P.ROTATION_DEPTH
    best = options[0]
    assert best.player.name == "swingman"
    assert best.promoted and best.pen_role in ("CL", "SU", "MR") and best.backfill is not None
    # each a different arm, best first; the weak call-up is on the chart too
    assert len({o.player.id for o in options}) == len(options)
    assert [o.net for o in options] == sorted((o.net for o in options), reverse=True)
    assert "spot starter" in {o.player.name for o in options}


def test_utility_names_infield_outfield_or_both_by_what_he_covers():
    from roster.plan import covers, utility

    assert utility(hitter("if", ["2B"], covers=["3B"])) == "IF"
    assert utility(hitter("of", ["LF"], covers=["RF"])) == "OF"
    assert utility(hitter("ut", ["SS"], covers=["2B", "CF", "RF"])) == "UT"
    # 1B and one middle spot isn't a utility man
    assert utility(hitter("corner", ["1B"], covers=["3B"])) is None
    assert covers(hitter("ut", ["SS"], covers=["CF", "C"])) == ["C", "SS", "CF"]


def lefty_lineup(**overrides):
    """team(), every regular a lefty who can't hit lefties."""
    regulars = {p: hitter(f"{p} regular", [p], 2.0, vl=-1.0) for p in FIELD}
    regulars["DH"] = hitter("DH regular", [], 2.0, vl=-1.0)
    return team(**regulars, **overrides)


def test_a_lefty_heavy_lineup_carries_a_righty_bat_to_pinch_hit():
    # the righty starts against lefties and, in the other games, hits for a
    # lefty against a left-handed reliever; the lefty bat sits behind the
    # regulars both ways
    righty = hitter("righty bat", ["1B"], vr=-1.0, vl=2.0)
    lefty = hitter("lefty bat", ["1B"], vr=1.5, vl=-1.0)
    got = H.solve(lefty_lineup(righty=righty, lefty=lefty))
    names = {x.name for x in got.roster}
    assert "righty bat" in names and "lefty bat" not in names
    from roster.plan import pinch, positions
    assert pinch(righty, got) > 0.2
    assert got.war == pytest.approx(sum(w for _, w, _ in positions(got)))


def test_a_righty_who_hits_lefties_starts_rather_than_waiting_to_pinch_hit():
    # in a lefty-heavy lineup a starter bats against the lefties out of the
    # pen too, so the righty with the glove starts at 2B against righties
    # instead of sitting for a lefty bat to hit for him late
    regulars = {p: hitter(f"{p} regular", [p], 2.0, vl=1.0) for p in FIELD if p != "2B"}
    regulars["DH"] = hitter("DH regular", [], 2.0, vl=1.0)
    lefty = hitter("lefty bat", ["2B"], vr=1.2, vl=0.1)
    righty = hitter("righty glove", ["2B"], vr=0.5, vl=2.6, glove=0.9)
    got = H.solve([x for x in team(**regulars, lefty=lefty, righty=righty) if x.name != "2B regular"])
    assert dict(got.lineups["vR"])["2B"] is righty
    assert got.mix["vR"]["vL"] > 0.5
    assert H.start_war(righty, "2B", "vR", got.mix) > righty.war("2B", "vR")


def test_the_opponent_brings_lefties_against_a_lefty_heavy_lineup():
    lineup = [(p, hitter(p, [p], 2.0, vl=-1.0)) for p in POSITIONS]
    balanced = [(p, hitter(p, [p], 2.0)) for p in POSITIONS]
    assert H.relievers(lineup)["vL"] == pytest.approx(H.MATCHUP + (1 - H.MATCHUP) * H.LEFTY_RELIEVERS)
    assert H.relievers(balanced)["vL"] == pytest.approx((1 - H.MATCHUP) * H.LEFTY_RELIEVERS)


def test_pinch_hits_keep_to_the_cap_and_spare_the_backup_catcher():
    bats = {f"PH{k}": hitter(f"PH{k}", ["1B"], vr=-1.0, vl=3.0) for k in range(3)}
    got = H.solve(lefty_lineup(UT1=None, UT2=None, **bats))
    games = sum(g for rows in got.pinch.values() for _, g, _ in rows)
    assert 1.0 < games <= H.MAX_PINCH + 1e-6
    assert all(x.name != "C2" for rows in got.pinch.values() for x, _, _ in rows)


# -- league-wide ----------------------------------------------------------------

def test_positions_add_up_to_the_hitting_total_and_each_position_is_fully_played():
    from roster.plan import positions

    platoon = hitter("platoon 1B", ["1B"], 0.5, vl=3.0)
    lineups = H.solve(team(platoon=platoon))
    rows = positions(lineups)
    assert [pos for pos, _, _ in rows] == [*POSITIONS, "PH"]
    assert sum(war for _, war, _ in rows) == pytest.approx(lineups.war)
    for pos, war, players in rows:
        if pos != "PH":
            assert sum(share for _, share, _, _ in players) == pytest.approx(1.0)
        assert sum(w for _, _, w, _ in players) == pytest.approx(war)
    # the platoon bat starts against lefties (at 1B, so the regular there
    # can hit for him against a right-handed reliever)
    at = next(players for pos, _, players in rows if pos in ("1B", "DH")
              and any(x.name == "platoon 1B" for x, *_ in players))
    share, hand = next((share, hand) for x, share, _, hand in at if x.name == "platoon 1B")
    assert hand == "vL" and share >= H.HAND_WEIGHT["vL"] * (1 - H.rest("1B")) - 1e-6
    ph = dict((pos, players) for pos, _, players in rows)["PH"]
    assert [x.name for x, *_ in ph] == ["1B regular"]


def test_the_staff_splits_into_rotation_and_bullpen(pen):
    got = P.solve(staff(), pen, penalty=0.0)
    assert got.starter_war == pytest.approx(sum(P.starter(p) for p in got.rotation))
    assert got.starter_war + got.reliever_war == pytest.approx(got.war)


def test_league_ranks_each_split_and_position():
    from roster.league import ranked

    def org(n, war, hit, sp, pos_war):
        return {"org_id": str(n), "war": war, "hitter_war": hit, "starter_war": sp, "reliever_war": war - hit - sp,
                "positions": [{"position": "C", "war": pos_war}]}

    teams = ranked([org(1, 30.0, 10.0, 18.0, 1.0), org(2, 40.0, 25.0, 12.0, 3.0), org(3, 35.0, 20.0, 14.0, 2.0)])
    assert [t["org_id"] for t in teams] == ["2", "3", "1"]
    assert [t["ranks"]["hitter"] for t in teams] == [1, 2, 3]
    assert [t["ranks"]["starter"] for t in teams] == [3, 2, 1]
    assert [t["positions"][0]["rank"] for t in teams] == [1, 2, 3]



# -- the active roster and moves -------------------------------------------------

def _on(x, active=True, injury_days=0, on_40=True):
    from roster.inputs import Status

    x.status = Status(active=active, on_40=on_40, injury_days=injury_days)
    return x


def test_days_to_opening_day():
    from roster.plan import to_opening_day

    assert to_opening_day("2042-11-07") == 145
    assert to_opening_day("2043-04-01") == 0
    assert to_opening_day("") == 0


def test_the_active_view_leaves_off_the_injured_until_the_offseason(pen):
    from roster.plan import active

    hurt = _on(hitter("hurt SS", ["SS"], 4.0), injury_days=100)
    bats = [_on(x) for x in team()] + [hurt]
    # in season: 12 + 14 = 26 carried, so 100 days out is out
    arms = [_on(p) for p in staff()[:13]]
    got = active(bats, arms, pen, league_date="2042-11-07")
    assert not got.offseason and "hurt SS" not in {x.name for x in got.lineups.roster}
    assert [x.name for x in got.hurt] == ["hurt SS"]
    # the offseason (over 26 carried): back by opening day, so he plays
    arms = [_on(p) for p in staff()]
    got = active(bats, arms, pen, league_date="2042-11-07")
    assert got.offseason and "hurt SS" in {x.name for x in got.lineups.roster}


def test_the_best_26_leaves_off_the_injured_as_the_active_view_does(pen):
    from roster.plan import best

    hurt = _on(hitter("hurt SS", ["SS"], 4.0), injury_days=100)
    short = _on(hitter("day-to-day SS", ["SS"], 3.5), active=False, injury_days=5)
    bats = [_on(x) for x in team()] + [hurt, short]   # 13 + 13 arms = 26 carried
    arms = [_on(p) for p in staff()[:13]]
    got = best(bats, arms, pen, league_date="2042-11-07")
    names = {x.name for x in got.lineups.roster}
    assert "hurt SS" not in names and "day-to-day SS" in names
    assert [x.name for x in got.hurt] == ["hurt SS"]   # the MLB club's
    # the offseason: back by opening day, so he's in the 26
    arms = [_on(p) for p in staff()]
    got = best(bats, arms, pen, league_date="2042-11-07")
    assert "hurt SS" in {x.name for x in got.lineups.roster}


def test_the_40_man_view_takes_its_26_and_call_ups_off_the_40_man(pen):
    from roster.plan import bullpen_next, forty, hitters_next

    bats = [_on(x) for x in team()]
    arms = [_on(p) for p in staff()[:13]]
    star = _on(hitter("star SS", ["SS"], 4.0), active=False, on_40=False)
    spare = _on(hitter("40-man SS", ["SS"], 0.5), active=False)
    arm = _on(staff()[-1], active=False, on_40=False)
    got = forty(bats + [star, spare], arms + [arm], pen)
    assert got.view == "forty" and "star SS" not in {x.name for x in got.lineups.roster}
    called = {pick[0].name for _, b, c in hitters_next(got) for pick in (b, c) if pick}
    assert "star SS" not in called and arm.name not in {p.name for p, _ in bullpen_next(got)}


def test_the_injured_are_the_big_league_clubs_only():
    from roster.inputs import Status
    from roster.plan import injured

    active = _on(hitter("active", ["SS"]), injury_days=5)
    mlb_il = hitter("MLB IL", ["2B"])
    mlb_il.status = Status(injury_days=40, on_il=True)
    farm_il = hitter("AAA IL", ["3B"])
    farm_il.level = "AAA"
    farm_il.status = Status(injury_days=60, on_il=True)
    assert [x.name for x in injured([active, mlb_il, farm_il], [])] == ["MLB IL", "active"]


def test_a_better_call_up_is_a_move_that_sends_a_regular_down(pen):
    from roster.moves import moves
    from roster.plan import active

    bats = [_on(x) for x in team()]
    arms = [_on(p) for p in staff()[:14]]   # 12 + 14 = 26: in season
    star = _on(hitter("star SS", ["SS"], 4.0), active=False, on_40=False)
    hurt = _on(hitter("hurt CF", ["CF"], 6.0), active=False, injury_days=60)
    plan = active(bats + [star, hurt], arms, pen)
    got = [m for m in moves(plan) if m.side == "hitters"]
    # he takes SS; the regular he bumps moves to DH if that's worth more, and
    # a regular goes down either way
    assert [m.player.name for m in got] == ["star SS"] and got[0].out.name.endswith("regular")
    assert got[0].war > 1.0


def test_an_open_spot_takes_a_call_up_with_nobody_sent_down(pen):
    from roster.moves import moves
    from roster.plan import active

    # no backup catcher, and 11 + 14 = 25 carried: a spot open
    bats = [_on(x) for x in team(C2=None)]
    arms = [_on(p) for p in staff()[:14]]
    backup = _on(hitter("backup C", ["C"], 1.0), active=False, on_40=False)
    got = moves(active(bats + [backup], arms, pen))
    assert [(m.player.name, m.out) for m in got if m.side == "hitters"] == [("backup C", None)]



# -- the batting order -------------------------------------------------------------

def _bat(name, wrc=100, speed=50, **events):
    from roster.lineup import average_events

    x = hitter(name, ["DH"], 0.0)
    e = dict(average_events())
    for k, v in events.items():
        e["out"] -= v - e[k]
        e[k] = v
    x.events = {"vR": e, "vL": e}
    x.wrc = {"vR": wrc, "vL": wrc}
    x.speed = x.running_rating = speed
    return x


def test_a_league_average_lineup_scores_like_the_league():
    from roster.lineup import Game, average_events

    runs = Game([(average_events(), 50, 50)] * 9).runs(list(range(9)))
    assert 4.0 < runs < 4.8


def test_a_walk_is_worth_less_batting_third_than_fifth():
    """The Book: the #3 hitter bats most often with two out and nobody on."""
    from roster.lineup import Game, average_events

    avg = average_events()
    more = dict(avg, bb=avg["bb"] + 0.02, out=avg["out"] - 0.02)
    def at(slot):
        hitters = [(avg, 50, 50)] * 9
        hitters[slot] = (more, 50, 50)
        return Game(hitters).runs(list(range(9)))
    assert at(2) < at(4)


def test_the_on_base_man_leads_off_and_the_slugger_hits_in_the_middle():
    from roster.lineup import best

    table = _bat("table setter", wrc=115, bb=0.16, hr=0.015)
    slugger = _bat("slugger", wrc=130, bb=0.07, hr=0.075)
    rest = [_bat(f"avg {i}") for i in range(7)]
    lineup = [("DH", x) for x in [slugger, table, *rest]]
    got = best(lineup, "vR")
    names = [x.name for _, x in got["order"]]
    assert names[0] == "table setter" and names.index("slugger") in (1, 2, 3, 4)
    assert got["runs"] >= max(got["usual"], got["by_wrc"]) - 1e-9


def test_the_top_orders_lead_with_the_best_and_are_distinct():
    from roster.lineup import best, top

    table = _bat("table setter", wrc=115, bb=0.16, hr=0.015)
    slugger = _bat("slugger", wrc=130, bb=0.07, hr=0.075)
    rest = [_bat(f"avg {i}", wrc=100 - i, hr=0.03 - 0.002 * i) for i in range(7)]
    lineup = [("DH", x) for x in [slugger, table, *rest]]
    shown = best(lineup, "vR")["order"]
    orders, runs = top(shown, "vR")
    assert len(orders) == 5 and orders[0]["order"] == shown
    assert len({tuple(x.name for _, x in o["order"]) for o in orders}) == 5
    assert [o["runs"] for o in orders] == sorted((o["runs"] for o in orders), reverse=True)
    assert orders[0]["runs"] == pytest.approx(runs)
    # an order that isn't among the best comes last
    worst = list(reversed(shown))
    orders, runs = top(worst, "vR")
    assert len(orders) == 6 and orders[-1]["order"] == worst and orders[-1]["runs"] == runs


def test_a_short_lineup_still_orders():
    from roster.lineup import best

    assert len(best([("DH", _bat("solo"))], "vR")["order"]) == 1
    got = best([("DH", _bat("a")), ("1B", _bat("b", wrc=120, hr=0.05))], "vR")
    assert len(got["order"]) == 2 and got["runs"] > 0
    assert best([], "vR")["order"] == []



def _platoon(name, weak_vs, wrc=110):
    """A bat who hits well, except against `weak_vs` ("vL" | "vR")."""
    from roster.lineup import average_events

    good = dict(average_events())
    bad = dict(good, single=good["single"] - 0.04, hr=good["hr"] - 0.02, out=good["out"] + 0.06)
    for k in ("single", "hr"):
        good[k] += {"single": 0.02, "hr": 0.01}[k]
    good["out"] -= 0.03
    x = _bat(name, wrc=wrc)
    x.events = {"vR": good, "vL": good, weak_vs: bad}
    return x


def test_matchup_relievers_cost_a_lineup_that_cant_hit_lefties():
    from roster.lineup import best

    lefty_bats = [("DH", _platoon(f"L{i}", "vL")) for i in range(9)]
    balanced = [("DH", _platoon(f"L{i}", "vL")) for i in range(5)] + \
               [("DH", _platoon(f"R{i}", "vR")) for i in range(4)]
    stacked, mixed = best(lefty_bats, "vR"), best(balanced, "vR")
    # nine bats who can't hit lefties lose more late than a mixed nine
    assert stacked["exposure"] > mixed["exposure"] > 0


def test_a_blend_of_runners_is_the_transitions_at_the_blended_ratings():
    import numpy as np
    from roster.lineup import Game, average_events, transitions

    avg = average_events()
    speeds = [20, 80, 35, 65, 50, 25, 75, 40, 60]
    game = Game([(avg, 50, s) for s in speeds])
    order = np.array([list(range(9))])
    T, R, _ = game._slots(order, (0.0,), np.zeros_like(order))
    x = game.runners(order)[0, 4]   # slot 5: the runners are mostly slots 2-4
    want_T, want_R, _ = transitions(avg, 50, tuple(20 + 60 * v for v in x))
    assert np.allclose(T[0, 4], want_T) and np.allclose(R[0, 4], want_R)
    # first is mostly the man just ahead (65), second two ahead (35)
    share = lambda r: (r - 20) / 60
    assert x[0] == pytest.approx(0.72 * share(65) + 0.23 * share(35) + 0.05 * share(80))
    assert x[1] == pytest.approx(0.24 * share(65) + 0.44 * share(35) + 0.26 * share(80) + 0.06 * share(20))


def test_matchup_relievers_take_more_from_a_run_of_one_hand():
    from roster.lineup import Game

    lefties = [(_platoon(f"L{i}", "vL").events, 50, 50) for i in range(5)]
    righties = [(_platoon(f"R{i}", "vR").events, 50, 50) for i in range(4)]
    bunched, mixed = list(range(9)), [0, 5, 1, 6, 2, 7, 3, 8, 4]
    game = Game(lefties + righties, "vR")
    flat = game.without_matchups()
    cost = lambda order: (flat.runs(order) - game.runs(order)) * 162
    # runs a season, as the batter-by-batter simulator has them (40,000
    # games, +/- 3): five lefties in a row give lefty relievers their pick
    assert cost(bunched) == pytest.approx(49.2, abs=6)
    assert cost(mixed) == pytest.approx(27.1, abs=6)


def test_the_simulator_agrees_with_the_markov_model():
    from roster.lineup import Game, average_events
    from roster.simulate import Sim

    avg = average_events()
    markov = Game([(avg, 50, 50)] * 9).runs(list(range(9)))
    sim, se = Sim([(avg, 50, 50)] * 9).runs(4000, seed=3)
    assert abs(sim - markov) < 4 * se



def test_a_better_bench_bat_pinch_hits_for_a_bad_matchup():
    from roster.lineup import HANDS
    from roster.simulate import Sim, bench_value

    # nine bats who can't hit lefties, and a righty on the bench who can
    lineup = [_platoon(f"L{i}", "vL") for i in range(9)]
    righty = _platoon("R bench", "vR")
    tup = lambda x: ({h: x.events[h] for h in HANDS}, 50, 50)
    added, se, per_game = bench_value([tup(x) for x in lineup], [tup(righty)], "vR", 3000, seed=5)
    assert per_game > 0.5 and added > 0
    # a bat who can't play anyone's position never comes in
    sim = Sim([tup(x) for x in lineup], "vR", bench=[tup(righty)], eligible=[[]])
    import random
    for _ in range(200):
        sim.game(random.Random(1))
    assert sim.pinch_hits == 0


def test_the_backup_catcher_stays_on_the_bench():
    from roster.simulate import pinch_bench

    c2 = hitter("C2", ["C"], 0.0)
    util = hitter("util", ["2B"], 0.0, covers=["SS"])
    order = [("C", hitter("C", ["C"], 1.0)), ("2B", hitter("2B", ["2B"], 1.0)), ("DH", hitter("DH", [], 1.0))]
    bench, eligible = pinch_bench(order, [c2, util])
    assert [x.name for x in bench] == ["util"] and eligible == [[1, 2]]
