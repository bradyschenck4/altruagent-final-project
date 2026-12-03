# V15.1 (requires existing V15 installation)

Extract into the root of your altruagent-final-project repository. No original files are overwritten. Keep V15 as your known baseline. V15.1 uses the same V15 draft, preview, simulator, support and damage modules; only the battle ranking objective changes. Forced replacements are unchanged. If the new adapter errors, it uses the V15 adapter (which retains its own V8 fallback).

- Risk: downside weight = clamp(0.20 + 0.05 * (living count advantage + 0.6 * known mean HP advantage), 0.05, 0.35). Opponent unrevealed roster slots are presumed alive; count uses public fainted observations, not the drafted six. This is a heuristic, not a fitted probability.
- Double Protect penalty: 0.28 + 0.10 * negative advantage, discounted when opposing Tailwind or residual status offers a reason to stall.
- Lone remaining Pokémon Protect penalty: 0.85 (0.18 with a plausible stall reason). Repeated Protect adds 0.12 + 0.06 * negative advantage. These are soft penalties, not forbidden actions.
- No changes to card memory; missing public draft data cannot be recovered reliably. No opponent prediction or switch model changes. Stalling logic does not fully model residual damage, healing, or Trick Room.

Run `python -m agent.pokemon_test_v15_1` and `python -m agent --check-tournament --agent agent.pokemon_v15_1` before live play. The policy-only tests were run independently; full project replay and live tests require your local repository.

Testing commands (stop the prior worker with Control+C first):

`V15_1_SEAT=0 V15_1_OPPONENT=v15 python -m agent --match --agent agent.pokemon_compare_v15_1`

`V15_1_SEAT=1 V15_1_OPPONENT=v15 python -m agent --match --agent agent.pokemon_compare_v15_1`

Use `V15_1_OPPONENT=ace` for external comparison. This comparison module is for Testing only. For actual tournament games use the chosen agent directly, never a comparison module.
