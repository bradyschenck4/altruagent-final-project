
from math import isclose
from time import perf_counter

from agent.pokemon_lineup_v9 import (
    pokemon_profile,
    contextual_lead_matchup
)

from agent.pokemon_damage_v9 import estimate_damage

from agent.pokemon_turn_v9 import (
    get_move,
    has_condition
)

from agent.pokemon_battle_v9 import execution_adjusted


cards = {}


def p(species, **kw):

    result = pokemon_profile(
        {"species": species}, cards
    )

    assert result is not None, species

    return {**result, **kw}


def hit(move, a, d, obs=None):

    r = estimate_damage(
        get_move(move),
        a,
        d,
        obs or {},
        cards,
        include_pmf=True
    )

    assert r is not None, move

    assert isclose(
        sum(x[1] for x in r["damage_pmf"]),
        1.0,
        abs_tol=1e-8
    )

    return r["expected_hp_damage"]


a = p("arcanine", ability="intimidate", item="")
d = p("cresselia", ability="levitate", item="")


# Test 1: Immunities.

assert hit(
    "highhorsepower", p("irontreads"), d
) == 0

assert hit(
    "fakeout", a, p("fluttermane")
) == 0

print("PASS: Immunities")


# Test 2: Weather.

neutral = hit("flamethrower", a, d)

assert hit(
    "flamethrower", a, d,
    {"weather": "sunnyday"}
) > neutral

assert hit(
    "flamethrower", a, d,
    {"weather": "raindance"}
) < neutral

print("PASS: Weather")


# Test 3: Held items.

assert hit(
    "flamethrower",
    {**a, "item": "choicespecs"},
    d
) > neutral

assert hit(
    "flamethrower",
    a,
    {**d, "item": "assaultvest"}
) < neutral

print("PASS: Held items")


# Test 4: Ruin abilities.

assert hit(
    "flamethrower", a, d,
    {
        "active_pokemon": [
            p("chiyu", ability="beadsofruin")
        ]
    }
) > neutral

assert hit(
    "flamethrower", a, d,
    {
        "active_pokemon": [
            p("tinglu", ability="vesselofruin")
        ]
    }
) < neutral

print("PASS: Ruin abilities")


# Test 5: Body Press and Foul Play.

b = p("archaludon", ability="stamina")

assert hit(
    "bodypress",
    {**b, "boosts": {"def": 2}},
    d
) > hit("bodypress", b, d)

assert hit(
    "foulplay",
    a,
    {**d, "boosts": {"atk": 2}}
) > hit("foulplay", a, d)

print("PASS: Special move calculations")


# Test 6: Weather condition strings.

assert has_condition(
    "raindance", "raindance"
)

print("PASS: Weather condition handling")


# Test 7: Unaware.

assert hit(
    "moonblast",
    p("fluttermane", boosts={"spa": 2}),
    p("dondozo", ability="unaware")
) == hit(
    "moonblast",
    p("fluttermane"),
    p("dondozo", ability="unaware")
)

print("PASS: Unaware")


# Test 8: Execution-adjusted distributions.

r = estimate_damage(
    get_move("flamethrower"),
    a,
    d,
    {},
    cards,
    include_pmf=True
)

new = execution_adjusted({
    "early_ko_probability": 1.0,
    "damage_estimates": [r]
})["damage_estimates"][0]

assert (
    new["expected_hp_damage"]
    < r["expected_hp_damage"]
)

assert isclose(
    sum(x[1] for x in new["damage_pmf"]),
    1.0,
    abs_tol=1e-8
)

print("PASS: Execution-adjusted distributions")


# Test 9: Joint lead calculations.

profiles = {

    x["species"]: x

    for x in [
        p("chiyu", moves=["heatwave"]),
        p("incineroar", moves=["flareblitz"]),
        p("fluttermane", moves=["moonblast"]),
        p("baxcalibur", moves=["glaiverush"])
    ]
}

t = perf_counter()

result = contextual_lead_matchup(
    ("chiyu", "incineroar"),
    ("fluttermane", "baxcalibur"),
    profiles,
    cards
)

assert set(result) == {
    "offense",
    "incoming",
    "advantage"
}

print("PASS: Joint lead calculations")

print(
    "Lead matchup:",
    result,
    "seconds:",
    round(perf_counter() - t, 4)
)

print("V9 directional mechanics tests passed.")
