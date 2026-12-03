
from math import isclose

from agent.pokemon_damage_v10 import (
    estimate_damage,
    known_item,
    prepare_move
)

from agent.pokemon_lineup_v10 import pokemon_profile

from agent.pokemon_battle_v10 import (
    targeted_friendly_fire,
    INTERRUPTION_WEIGHT
)

from agent.pokemon_compat_v10 import (
    compatibility_cost
)

from agent.pokemon_turn_v9 import get_move


cards = {}


def p(species, **kwargs):

    profile = pokemon_profile(
        {"species": species},
        cards
    )

    assert profile is not None, species

    return {
        **profile,
        **kwargs
    }


def hit(move, attacker, defender, observation=None):

    result = estimate_damage(

        get_move(move),

        attacker,

        defender,

        observation or {},

        cards,

        include_pmf=True
    )

    assert result is not None, move

    assert isclose(

        sum(
            probability
            for damage, probability
            in result["damage_pmf"]
        ),

        1.0,

        abs_tol=1e-8
    )

    return result


# ==================================================
# TEST 1: TARGETED FRIENDLY FIRE
# ==================================================

assert targeted_friendly_fire({
    "type": "move",
    "move": "scaleshot",
    "target": -2
})

assert targeted_friendly_fire({
    "type": "move",
    "move": "iciclespear",
    "target": -1
})

assert not targeted_friendly_fire({
    "type": "move",
    "move": "scaleshot",
    "target": 1
})

assert not targeted_friendly_fire({
    "type": "move",
    "move": "helpinghand",
    "target": -2
})

assert not targeted_friendly_fire({
    "type": "move",
    "move": "pollenpuff",
    "target": -2
})

assert not targeted_friendly_fire({
    "type": "move",
    "move": "earthquake",
    "target": 0
})

print("PASS: Targeted friendly-fire protection")


# ==================================================
# TEST 2: MULTI-HIT MOVES
# ==================================================

dragonite = p(
    "dragonite",
    ability="multiscale",
    item=""
)

dondozo = p(
    "dondozo",
    ability="unaware"
)

normal = hit(
    "scaleshot",
    dragonite,
    dondozo
)

loaded = hit(
    "scaleshot",
    {
        **dragonite,
        "item": "loadeddice"
    },
    dondozo
)

assert (
    loaded["expected_hp_damage"]
    > normal["expected_hp_damage"]
)

print(
    "Normal Scale Shot:",
    normal["expected_hp_damage"]
)

print(
    "Loaded Dice Scale Shot:",
    loaded["expected_hp_damage"]
)

print("PASS: Multi-hit damage distributions")


# ==================================================
# TEST 3: UNKNOWN HELD ITEMS
# ==================================================

test_cards = {

    "ironhands": {
        "item": "Assault Vest"
    }
}

assert known_item(

    {
        "species": "ironhands",
        "item": "unknown_item"
    },

    test_cards

) == "assaultvest"

# An explicitly empty item must not be restored.

assert known_item(

    {
        "species": "ironhands",
        "item": ""
    },

    test_cards

) == ""

print("PASS: Cached held-item information")


# ==================================================
# TEST 4: WEATHER ACCURACY
# ==================================================

pelipper = p(
    "pelipper",
    ability="drizzle"
)

neutral = prepare_move(

    get_move("hurricane"),

    pelipper,

    {},

    cards
)

rain = prepare_move(

    get_move("hurricane"),

    pelipper,

    {"weather": {"RAINDANCE": 1}},

    cards
)

sun = prepare_move(

    get_move("hurricane"),

    pelipper,

    {"weather": {"SUNNYDAY": 1}},

    cards
)

assert rain["accuracy"] == 1.0

assert sun["accuracy"] == 0.5

assert (
    neutral["accuracy"]
    < rain["accuracy"]
)

print("PASS: Conditional weather accuracy")


# ==================================================
# TEST 5: GRASSY GLIDE PRIORITY
# ==================================================

rillaboom = p(
    "rillaboom",
    ability="grassysurge"
)

normal = prepare_move(

    get_move("grassyglide"),

    rillaboom,

    {},

    cards
)

grass = prepare_move(

    get_move("grassyglide"),

    rillaboom,

    {
        "fields": {
            "GRASSY_TERRAIN": 0
        }
    },

    cards
)

assert normal["priority"] == 0

assert grass["priority"] == 1

print("PASS: Conditional move priority")


# ==================================================
# TEST 6: FACADE
# ==================================================

ursaluna = p(
    "ursaluna",
    ability="guts"
)

healthy = hit(
    "facade",
    ursaluna,
    dondozo
)

burned = hit(

    "facade",

    {
        **ursaluna,
        "status": "brn"
    },

    dondozo
)

assert (
    burned["expected_hp_damage"]
    > healthy["expected_hp_damage"]
)

print("PASS: Guts and Facade")


# ==================================================
# TEST 7: TEAM COMPATIBILITY
# ==================================================

indeedee = p(
    "indeedeef",
    ability="psychicsurge"
)

dragonite = p(
    "dragonite",
    moves=["extremespeed", "scaleshot"]
)

assert compatibility_cost(
    indeedee,
    dragonite
) > 0

assert compatibility_cost(
    indeedee,
    rillaboom
) > 0

print("PASS: Team compatibility penalties")


# ==================================================
# TEST 8: PRESERVE V9 IMMUNITY CORRECTIONS
# ==================================================

cresselia = p(
    "cresselia",
    ability="levitate"
)

result = hit(

    "highhorsepower",

    p("irontreads"),

    cresselia
)

assert result["expected_hp_damage"] == 0

assert result["approx_ko_probability"] == 0

print("PASS: Ability immunities")


# ==================================================
# TEST 9: RESTORE V8 INTERRUPTION WEIGHT
# ==================================================

assert INTERRUPTION_WEIGHT == 0.35

print("PASS: V8 interruption weight restored")


print("\\nAll V10 tests passed.")
