
from collections import defaultdict
from dataclasses import replace

from dotenv import load_dotenv

from examples.llm_agent import STRUCTURED_ADAPTERS
from examples.llm.providers import provider_from_env

from agent.pokemon_v2 import v2_doubles_choice

from agent.pokemon_v3 import (
    PokemonAgentV3,
    enrich_damage,
    DAMAGE_GUIDANCE
)


# ==================================================
# 1. OBJECTIVE FUNCTION WEIGHTS
# ==================================================

WEIGHTS = {
    "opponent_damage": 1.0,
    "opponent_ko": 0.8,
    "friendly_damage": 1.25,
    "friendly_ko": 1.0
}


# ==================================================
# 2. COMBINE DISCRETE DAMAGE DISTRIBUTIONS
# ==================================================

def combine_distributions(pmfs):

    distribution = {0: 1.0}

    for pmf in pmfs:

        updated = defaultdict(float)

        for damage_a, prob_a in distribution.items():

            for damage_b, prob_b in pmf:

                combined_damage = damage_a + damage_b

                combined_probability = prob_a * prob_b

                updated[combined_damage] += (
                    combined_probability
                )

        distribution = dict(updated)

    return distribution


# ==================================================
# 3. EXPECTED DAMAGE AND COMBINED KO PROBABILITY
# ==================================================

def combined_target_metrics(metrics):

    if not metrics:
        return None

    first = metrics[0]

    current_hp = first["estimated_current_hp"]
    max_hp = first["estimated_max_hp"]

    pmfs = [
        m["damage_pmf"]
        for m in metrics
    ]

    distribution = combine_distributions(pmfs)

    expected_damage = sum(

        min(damage, current_hp) * probability

        for damage, probability
        in distribution.items()
    )

    ko_probability = sum(

        probability

        for damage, probability
        in distribution.items()

        if damage >= current_hp
    )

    return {

        "target": first["target_species"],

        "side": first["side"],

        "expected_damage": expected_damage,

        "hp_fraction_removed": (
            expected_damage / max_hp
        ),

        "ko_probability": min(
            1.0, ko_probability
        )
    }


# ==================================================
# 4. EVALUATE A COMPLETE PAIR OF ACTIONS
# ==================================================

def score_action_pair(
    pair_id,
    action_a,
    action_b
):

    grouped = defaultdict(list)

    unmodeled_actions = []

    # Gather damage distributions against
    # each Pokemon affected by the two moves.

    for action in (action_a, action_b):

        estimates = action.get(
            "damage_estimates", []
        )

        if not estimates:

            if action.get("type") != "pass":

                unmodeled_actions.append({

                    "type": action.get("type"),

                    "move": action.get("move"),

                    "species": action.get("species")
                })

        for metric in estimates:

            if "damage_pmf" not in metric:
                continue

            key = (

                metric["side"] == "opponent",

                metric["target_species"]
            )

            grouped[key].append(metric)

    # ----------------------------------------------
    # Evaluate joint damage to every target.
    # ----------------------------------------------

    opponent_damage = 0.0
    opponent_kos = 0.0

    friendly_damage = 0.0
    friendly_kos = 0.0

    targets = []

    for key, metrics in grouped.items():

        result = combined_target_metrics(
            metrics
        )

        if result is None:
            continue

        targets.append(result)

        if key[0]:

            opponent_damage += result[
                "hp_fraction_removed"
            ]

            opponent_kos += result[
                "ko_probability"
            ]

        else:

            friendly_damage += result[
                "hp_fraction_removed"
            ]

            friendly_kos += result[
                "ko_probability"
            ]

    # ----------------------------------------------
    # Combined objective function.
    # ----------------------------------------------

    score = (

        WEIGHTS["opponent_damage"]
        * opponent_damage

        + WEIGHTS["opponent_ko"]
        * opponent_kos

        - WEIGHTS["friendly_damage"]
        * friendly_damage

        - WEIGHTS["friendly_ko"]
        * friendly_kos
    )

    return {

        "action_pair": pair_id,

        "score": round(score, 4),

        "expected_opponent_hp_removed": round(
            opponent_damage, 3
        ),

        "expected_opponent_kos": round(
            opponent_kos, 3
        ),

        "expected_friendly_hp_removed": round(
            friendly_damage, 3
        ),

        "expected_friendly_kos": round(
            friendly_kos, 3
        ),

        "actions": [

            action_a.get("move")
            or action_a.get("species")
            or action_a.get("type"),

            action_b.get("move")
            or action_b.get("species")
            or action_b.get("type")
        ],

        "target_results": [

            {
                "target": t["target"],

                "side": t["side"],

                "expected_damage": round(
                    t["expected_damage"], 1
                ),

                "ko_probability": round(
                    t["ko_probability"], 3
                )
            }

            for t in targets
        ],

        "unmodeled_actions": unmodeled_actions,

        "has_damage_estimates": bool(targets)
    }


# ==================================================
# 5. RANK ALL LEGAL ACTION COMBINATIONS
# ==================================================

def rank_action_pairs(
    legal_pairs,
    actions_a,
    actions_b
):

    results = []

    for pair_id in legal_pairs:

        id_a, id_b = pair_id.split("+")

        if (
            id_a not in actions_a
            or id_b not in actions_b
        ):
            continue

        result = score_action_pair(

            pair_id,

            actions_a[id_a],

            actions_b[id_b]
        )

        results.append(result)

    return sorted(

        results,

        key=lambda r: r["score"],

        reverse=True
    )


# ==================================================
# 6. REMOVE LARGE PROBABILITY DISTRIBUTIONS
# ==================================================

# Python uses the probability distributions.
# The LLM only needs the calculated summaries.
# This keeps API costs and latency lower.

def compact_actions(actions):

    result = {}

    for action_id, action in actions.items():

        item = dict(action)

        if "damage_estimates" in item:

            item["damage_estimates"] = [

                {
                    k: v
                    for k, v in metric.items()
                    if k != "damage_pmf"
                }

                for metric
                in item["damage_estimates"]
            ]

        result[action_id] = item

    return result


# ==================================================
# 7. JOINT STRATEGIC GUIDANCE
# ==================================================

JOINT_GUIDANCE = """
Python has evaluated every legal pair of actions.

The joint score combines:
- Expected opponent HP removed.
- Expected number of opponent knockouts.
- Penalties for friendly fire.

Combined knockout probabilities account for
both attacks hitting the same Pokemon.

Expected damage is capped at remaining HP.
This prevents unnecessary overkill from
artificially increasing an action pair's score.

The highest-scoring pairs are supplied below.

Use these rankings as numerical decision support,
not as mandatory choices.

IMPORTANT:
- Estimates assume the attacks execute against
  their current targets.
- Opponent switches, Protect, speed order,
  interruptions and many abilities are not
  fully modeled.
- Some moves have unmodeled effects.
- Support moves and switches can have major
  strategic value even with a low damage score.
- Unmodeled moves do not necessarily deal
  zero damage.

Prefer the highest-scoring pair when it makes
strategic sense.

Override the ranking if speed, defensive
positioning, status moves, abilities, items
or opponent behavior justify doing so.

Avoid unnecessary double targeting when one
attack can probably secure the knockout.

Consider defensive plays when our Pokemon
are likely to faint before executing attacks.

All original legal action pairs remain available.
Choose the pair that maximizes our probability
of winning the entire battle.
"""


# ==================================================
# 8. V4 BATTLE ADAPTER
# ==================================================

def v4_doubles_choice(action, state, cards):

    original = v2_doubles_choice(
        action,
        state
    )

    prompt = original.prompt

    required_keys = (

        "pokemon_a_actions",

        "pokemon_b_actions",

        "legal_action_pairs"
    )

    if not all(
        key in prompt
        for key in required_keys
    ):

        return original

    observation = (
        state.raw.get("observation") or {}
    )

    # Obtain individual damage distributions.

    actions_a = enrich_damage(

        prompt["pokemon_a_actions"],

        observation,

        0,

        cards,

        include_pmf=True
    )

    actions_b = enrich_damage(

        prompt["pokemon_b_actions"],

        observation,

        1,

        cards,

        include_pmf=True
    )

    # Rank every legal combination.

    rankings = rank_action_pairs(

        prompt["legal_action_pairs"],

        actions_a,

        actions_b
    )

    modeled = [

        r for r in rankings

        if r["has_damage_estimates"]
    ]

    print(

        f"[V4] Turn {observation.get('turn')}: "
        f"evaluated {len(rankings)} legal pairs",

        flush=True
    )

    # If there are no modeled attacks, such as
    # during forced switching, retain the normal
    # LLM decision process.

    if modeled:

        best = modeled[0]

        print(

            f"[V4] Top pair: "
            f"{best['action_pair']} "
            f"{best['actions']} | "
            f"score={best['score']} | "
            f"expected KOs="
            f"{best['expected_opponent_kos']}",

            flush=True
        )

        print(

            f"[V4] Top 3 pairs: "
            f"{[(r['action_pair'], r['score']) for r in modeled[:3]]}",

            flush=True
        )

    # Log whether the LLM follows or overrides
    # the numerical recommendation.

    def build(answer):

        chosen = answer.get("action_pair")

        # Validate using the existing V1 system.

        payload = original.build(answer)

        selected = next(

            (
                r for r in rankings

                if r["action_pair"] == chosen
            ),

            None
        )

        if selected and modeled:

            print(

                f"[V4] Selected pair score: "
                f"{selected['score']} | "
                f"top score: "
                f"{modeled[0]['score']}",

                flush=True
            )

        return payload

    return replace(

        original,

        prompt={

            **prompt,

            "pokemon_a_actions": compact_actions(
                actions_a
            ),

            "pokemon_b_actions": compact_actions(
                actions_b
            ),

            "damage_guidance": DAMAGE_GUIDANCE,

            "joint_action_guidance": JOINT_GUIDANCE,

            "top_joint_action_pairs": modeled[:8]

        },

        build=build
    )


# ==================================================
# 9. INITIALIZE V4
# ==================================================

def create_agent():

    load_dotenv(".env")

    cards = {}

    adapters = dict(STRUCTURED_ADAPTERS)

    def adapter(action, state):

        return v4_doubles_choice(

            action,

            state,

            cards
        )

    adapters["doubles_turn"] = adapter

    print(

        "[V4] Pokemon joint optimization agent initialized",

        flush=True
    )

    return PokemonAgentV3(

        provider_from_env(),

        adapters=adapters,

        cards=cards
    )
