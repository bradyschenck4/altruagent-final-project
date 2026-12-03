
from collections import defaultdict
from math import floor

from agent.pokemon_damage_core_v10 import (
    estimate_damage as estimate_damage_v3,
    normalize
)

from agent.pokemon_lineup import SPECIES_DATABASE
from agent.pokemon_turn_v9 import MOVE_DATABASE, has_condition
from agent.pokemon_v2 import identity


# ==================================================
# 1. ABILITY IMMUNITIES
# ==================================================

ABILITY_IMMUNITIES = {
    "levitate": {"ground"},
    "eartheater": {"ground"},
    "flashfire": {"fire"},
    "wellbakedbody": {"fire"},
    "waterabsorb": {"water"},
    "stormdrain": {"water"},
    "dryskin": {"water"},
    "voltabsorb": {"electric"},
    "lightningrod": {"electric"},
    "motordrive": {"electric"},
    "sapsipper": {"grass"}
}

IGNORE_ABILITIES = {
    "moldbreaker",
    "teravolt",
    "turboblaze"
}

IGNORE_ABILITY_MOVES = {
    "sunsteelstrike",
    "moongeistbeam",
    "photongeyser"
}


# ==================================================
# 2. IDENTIFY KNOWN ABILITIES
# ==================================================

def known_ability(pokemon, cards):

    ability = normalize(pokemon.get("ability"))

    if ability:
        return ability

    species = normalize(identity(pokemon))

    card = cards.get(species, {})

    ability = normalize(card.get("ability"))

    if ability:
        return ability

    # If the species has exactly one possible ability,
    # infer it from the species database.

    data = SPECIES_DATABASE.get(species, {})

    abilities = {
        normalize(a)
        for a in data.get("abilities", {}).values()
    }

    if len(abilities) == 1:
        return next(iter(abilities))

    return ""


def has_field(observation, name):

    fields = observation.get("fields") or []

    if isinstance(fields, str):
        fields = [fields]

    return normalize(name) in {
        normalize(x) for x in fields
    }


# ==================================================
# 3. CALCULATE ABILITY MODIFIER
# ==================================================

def ability_modifier(
    move,
    attacker,
    defender,
    observation,
    cards,
    metrics,
    own_target=False
):

    attack_ability = known_ability(attacker, cards)
    defense_ability = known_ability(defender, cards)

    move_id = normalize(move.get("id"))

    move_type = normalize(
        metrics["effective_move_type"]
    )

    effectiveness = metrics["type_multiplier"]

    physical = move.get("category") == "PHYSICAL"

    data = MOVE_DATABASE.get(move_id, {})
    flags = data.get("flags") or {}

    if (
        attack_ability in IGNORE_ABILITIES
        or move_id in IGNORE_ABILITY_MOVES
    ):
        return 1.0, []

    reasons = []

    # Ability-based type immunities.

    if move_type in ABILITY_IMMUNITIES.get(
        defense_ability, set()
    ):

        grounded_levitate = (
            defense_ability == "levitate"
            and (
                has_field(observation, "gravity")
                or normalize(defender.get("item")) == "ironball"
                or move_id == "thousandarrows"
            )
        )

        if not grounded_levitate:
            return 0.0, [defense_ability]

    # Immunities based on move properties.

    if defense_ability == "soundproof" and flags.get("sound"):
        return 0.0, ["soundproof"]

    if defense_ability == "bulletproof" and flags.get("bullet"):
        return 0.0, ["bulletproof"]

    if defense_ability == "windrider" and flags.get("wind"):
        return 0.0, ["windrider"]

    if defense_ability == "telepathy" and own_target:
        return 0.0, ["telepathy"]

    if defense_ability == "wonderguard" and effectiveness <= 1:
        return 0.0, ["wonderguard"]

    modifier = 1.0

    # Damage-reducing abilities.

    if (
        defense_ability in {"multiscale", "shadowshield"}
        and defender.get("current_hp_fraction") == 1.0
        and not data.get("multihit")
        and move_id != "surgingstrikes"
    ):
        modifier *= 0.5
        reasons.append(defense_ability)

    if (
        defense_ability == "thickfat"
        and move_type in {"fire", "ice"}
    ):
        modifier *= 0.5
        reasons.append("thickfat")

    if defense_ability in {
        "filter", "solidrock", "prismarmor"
    } and effectiveness > 1:

        modifier *= 0.75
        reasons.append(defense_ability)

    if defense_ability == "purifyingsalt" and move_type == "ghost":
        modifier *= 0.5
        reasons.append("purifyingsalt")

    if defense_ability == "furcoat" and physical:
        modifier *= 0.5
        reasons.append("furcoat")

    if defense_ability == "icescales" and not physical:
        modifier *= 0.5
        reasons.append("icescales")

    if defense_ability == "waterbubble" and move_type == "fire":
        modifier *= 0.5
        reasons.append("waterbubble")

    if defense_ability == "heatproof" and move_type == "fire":
        modifier *= 0.5
        reasons.append("heatproof")

    if defense_ability == "fluffy":

        if flags.get("contact"):
            modifier *= 0.5

        if move_type == "fire":
            modifier *= 2.0

        reasons.append("fluffy")

    return modifier, reasons


# ==================================================
# 4. REBUILD THE DAMAGE PROBABILITY DISTRIBUTION
# ==================================================

def adjust_distribution(metrics, modifier, reasons):

    result = dict(metrics)

    max_hp = result["estimated_max_hp"]
    current_hp = result["estimated_current_hp"]

    distribution = defaultdict(float)

    for damage, probability in metrics["damage_pmf"]:

        if damage == 0 or modifier == 0:
            adjusted = 0

        else:
            adjusted = max(1, floor(damage * modifier))

        distribution[adjusted] += probability

    expected = sum(
        min(damage, current_hp) * probability
        for damage, probability in distribution.items()
    )

    ko_probability = sum(
        probability
        for damage, probability in distribution.items()
        if damage >= current_hp
    )

    result["damage_pmf"] = [
        [damage, probability]
        for damage, probability in sorted(distribution.items())
    ]

    positive_damage = [
        damage
        for damage, probability in distribution.items()
        if damage > 0 and probability > 0
    ]

    result["damage_range_on_hit"] = [
        min(positive_damage, default=0),
        max(positive_damage, default=0)
    ]

    result["expected_hp_damage"] = round(expected, 1)

    result["expected_hp_fraction_removed"] = round(
        expected / max_hp, 3
    )

    result["approx_ko_probability"] = round(
        min(1.0, ko_probability), 3
    )

    result["ability_modifier"] = modifier
    result["ability_effects"] = reasons

    if modifier == 0:
        result["blocked_reason"] = ", ".join(reasons)

    return result


# ==================================================
# 5. MAIN V8 DAMAGE FUNCTION
# ==================================================

def estimate_damage(
    move,
    attacker,
    defender,
    observation,
    cards,
    spread=1.0,
    own_target=False,
    include_pmf=False
):

    # Fill in known abilities without modifying
    # the original observation dictionaries.

    attacker = {
        **attacker,
        "ability": known_ability(attacker, cards)
    }

    defender = {
        **defender,
        "ability": known_ability(defender, cards)
    }

    # Include known Ruin abilities in draft and lineup estimates.

    active = [
        p
        for key in ("active_pokemon", "opponent_active_pokemon")
        for p in observation.get(key, [])
        if isinstance(p, dict) and p and not p.get("fainted")
    ]

    active = [
        {**p, "ability": known_ability(p, cards)}
        for p in active
    ]

    active += [
        p for p in (attacker, defender)
        if not any(
            normalize(identity(p)) == normalize(identity(q))
            for q in active
        )
    ]

    obs = {
        **observation,
        "active_pokemon": active,
        "opponent_active_pokemon": []
    }

    attacker = {
        **attacker,
        "item": known_item(attacker, cards)
    }

    defender = {
        **defender,
        "item": known_item(defender, cards)
    }

    move = prepare_move(
        move, attacker, observation, cards
    )

    metrics = estimate_damage_v3(
        move,
        attacker,
        defender,
        obs,
        cards,
        spread=spread,
        own_target=own_target,
        include_pmf=True
    )

    if metrics is None:
        return None

    modifier, reasons = ability_modifier(
        move,
        attacker,
        defender,
        observation,
        cards,
        metrics,
        own_target
    )

    extra, extra_reasons = field_modifier(
        move, attacker, defender, observation, cards, metrics
    )

    result = adjust_distribution(
        metrics,
        modifier * extra,
        reasons + extra_reasons
    )

    if not include_pmf:
        result.pop("damage_pmf", None)

    return result



# ==================================================
# 6. GROUNDED POKEMON
# ==================================================

def grounded(pokemon, observation, cards):

    if (
        has_field(observation, "gravity")
        or normalize(pokemon.get("item")) == "ironball"
    ):
        return True

    return (
        "flying" not in {
            normalize(t) for t in pokemon.get("types", [])
        }
        and known_ability(pokemon, cards) != "levitate"
        and normalize(pokemon.get("item")) != "airballoon"
    )


# ==================================================
# 7. WEATHER, TERRAIN AND HELD ITEMS
# ==================================================

def field_modifier(
    move, attacker, defender, observation, cards, metrics
):

    move_id = normalize(move.get("id"))
    typ = metrics["effective_move_type"]
    category = move.get("category")
    weather = observation.get("weather")

    item = normalize(attacker.get("item"))
    target_item = normalize(defender.get("item"))

    target_types = {
        normalize(t)
        for t in defender.get("types", [])
    }

    modifier = 1.0
    reasons = []

    def apply(value, reason):
        nonlocal modifier
        modifier *= value
        reasons.append(reason)

    # Type immunities.

    if metrics["type_multiplier"] == 0:
        return 0.0, ["type immunity"]

    if (
        typ == "ground"
        and target_item == "airballoon"
        and not has_field(observation, "gravity")
    ):
        return 0.0, ["air balloon"]

    active = [
        p
        for key in ("active_pokemon", "opponent_active_pokemon")
        for p in observation.get(key, [])
        if isinstance(p, dict)
        and p
        and not p.get("fainted")
    ]

    weather_suppressed = any(
        known_ability(p, cards) in {"cloudnine", "airlock"}
        for p in active + [attacker, defender]
    )

    # Weather modifiers.

    if not weather_suppressed:

        if any(
            has_condition(weather, w)
            for w in ("rain", "raindance")
        ):

            if typ in {"water", "fire"}:
                apply(
                    1.5 if typ == "water" else 0.5,
                    "rain"
                )

        if any(
            has_condition(weather, w)
            for w in ("sun", "sunnyday")
        ):

            if typ in {"water", "fire"}:
                apply(
                    1.5 if typ == "fire" else 0.5,
                    "sun"
                )

        special_defense = (
            category == "SPECIAL"
            and move_id not in {
                "psyshock", "psystrike", "secretsword"
            }
        )

        if (
            has_condition(weather, "sandstorm")
            and "rock" in target_types
            and special_defense
        ):
            apply(2 / 3, "sand special defense")

        if (
            any(
                has_condition(weather, w)
                for w in ("snow", "snowscape")
            )
            and "ice" in target_types
            and not special_defense
        ):
            apply(2 / 3, "snow defense")

    # Terrain damage boosts.

    if grounded(attacker, observation, cards):

        for field, boosted_type in (
            ("electricterrain", "electric"),
            ("grassyterrain", "grass"),
            ("psychicterrain", "psychic")
        ):

            if (
                has_field(observation, field)
                and typ == boosted_type
            ):
                apply(1.3, field)

    if grounded(defender, observation, cards):

        if (
            has_field(observation, "mistyterrain")
            and typ == "dragon"
        ):
            apply(0.5, "misty terrain")

        if (
            has_field(observation, "grassyterrain")
            and move_id in {
                "earthquake", "bulldoze", "magnitude"
            }
        ):
            apply(0.5, "grassy terrain")

        # Psychic Terrain prevents opposing priority moves.

        own = any(
            normalize(identity(defender)) == normalize(identity(p))
            for p in observation.get("active_pokemon", [])
        )

        attacker_own = any(
            normalize(identity(attacker)) == normalize(identity(p))
            for p in observation.get("active_pokemon", [])
        )

        if (
            own != attacker_own
            and has_field(observation, "psychicterrain")
            and move.get("priority", 0) > 0
        ):
            return 0.0, ["psychic terrain priority immunity"]

    # Held-item damage modifiers.

    if item == "lifeorb":
        apply(1.3, "life orb")

    elif (
        item == "expertbelt"
        and metrics["type_multiplier"] > 1
    ):
        apply(1.2, "expert belt")

    elif item == "muscleband" and category == "PHYSICAL":
        apply(1.1, "muscle band")

    elif item == "wiseglasses" and category == "SPECIAL":
        apply(1.1, "wise glasses")

    return modifier, reasons



# ==================================================
# 8. IDENTIFY KNOWN HELD ITEMS
# ==================================================

def known_item(pokemon, cards):

    item = pokemon.get("item")

    # An explicit unknown-item marker is different
    # from an item that has already been consumed.

    if normalize(item) != "unknownitem":
        return normalize(item)

    card = cards.get(
        normalize(identity(pokemon)), {}
    )

    return normalize(
        card.get("item")
        or card.get("held_item")
        or item
    )


# ==================================================
# 9. CONDITIONAL MOVE MECHANICS
# ==================================================

def prepare_move(
    move, attacker, observation, cards
):

    move = dict(move)

    move_id = normalize(move.get("id"))

    attacker = {
        **attacker,
        "item": known_item(attacker, cards)
    }

    weather = observation.get("weather")

    active = [

        p

        for key in (
            "active_pokemon",
            "opponent_active_pokemon"
        )

        for p in observation.get(key, [])

        if isinstance(p, dict)
        and p
        and not p.get("fainted")
    ]

    suppressed = any(

        known_ability(p, cards)
        in {"cloudnine", "airlock"}

        for p in active + [attacker]
    )

    rain = (

        not suppressed

        and any(
            has_condition(weather, w)
            for w in ("rain", "raindance")
        )
    )

    sun = (

        not suppressed

        and any(
            has_condition(weather, w)
            for w in ("sun", "sunnyday")
        )
    )

    # Hurricane and Thunder ignore normal
    # accuracy checks in rain.

    if move_id in {"hurricane", "thunder"}:

        if rain:
            move["accuracy"] = 1.0

        elif sun:
            move["accuracy"] = 0.5

    # Blizzard in snow.

    if (

        move_id == "blizzard"

        and not suppressed

        and any(
            has_condition(weather, w)
            for w in ("snow", "snowscape")
        )
    ):

        move["accuracy"] = 1.0

    # Grassy Glide has priority only when
    # the attacker is grounded in Grassy Terrain.

    if move_id == "grassyglide":

        move["priority"] = int(

            grounded(attacker, observation, cards)

            and has_field(
                observation,
                "grassyterrain"
            )
        )

    # Facade doubles its power when the user
    # is burned, poisoned or paralyzed.

    if move_id == "facade":

        status = normalize(
            attacker.get("status")
        )

        if status in {
            "brn", "burn",
            "psn", "poison",
            "tox", "toxic",
            "par", "paralysis"
        }:

            # Assign directly so repeated calls
            # do not double the power again.

            move["base_power"] = 140

    return move
