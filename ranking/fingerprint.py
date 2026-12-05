"""A model version from what the model computes, not from its source.

`ranking.manifest.model_version` decides when a stored ranking is stale. Hashed
from the model's source, every deploy that touches a model file - a moved
import, a comment, a refactor - marks every stored ranking stale, and each one
re-scores on its next view: minutes per league on the shared CPU. Hashed from
the scores themselves, only a deploy that changes a score does.

`compute()` scores a fixed synthetic sample - draft-class rows for the draft
method, league-snapshot rows for the league methods, every rating across its
whole range - under every engine, stored method and league fit, and hashes the
stored result rows. The Docker build runs it (`python -m ranking.fingerprint
FILE`), so the production CPU never does; `model_version` reads the file and
falls back to the source hash without it (local runs, or a build where this
failed).

A change that moves no sample player's score goes unnoticed. The sample is
wide enough that this should take a rule only a handful of real players ever
meet; bump `EPOCH` to force a re-score anyway.
"""
import hashlib
import json
import random
import sys

# Bump to mark every stored ranking stale on the next deploy, whatever the scores.
EPOCH = 1

SEED = 20261205
DRAFT_PLAYERS = 1200
LEAGUE_PLAYERS = 1500
DRAFT_YEAR = 2042
# Stored methods by the pool they score: classes and league snapshots.
DRAFT_METHODS = ("draft_class",)
LEAGUE_METHODS = ("overall", "potential")
# Floats are rounded before hashing, so a different CPU's last-bit rounding in
# the build doesn't read as a model change.
PLACES = 6

RATINGS = list(range(20, 85, 5))
POSITIONS = ["SP", "RP", "CL", "C", "1B", "2B", "3B", "SS", "LF", "CF", "RF", "DH"]
POSITION_WEIGHTS = [30, 20, 3, 9, 5, 6, 5, 6, 5, 8, 5, 1]
PITCHES = [  # (current, potential)
    ("CH", "CHP"), ("CB", "CBP"), ("SL", "SLP"), ("SI", "SIP"), ("SP", "SPP"),
    ("CT", "CTP"), ("FO", "FOP"), ("CC", "CCP"), ("SC", "SCP"), ("KN", "KNP"),
    ("KC", "KCP"),
]
HITTING = [("CON", "CON P"), ("GAP", "GAP P"), ("POW", "POW P"), ("EYE", "EYE P"), ("K's", "K P")]
PITCHING = [("STU", "STU P"), ("MOV", "MOV P"), ("CONT", "CONT P")]
COMPOSITE_PARTS = [("BABIP", "HT P"), ("HRA", "HRA P"), ("PBABIP", "PBABIP P")]
FIELDING = ["C ARM", "C ABI", "C FRM", "IF RNG", "IF ARM", "IF ERR", "TDP", "OF RNG", "OF ARM", "OF ERR"]
RUNNING = ["SPE", "STE", "RUN"]
SPLIT_RATINGS = ["CON", "GAP", "POW", "EYE", "K's", "BABIP", "STU", "MOV", "CONT", "HRA", "PBABIP"]
VELOCITIES = [f"{lo}-{lo + 2}" for lo in range(78, 99)] + ["80-83", "100+"]
DEMANDS = ["Slot"] * 6 + ["$500k", "$650k", "$900k", "$1.1m", "$1.8m", "$3.2m", "$5.5m", "$9.0m", "Impossible"]
# A draft export and a StatsPlus snapshot spell some values differently.
DRAFT_SLOTS = ["3/4", "OTT", "SIDE", "SUB"]
LEAGUE_SLOTS = ["Normal", "Over the Top", "Sidearm", "Submarine"]
LEVELS = ["MLB", "AAA", "AA", "A", "A-", "R", "INT", "FA"]


def _grade(rng, lo=20, hi=80):
    return rng.choice([r for r in RATINGS if lo <= r <= hi])


def _below(rng, potential):
    return max(20, potential - rng.choice([0, 0, 5, 10, 15, 20, 30]))


def _common(rng, i, pos, age):
    """The fields both pools carry, drawn across their whole range."""
    pitcher = pos in ("SP", "RP", "CL")
    # most players lean one way, some do both, a few do neither well
    two_way = rng.random() < 0.08
    pot = _grade(rng, 20, 80)
    row = {
        "ID": str(70000 + i), "POS": pos, "Name": f"Sample {i}", "Age": str(age),
        "OVR": str(_below(rng, pot)), "POT": str(pot),
        "T": rng.choice(["Right", "Right", "Left"]),
        "B": rng.choice(["Right", "Right", "Left", "Switch"]),
        "Prone": rng.choice(["Normal", "Normal", "Durable", "Fragile", "Iron Man", "Wrecked"]),
        "SctAcc": rng.choice(["Very High", "High", "Average", "Low"]),
        "GBT": rng.choice(["Normal", "Pull", "Spray", "Ex. Pull"]),
        "FBT": rng.choice(["Normal", "Pull", "Spray"]),
        "BBT": rng.choice(["Normal", "Groundball", "Line Drive", "Flyball"]),
        "G/F": rng.choice(["NEU", "GB", "FB", "EX GB", "EX FB"]),
        "VT": rng.choice(VELOCITIES),
        "STM": str(_grade(rng, 45, 80) if pos == "SP" else _grade(rng, 20, 60) if pitcher else _grade(rng, 20, 40)),
    }
    for field in ("LOY", "FIN", "INT", "WE", "LEA"):
        row[field] = rng.choice(["N", "N", "H", "L"])
    hit_hi = 50 if pitcher and not two_way else 80
    for cur, pot_field in HITTING:
        p = _grade(rng, 20, hit_hi)
        row[pot_field], row[cur] = str(p), str(_below(rng, p))
    pit_hi = 80 if pitcher or two_way else 40
    for cur, pot_field in PITCHING:
        p = _grade(rng, 20, pit_hi)
        row[pot_field], row[cur] = str(p), str(_below(rng, p))
    for field in FIELDING + RUNNING:
        row[field] = str(_grade(rng))
    for cur, pot_field in PITCHES + [("FB", "FBP")]:
        row[cur] = row[pot_field] = "-"
    if pitcher or two_way or rng.random() < 0.1:
        fb = _grade(rng)
        row["FBP"], row["FB"] = str(fb), str(_below(rng, fb))
        for cur, pot_field in rng.sample(PITCHES, rng.randint(0, 5)):
            p = _grade(rng)
            row[pot_field], row[cur] = str(p), str(_below(rng, p))
    return row


def draft_rows(n=DRAFT_PLAYERS, seed=SEED):
    """Draft-class rows as an OOTP scouting export has them."""
    rng = random.Random(seed)
    rows = []
    for i in range(n):
        pos = rng.choices(POSITIONS[:-1], weights=POSITION_WEIGHTS[:-1])[0]
        age = rng.choice([16, 17, 18, 18, 18, 19, 20, 21, 21, 21, 22, 22, 23, 24])
        row = _common(rng, i, pos, age)
        row["OVR"] = str(min(int(row["OVR"]), _grade(rng, 20, 60)))
        born = DRAFT_YEAR - age - rng.choice([0, 1])
        row.update({
            "DOB": f"{rng.randint(1, 12):02d}/{rng.randint(1, 28):02d}/{born}",
            "ORG": "-", "Lev": "-", "DEM": rng.choice(DEMANDS),
            "AD": rng.choice(["N", "N", "H", "L"]), "Slot": rng.choice(DRAFT_SLOTS),
        })
        rows.append(row)
    return rows


def league_rows(n=LEAGUE_PLAYERS, seed=SEED + 1):
    """League-snapshot rows as `league_snapshot.join_rows` writes them: the
    composite parts and platoon splits on most, no demand or birth date."""
    rng = random.Random(seed)
    rows = []
    for i in range(n):
        pos = rng.choices(POSITIONS, weights=POSITION_WEIGHTS)[0]
        row = _common(rng, i, pos, rng.randint(16, 40))
        row.update({
            "DOB": "", "DEM": "", "Sign": "", "AD": "",
            "ORG": rng.choice(["", "Sample City"]), "Lev": rng.choice(LEVELS),
            "Slot": rng.choice(LEAGUE_SLOTS),
            "mlb_service_years": str(rng.choice([0, 0, 0, 1, 2, 3, 5, 8, 12])),
            "is_amateur": "", "injury_days": str(rng.choice([0, 0, 0, 5, 40, 150])),
        })
        if rng.random() < 0.9:  # newer exports carry the composite parts
            for cur, pot_field in COMPOSITE_PARTS:
                p = _grade(rng)
                row[pot_field], row[cur] = str(p), str(_below(rng, p))
        if rng.random() < 0.8:  # and the platoon splits
            for field in SPLIT_RATINGS:
                base = int(row.get(field) or 20)
                for side in ("vL", "vR"):
                    row[f"{field} {side}"] = str(min(80, max(20, base + rng.choice([-10, -5, 0, 5, 10]))))
        rows.append(row)
    return rows


def combinations():
    """(engine, method, league, pool) for every stored kind of ranking. The
    legacy engine scores every league alike; v2 scores on a league's own fits
    where it has them, so it runs once per league with fits, the default
    league by name, and no league at all."""
    from ranking import artifacts

    fitted = artifacts.LEAGUES_DIR.iterdir() if artifacts.LEAGUES_DIR.is_dir() else ()
    leagues = [None, artifacts.DEFAULT_LEAGUE, *sorted(p.name for p in fitted if p.is_dir())]
    pools = [(m, "draft") for m in DRAFT_METHODS] + [(m, "league") for m in LEAGUE_METHODS]
    out = [("legacy", method, None, pool) for method, pool in pools]
    out += [("v2", method, league, pool) for method, pool in pools for league in leagues]
    return out


def _canonical(value):
    if isinstance(value, float):
        return round(value, PLACES)
    if isinstance(value, dict):
        return {str(k): _canonical(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_canonical(v) for v in value]
    return value


def compute(draft=None, league=None) -> str:
    """The fingerprint of the model scoring now, over the sample (or the rows given)."""
    import ranking_engine
    from models.game_players import GamePlayer
    from results_store import result_from_scored

    pools = {"draft": draft or draft_rows(), "league": league or league_rows()}
    digest = hashlib.sha256(f"epoch {EPOCH}".encode())
    for engine, method, league_id, pool in combinations():
        ranker = ranking_engine.get_ranker(method, engine, league=league_id)
        scored = ranker.rank(GamePlayer(dict(row)) for row in pools[pool])
        rows = [_canonical(result_from_scored(s)) for s in scored]
        digest.update(f"{engine}/{method}/{league_id}".encode())
        digest.update(json.dumps(rows, sort_keys=True, default=str).encode())
    return "fp-" + digest.hexdigest()[:12]


def main(argv):
    """`python -m ranking.fingerprint FILE`: write the fingerprint to FILE. On a
    failure it writes nothing and says so, and the source hash stays in charge."""
    if len(argv) != 2:
        print("usage: python -m ranking.fingerprint FILE", file=sys.stderr)
        return 2
    try:
        value = compute()
    except Exception as exc:  # never fail the build over it
        print(f"[fingerprint] skipped, the source hash versions the model: {exc!r}", file=sys.stderr)
        return 0
    with open(argv[1], "w") as f:
        f.write(value + "\n")
    print(f"[fingerprint] {value}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
