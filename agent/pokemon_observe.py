
import json
import os

from pathlib import Path
from dotenv import load_dotenv

from examples.llm_agent import STRUCTURED_ADAPTERS
from examples.llm.providers import provider_from_env

from agent.pokemon_agent import (
    PokemonAgent,
    strategic_doubles_choice
)


# ==================================================
# V2 DATA COLLECTION AGENT
# ==================================================

class PokemonAgentV2(PokemonAgent):

    def __init__(self, *args, **kwargs):

        super().__init__(*args, **kwargs)

        self.snapshot_counts = {}

    def _action_choice(self, state):

        phase = state.phase

        count = self.snapshot_counts.get(phase, 0)

        # Capture a small sample of each game phase.
        limits = {
            "draft": 2,
            "team_preview": 1,
            "moving": 4
        }

        if count < limits.get(phase, 0):

            self.save_observation(state)

            self.snapshot_counts[phase] = count + 1

        # Continue using our working V1 strategy.
        return super()._action_choice(state)


    def save_observation(self, state):

        folder = (
            Path.home()
            / "Desktop"
            / "pokemon_observations"
        )

        folder.mkdir(parents=True, exist_ok=True)

        path = folder / f"observations_{os.getpid()}.jsonl"

        snapshot = {

            "phase": state.phase,

            "observation": state.raw.get("observation"),

            "legal_actions": [
                {
                    "action_id": action.action_id,
                    "label": action.label,
                    "input": action.input
                }
                for action in state.legal_actions
            ]
        }

        with path.open("a", encoding="utf-8") as file:

            file.write(
                json.dumps(snapshot, default=str) + "\n"
            )

        print(
            f"[V2] Saved {state.phase} observation",
            flush=True
        )


# ==================================================
# INITIALIZE AGENT
# ==================================================

def create_agent():

    load_dotenv(".env")

    adapters = dict(STRUCTURED_ADAPTERS)

    adapters["doubles_turn"] = strategic_doubles_choice

    print(
        "[V2] Pokemon data collection initialized",
        flush=True
    )

    return PokemonAgentV2(
        provider_from_env(),
        adapters=adapters
    )
