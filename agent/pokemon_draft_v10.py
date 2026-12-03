from agent.pokemon_compat_v10 import compatibility_cost

from statistics import mean

from agent.pokemon_damage import (
    estimate_stat,
    normalize
)

from agent.pokemon_types import (
    TYPES,
    type_effectiveness
)

from agent.pokemon_lineup_v10 import (
    pokemon_profile,
    best_attack,
    attacking_moves
)

from agent.pokemon_turn import effective_speed


# ==================================================
# 1. OBJECTIVE FUNCTION WEIGHTS
# ==================================================

DRAFT_WEIGHTS = {
    "offense": 0.25,
    "defense": 0.15,
    "coverage": 0.20,
    "counter": 0.20,
    "synergy": 0.15,
    "speed": 0.05
}


# ==================================================
# 2. STRATEGIC ABILITY VALUES
# ==================================================

ABILITY_VALUES = {
    "intimidate": 0.30,
    "prankster": 0.25,
    "friendguard": 0.25,
    "unseenfist": 0.20,
    "multiscale": 0.20,
    "goodasgold": 0.20,
    "unaware": 0.15,
    "regenerator": 0.20,
    "magicbounce": 0.15,
    "swordofruin": 0.20,
    "beadsofruin": 0.20,
    "tabletsofruin": 0.15,
    "vesselofruin": 0.15,
    "grassy surge": 0.15,
    "grassysurge": 0.15,
    "psychicsurge": 0.15,
    "drizzle": 0.20,
    "drought": 0.20,
    "levitate": 0.15,
    "pixilate": 0.15,
    "unburden": 0.15,
    "defiant": 0.15,
    "competitive": 0.15,
    "purifyingsalt": 0.10,
    "protosynthesis": 0.15,
    "quarkdrive": 0.15
}


# ==================================================
# 3. STRATEGIC MOVE VALUES
# ==================================================

MOVE_VALUES = {
    "fakeout": 0.25,
    "protect": 0.10,
    "detect": 0.10,
    "tailwind": 0.25,
    "trickroom": 0.25,
    "followme": 0.25,
    "ragepowder": 0.25,
    "spore": 0.30,
    "helpinghand": 0.15,
    "reflect": 0.12,
    "lightscreen": 0.12,
    "auroraveil": 0.20,
    "wideguard": 0.20,
    "icywind": 0.15,
    "electroweb": 0.15,
    "thunderwave": 0.15,
    "willowisp": 0.20,
    "taunt": 0.15,
    "partingshot": 0.20,
    "uturn": 0.10,
    "voltswitch": 0.10,
    "snarl": 0.15,
    "knockoff": 0.15,
    "direclaw": 0.15,
    "encore": 0.15,
    "haze": 0.10
}


SPEED_CONTROL = {
    "tailwind",
    "trickroom",
    "icywind",
    "electroweb",
    "thunderwave"
}


# ==================================================
# 4. BASIC HELPER FUNCTIONS
# ==================================================

def clamp(value):

    return max(0.0, min(1.0, value))


def average(values, default=0.0):

    return mean(values) if values else default


def species_id(pokemon):

    if isinstance(pokemon, str):
        return normalize(pokemon)

    return normalize(
        pokemon.get("species")
        or pokemon.get("name")
    )


def move_names(pokemon):

    result = set()

    for move in pokemon.get("moves") or []:

        if isinstance(move, dict):
            move = move.get("id") or move.get("name")

        name = normalize(move)

        if name:
            result.add(name)

    return result


def ability_name(pokemon):

    return normalize(
        pokemon.get("ability")
    )


def make_profiles(rows, cards):

    profiles = {}

    for pokemon in rows or []:

        if isinstance(pokemon, str):
            pokemon = {"species": pokemon}

        if not isinstance(pokemon, dict):
            continue

        profile = pokemon_profile(
            pokemon,
            cards
        )

        if profile:

            profiles[profile["species"]] = profile

    return profiles


# ==================================================
# 5. INDIVIDUAL MATCHUP PRESSURE
# ==================================================

def normalized_pressure(attacker, defender, matrix):

    result = matrix.get(
        (attacker, defender)
    )

    if result is None:
        return 0.0

    # Maximum approximate V6 attack value:
    # 1.10 * (1.0 + 0.8) = 1.98.

    return clamp(
        result["value"] / 1.98
    )


def incoming_pressure(attacker, defender, matrix):

    result = matrix.get(
        (attacker, defender)
    )

    # Unknown damage is not assumed to be harmless.

    if result is None:
        return 0.5

    return clamp(
        result["value"] / 1.98
    )


# ==================================================
# 6. OFFENSIVE AND DEFENSIVE STRENGTH
# ==================================================

def individual_strength(candidate, opponents, matrix):

    targets = [
        p for p in opponents
        if p != candidate
    ]

    offense = average([

        normalized_pressure(
            candidate, enemy, matrix
        )

        for enemy in targets
    ])

    defense = 1.0 - average([

        incoming_pressure(
            enemy, candidate, matrix
        )

        for enemy in targets

    ], default=0.5)

    return offense, defense


# ==================================================
# 7. MARGINAL OFFENSIVE COVERAGE
# ==================================================

def marginal_coverage(
    candidate,
    teammates,
    opponents,
    matrix
):

    improvements = []

    for enemy in opponents:

        if enemy == candidate:
            continue

        current = max(

            (
                normalized_pressure(
                    teammate,
                    enemy,
                    matrix
                )

                for teammate in teammates
            ),

            default=0.0
        )

        new = max(

            current,

            normalized_pressure(
                candidate,
                enemy,
                matrix
            )
        )

        improvements.append(
            new - current
        )

    # Scale the marginal improvements so they
    # remain meaningful later in the draft.

    return clamp(
        2.0 * average(improvements)
    )


# ==================================================
# 8. COUNTER OPPONENT SELECTIONS
# ==================================================

def counter_score(
    candidate,
    opponents,
    matrix
):

    values = []

    for enemy in opponents:

        if candidate == enemy:
            continue

        offense = normalized_pressure(
            candidate, enemy, matrix
        )

        defense = incoming_pressure(
            enemy, candidate, matrix
        )

        values.append(
            0.5 + 0.5 * (offense - defense)
        )

    return average(
        values,
        default=0.5
    )


# ==================================================
# 9. OFFENSIVE ROLE
# ==================================================

def offensive_role(pokemon, cards):

    moves = attacking_moves(pokemon)

    categories = {
        m["category"] for m in moves
    }

    attack = estimate_stat(
        pokemon, "atk", cards
    ) or 0

    special = estimate_stat(
        pokemon, "spa", cards
    ) or 0

    if categories == {"PHYSICAL"}:
        return "physical"

    if categories == {"SPECIAL"}:
        return "special"

    if not categories:
        return "support"

    if attack > 1.25 * special:
        return "physical"

    if special > 1.25 * attack:
        return "special"

    return "mixed"


# ==================================================
# 10. DEFENSIVE COMPLEMENTARITY
# ==================================================

def defensive_complementarity(a, b):

    covered = []

    for own, partner in ((a, b), (b, a)):

        for attack_type in TYPES:

            weakness = type_effectiveness(
                attack_type,
                own["types"]
            )

            if weakness <= 1:
                continue

            resistance = type_effectiveness(
                attack_type,
                partner["types"]
            )

            covered.append(

                1.0 if resistance < 1

                else 0.0
            )

    return average(
        covered,
        default=0.5
    )


# ==================================================
# 11. SPECIAL TEAM SYNERGIES
# ==================================================

def pair_synergy(a, b, cards):

    moves_a = move_names(a)
    moves_b = move_names(b)

    ability_a = ability_name(a)
    ability_b = ability_name(b)

    role_a = offensive_role(a, cards)
    role_b = offensive_role(b, cards)

    speed_a = effective_speed(
        a, {}, cards, True
    ) or 0

    speed_b = effective_speed(
        b, {}, cards, True
    ) or 0

    score = (
        0.50 * defensive_complementarity(a, b)
    )

    # Balance physical and special attackers.

    if {role_a, role_b} == {
        "physical", "special"
    }:
        score += 0.20

    # Support paired with an attacker.

    support = {
        "fakeout",
        "followme",
        "ragepowder",
        "helpinghand",
        "spore",
        "tailwind"
    }

    if moves_a & support and role_b != "support":
        score += 0.10

    if moves_b & support and role_a != "support":
        score += 0.10

    # Speed control.

    if "tailwind" in moves_a and speed_b >= 90:
        score += 0.15

    if "tailwind" in moves_b and speed_a >= 90:
        score += 0.15

    if "trickroom" in moves_a and speed_b <= 90:
        score += 0.20

    if "trickroom" in moves_b and speed_a <= 90:
        score += 0.20

    # Weather combinations.

    for setter, partner in (

        (ability_a, ability_b),

        (ability_b, ability_a)

    ):

        if (setter, partner) in {

            ("drizzle", "swiftswim"),

            ("drought", "chlorophyll"),

            ("sandstream", "sandrush"),

            ("snowwarning", "slushrush")

        }:
            score += 0.30

    # Ruin ability offensive combinations.

    if ability_a == "swordofruin" and role_b == "physical":
        score += 0.15

    if ability_b == "swordofruin" and role_a == "physical":
        score += 0.15

    if ability_a == "beadsofruin" and role_b == "special":
        score += 0.15

    if ability_b == "beadsofruin" and role_a == "special":
        score += 0.15

    # Earthquake with a naturally immune partner.

    if "earthquake" in moves_a:

        if "flying" in b["types"] or ability_b == "levitate":
            score += 0.20

        elif type_effectiveness(
            "ground", b["types"]
        ) > 1:
            score -= 0.15

    if "earthquake" in moves_b:

        if "flying" in a["types"] or ability_a == "levitate":
            score += 0.20

        elif type_effectiveness(
            "ground", a["types"]
        ) > 1:
            score -= 0.15

    # Avoid some obvious conflicting strategies.

    if ability_a == "drizzle" and ability_b == "drought":
        score -= 0.20

    if ability_a == "drought" and ability_b == "drizzle":
        score -= 0.20

    if ability_a == "tabletsofruin" and role_b == "physical":
        score -= 0.15

    if ability_b == "tabletsofruin" and role_a == "physical":
        score -= 0.15

    if ability_a == "vesselofruin" and role_b == "special":
        score -= 0.15

    if ability_b == "vesselofruin" and role_a == "special":
        score -= 0.15

    # Psychic Terrain can interfere with grounded
    # targets of priority attacks.

    if ability_a == "psychicsurge" and "fakeout" in moves_b:
        score -= 0.10

    if ability_b == "psychicsurge" and "fakeout" in moves_a:
        score -= 0.10

    return clamp(score)


# ==================================================
# 12. INDIVIDUAL UTILITY AND TEAM SYNERGY
# ==================================================

def utility_score(candidate, teammates, cards):

    moves = move_names(candidate)

    ability = ability_name(candidate)

    standalone = clamp(

        ABILITY_VALUES.get(ability, 0.0)

        + sum(
            MOVE_VALUES.get(move, 0.0)
            for move in moves
        )
    )

    if not teammates:
        return standalone

    pair_scores = [

        pair_synergy(
            candidate,
            teammate,
            cards
        )

        for teammate in teammates
    ]

    compatibility = (

        0.60 * max(pair_scores)

        + 0.40 * average(pair_scores)
    )

    return (

        0.40 * standalone

        + 0.60 * compatibility
    )


# ==================================================
# 13. SPEED AND PRIORITY VALUE
# ==================================================

def speed_score(candidate, teammates, cards):

    speed = effective_speed(
        candidate, {}, cards, True
    ) or 0

    moves = move_names(candidate)

    score = clamp(speed / 200)

    team_moves = set()

    for teammate in teammates:

        team_moves.update(
            move_names(teammate)
        )

    # Slow attackers can be valuable on a team
    # that has access to Trick Room.

    if "trickroom" in team_moves and speed <= 90:

        score = max(
            score,
            1.0 - speed / 180
        )

    if moves & SPEED_CONTROL:
        score += 0.15

    if any(

        m.get("priority", 0) > 0

        for m in attacking_moves(candidate)

    ):
        score += 0.15

    return clamp(score)


# ==================================================
# 14. MAIN DRAFT OPTIMIZATION
# ==================================================

def rank_draft_candidates(
    observation,
    prompt,
    cards
):

    available = make_profiles(

        observation.get("available_cards", []),

        cards
    )

    own = make_profiles(

        observation.get("your_roster", []),

        cards
    )

    opponent = make_profiles(

        observation.get("opponent_roster", []),

        cards
    )

    if not available:
        return []

    # Use the remaining pool and already drafted
    # opponents as possible future matchups.

    potential_opponents = {
        **available,
        **opponent
    }

    profiles = {
        **available,
        **own,
        **opponent
    }

    matrix = {}

    # Cache each matchup once per draft decision.

    for attacker in profiles:

        for defender in profiles:

            if attacker == defender:
                continue

            matrix[(attacker, defender)] = best_attack(

                profiles[attacker],

                profiles[defender],

                cards
            )

    rankings = []

    for candidate_id, candidate in available.items():

        offense, defense = individual_strength(

            candidate_id,

            potential_opponents,

            matrix
        )

        coverage = marginal_coverage(

            candidate_id,

            own,

            potential_opponents,

            matrix
        )

        counter = counter_score(

            candidate_id,

            opponent or potential_opponents,

            matrix
        )

        synergy = utility_score(

            candidate,

            list(own.values()),

            cards
        )

        speed = speed_score(

            candidate,

            list(own.values()),

            cards
        )

        components = {

            "offense": offense,

            "defense": defense,

            "coverage": coverage,

            "counter": counter,

            "synergy": synergy,

            "speed": speed
        }

        score = sum(

            DRAFT_WEIGHTS[key] * value

            for key, value in components.items()
        )

        conflict = max(

            (
                compatibility_cost(candidate, teammate)

                for teammate in own.values()
            ),

            default=0.0
        )

        score -= 0.5 * conflict

        rankings.append({

            "species": candidate_id,

            "score": round(score, 4),

            "compatibility_cost": round(
                0.5 * conflict, 3
            ),

            **{
                key: round(value, 3)

                for key, value in components.items()
            },

            "role": offensive_role(
                candidate, cards
            ),

            "ability": candidate.get("ability"),

            "types": candidate.get("types")
        })

    return sorted(

        rankings,

        key=lambda row: row["score"],

        reverse=True
    )
