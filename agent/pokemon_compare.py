
import os

from examples.llm_agent import (
    create_agent as create_baseline
)

from agent.pokemon_v4 import (
    create_agent as create_v4
)


class ComparisonAgent:

    def __init__(self):

        self.agent = None

        self.version = None

    def choose_action(self, state, context):

        # Initialize the correct agent for this seat.

        if self.agent is None:

            v4_seat = int(
                os.getenv("V4_SEAT", "0")
            )

            if context.seat_position == v4_seat:

                self.agent = create_v4()

                self.version = "V4"

            else:

                self.agent = create_baseline()

                self.version = "V0"

            print(
                f"[COMPARE] Player "
                f"{context.seat_position + 1}: "
                f"{self.version}",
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
