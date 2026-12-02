
from dataclasses import replace

from dotenv import load_dotenv

from examples.llm_agent import STRUCTURED_ADAPTERS
from examples.llm.providers import provider_from_env
from examples.llm.base import object_schema, InvalidChoice

from agent.pokemon_v2 import (
    v2_doubles_choice,
    identity,
    living,
    get_slot
)

from agent.pokemon_v3 import (
    PokemonAgentV3,
    enrich_damage,
    DAMAGE_GUIDANCE
)

from agent.pokemon_v4 import (
    score_action_pair,
    combined_target_metrics,
    compact_actions,
    JOINT_GUIDANCE
)

from agent.pokemon_turn import (
    effective_speed,
    acts_before,
    active_history,
    fake_out_expired,
    enemy_scenarios
)


# ==================================================
# 1. V5 OBJECTIVE WEIGHTS
# ==================================================

RISK_WEIGHTS = {
    "incoming_damage": 0.45,
    "incoming_ko": 0.65,
    "interruption": 0.35
}

PROTECT_MOVES = {
    "protect",
    "detect",
    "spikyshield",
    "banefulbunker",
    "silktrap",
    "burningbulwark"
}


# ==================================================
# 2. IDENTIFY INEFFECTIVE FAKE OUT ACTIONS
# ==================================================

def blocked_action(action, pokemon, observation):

    return (
        action.get("move") == "fakeout"
        and living(pokemon)
        and fake_out_expired(pokemon, observation)
    )


# ==================================================
# 3. FIND DEFENDER AFTER A SWITCH
# ==================================================

def get_defender(action, slot, observation):

    current = get_slot(
        observation.get("active_pokemon", []),
        slot
    )

    if action.get("type") != "switch":
        return current

    switches = get_slot(
        observation.get("available_switches", []),
        slot
    ) or []

    replacement = next(
        (
            p for p in switches
            if identity(p) == action.get("species")
        ),
        None
    )

    return replacement if replacement else current


# ==================================================
# 4. PROBABILITY OF AN EARLY OPPONENT KO
# ==================================================

def early_ko_probability(
    actions,
    actors,
    enemy,
    enemy_priority,
    observation,
    cards
):

    metrics = []

    for action, actor in zip(actions, actors):

        if not living(actor):
            continue

        if action.get("type") != "move":
            continue

        if not acts_before(
            actor,
            action.get("priority") or 0,
            True,
            enemy,
            enemy_priority,
            False,
            observation,
            cards
        ):
            continue

        for metric in action.get("damage_estimates", []):

            if (
                metric["side"] == "opponent"
                and metric["target_species"] == identity(enemy)
                and "damage_pmf" in metric
            ):
                metrics.append(metric)

    combined = combined_target_metrics(metrics)

    if combined is None:
        return 0.0

    return combined["ko_probability"]


# ==================================================
# 5. PRELIMINARY PROTECT VALUE
# ==================================================

def protection_factor(action, actor, observation):

    if action.get("move") not in PROTECT_MOVES:
        return 1.0

    history = active_history(actor, observation)

    # Do not assume consecutive Protect attempts
    # will succeed.

    if history and history.get("last_move") in PROTECT_MOVES:
        return 1.0

    # Heuristic discount, not a literal
    # probability that Protect succeeds.

    return 0.25


# ==================================================
# 6. EVALUATE INCOMING DAMAGE RISK
# ==================================================

def evaluate_risk(
    actions,
    actors,
    defenders,
    enemies,
    scenarios_by_enemy,
    observation,
    cards
):

    incoming_damage = 0.0
    incoming_kos = 0.0

    interruption_risk = [0.0, 0.0]

    worst_threats = []

    for enemy, scenarios in zip(
        enemies, scenarios_by_enemy
    ):

        if not scenarios:
            continue

        worst_score = -1.0
        worst = None

        enemy_interruptions = [0.0, 0.0]

        for scenario in scenarios:

            priority = scenario["priority"]

            early_ko = early_ko_probability(
                actions,
                actors,
                enemy,
                priority,
                observation,
                cards
            )

            # An opponent eliminated before attacking
            # cannot inflict its modeled damage.

            survival = 1.0 - early_ko

            damage = 0.0
            kos = 0.0

            for target in scenario["targets"]:

                slot = target["slot"]

                protection = protection_factor(
                    actions[slot],
                    actors[slot],
                    observation
                )

                risk_multiplier = survival * protection

                damage += (
                    risk_multiplier
                    * target["damage_fraction"]
                )

                ko_risk = (
                    risk_multiplier
                    * target["ko_probability"]
                )

                kos += ko_risk

                actor = actors[slot]

                if (
                    living(actor)
                    and actions[slot].get("type") == "move"
                    and acts_before(
                        enemy,
                        priority,
                        False,
                        actor,
                        actions[slot].get("priority") or 0,
                        True,
                        observation,
                        cards
                    )
                ):

                    enemy_interruptions[slot] = max(
                        enemy_interruptions[slot],
                        ko_risk
                    )

            risk_score = (
                RISK_WEIGHTS["incoming_damage"] * damage
                + RISK_WEIGHTS["incoming_ko"] * kos
            )

            if risk_score > worst_score:

                worst_score = risk_score

                worst = {
                    "enemy": identity(enemy),
                    "move": scenario["move"],
                    "damage": damage,
                    "kos": kos,
                    "early_ko_probability": early_ko
                }

        if worst:

            incoming_damage += worst["damage"]
            incoming_kos += worst["kos"]

            worst_threats.append(worst)

        for slot in range(2):

            interruption_risk[slot] = min(
                1.0,
                interruption_risk[slot]
                + enemy_interruptions[slot]
            )

    # Penalize valuable attacks if their user
    # may faint before executing them.

    interruption_penalty = 0.0

    for slot, action in enumerate(actions):

        value = sum(
            metric["expected_hp_fraction_removed"]
            + 0.8 * metric["approx_ko_probability"]

            for metric in action.get("damage_estimates", [])

            if metric["side"] == "opponent"
        )

        interruption_penalty += (
            interruption_risk[slot] * value
        )

    return {
        "incoming_damage": incoming_damage,
        "incoming_kos": incoming_kos,
        "interruption_penalty": interruption_penalty,
        "worst_threats": worst_threats
    }


# ==================================================
# 7. V5 ACTION PAIR OPTIMIZATION
# ==================================================

def rank_v5_pairs(
    legal_pairs,
    actions_a,
    actions_b,
    observation,
    cards
):

    actors = [
        get_slot(
            observation.get("active_pokemon", []),
            slot
        )
        for slot in range(2)
    ]

    enemies = [
        p for p in observation.get(
            "opponent_active_pokemon", []
        )
        if living(p)
    ]

    rankings = []

    scenario_cache = {}

    for pair_id in legal_pairs:

        id_a, id_b = pair_id.split("+")

        a = actions_a[id_a]
        b = actions_b[id_b]

        actions = [a, b]

        # Skip known expired Fake Out choices.

        if any(
            blocked_action(action, actor, observation)
            for action, actor in zip(actions, actors)
        ):
            continue

        # Calculate our existing V4 objective.

        result = score_action_pair(
            pair_id,
            a,
            b
        )

        # Account for defensive switching.

        defenders = [
            get_defender(action, slot, observation)
            for slot, action in enumerate(actions)
        ]

        key = tuple(
            identity(p) for p in defenders
        )

        # Cache enemy scenarios to avoid calculating
        # the same damage distributions repeatedly.

        if key not in scenario_cache:

            scenario_cache[key] = [
                enemy_scenarios(
                    enemy,
                    defenders,
                    observation,
                    cards
                )
                for enemy in enemies
            ]

        scenarios = scenario_cache[key]

        risk = evaluate_risk(
            actions,
            actors,
            defenders,
            enemies,
            scenarios,
            observation,
            cards
        )

        v4_score = result["score"]

        v5_score = (

            v4_score

            - RISK_WEIGHTS["incoming_damage"]
            * risk["incoming_damage"]

            - RISK_WEIGHTS["incoming_ko"]
            * risk["incoming_kos"]

            - RISK_WEIGHTS["interruption"]
            * risk["interruption_penalty"]
        )

        result.update({

            "v4_score": v4_score,

            "score": round(v5_score, 4),

            "incoming_damage_risk": round(
                risk["incoming_damage"], 3
            ),

            "incoming_ko_risk": round(
                risk["incoming_kos"], 3
            ),

            "interruption_penalty": round(
                risk["interruption_penalty"], 3
            ),

            "worst_enemy_threats": risk["worst_threats"]
        })

        rankings.append(result)

    return sorted(
        rankings,
        key=lambda r: r["score"],
        reverse=True
    )


# ==================================================
# 8. V5 LLM GUIDANCE
# ==================================================

V5_GUIDANCE = """
Use the V5 action pair rankings as your main
numerical decision support.

The V5 score combines:
- Outgoing damage.
- Opponent knockout probabilities.
- Friendly fire penalties.
- Incoming damage risk.
- Incoming knockout risk.
- Risk of fainting before executing a move.

The enemy risk estimates use the most threatening
modeled attack scenario for each opponent.

These are conservative risk estimates, not
predictions that the opponent will definitely
choose those moves.

Priority and estimated Speed determine which
Pokemon is expected to attack first.

Eliminating an opponent before it attacks reduces
its modeled incoming damage.

Consider Protect, switching, Tailwind, Trick Room,
and other support moves when strategically useful.

Do not repeatedly use Fake Out after its eligible
turn. Known expired Fake Out combinations have
been removed when alternatives exist.

Do not treat unmodeled moves or effects as having
zero strategic value.

The calculations remain approximate. They do not
fully simulate redirection, flinching, recoil,
items, abilities, speed ties, or changes to the
field during a turn.

Prefer strong numerical rankings, but override
them when important strategic factors are missing
from the model.

Select exactly one listed legal action pair.
"""


# ==================================================
# 9. V5 BATTLE ADAPTER
# ==================================================

def v5_doubles_choice(action, state, cards):

    original = v2_doubles_choice(action, state)

    prompt = original.prompt

    required = (
        "pokemon_a_actions",
        "pokemon_b_actions",
        "legal_action_pairs"
    )

    if not all(k in prompt for k in required):
        return original

    observation = (
        state.raw.get("observation") or {}
    )

    # Let our existing agent handle forced switches.

    if any(observation.get("force_switch") or []):
        return original

    a = enrich_damage(
        prompt["pokemon_a_actions"],
        observation,
        0,
        cards,
        include_pmf=True
    )

    b = enrich_damage(
        prompt["pokemon_b_actions"],
        observation,
        1,
        cards,
        include_pmf=True
    )

    rankings = rank_v5_pairs(
        prompt["legal_action_pairs"],
        a,
        b,
        observation,
        cards
    )

    if not rankings:
        return original

    allowed_pairs = [
        r["action_pair"] for r in rankings
    ]

    best = rankings[0]

    speeds = []

    for own, key in [
        (True, "active_pokemon"),
        (False, "opponent_active_pokemon")
    ]:

        for pokemon in observation.get(key, []):

            if living(pokemon):

                speeds.append({
                    "species": identity(pokemon),
                    "side": "own" if own else "opponent",
                    "estimated_speed": effective_speed(
                        pokemon,
                        observation,
                        cards,
                        own
                    )
                })

    removed = (
        len(prompt["legal_action_pairs"])
        - len(allowed_pairs)
    )

    print(
        f"[V5] Turn {observation.get('turn')}: "
        f"evaluated {len(rankings)} action pairs | "
        f"expired Fake Out pairs removed={removed}",
        flush=True
    )

    print(
        f"[V5] Speed estimates: {speeds}",
        flush=True
    )

    print(
        f"[V5] Top pair: {best['action_pair']} "
        f"{best['actions']} | "
        f"V4 score={best['v4_score']} | "
        f"V5 score={best['score']} | "
        f"incoming KO risk={best['incoming_ko_risk']}",
        flush=True
    )

    ranking_lookup = {
        r["action_pair"]: r
        for r in rankings
    }

    def build(answer):

        selected_id = answer.get("action_pair")

        if selected_id not in ranking_lookup:

            raise InvalidChoice(
                "Select an available V5 action pair."
            )

        payload = original.build(answer)

        selected = ranking_lookup[selected_id]

        print(
            f"[V5] Selected score={selected['score']} | "
            f"top score={best['score']}",
            flush=True
        )

        return payload

    def fallback():

        return original.build({
            "action_pair": best["action_pair"]
        })

    return replace(

        original,

        prompt={

            **prompt,

            "pokemon_a_actions": compact_actions(a),

            "pokemon_b_actions": compact_actions(b),

            "legal_action_pairs": allowed_pairs,

            "damage_guidance": DAMAGE_GUIDANCE,

            "joint_guidance": JOINT_GUIDANCE,

            "v5_guidance": V5_GUIDANCE,

            "estimated_speeds": speeds,

            "top_v5_action_pairs": rankings[:8]
        },

        schema=object_schema({

            "action_pair": {
                "type": "string",
                "enum": allowed_pairs
            }
        }),

        build=build,

        fallback=fallback
    )


# ==================================================
# 10. INITIALIZE V5
# ==================================================

def create_agent():

    load_dotenv(".env")

    cards = {}

    adapters = dict(STRUCTURED_ADAPTERS)

    def adapter(action, state):

        return v5_doubles_choice(
            action,
            state,
            cards
        )

    adapters["doubles_turn"] = adapter

    print(
        "[V5] Pokemon risk-aware agent initialized",
        flush=True
    )

    return PokemonAgentV3(
        provider_from_env(),
        adapters=adapters,
        cards=cards
    )
