
import os

from agent.pokemon_v8 import create_agent as create_v8
from agent.pokemon_v10 import create_agent as create_v10


class ComparisonAgent:

    def __init__(self):
        self.agent = None

    def choose_action(self, state, context):

        if self.agent is None:

            v10_seat = int(os.getenv("V10_SEAT", "0"))

            if context.seat_position == v10_seat:
                self.agent = create_v10()
                version = "V10"

            else:
                self.agent = create_v8()
                version = "V8"

            print(
                f"[COMPARE] Player "
                f"{context.seat_position + 1}: {version}",
                flush=True
            )

        return self.agent.choose_action(state, context)

    def on_action_result(self, result, context):

        callback = getattr(
            self.agent, "on_action_result", None
        )

        if callback is not None:
            callback(result, context)


def create_agent():
    return ComparisonAgent()
