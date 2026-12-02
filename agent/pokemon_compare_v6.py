
import os

from agent.pokemon_v4 import (
    create_agent as create_v4
)

from agent.pokemon_v6 import (
    create_agent as create_v6
)


class ComparisonAgent:

    def __init__(self):
        self.agent = None

    def choose_action(self, state, context):

        if self.agent is None:

            v6_seat = int(
                os.getenv("V6_SEAT", "0")
            )

            if context.seat_position == v6_seat:

                self.agent = create_v6()
                version = "V6"

            else:

                self.agent = create_v4()
                version = "V4"

            print(
                f"[COMPARE] Player "
                f"{context.seat_position + 1}: "
                f"{version}",
                flush=True
            )

        return self.agent.choose_action(
            state,
            context
        )

    def on_action_result(self, result, context):

        callback = getattr(
            self.agent,
            "on_action_result",
            None
        )

        if callback is not None:
            callback(result, context)


def create_agent():

    return ComparisonAgent()
