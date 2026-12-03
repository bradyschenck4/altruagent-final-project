
from dataclasses import replace
from time import perf_counter

from dotenv import load_dotenv

from examples.llm_agent import STRUCTURED_ADAPTERS
from examples.llm.providers import provider_from_env

from agent.pokemon_v3 import PokemonAgentV3
from agent.pokemon_v4 import v4_doubles_choice

from agent.pokemon_lineup_v9 import rank_lineups


# ==================================================
# 1. LINEUP STRATEGY
# ==================================================

LINEUP_GUIDANCE = """
The numerical lineup rankings evaluate all
possible combinations of four Pokemon and
two starting leads.

They consider:
- Actual known attacking moves.
- Estimated damage and knockout probabilities.
- Approximate Speed and priority advantage.
- Offensive and defensive lead matchups.
- Downside risk against difficult opposing leads.
- Full roster coverage.
- Reserve Pokemon as alternative matchups.

Prioritize the V9 lineup rankings over the
older V2 type-only rankings.

A negative worst matchup advantage means the
opponent may have a strong counter to our leads.

Prefer a balanced lineup that performs well
against multiple possible opposing combinations.

The model does not fully account for support
moves, weather, terrain, redirection, field
abilities, spread attack interactions or
long-term strategies.

Unknown movesets may be approximated using
hypothetical STAB attacks. Do not treat those
as confirmed moves.

Consider these limitations when selecting
your final lineup.

Return exactly four legal Pokemon in bring
and exactly two of those Pokemon in leads.
"""


# ==================================================
# 2. CUSTOM V6 AGENT
# ==================================================

class PokemonAgentV6(PokemonAgentV3):

    def _action_choice(self, state):

        choice = super()._action_choice(state)

        if choice.kind != "select_lineup":
            return choice

        observation = (
            state.raw.get("observation") or {}
        )

        started = perf_counter()
        rankings = rank_lineups(
            observation,
            choice.prompt,
            self.cards
        )

        print(
            f"[V9 LINEUP] Computation: "
            f"{perf_counter() - started:.3f} seconds",
            flush=True
        )

        if not rankings:

            print(
                "[V9 LINEUP] Incomplete lineup data; "
                "using previous lineup strategy",
                flush=True
            )

            return choice

        best = rankings[0]

        print(
            f"[V9 LINEUP] Evaluated {len(rankings)} "
            "lineup configurations",
            flush=True
        )

        print(
            f"[V9 LINEUP] Top lineup: {best}",
            flush=True
        )

        print(
            f"[V9 LINEUP] Top 3 lineups: {rankings[:3]}",
            flush=True
        )

        def build(answer):

            # Preserve the existing legality checks.

            payload = choice.build(answer)

            selected = next(

                (
                    r for r in rankings

                    if set(r["bring"]) == set(
                        answer.get("bring", [])
                    )

                    and set(r["leads"]) == set(
                        answer.get("leads", [])
                    )
                ),

                None
            )

            if selected:

                print(
                    f"[V9 LINEUP] Selected lineup score="
                    f"{selected['score']} | "
                    f"top score={best['score']}",
                    flush=True
                )

            return payload

        return replace(

            choice,

            prompt={

                **choice.prompt,

                "v6_lineup_guidance": LINEUP_GUIDANCE,

                "top_lineup_configurations": rankings[:10]
            },

            build=build
        )


# ==================================================
# 3. INITIALIZE V6
# ==================================================

def create_agent():

    load_dotenv(".env")

    cards = {}

    adapters = dict(STRUCTURED_ADAPTERS)

    def adapter(action, state):

        # Deliberately retain V4's battle model.

        return v4_doubles_choice(
            action,
            state,
            cards
        )

    adapters["doubles_turn"] = adapter

    print(
        "[V9 LINEUP] Pokemon lineup optimization "
        "agent initialized",
        flush=True
    )

    return PokemonAgentV6(
        provider_from_env(),
        adapters=adapters,
        cards=cards
    )
