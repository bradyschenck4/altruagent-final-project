
from dotenv import load_dotenv

from examples.llm_agent import STRUCTURED_ADAPTERS
from examples.llm.providers import provider_from_env

from agent.pokemon_selection_v10 import PokemonAgentV7
from agent.pokemon_battle_v10 import v10_doubles_choice


def create_agent():

    load_dotenv(".env")

    cards = {}

    adapters = dict(STRUCTURED_ADAPTERS)

    def adapter(action, state):

        return v10_doubles_choice(
            action,
            state,
            cards
        )

    adapters["doubles_turn"] = adapter

    print(
        "[V10] Pokemon hybrid optimization agent initialized",
        flush=True
    )

    return PokemonAgentV7(
        provider_from_env(),
        adapters=adapters,
        cards=cards
    )
