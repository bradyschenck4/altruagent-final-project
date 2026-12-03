
from dotenv import load_dotenv

from examples.llm_agent import STRUCTURED_ADAPTERS
from examples.llm.providers import provider_from_env

from agent.pokemon_selection_v9 import PokemonAgentV7
from agent.pokemon_battle_v9 import v9_doubles_choice


def create_agent():

    load_dotenv(".env")

    cards = {}

    adapters = dict(STRUCTURED_ADAPTERS)

    def adapter(action, state):

        return v9_doubles_choice(
            action,
            state,
            cards
        )

    adapters["doubles_turn"] = adapter

    print(
        "[V9] Pokemon integrated optimization agent initialized",
        flush=True
    )

    return PokemonAgentV7(
        provider_from_env(),
        adapters=adapters,
        cards=cards
    )
