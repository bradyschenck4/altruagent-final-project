
from math import floor, ceil
from collections import Counter

from agent.pokemon_types import (
    type_effectiveness,
    stab_multiplier
)

from agent.pokemon_v2 import (
    get_types,
    living,
    identity,
    SPECIAL_MOVES
)


# ==================================================
# 1. POKEMON NATURES
# ==================================================

NATURES = {
    "lonely": ("atk", "def"),
    "brave": ("atk", "spe"),
    "adamant": ("atk", "spa"),
    "naughty": ("atk", "spd"),
    "bold": ("def", "atk"),
    "relaxed": ("def", "spe"),
    "impish": ("def", "spa"),
    "lax": ("def", "spd"),
    "timid": ("spe", "atk"),
    "hasty": ("spe", "def"),
    "jolly": ("spe", "spa"),
    "naive": ("spe", "spd"),
    "modest": ("spa", "atk"),
    "mild": ("spa", "def"),
    "quiet": ("spa", "spe"),
    "rash": ("spa", "spd"),
    "calm": ("spd", "atk"),
    "gentle": ("spd", "def"),
    "sassy": ("spd", "spe"),
    "careful": ("spd", "spa")
}


# ==================================================
# 2. NORMALIZE POKEMON NAMES
# ==================================================

def normalize(value):

    return "".join(
        c for c in str(value or "").lower()
        if c.isalnum()
    )


# ==================================================
# 3. ESTIMATE ACTUAL POKEMON STATS
# ==================================================

def estimate_stat(pokemon, key, cards):

    base = pokemon.get(
        "base_stats", {}
    ).get(key)

    if base is None:
        return None

    card = cards.get(
        normalize(identity(pokemon)), {}
    )

    level = card.get("level", 50)

    iv = (card.get("ivs") or {}).get(key, 31)
    ev = (card.get("evs") or {}).get(key, 0)

    value = floor(
        (2 * base + iv + ev // 4)
        * level / 100
    )

    # HP uses a different stat formula.

    if key == "hp":
        return value + level + 10

    increased, decreased = NATURES.get(
        normalize(card.get("nature")),
        ("", "")
    )

    if key == increased:
        nature = 1.1

    elif key == decreased:
        nature = 0.9

    else:
        nature = 1.0

    return floor(
        (value + 5) * nature + 1e-9
    )


# ==================================================
# 4. STAT BOOST MULTIPLIERS
# ==================================================

def stage_multiplier(stage):

    if stage >= 0:
        return (2 + stage) / 2

    return 2 / (2 - stage)


# ==================================================
# 5. DAMAGE ESTIMATION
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

    move_id = move.get("id")
    category = move.get("category")
    power = move.get("base_power")
    accuracy = move.get("accuracy")

    # Skip moves requiring more complex mechanics.

    if (
        category not in {"PHYSICAL", "SPECIAL"}
        or (move_id in SPECIAL_MOVES and move_id not in {
            "bodypress",
            "foulplay",
            "facade",
            "scaleshot",
            "iciclespear",
            "rockblast",
            "bulletseed",
            "doublehit",
            "dualwingbeat"
        })
        or not isinstance(power, (int, float))
        or power <= 0
        or not isinstance(accuracy, (int, float))
        or not 0 <= accuracy <= 1
        or not get_types(attacker)
        or not get_types(defender)
        or attacker.get("is_terastallized")
        or defender.get("is_terastallized")
    ):
        return None

    move_type = normalize(move.get("type"))

    ability = normalize(
        attacker.get("ability")
    )

    # ----------------------------------------------
    # ABILITIES THAT CHANGE NORMAL-TYPE MOVES
    # ----------------------------------------------

    conversion = {
        "pixilate": "fairy",
        "aerilate": "flying",
        "refrigerate": "ice",
        "galvanize": "electric"
    }

    if (
        move_type == "normal"
        and ability in conversion
    ):

        move_type = conversion[ability]

        power *= 1.2

    # ----------------------------------------------
    # SELECT ATTACK AND DEFENSE STATS
    # ----------------------------------------------

    physical = category == "PHYSICAL"

    attack_key = (
        "def" if move_id == "bodypress" else ("atk" if physical else "spa")
    )

    defense_key = (

        "def"

        if physical or move_id in {
            "psyshock",
            "psystrike",
            "secretsword"
        }

        else "spd"
    )

    attack_source = defender if move_id == "foulplay" else attacker
    attack = estimate_stat(
        attack_source,
        attack_key,
        cards
    )

    defense = estimate_stat(
        defender,
        defense_key,
        cards
    )

    # Our own Pokemon's HP is directly observable.
    # Opponent HP is estimated from its stats.

    max_hp = (

        defender.get("max_hp")

        if own_target

        else estimate_stat(
            defender,
            "hp",
            cards
        )
    )

    hp_fraction = defender.get(
        "current_hp_fraction"
    )

    if (
        not attack
        or not defense
        or not max_hp
        or not isinstance(
            hp_fraction, (int, float)
        )
    ):
        return None

    # ----------------------------------------------
    # ACCOUNT FOR STAT BOOSTS
    # ----------------------------------------------

    critical = move_id == "surgingstrikes"

    attack_boost = (
        attack_source.get("boosts") or {}
    ).get(attack_key, 0)

    defense_boost = (
        defender.get("boosts") or {}
    ).get(defense_key, 0)

    bypass = ability in {"moldbreaker", "teravolt", "turboblaze"} or move_id in {"sunsteelstrike", "moongeistbeam", "photongeyser"}

    if normalize(defender.get("ability")) == "unaware" and not bypass:
        attack_boost = 0

    if ability == "unaware":
        defense_boost = 0

    if critical:

        attack_boost = max(attack_boost, 0)
        defense_boost = min(defense_boost, 0)

    if move_id == "sacredsword":
        defense_boost = 0

    attack *= stage_multiplier(
        attack_boost
    )

    defense *= stage_multiplier(
        defense_boost
    )

    # ----------------------------------------------
    # ACCOUNT FOR RUIN ABILITIES
    # ----------------------------------------------

    active = [

        p

        for key in (
            "active_pokemon",
            "opponent_active_pokemon"
        )

        for p in observation.get(key, [])

        if living(p)
    ]

    for key, ruin in [
        ("atk", "tabletsofruin"),
        ("spa", "vesselofruin")
    ]:

        if (
            ("atk" if physical else "spa") == key
            and ability != ruin
            and any(
                normalize(p.get("ability")) == ruin
                for p in active
            )
        ):
            attack *= 0.75

    for key, ruin in [
        ("def", "swordofruin"),
        ("spd", "beadsofruin")
    ]:

        if (
            defense_key == key
            and normalize(
                defender.get("ability")
            ) != ruin

            and any(
                normalize(p.get("ability")) == ruin
                for p in active
            )
        ):
            defense *= 0.75

    # ----------------------------------------------
    # TYPE EFFECTIVENESS AND STAB
    # ----------------------------------------------

    effectiveness = type_effectiveness(
        move_type,
        get_types(defender)
    )

    stab = stab_multiplier(
        move_type,
        get_types(attacker)
    )

    if stab > 1 and ability == "adaptability":
        stab = 2.0

    # ----------------------------------------------
    # ACCOUNT FOR BURN
    # ----------------------------------------------

    burned = normalize(
        attacker.get("status")
    ) in {"brn", "burn"}

    burn = (

        0.5

        if physical and burned and ability != "guts" and move_id != "facade"

        else 1.0
    )

    # ----------------------------------------------
    # BASE DAMAGE FORMULA
    # ----------------------------------------------

    level = cards.get(
        normalize(identity(attacker)), {}
    ).get("level", 50)

    item = normalize(attacker.get("item"))
    defender_item = normalize(defender.get("item"))

    if physical and item == "choiceband":
        attack *= 1.5

    if not physical and item == "choicespecs":
        attack *= 1.5

    if physical and ability in {"hugepower", "purepower"}:
        attack *= 2

    if physical and ability == "guts" and normalize(attacker.get("status")) not in {"", "none", "healthy"}:
        attack *= 1.5

    if defense_key == "spd" and defender_item == "assaultvest":
        defense *= 1.5

    base_damage = floor(

        floor(

            (floor(2 * level / 5) + 2)
            * power
            * attack
            / defense

        ) / 50

    ) + 2

    modifier = (

        effectiveness
        * stab
        * spread
        * burn
        * (1.5 if critical else 1.0)

    )

    # ----------------------------------------------
    # ENUMERATE ALL 16 DAMAGE ROLLS
    # ----------------------------------------------

    rolls = [

        max(
            1,
            floor(
                base_damage
                * modifier
                * r / 100
            )
        )

        if effectiveness > 0

        else 0

        for r in range(85, 101)
    ]

    # ----------------------------------------------
    # MULTI-HIT DAMAGE DISTRIBUTION
    # ----------------------------------------------

    # Probability distribution for number of hits,
    # conditional on the attack connecting.

    variable_hit_moves = {
        "scaleshot",
        "iciclespear",
        "rockblast",
        "bulletseed"
    }

    if move_id == "surgingstrikes":

        hit_counts = {3: 1.0}

    elif move_id in {"doublehit", "dualwingbeat"}:

        hit_counts = {2: 1.0}

    elif move_id in variable_hit_moves:

        if ability == "skilllink":

            hit_counts = {5: 1.0}

        elif item == "loadeddice":

            hit_counts = {
                4: 0.50,
                5: 0.50
            }

        else:

            hit_counts = {
                2: 0.35,
                3: 0.35,
                4: 0.15,
                5: 0.15
            }

    else:

        hit_counts = {1: 1.0}

    # Convolve the independent damage rolls
    # for each possible number of hits.

    distribution = Counter()

    conditional = Counter({0: 1.0})

    for n in range(1, max(hit_counts) + 1):

        updated = Counter()

        for damage, probability in conditional.items():

            for roll in rolls:

                updated[damage + roll] += (
                    probability / len(rolls)
                )

        conditional = updated

        if n in hit_counts:

            for damage, probability in conditional.items():

                distribution[damage] += (
                    probability * hit_counts[n]
                )

    total = sum(distribution.values())

    current_hp = max(

        1,

        ceil(max_hp * hp_fraction - 1e-9)
    )

    # ----------------------------------------------
    # EXPECTED DAMAGE
    # ----------------------------------------------

    expected = accuracy * (

        sum(

            min(damage, current_hp) * count

            for damage, count
            in distribution.items()

        ) / total

    )

    # ----------------------------------------------
    # KNOCKOUT PROBABILITY
    # ----------------------------------------------

    ko_probability = accuracy * (

        sum(

            count

            for damage, count
            in distribution.items()

            if damage >= current_hp

        ) / total

    )

    # ----------------------------------------------
    # RETURN NUMERICAL RESULTS
    # ----------------------------------------------

    return {

        **({
            "damage_pmf": [
                [damage, accuracy * count / total]
                for damage, count in distribution.items()
            ] + [[0, 1 - accuracy]]
        } if include_pmf else {}),

        "effective_move_type": move_type,

        "type_multiplier": effectiveness,

        "stab_multiplier": stab,

        "estimated_max_hp": max_hp,

        "estimated_current_hp": current_hp,

        "damage_range_on_hit": [
            min(distribution),
            max(distribution)
        ],

        "expected_hp_damage": round(
            expected, 1
        ),

        "expected_hp_fraction_removed": round(
            expected / max_hp, 3
        ),

        "approx_ko_probability": round(
            ko_probability, 3
        ),

        "base_accuracy": accuracy,

        "draft_cards_available": (

            normalize(identity(attacker)) in cards

            and

            normalize(identity(defender)) in cards
        )
    }
