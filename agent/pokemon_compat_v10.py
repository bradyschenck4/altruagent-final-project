
from agent.pokemon_damage import normalize


PRIORITY_MOVES = {

    "fakeout",
    "extremespeed",
    "aquajet",
    "iceshard",
    "bulletpunch",
    "machpunch",
    "suckerpunch",
    "shadow_sneak",
    "shadowsneak",
    "quickattack",
    "grassyglide",
    "vacuumwave"
}


TERRAIN_SETTERS = {

    "grassysurge",
    "psychicsurge",
    "electricsurge",
    "mistysurge"
}


WEATHER_SETTERS = {

    "drizzle",
    "drought",
    "sandstream",
    "snowwarning"
}


def move_names(pokemon):

    result = set()

    for move in pokemon.get("moves") or []:

        if isinstance(move, dict):
            move = move.get("id") or move.get("name")

        result.add(normalize(move))

    return result


def compatibility_cost(a, b):

    ability_a = normalize(a.get("ability"))
    ability_b = normalize(b.get("ability"))

    moves_a = move_names(a)
    moves_b = move_names(b)

    cost = 0.0

    # Psychic Terrain can block the partner's
    # priority attacks against grounded enemies.

    if (
        ability_a == "psychicsurge"
        and moves_b & PRIORITY_MOVES
    ):
        cost += 0.10

    if (
        ability_b == "psychicsurge"
        and moves_a & PRIORITY_MOVES
    ):
        cost += 0.10

    # Competing weather and terrain setters.

    if (
        ability_a in TERRAIN_SETTERS
        and ability_b in TERRAIN_SETTERS
        and ability_a != ability_b
    ):
        cost += 0.04

    if (
        ability_a in WEATHER_SETTERS
        and ability_b in WEATHER_SETTERS
        and ability_a != ability_b
    ):
        cost += 0.04

    return cost
