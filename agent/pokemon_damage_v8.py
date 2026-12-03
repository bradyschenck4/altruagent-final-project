
from collections import defaultdict
from math import floor

from agent.pokemon_damage import (
    estimate_damage as estimate_damage_v3,
    normalize
)

from agent.pokemon_lineup import SPECIES_DATABASE
from agent.pokemon_turn import MOVE_DATABASE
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

    metrics = estimate_damage_v3(
        move,
        attacker,
        defender,
        observation,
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

    result = adjust_distribution(
        metrics,
        modifier,
        reasons
    )

    if not include_pmf:
        result.pop("damage_pmf", None)

    return result
