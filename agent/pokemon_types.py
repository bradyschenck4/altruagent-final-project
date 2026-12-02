
# ==================================================
# POKEMON TYPE EFFECTIVENESS
# ==================================================

TYPES = [
    "normal", "fire", "water", "electric",
    "grass", "ice", "fighting", "poison",
    "ground", "flying", "psychic", "bug",
    "rock", "ghost", "dragon", "dark",
    "steel", "fairy"
]


# Attacking type:
# (
#     super effective against,
#     not very effective against,
#     immune defending types
# )

TYPE_RELATIONS = {

    "normal": (
        [],
        ["rock", "steel"],
        ["ghost"]
    ),

    "fire": (
        ["grass", "ice", "bug", "steel"],
        ["fire", "water", "rock", "dragon"],
        []
    ),

    "water": (
        ["fire", "ground", "rock"],
        ["water", "grass", "dragon"],
        []
    ),

    "electric": (
        ["water", "flying"],
        ["electric", "grass", "dragon"],
        ["ground"]
    ),

    "grass": (
        ["water", "ground", "rock"],
        ["fire", "grass", "poison", "flying",
         "bug", "dragon", "steel"],
        []
    ),

    "ice": (
        ["grass", "ground", "flying", "dragon"],
        ["fire", "water", "ice", "steel"],
        []
    ),

    "fighting": (
        ["normal", "ice", "rock", "dark", "steel"],
        ["poison", "flying", "psychic", "bug", "fairy"],
        ["ghost"]
    ),

    "poison": (
        ["grass", "fairy"],
        ["poison", "ground", "rock", "ghost"],
        ["steel"]
    ),

    "ground": (
        ["fire", "electric", "poison", "rock", "steel"],
        ["grass", "bug"],
        ["flying"]
    ),

    "flying": (
        ["grass", "fighting", "bug"],
        ["electric", "rock", "steel"],
        []
    ),

    "psychic": (
        ["fighting", "poison"],
        ["psychic", "steel"],
        ["dark"]
    ),

    "bug": (
        ["grass", "psychic", "dark"],
        ["fire", "fighting", "poison", "flying",
         "ghost", "steel", "fairy"],
        []
    ),

    "rock": (
        ["fire", "ice", "flying", "bug"],
        ["fighting", "ground", "steel"],
        []
    ),

    "ghost": (
        ["psychic", "ghost"],
        ["dark"],
        ["normal"]
    ),

    "dragon": (
        ["dragon"],
        ["steel"],
        ["fairy"]
    ),

    "dark": (
        ["psychic", "ghost"],
        ["fighting", "dark", "fairy"],
        []
    ),

    "steel": (
        ["ice", "rock", "fairy"],
        ["fire", "water", "electric", "steel"],
        []
    ),

    "fairy": (
        ["fighting", "dragon", "dark"],
        ["fire", "poison", "steel"],
        []
    )
}


# ==================================================
# BUILD THE 18 x 18 TYPE MATRIX
# ==================================================

TYPE_CHART = {
    attack: {
        defense: 1.0
        for defense in TYPES
    }
    for attack in TYPES
}


for attack, relations in TYPE_RELATIONS.items():

    strong, weak, immune = relations

    for defense in strong:
        TYPE_CHART[attack][defense] = 2.0

    for defense in weak:
        TYPE_CHART[attack][defense] = 0.5

    for defense in immune:
        TYPE_CHART[attack][defense] = 0.0


# ==================================================
# CALCULATE TYPE EFFECTIVENESS
# ==================================================

def type_effectiveness(attack_type, defender_types):

    attack_type = attack_type.lower()

    if isinstance(defender_types, str):
        defender_types = [defender_types]

    multiplier = 1.0

    for defense in defender_types:

        defense = defense.lower()

        multiplier *= TYPE_CHART[attack_type][defense]

    return multiplier


# ==================================================
# CALCULATE SAME-TYPE ATTACK BONUS
# ==================================================

def stab_multiplier(attack_type, attacker_types):

    if isinstance(attacker_types, str):
        attacker_types = [attacker_types]

    attacker_types = [
        t.lower() for t in attacker_types
    ]

    if attack_type.lower() in attacker_types:
        return 1.5

    return 1.0
