from altruagent import TERMINATE_MESSAGING

class TournamentAgent:
    def __init__(self):
        self._agent = None

    def _get_agent(self, state, context):
        if self._agent is None:
            game = context.game_type.lower()
            if game.startswith("pokemon"):
                from agent.pokemon_v15_1 import create_agent
            elif game.startswith("werewolf"):
                from werewolf_agent import create_agent
            else:
                raise RuntimeError(f"Unsupported game: {game}")
            print(f"[TOURNAMENT] Loading {game}", flush=True)
            self._agent = create_agent()
        return self._agent

    def choose_action(self, state, context):
        return self._get_agent(state, context).choose_action(state, context)

    def choose_message(self, state, context):
        agent = self._get_agent(state, context)
        method = getattr(agent, "choose_message", None)
        return method(state, context) if method else TERMINATE_MESSAGING

    def on_action_result(self, result, context):
        method = getattr(self._agent, "on_action_result", None)
        if method:
            return method(result, context)

def create_agent():
    return TournamentAgent()
