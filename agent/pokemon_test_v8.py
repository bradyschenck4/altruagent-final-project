
from agent.pokemon_lineup import pokemon_profile
from agent.pokemon_turn import get_move

from agent.pokemon_damage import (
    estimate_damage as old_damage
)

from agent.pokemon_damage_v8 import (
    estimate_damage as new_damage
)


cards = {}

attacker = pokemon_profile(
    {"species": "irontreads"},
    cards
)

defender = pokemon_profile(
    {
        "species": "cresselia",
        "ability": "Levitate"
    },
    cards
)

move = get_move("highhorsepower")

old = old_damage(
    move, attacker, defender, {}, cards
)

new = new_damage(
    move, attacker, defender, {}, cards,
    include_pmf=True
)

print("CRESSELIA IMMUNITY TEST")

print("V7 expected damage:",
      old["expected_hp_damage"])

print("V8 expected damage:",
      new["expected_hp_damage"])

print("V8 KO probability:",
      new["approx_ko_probability"])

print("V8 damage distribution:",
      new["damage_pmf"])

assert old["expected_hp_damage"] > 0
assert new["expected_hp_damage"] == 0
assert new["approx_ko_probability"] == 0

assert abs(
    sum(p for d, p in new["damage_pmf"]) - 1
) < 1e-9

# Verify a Mold Breaker exception.

mold_breaker = {
    **attacker,
    "ability": "Mold Breaker"
}

bypass = new_damage(
    move, mold_breaker, defender, {}, cards
)

assert bypass["expected_hp_damage"] > 0

# Verify immunity is not applied to other move types.

neutral = new_damage(
    get_move("ironhead"),
    attacker, defender, {}, cards
)

assert neutral["expected_hp_damage"] > 0

print("\nAll V8 damage tests passed.")
