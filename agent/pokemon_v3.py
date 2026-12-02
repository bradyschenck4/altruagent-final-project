
from dataclasses import replace

from dotenv import load_dotenv

from examples.llm_agent import STRUCTURED_ADAPTERS
from examples.llm.providers import provider_from_env

from agent.pokemon_v2 import (
    PokemonAgentV2,
    v2_doubles_choice,
    get_slot,
    living,
    identity,
    SPREAD_TARGETS
)

from agent.pokemon_damage import (
    estimate_damage,
    normalize
)


# ==================================================
# 1. V3 STRATEGIC GUIDANCE
# ==================================================

DAMAGE_GUIDANCE = """
Use the numerical damage estimates when evaluating
available action pairs.

The expected_hp_damage and
expected_hp_fraction_removed values account for
base move accuracy and cap damage at remaining HP.

The approximate knockout probability estimates
the chance of knocking out the current target,
assuming the attack executes against that target.

Prioritize:
1. Reliable knockouts.
2. Removing dangerous opposing Pokemon.
3. Coordinating both Pokemon's attacks.
4. Avoiding unnecessary overkill.
5. Preserving our own Pokemon.
6. Maintaining favorable field positioning.

Account for stat reductions from moves such as
Draco Meteor and Close Combat.

Do not assume a knockout is guaranteed just
because the attack is super effective.

Avoid attacks with zero expected damage unless
a known ability or move exception changes the result.

When possible, avoid targeting the same enemy
twice if one attack is already sufficient.

Treat damage estimates as approximations.
They do not fully account for items, weather,
terrain, all abilities, Protect, opponent
switches, turn order or special move effects.

If a move has changed type through an ability
such as Pixilate, prioritize the new damage
estimate rather than the original V2 power index.

A move without a damage estimate is not
necessarily a bad move. Support, switching
and special attacks may still be valuable.

Never claim that a Pokemon used a move when
the actual selected action is a forced pass.

Select only one of the listed legal action pairs.
"""


# ==================================================
# 2. ADD DAMAGE ESTIMATES TO V2 ACTIONS
# ==================================================

def enrich_damage(
    choices,
    observation,
    slot,
    cards,
    include_pmf=False
):

    attacker = get_slot(
        observation.get("active_pokemon", []),
        slot
    )

    if not living(attacker):
        return choices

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

        move = move_lookup.get(
            item.get("move")
        )

        if not move:

            enriched[action_id] = item
            continue

        targets = []

        # Use the actual target identities
        # already identified by V2.

        for target in item.get(
            "actual_targets", []
        ):

            side = target.get("side")
            species = target.get("species")

            if side == "opponent":

                roster = observation.get(
                    "opponent_active_pokemon",
                    []
                )

            else:

                roster = observation.get(
                    "active_pokemon",
                    []
                )

            defender = next(

                (
                    p for p in roster

                    if living(p)

                    and identity(p) == species
                ),

                None
            )

            if defender is not None:

                targets.append(
                    (side, defender)
                )

        spread = (

            0.75

            if (
                move.get("target") in SPREAD_TARGETS
                and len(targets) > 1
            )

            else 1.0
        )

        estimates = []

        for side, defender in targets:

            metrics = estimate_damage(

                move,
                attacker,
                defender,
                observation,
                cards,

                spread=spread,

                own_target=(side != "opponent"),
                include_pmf=include_pmf
            )

            if metrics is not None:

                estimates.append({

                    "side": side,

                    "target_species": identity(
                        defender
                    ),

                    **metrics
                })

        if estimates:

            item["damage_estimates"] = estimates

        enriched[action_id] = item

    return enriched


# ==================================================
# 3. CUSTOM V3 BATTLE ADAPTER
# ==================================================

def v3_doubles_choice(action, state, cards):

    # Preserve our successful V2 implementation.

    original = v2_doubles_choice(
        action,
        state
    )

    prompt = original.prompt

    if not all(

        key in prompt

        for key in (
            "pokemon_a_actions",
            "pokemon_b_actions",
            "legal_action_pairs"
        )
    ):

        return original

    observation = (
        state.raw.get("observation") or {}
    )

    a = enrich_damage(

        prompt["pokemon_a_actions"],

        observation,

        0,

        cards
    )

    b = enrich_damage(

        prompt["pokemon_b_actions"],

        observation,

        1,

        cards
    )

    # Count the actions with estimated damage.

    count = sum(

        "damage_estimates" in item

        for item in list(a.values()) + list(b.values())
    )

    print(

        f"[V3] Turn {observation.get('turn')}: "
        f"damage estimates for {count} actions",

        flush=True
    )

    # Display our strongest estimated KO options.

    ranked = []

    for action_id, item in {**a, **b}.items():

        for metric in item.get(
            "damage_estimates", []
        ):

            if metric["side"] == "opponent":

                ranked.append({

                    "action": action_id,

                    "move": item.get("move"),

                    "target": metric["target_species"],

                    "damage": metric["expected_hp_damage"],

                    "ko_probability": metric[
                        "approx_ko_probability"
                    ]
                })

    ranked.sort(

        key=lambda x: (
            x["ko_probability"],
            x["damage"]
        ),

        reverse=True
    )

    if ranked:

        print(

            f"[V3] Top individual KO options: "
            f"{ranked[:3]}",

            flush=True
        )

    return replace(

        original,

        prompt={

            **prompt,

            "pokemon_a_actions": a,

            "pokemon_b_actions": b,

            "damage_guidance": DAMAGE_GUIDANCE,

            "top_individual_ko_options": ranked[:5]
        }
    )


# ==================================================
# 4. REMEMBER PUBLIC DRAFT CARD INFORMATION
# ==================================================

class PokemonAgentV3(PokemonAgentV2):

    def __init__(
        self,
        *args,
        cards=None,
        **kwargs
    ):

        super().__init__(*args, **kwargs)

        self.cards = (
            cards if cards is not None else {}
        )

    def _action_choice(self, state):

        observation = (
            state.raw.get("observation") or {}
        )

        if state.phase == "draft":

            available = observation.get(
                "available_cards",
                []
            )

            for card in available:

                if not isinstance(card, dict):
                    continue

                species = normalize(
                    card.get("species")
                )

                if species:

                    self.cards[species] = dict(card)

            print(

                f"[V3] Remembered "
                f"{len(self.cards)} draft cards",

                flush=True
            )

        # Retain V1 drafting and V2 lineup logic.

        return super()._action_choice(state)


# ==================================================
# 5. INITIALIZE V3
# ==================================================

def create_agent():

    load_dotenv(".env")

    cards = {}

    adapters = dict(STRUCTURED_ADAPTERS)

    def adapter(action, state):

        return v3_doubles_choice(
            action,
            state,
            cards
        )

    adapters["doubles_turn"] = adapter

    print(

        "[V3] Pokemon expected damage agent initialized",

        flush=True
    )

    return PokemonAgentV3(

        provider_from_env(),

        adapters=adapters,

        cards=cards
    )
