
from dataclasses import replace
from time import perf_counter

from dotenv import load_dotenv

from examples.llm_agent import STRUCTURED_ADAPTERS
from examples.llm.providers import provider_from_env

from agent.pokemon_preview_v10 import PokemonAgentV6
from agent.pokemon_v4 import v4_doubles_choice

from agent.pokemon_damage import normalize

from agent.pokemon_draft_v10 import (
    rank_draft_candidates
)


# ==================================================
# 1. V7 DRAFT GUIDANCE
# ==================================================

DRAFT_GUIDANCE = """
Use the V10 numerical draft rankings as your
primary quantitative decision support.

The candidate scores incorporate:

25% individual offensive strength
15% defensive strength
20% marginal offensive team coverage
20% countering opposing Pokemon
15% utility and team synergy
5% speed and priority

Prefer high-scoring candidates while considering
the strategic needs of our existing team.

Early in the draft, prioritize strong individual
Pokemon that can fit multiple team compositions.

Later in the draft, prioritize complementary
coverage and countering the opponent's selections.

Avoid redundant weaknesses and excessive reliance
on either physical or special attackers.

Consider support moves, held items, abilities,
speed control, and complementary battle roles.

The numerical scores are approximate heuristics,
not estimated probabilities of winning.

You may override the rankings when important
strategic factors are not captured.

When rankings include hypothetical moves or
unknown opponent information, treat the estimates
as uncertain.

Select an exact legal action_id from the server's
current draft choices. Species names alone are
not necessarily valid action IDs.
"""


# ==================================================
# 2. MATCH LEGAL ACTIONS TO DRAFT CARDS
# ==================================================

def action_species_map(state, observation):

    card_lookup = {}

    for card in observation.get(
        "available_cards", []
    ):

        if not isinstance(card, dict):
            continue

        species = normalize(
            card.get("species")
        )

        if not species:
            continue

        for key in ("id", "card_id"):

            value = card.get(key)

            if value is not None:

                card_lookup[str(value)] = species

    mapping = {}

    for action in state.legal_actions:

        payload = action.input.get(
            "action", {}
        )

        if not isinstance(payload, dict):
            continue

        card_id = payload.get("card_id")

        species = card_lookup.get(
            str(card_id)
        )

        if species is None:

            species = normalize(
                payload.get("species")
            )

        if species:

            mapping[action.action_id] = species

    return mapping


# ==================================================
# 3. V7 AGENT CLASS
# ==================================================

class PokemonAgentV7(PokemonAgentV6):

    def _action_choice(self, state):

        # Inherit V3 card memory, V6 lineup
        # optimization and V4 battle decisions.

        choice = super()._action_choice(state)

        if state.phase != "draft":
            return choice

        if choice.kind != "choose_action":
            return choice

        observation = dict(
            state.raw.get("observation") or {}
        )

        rosters = observation.get("rosters") or {}
        current_seat = observation.get("current_seat")

        observation["your_roster"] = rosters.get(
            current_seat, []
        )

        observation["opponent_roster"] = [
            pokemon
            for seat, roster in rosters.items()
            if seat != current_seat
            for pokemon in roster
        ]

        start = perf_counter()

        try:

            rankings = rank_draft_candidates(

                observation,

                choice.prompt,

                self.cards
            )

        except (TypeError, ValueError, KeyError, AttributeError) as exc:

            print(
                f"[V10 DRAFT] Draft scoring unavailable: {exc}; "
                "using existing draft strategy",
                flush=True
            )

            return choice

        if not rankings:

            print(
                "[V10 DRAFT] No candidate rankings available",
                flush=True
            )

            return choice

        mapping = action_species_map(
            state, observation
        )
        if mapping and len(mapping) == len(state.legal_actions):

            legal_species = set(mapping.values())

            rankings = [
             row for row in rankings
                if row["species"] in legal_species
            ]

            if not rankings:
                return choice

        for row in rankings:

            matching_ids = [

                action_id

                for action_id, species in mapping.items()

                if species == row["species"]
            ]

            if matching_ids:

                row["legal_action_ids"] = matching_ids

        best = rankings[0]

        elapsed = perf_counter() - start

        print(

            f"[V10 DRAFT] Ranked {len(rankings)} draft candidates "
            f"in {elapsed:.3f} seconds",

            flush=True
        )

        print(

            f"[V10 DRAFT] Existing roster: "
            f"{len(observation.get('your_roster') or [])} | "
            f"Opponent roster: "
            f"{len(observation.get('opponent_roster') or [])}",

            flush=True
        )

        print(

            f"[V10 DRAFT] Top draft candidate: {best}",

            flush=True
        )

        print(

            f"[V10 DRAFT] Top 5 draft rankings: "
            f"{[(r['species'], r['score']) for r in rankings[:5]]}",

            flush=True
        )

        if not mapping:

            print(
                "[V10 DRAFT] Action-to-species mapping unavailable; "
                "retaining original legal actions",
                flush=True
            )

        def build(answer):

            # Keep the professor's legality validation.

            payload = choice.build(answer)

            action_id = answer.get("action_id")

            species = mapping.get(action_id)

            selected = next(

                (
                    row for row in rankings
                    if row["species"] == species
                ),

                None
            )

            if selected:

                print(

                    f"[V10 DRAFT] Selected {species}: "
                    f"score={selected['score']} | "
                    f"top score={best['score']}",

                    flush=True
                )

            else:

                print(

                    f"[V10 DRAFT] Selected legal action: "
                    f"{action_id}",

                    flush=True
                )

            return payload

        return replace(

            choice,

            prompt={

                **choice.prompt,

                "v7_draft_guidance": DRAFT_GUIDANCE,

                "numerical_draft_rankings": rankings[:8]
            },

            build=build
        )


# ==================================================
# 4. INITIALIZE V7
# ==================================================

def create_agent():

    load_dotenv(".env")

    cards = {}

    adapters = dict(STRUCTURED_ADAPTERS)

    def adapter(action, state):

        # Retain our established V4 battle model.

        return v4_doubles_choice(
            action,
            state,
            cards
        )

    adapters["doubles_turn"] = adapter

    print(

        "[V10 DRAFT] Pokemon quantitative draft agent initialized",

        flush=True
    )

    return PokemonAgentV7(

        provider_from_env(),

        adapters=adapters,

        cards=cards
    )
