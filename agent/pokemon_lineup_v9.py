
import json
from pathlib import Path
from itertools import combinations
from statistics import mean

from agent.pokemon_damage import estimate_stat, normalize
from agent.pokemon_damage_v9 import estimate_damage, known_ability

from agent.pokemon_turn_v9 import (
    get_move,
    effective_speed
)

from agent.pokemon_v4 import (
    combined_target_metrics
)

from agent.pokemon_v2 import identity


# ==================================================
# 1. LOAD SPECIES DATABASE
# ==================================================

SPECIES_PATH = Path(__file__).with_name(
    "pokemon_species.json"
)

with SPECIES_PATH.open() as file:
    SPECIES_DATABASE = json.load(file)


# ==================================================
# 2. CREATE A COMPLETE POKEMON PROFILE
# ==================================================

def pokemon_profile(pokemon, cards):

    species = normalize(identity(pokemon))

    data = SPECIES_DATABASE.get(species, {})
    card = cards.get(species, {})

    types = (
        pokemon.get("types")
        or data.get("types")
        or []
    )

    base_stats = (
        pokemon.get("base_stats")
        or data.get("baseStats")
        or {}
    )

    if not types or not base_stats:
        return None

    profile = {
        "species": species,
        "types": [t.lower() for t in types],
        "base_stats": base_stats,

        "ability": (
            pokemon.get("ability")
            or card.get("ability")
        ),

        "item": (
            pokemon.get("item")
            or card.get("item")
            or card.get("held_item")
        ),

        "moves": (
            card.get("moves")
            or pokemon.get("moves")
            or []
        ),

        # Evaluate the starting matchup
        # assuming full HP and neutral boosts.

        "current_hp_fraction": 1.0,
        "boosts": {},
        "status": None,
        "fainted": False,
        "is_terastallized": False
    }

    profile["max_hp"] = estimate_stat(
        profile,
        "hp",
        cards
    )

    return profile


# ==================================================
# 3. GET KNOWN ATTACKING MOVES
# ==================================================

def attacking_moves(pokemon):

    moves = []

    for name in pokemon.get("moves", []):

        if isinstance(name, dict):
            name = name.get("id") or name.get("name")

        move = get_move(name)

        if move and move["category"] in {
            "PHYSICAL", "SPECIAL"
        }:
            moves.append(move)

    return moves


# ==================================================
# 4. FALLBACK WHEN MOVESET IS UNKNOWN
# ==================================================

def proxy_moves(pokemon, cards):

    attack = estimate_stat(
        pokemon, "atk", cards
    ) or 0

    special_attack = estimate_stat(
        pokemon, "spa", cards
    ) or 0

    category = (
        "PHYSICAL"
        if attack >= special_attack
        else "SPECIAL"
    )

    # These are hypothetical STAB attacks,
    # not claims about the actual moveset.

    return [
        {
            "id": "type_proxy",
            "type": t.upper(),
            "category": category,
            "base_power": 70,
            "accuracy": 1.0,
            "priority": 0,
            "target": "normal"
        }

        for t in pokemon["types"]
    ]


# ==================================================
# 5. ESTIMATE INDIVIDUAL ATTACK ADVANTAGE
# ==================================================

def best_attack(
    attacker, defender, cards, observation=None, own=True
):

    observation = observation or {}

    moves = attacking_moves(attacker)

    if not attacker.get("moves"):
        moves = proxy_moves(attacker, cards)

    best = None

    attacker_speed = effective_speed(
        attacker, observation, cards, own
    ) or 0

    defender_speed = effective_speed(
        defender, observation, cards, not own
    ) or 0

    for move in moves:

        target = normalize(move.get("target"))

        if target not in {
            "normal",
            "adjacentfoe",
            "randomnormal",
            "any",
            "alladjacentfoes",
            "alladjacent",
            "all"
        }:
            continue

        spread = (
            0.75
            if target in {
                "alladjacentfoes",
                "alladjacent",
                "all"
            }
            else 1.0
        )

        metrics = estimate_damage(
            move,
            attacker,
            defender,
            observation,
            cards,
            spread=spread,
            include_pmf=True
        )

        if metrics is None:
            continue

        # Modest heuristic reward for initiative.
        # This is not a full turn simulation.

        priority = move.get("priority", 0)

        if priority > 0:
            initiative = 1.10

        elif priority < 0:
            initiative = 0.90

        elif attacker_speed > defender_speed:
            initiative = 1.10

        elif attacker_speed < defender_speed:
            initiative = 0.90

        else:
            initiative = 1.0

        value = initiative * (
            metrics["expected_hp_fraction_removed"]
            + 0.8 * metrics["approx_ko_probability"]
        )

        result = {
            **metrics,

            "target_species": defender["species"],
            "side": "opponent",
            "move": move["id"],
            "initiative": initiative,
            "value": value
        }

        if best is None or value > best["value"]:
            best = result

    return best


# ==================================================
# 6. COMBINE TWO ATTACKS ON ONE TARGET
# ==================================================

def focus_fire_value(attack_a, attack_b):

    metrics = [
        attack
        for attack in (attack_a, attack_b)
        if attack is not None
    ]

    if not metrics:
        return 0.0

    combined = combined_target_metrics(metrics)

    initiative = mean(
        attack["initiative"]
        for attack in metrics
    )

    return initiative * (
        combined["hp_fraction_removed"]
        + 0.8 * combined["ko_probability"]
    )


def attack_value(attack):

    return attack["value"] if attack else 0.0


# ==================================================
# 7. SCORE AN ENTIRE LEAD PAIR'S OFFENSE
# ==================================================

def pair_pressure(leads, enemies, matrix):

    a, b = leads
    x, y = enemies

    ax = matrix.get((a, x))
    ay = matrix.get((a, y))
    bx = matrix.get((b, x))
    by = matrix.get((b, y))

    # Option 1: split attacks.

    split_1 = (
        attack_value(ax)
        + attack_value(by)
    )

    split_2 = (
        attack_value(ay)
        + attack_value(bx)
    )

    # Option 2: combine attacks against
    # one opposing Pokemon.

    focus_x = focus_fire_value(ax, bx)
    focus_y = focus_fire_value(ay, by)

    return max(
        split_1,
        split_2,
        focus_x,
        focus_y
    )


# ==================================================
# 8. SCORE A TWO-VS-TWO LEAD MATCHUP
# ==================================================

def lead_matchup(leads, enemies, matrix):

    offense = pair_pressure(
        leads,
        enemies,
        matrix
    )

    incoming = pair_pressure(
        enemies,
        leads,
        matrix
    )

    return {
        "offense": offense,
        "incoming": incoming,
        "advantage": offense - incoming
    }


# ==================================================
# 9. SCORE ALL FOUR SELECTED POKEMON
# ==================================================

def roster_score(bring, opponents, matrix):

    matchups = []

    for enemy in opponents:

        advantages = []

        for pokemon in bring:

            offense = attack_value(
                matrix.get((pokemon, enemy))
            )

            defense = attack_value(
                matrix.get((enemy, pokemon))
            )

            advantages.append(
                offense - defense
            )

        # Find our best available answer
        # to each opposing Pokemon.

        matchups.append(max(advantages))

    return mean(matchups)


# ==================================================
# 10. SCORE RESERVE POKEMON
# ==================================================

def reserve_score(leads, reserves, opponents, matrix):

    improvements = []

    for lead in leads:

        for enemy in opponents:

            lead_advantage = (

                attack_value(
                    matrix.get((lead, enemy))
                )

                - attack_value(
                    matrix.get((enemy, lead))
                )
            )

            reserve_advantages = [

                attack_value(
                    matrix.get((reserve, enemy))
                )

                - attack_value(
                    matrix.get((enemy, reserve))
                )

                for reserve in reserves
            ]

            best_reserve = max(
                reserve_advantages
            )

            improvements.append(
                max(
                    0.0,
                    best_reserve - lead_advantage
                )
            )

    return mean(improvements)


# ==================================================
# 11. RANK ALL POSSIBLE LINEUPS
# ==================================================

def rank_lineups(observation, prompt, cards):

    # Preserve the original legal species IDs
    # for the final lineup selection.

    legal_names = {
        normalize(name): name
        for name in prompt.get("roster", [])
    }

    your_profiles = {}
    opponent_profiles = {}

    for pokemon in observation.get("your_roster", []):

        profile = pokemon_profile(pokemon, cards)

        if profile:
            your_profiles[profile["species"]] = profile

    for pokemon in observation.get("opponent_roster", []):

        profile = pokemon_profile(pokemon, cards)

        if profile:
            opponent_profiles[profile["species"]] = profile

    # Fall back to the previous agent if
    # the required data is incomplete.

    if (
        len(your_profiles) != 6
        or len(opponent_profiles) != 6
        or not set(your_profiles) <= set(legal_names)
    ):
        return []

    ours = list(your_profiles)
    theirs = list(opponent_profiles)

    profiles = {
        **your_profiles,
        **opponent_profiles
    }

    # Precompute all cross-team matchups.

    matrix = {}

    for a in ours:

        for b in theirs:

            matrix[(a, b)] = best_attack(
                profiles[a],
                profiles[b],
                cards
            )

            matrix[(b, a)] = best_attack(
                profiles[b],
                profiles[a],
                cards
            )

    # Evaluate all 15 opposing lead pairs.

    enemy_pairs = list(
        combinations(theirs, 2)
    )

    lead_cache = {}

    for leads in combinations(ours, 2):

        matchups = [

            (
                enemies,
                contextual_lead_matchup(
                    leads, enemies, profiles, cards
                )
            )

            for enemies in enemy_pairs
        ]

        matchups.sort(
            key=lambda x: x[1]["advantage"]
        )

        advantages = [
            result["advantage"]
            for _, result in matchups
        ]

        # Average of the four hardest matchups:
        # approximately the worst quarter.

        downside = mean(advantages[:4])

        lead_cache[leads] = {
            "average": mean(advantages),
            "downside": downside,
            "worst_pair": list(matchups[0][0]),
            "worst_advantage": advantages[0]
        }

    rankings = []

    for bring in combinations(ours, 4):

        coverage = roster_score(
            bring,
            theirs,
            matrix
        )

        for leads in combinations(bring, 2):

            reserves = [
                p for p in bring
                if p not in leads
            ]

            lead = lead_cache[leads]

            backup = reserve_score(
                leads,
                reserves,
                theirs,
                matrix
            )

            score = (

                0.40 * lead["average"]

                + 0.30 * lead["downside"]

                + 0.20 * coverage

                + 0.10 * backup
            )

            rankings.append({

                "bring": [
                    legal_names[p] for p in bring
                ],

                "leads": [
                    legal_names[p] for p in leads
                ],

                "reserves": [
                    legal_names[p] for p in reserves
                ],

                "score": round(score, 4),

                "average_lead_advantage": round(
                    lead["average"], 3
                ),

                "downside_lead_advantage": round(
                    lead["downside"], 3
                ),

                "roster_coverage": round(
                    coverage, 3
                ),

                "reserve_value": round(
                    backup, 3
                ),

                "worst_opponent_pair": (
                    lead["worst_pair"]
                ),

                "worst_matchup_advantage": round(
                    lead["worst_advantage"], 3
                )
            })

    return sorted(
        rankings,
        key=lambda x: x["score"],
        reverse=True
    )



# ==================================================
# 12. CONTEXTUAL LEAD MATCHUPS
# ==================================================

def contextual_lead_matchup(
    leads, enemies, profiles, cards
):

    # Build a hypothetical four-Pokemon opening board.

    board = {
        p: {
            **profiles[p],
            "boosts": dict(
                profiles[p].get("boosts") or {}
            ),
            "ability": known_ability(profiles[p], cards)
        }

        for p in (*leads, *enemies)
    }

    # Simulate entry Intimidate.

    for group, opposing in (
        (leads, enemies),
        (enemies, leads)
    ):

        n = sum(
            board[p]["ability"] == "intimidate"
            for p in opposing
        )

        if not n:
            continue

        for p in group:

            target = board[p]
            ability = target["ability"]

            if (
                ability in {
                    "clearbody",
                    "whitesmoke",
                    "fullmetalbody",
                    "innerfocus",
                    "oblivious",
                    "owntempo",
                    "scrappy",
                    "hypercutter"
                }
                or normalize(target.get("item")) == "clearamulet"
            ):
                continue

            if ability in {
                "contrary",
                "guarddog",
                "defiant"
            }:

                target["boosts"]["atk"] = min(6, n)

            else:

                target["boosts"]["atk"] = max(-6, -n)

                if ability == "competitive":
                    target["boosts"]["spa"] = min(6, 2 * n)

    # Weather-setting abilities.

    weather_map = {
        "drizzle": "raindance",
        "drought": "sunnyday",
        "sandstream": "sandstorm",
        "snowwarning": "snow"
    }

    terrain_map = {
        "electricsurge": "electricterrain",
        "grassysurge": "grassyterrain",
        "psychicsurge": "psychicterrain",
        "mistysurge": "mistyterrain"
    }

    weather = {
        weather_map[p["ability"]]
        for p in board.values()
        if p["ability"] in weather_map
    }

    terrain = {
        terrain_map[p["ability"]]
        for p in board.values()
        if p["ability"] in terrain_map
    }

    # If setters conflict, do not assume which wins.

    observation = {
        "active_pokemon": [
            board[p] for p in leads
        ],

        "opponent_active_pokemon": [
            board[p] for p in enemies
        ],

        "weather": (
            next(iter(weather))
            if len(weather) == 1
            else []
        ),

        "fields": (
            list(terrain)
            if len(terrain) == 1
            else []
        )
    }

    # Calculate all eight directed attack matchups
    # using the entire opening battlefield.

    matrix = {}

    for a in leads:

        for b in enemies:

            matrix[a, b] = best_attack(
                board[a],
                board[b],
                cards,
                observation,
                True
            )

            matrix[b, a] = best_attack(
                board[b],
                board[a],
                cards,
                observation,
                False
            )

    return lead_matchup(
        leads,
        enemies,
        matrix
    )
