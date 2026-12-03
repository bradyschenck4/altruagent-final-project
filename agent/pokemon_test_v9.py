
from agent.pokemon_lineup import (
    pokemon_profile,
    best_attack as old_attack
)

from agent.pokemon_lineup_v9 import (
    best_attack as new_attack
)

cards = {}

attacker = pokemon_profile(
    {
        "species": "irontreads",
        "moves": ["highhorsepower"]
    },
    cards
)

defender = pokemon_profile(
    {
        "species": "cresselia",
        "ability": "Levitate"
    },
    cards
)

old = old_attack(
    attacker, defender, cards
)

new = new_attack(
    attacker, defender, cards
)

print("ABILITY-AWARE MATCHUP TEST")

print("V8 matchup score:", old["value"])
print("V9 matchup score:", new["value"])

assert old["value"] > 0
assert new["value"] == 0

print("\nV9 matchup integration test passed.")
