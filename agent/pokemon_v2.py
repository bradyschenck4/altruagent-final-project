
from dataclasses import replace
from itertools import combinations

from dotenv import load_dotenv
from examples.llm_agent import STRUCTURED_ADAPTERS
from examples.llm.providers import provider_from_env

from agent.pokemon_agent import (
    PokemonAgent,
    strategic_doubles_choice
)

from agent.pokemon_types import (
    TYPES,
    type_effectiveness,
    stab_multiplier
)


# ==================================================
# SECTION 1: EXTRACT POKEMON INFORMATION
# ==================================================

def get_types(pokemon):

    if not isinstance(pokemon, dict):
        return []

    return [
        str(t).lower()
        for t in (pokemon.get("types") or [])
        if str(t).lower() in TYPES
    ]


def matchup(move_type, defender):

    types = get_types(defender)

    if not types or str(move_type).lower() not in TYPES:
        return None

    return type_effectiveness(
        str(move_type).lower(),
        types
    )


def living(pokemon):

    return (
        isinstance(pokemon, dict)
        and bool(pokemon)
        and not pokemon.get("fainted", False)
    )


def get_slot(rows, slot):

    return (
        rows[slot]
        if isinstance(rows, list) and slot < len(rows)
        else None
    )


def identity(pokemon):

    return (
        (pokemon or {}).get("species")
        or (pokemon or {}).get("name")
    )


def short_pokemon(pokemon):

    if not living(pokemon):
        return None

    return {
        k: pokemon.get(k)
        for k in (
            "species",
            "types",
            "current_hp_fraction",
            "status",
            "ability",
            "item",
            "base_stats",
            "boosts",
            "is_terastallized"
        )
    }


# ==================================================
# SECTION 2: SPECIAL MOVE EXCEPTIONS
# ==================================================

# These moves require more complicated damage
# calculations than our standard power index.

SPECIAL_MOVES = {
    "freezedry",
    "flyingpress",
    "thousandarrows",
    "struggle",
    "weatherball",
    "terablast",
    "revelationdance",
    "terrainpulse",
    "technoblast",
    "judgment",
    "multiattack",
    "ruination",
    "superfang",
    "naturesmadness",
    "seismictoss",
    "nightshade",
    "endeavor",
    "finalgambit",
    "counter",
    "mirrorcoat",
    "metalburst",
    "foulplay",
    "bodypress",
    "eruption",
    "waterspout",
    "electroball",
    "gyroball",
    "lowkick",
    "grassknot",
    "heavy slam",
    "heavyslam",
    "heatcrash",
    "storedpower",
    "powertrip",
    "iciclespear",
    "rockblast",
    "bulletseed",
    "populationbomb",
    "doublehit",
    "dualwingbeat",
    "tripleaxel",
    "scale shot",
    "scaleshot",
    "beatup",
    "ragefist",
    "lastrespects",
    "flail",
    "reversal",
    "facade"
}


SPREAD_TARGETS = {
    "ALL_ADJACENT_FOES",
    "ALL_ADJACENT",
    "ALL"
}


# ==================================================
# SECTION 3: IDENTIFY ACTUAL TARGETS
# ==================================================

def target_pokemon(observation, position):

    if not isinstance(position, int) or position == 0:
        return None

    key = (
        "opponent_active_pokemon"
        if position > 0
        else "active_pokemon"
    )

    return get_slot(
        observation.get(key, []),
        abs(position) - 1
    )


# ==================================================
# SECTION 4: NUMERICAL ATTACK EVALUATION
# ==================================================

def move_metrics(
    move,
    attacker,
    defender,
    spread_factor=1.0
):

    move_type = str(
        move.get("type", "")
    ).lower()

    multiplier = matchup(
        move_type,
        defender
    )

    attacker_types = get_types(attacker)

    stab = (
        stab_multiplier(move_type, attacker_types)
        if attacker_types and move_type in TYPES
        else None
    )

    result = {
        "target_species": identity(defender),
        "target_types": get_types(defender),

        "target_hp_fraction": defender.get(
            "current_hp_fraction"
        ),

        "type_multiplier": multiplier,
        "stab_multiplier": stab
    }

    power = move.get("base_power")
    accuracy = move.get("accuracy")
    move_id = move.get("id")

    # Calculate a relative offensive strength index.
    # This is NOT actual expected HP damage.

    if (
        move_id not in SPECIAL_MOVES
        and isinstance(power, (int, float))
        and power > 0
        and isinstance(accuracy, (int, float))
        and 0 <= accuracy <= 1
        and multiplier is not None
        and stab is not None
    ):

        # Surging Strikes hits three times.

        hits = (
            3 if move_id == "surgingstrikes"
            else 1
        )

        result["power_index"] = round(
            power
            * hits
            * accuracy
            * stab
            * multiplier
            * spread_factor,
            1
        )

    else:

        result["power_index"] = None

    if move_id in SPECIAL_MOVES:

        result["note"] = (
            "Special move mechanics: ordinary "
            "power/type estimates may be incomplete."
        )

    return result


# ==================================================
# SECTION 5: ENRICH OUR AVAILABLE BATTLE ACTIONS
# ==================================================

def enrich_actions(choices, observation, slot):

    attacker = get_slot(
        observation.get("active_pokemon", []),
        slot
    )

    moves = get_slot(
        observation.get("available_moves", []),
        slot
    ) or []

    move_lookup = {
        m.get("id"): m
        for m in moves
        if isinstance(m, dict)
    }

    enriched = {}

    for action_id, candidate in choices.items():

        item = dict(candidate)

        item["actor"] = identity(attacker)

        # Switches and passes do not require
        # an attacking move calculation.

        if candidate.get("type") != "move":

            enriched[action_id] = item
            continue

        move = move_lookup.get(
            candidate.get("move")
        )

        if not move or not living(attacker):

            enriched[action_id] = item
            continue

        item.update({
            k: move.get(k)
            for k in (
                "category",
                "base_power",
                "accuracy",
                "priority"
            )
        })

        item["move_type"] = move.get("type")

        pos = candidate.get("target")

        target_kind = move.get("target")

        item["target_kind"] = target_kind

        targets = []

        # ------------------------------------------
        # Individual targeted moves
        # ------------------------------------------

        if isinstance(pos, int) and pos != 0:

            defender = target_pokemon(
                observation,
                pos
            )

            if living(defender):

                side = (
                    "opponent"
                    if pos > 0
                    else (
                        "self"
                        if pos == -(slot + 1)
                        else "ally"
                    )
                )

                targets.append((side, defender))

        # ------------------------------------------
        # Spread moves
        # ------------------------------------------

        elif pos == 0 and target_kind in SPREAD_TARGETS:

            targets.extend(
                ("opponent", p)

                for p in observation.get(
                    "opponent_active_pokemon",
                    []
                )

                if living(p)
            )

            # Some spread attacks also hit our ally.

            if target_kind in {"ALL_ADJACENT", "ALL"}:

                ally = get_slot(
                    observation.get("active_pokemon", []),
                    1 - slot
                )

                if living(ally):

                    targets.append(("ally", ally))

        # ------------------------------------------
        # Self-targeted moves
        # ------------------------------------------

        elif (
            pos == 0
            and target_kind == "SELF"
            and living(attacker)
        ):

            targets.append(("self", attacker))

        # Record the actual affected Pokemon.

        item["actual_targets"] = [
            {
                "side": side,
                "species": identity(p)
            }
            for side, p in targets
        ]

        # Calculate offensive strength against
        # every affected target.

        if (
            move.get("category") in {"PHYSICAL", "SPECIAL"}
            or move.get("id") in SPECIAL_MOVES
        ):

            spread = (
                0.75
                if (
                    target_kind in SPREAD_TARGETS
                    and len(targets) > 1
                )
                else 1.0
            )

            item["target_metrics"] = [
                dict(
                    side=side,
                    **move_metrics(
                        move,
                        attacker,
                        p,
                        spread
                    )
                )
                for side, p in targets
            ]

        enriched[action_id] = item

    return enriched


# ==================================================
# SECTION 6: NUMERICAL GUIDANCE FOR THE LLM
# ==================================================

TYPE_GUIDANCE = """
Use the computed target_metrics and actual_targets,
not guesses about target numbers.

A type_multiplier of 0 normally means immunity.
Avoid attacking immune targets unless a known
exception applies.

The power_index is a relative attack-strength proxy,
NOT actual damage or a knockout probability.

It excludes actual attack and defense stats,
most abilities and items, critical hits, weather,
accuracy stages, opponent switches, and many
special move effects.

Do not blindly maximize the power index.

Account for:
- Remaining HP
- Speed
- Priority
- Status conditions
- Protect
- Fake Out timing
- Spread move friendly fire
- Coordinated knockouts

A pass may be forced.

Status moves and switches can be excellent even
without a power index.

Ruination and other fixed or variable damage
attacks need special treatment.

Do not invent hidden information.

Use the listed legal action pairs and keep your
explanation consistent with the selected IDs.
"""


# ==================================================
# SECTION 7: CUSTOM V2 BATTLE DECISIONS
# ==================================================

def v2_doubles_choice(action, state):

    # Preserve the successful V1 legal action system.

    original = strategic_doubles_choice(
        action,
        state
    )

    prompt = original.prompt

    if not all(
        k in prompt
        for k in (
            "pokemon_a_actions",
            "pokemon_b_actions",
            "legal_action_pairs"
        )
    ):

        return original

    observation = (
        state.raw.get("observation") or {}
    )

    # Add numerical information to both Pokemon's
    # available action options.

    a = enrich_actions(
        prompt["pokemon_a_actions"],
        observation,
        0
    )

    b = enrich_actions(
        prompt["pokemon_b_actions"],
        observation,
        1
    )

    print(
        f"[V2] Turn {observation.get('turn')}: "
        f"numerical guidance for {len(a)} + {len(b)} actions",
        flush=True
    )

    return replace(

        original,

        prompt={

            **prompt,

            "pokemon_a_actions": a,
            "pokemon_b_actions": b,

            "opponents": [
                short_pokemon(p)

                for p in observation.get(
                    "opponent_active_pokemon",
                    []
                )
            ],

            "weather": observation.get("weather"),

            "fields": observation.get("fields"),

            "side_conditions": observation.get(
                "side_conditions"
            ),

            "opponent_side_conditions": observation.get(
                "opponent_side_conditions"
            ),

            "numerical_guidance": TYPE_GUIDANCE

        }
    )


# ==================================================
# SECTION 8: COMPLEMENTARY LEAD PAIR OPTIMIZATION
# ==================================================

def lead_pair_scores(your_roster, opponent_roster):

    foes = [
        get_types(p)
        for p in opponent_roster
        if get_types(p)
    ]

    if not foes:
        return []

    # Identify every type represented by the opponent.

    threat_types = sorted({
        t
        for types in foes
        for t in types
    })

    result = []

    # Evaluate every possible pair of our Pokemon.

    for a, b in combinations(your_roster, 2):

        ta = get_types(a)
        tb = get_types(b)

        if not ta or not tb:
            continue

        # ------------------------------------------
        # 1. OFFENSIVE POTENTIAL (55%)
        # ------------------------------------------

        # Evaluate each pair's STAB-type potential
        # against every opposing Pokemon.

        coverage = [

            max(
                type_effectiveness(t, f)
                for t in set(ta + tb)
            )

            for f in foes
        ]

        offense = (
            sum(min(m, 2) / 2 for m in coverage)
            / len(coverage)
        )

        # ------------------------------------------
        # 2. DEFENSIVE SAFETY (30%)
        # ------------------------------------------

        # Identify types that threaten both Pokemon.

        shared = [

            t for t in threat_types

            if (
                type_effectiveness(t, ta) > 1
                and type_effectiveness(t, tb) > 1
            )
        ]

        safety = (
            1 - len(shared) / len(threat_types)
        )

        # ------------------------------------------
        # 3. DEFENSIVE COMPLEMENTARITY (15%)
        # ------------------------------------------

        # Identify each Pokemon's weaknesses.

        weaknesses = [

            (t, other)

            for own, other in (
                (ta, tb),
                (tb, ta)
            )

            for t in TYPES

            if type_effectiveness(t, own) > 1
        ]

        # Determine how often the partner resists
        # or is immune to those weaknesses.

        cover = (

            sum(
                type_effectiveness(t, other) < 1

                for t, other in weaknesses
            )

            / len(weaknesses)

            if weaknesses

            else 1.0
        )

        # ------------------------------------------
        # COMBINED LEAD PAIR SCORE
        # ------------------------------------------

        score = (
            0.55 * offense
            + 0.30 * safety
            + 0.15 * cover
        )

        result.append({

            "pair": [
                identity(a),
                identity(b)
            ],

            "score": round(score, 3),

            "offensive_type_potential": round(
                offense,
                3
            ),

            "shared_opponent_type_weaknesses": shared,

            "weaknesses_covered_fraction": round(
                cover,
                3
            )

        })

    # Rank pairs from best to worst.

    return sorted(
        result,
        key=lambda p: p["score"],
        reverse=True
    )


# ==================================================
# SECTION 9: COMBINE WITH OUR V1 AGENT
# ==================================================

class PokemonAgentV2(PokemonAgent):

    def _action_choice(self, state):

        choice = super()._action_choice(state)

        # Apply numerical pair optimization
        # during team preview.

        if choice.kind == "select_lineup":

            obs = (
                state.raw.get("observation") or {}
            )

            scores = lead_pair_scores(

                obs.get("your_roster") or [],

                obs.get("opponent_roster") or []

            )

            if scores:

                print(

                    f"[V2] Ranked {len(scores)} lead pairs; "
                    f"top type-based pair: {scores[0]}",

                    flush=True

                )

                return replace(

                    choice,

                    prompt={

                        **choice.prompt,

                        "lead_pair_type_scores": scores,

                        "lead_pair_score_note": (
                            "Heuristic type-only guidance "
                            "(55% offensive potential, "
                            "30% avoidance of shared opponent "
                            "type weaknesses, 15% defensive "
                            "complementarity). Check actual "
                            "moves, abilities, speed, items, "
                            "role and reserves before selecting "
                            "four Pokemon and two leads. "
                            "Species typing at preview may be "
                            "uncertain for alternate forms."
                        )

                    }

                )

        return choice


# ==================================================
# SECTION 10: INITIALIZE V2
# ==================================================

def create_agent():

    load_dotenv(".env")

    adapters = dict(STRUCTURED_ADAPTERS)

    adapters["doubles_turn"] = v2_doubles_choice

    print(
        "[V2] Pokemon numerical type agent initialized",
        flush=True
    )

    return PokemonAgentV2(
        provider_from_env(),
        adapters=adapters
    )
