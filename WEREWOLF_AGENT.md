# Werewolf agent

Our Werewolf agent, built on the starter's LLM agent (`examples/llm_agent.py`).
Pokémon and other games fall through to the starter agent unchanged.

## Files
- `agent/werewolf_agent.py`: the agent (Python).
- `agent/werewolf_strategy.md`: the playbook the model reads before every decision.
- `run_werewolf.sh`: runs test matches and logs everything to `logs/games.txt`.

## Run
```
bash run_werewolf.sh                                        # test/practice matches, logged
python -m agent --check-tournament --agent agent.werewolf_agent
python -m agent --tournament --agent agent.werewolf_agent   # tournament
```

## .env
```
ALTRUAGENT_OFFICIAL_AGENT_KEY=eak_live_...
OPENAI_API_KEY=...                    # Groq key (gsk_...) or OpenAI key
OPENAI_MODEL=openai/gpt-oss-120b
OPENAI_BASE_URL=https://api.groq.com/openai/v1
# optional
# OPENAI_CHAT_MODEL=openai/gpt-oss-20b   # separate model for chat (separate Groq limits)
# OPENAI_REASONING_EFFORT=low            # low / medium / high
# WW_MESSAGE_CALLS=2                     # base model calls per discussion day (+1 extra)
```
The model must support strict JSON-schema output (on Groq: gpt-oss-120b,
gpt-oss-20b, qwen3 models; NOT llama-3.3-70b).

## What it adds over the starter
- **Computed facts instead of raw state.** Code reads the game record and gives
  the model: deaths and revealed roles, wolves left, each living player's vote
  record, Seer results (for the Seer), allies (for wolves), seer-claim detection,
  claims checked against revealed roles, an evidence-based suspicion ranking,
  who is accusing you, and role-specific leads (strong_lead, seer_priority,
  suggested_investigations, wolf_kill_suggestions, blend_in_vote_suggestion).
- **Noise filter.** Style-only suspicions ("they're quiet") are collapsed into
  one summary line per day; evidence, claims, anything about you and private
  messages are kept word for word. Prompts are much smaller.
- **Full-game memory**, tagged by day.
- **Legal-action checks** (the model still picks): no Abstain on day votes; a
  wolf can't vote an ally unless that ally is clearly the table's top target.
- **Wolf leak guard.** Public messages and public reasoning that give away the
  wolf team are blocked and rewritten.
- **Chat flow.** A short opener on the first turn each day (no model call), and
  the first model message of the day must say something.
- **Rate limits.** Retries on HTTP 429 instead of falling back to a random move.
- **Logging.** Everyone's chat is logged before each move; a few raw states are
  saved to `logs/state_samples.jsonl`.

Add `logs/` to `.gitignore` so game logs aren't committed.
