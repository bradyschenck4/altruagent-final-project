
from dataclasses import replace
from itertools import product
from dotenv import load_dotenv

from examples.llm_agent import LLMAgent, STRUCTURED_ADAPTERS
from examples.llm.providers import provider_from_env
from examples.llm.pokemon import doubles_choice
from examples.llm.base import Choice, object_schema, InvalidChoice


# ==================================================
# SECTION 1: DRAFT STRATEGY
# ==================================================

DRAFT_STRATEGY = """
You are an expert competitive Pokemon VGC doubles player.

Build the strongest possible team of six Pokemon from
the available randomized draft pool.

Evaluate candidates using these approximate priorities:

1. Offensive type coverage (30%)
   - Cover as many opposing types as possible.
   - Evaluate actual attacking moves, not just Pokemon types.

2. Defensive type coverage (25%)
   - Select Pokemon that resist each other's weaknesses.
   - Avoid excessive shared weaknesses.
   - Consider immunities and dual typing.

3. Individual strength (25%)
   - Consider stats, moves, abilities, held items,
     speed, damage potential and survivability.

4. Doubles synergy (20%)
   - Identify complementary pairs.
   - Consider speed control, redirection, weather,
     Fake Out, spread attacks and defensive support.

Our preferred types are Steel, Fairy, Water,
Ground, Ghost and Dragon.

Treat these as preferences, NOT strict requirements.
Other types may be better depending on the draft pool.

Consider combinations such as Steel-Fairy,
Water-Ground and Steel-Dragon.

Avoid drafting too many passive support Pokemon.
Maintain strong physical and special offensive threats.

Adapt to the opponent's drafted Pokemon.
Consider how each new pick improves the existing team.

Use only available legal draft selections.
"""


# ==================================================
# SECTION 2: LINEUP STRATEGY
# ==================================================

LINEUP_STRATEGY = """
Choose the best four Pokemon from our drafted team of six
to counter the opponent's roster.

Select two complementary Pokemon to lead.

Evaluate each possible lead pair based on:

- Offensive type coverage against the opponent.
- Defensive resistances and shared weaknesses.
- Speed and ability to control turn order.
- Physical and special attacking capabilities.
- Move, ability, item and weather synergy.
- Ability to protect or support one another.

Prefer at least one immediate offensive threat.

Choose two reserves that can switch into unfavorable
matchups and cover the weaknesses of the starting pair.

Avoid selecting too many passive support Pokemon.

Do not choose a Pokemon solely because its type is
one of our preferred types.

Consider the entire battle, including potential switches.

Select exactly four distinct Pokemon and exactly two
leads from those four.
"""


# ==================================================
# SECTION 3: BATTLE STRATEGY
# ==================================================

BATTLE_STRATEGY = """
Maximize the probability of winning the entire battle.

Evaluate the actions of both active Pokemon together.

OFFENSE:
- Prioritize reliable knockouts.
- Consider type effectiveness, immunities, STAB,
  accuracy, priority, speed and remaining HP.
- Consider physical versus special defenses.
- Never attack an immune opponent if a better
  alternative is available.
- Focus both attacks on one opponent when doing so
  secures an important knockout.
- Avoid unnecessary overkill.

DEFENSE:
- Switch out Pokemon facing dangerous matchups when
  a useful defensive switch is available.
- Preserve healthy and valuable Pokemon.
- Use Protect only when it provides strategic value.

SUPPORT:
- Do not use Tailwind if already active unnecessarily.
- Do not repeatedly set active defensive screens.
- Do not repeatedly use Fake Out after the first
  turn on the field unless the Pokemon switched out
  and returned.
- Avoid repeatedly trying to inflict an existing status.
- Maintain offensive pressure.

DOUBLES:
- Never intentionally damage your own Pokemon
  unless there is a compelling strategic benefit.
- Consider friendly fire from spread moves such
  as Earthquake.
- Coordinate spread attacks, switching and Protect.
- Consider likely opponent attacks and switches.

TARGETING:
- Positive target numbers refer to opponents.
- Negative target numbers refer to our own side.
- Target zero means no explicit target is required.
- Target zero does NOT mean attacking yourself.

Choose exactly one of the provided legal action pairs.
Do not invent moves, targets or switches.

Keep the explanation short and accurately describe
the actions selected.
"""


# ==================================================
# SECTION 4: COMMON HARMFUL TARGETED MOVES
# ==================================================

HARMFUL_MOVES = {
    "thunderbolt",
    "thunder",
    "thunderpunch",
    "voltswitch",
    "sludgebomb",
    "sludgewave",
    "closecombat",
    "drainpunch",
    "iciclecrash",
    "icespinner",
    "icebeam",
    "iceshard",
    "extremespeed",
    "fakeout",
    "shadowball",
    "shadowclaw",
    "flamethrower",
    "fireblast",
    "flareblitz",
    "dragonclaw",
    "dragonpulse",
    "dracometeor",
    "earthpower",
    "highhorsepower",
    "moonblast",
    "dazzlinggleam",
    "psychic",
    "psyshock",
    "crunch",
    "darkpulse",
    "suckerpunch",
    "ironhead",
    "flashcannon",
    "hydropump",
    "surf",
    "waterfall",
    "aquajet",
    "leafblade",
    "energyball",
    "gigadrain",
    "woodhammer",
    "powerwhip",
    "grassyglide",
    "uturn",
    "knockoff",
    "spore",
    "willowisp",
    "thunderwave",
    "toxic",
    "taunt"
}


# ==================================================
# SECTION 5: EXPAND AVAILABLE ACTIONS
# ==================================================

def expand_slot(slot):

    candidates = {}

    for option in slot["options"]:

        targets = option.get("targets") or [None]

        for target in targets:

            if isinstance(target, dict):
                number = target.get("target")
                description = target.get("is", "")
            else:
                number = target
                description = str(target)

            move = option.get("move_id", "")

            friendly_fire = (
                move in HARMFUL_MOVES
                and isinstance(number, int)
                and number < 0
            )

            prefix = "A" if slot["slot"] == 0 else "B"

            action_id = f"{prefix}{len(candidates)}"

            candidates[action_id] = {
                "option": option["option"],
                "target": number,
                "target_description": description,
                "move": move,
                "type": option["type"],
                "species": option.get("species"),
                "friendly_fire": friendly_fire
            }

    return candidates


# ==================================================
# SECTION 6: CREATE LEGAL JOINT ACTIONS
# ==================================================

def strategic_doubles_choice(action, state):

    original = doubles_choice(action, state)

    slots = original.prompt["slots"]

    choices_a = expand_slot(slots[0])
    choices_b = expand_slot(slots[1])

    legal_pairs = {}

    # Evaluate every combination of actions.
    for id_a, id_b in product(choices_a, choices_b):

        a = choices_a[id_a]
        b = choices_b[id_b]

        try:

            # Use the professor's validator.
            payload = original.build({
                "slot_0": {
                    "option": a["option"],
                    "target": a["target"]
                },
                "slot_1": {
                    "option": b["option"],
                    "target": b["target"]
                }
            })

        except InvalidChoice:

            # Discard invalid joint actions.
            continue

        pair_id = f"{id_a}+{id_b}"

        legal_pairs[pair_id] = {
            "payload": payload,
            "friendly_fire": (
                int(a["friendly_fire"])
                + int(b["friendly_fire"])
            )
        }

    # Defensive fallback if no pairs were generated.
    if not legal_pairs:
        return original

    # Keep the pairs with the least obvious friendly fire.
    minimum_risk = min(
        pair["friendly_fire"]
        for pair in legal_pairs.values()
    )

    legal_pairs = {
        pair_id: pair
        for pair_id, pair in legal_pairs.items()
        if pair["friendly_fire"] == minimum_risk
    }

    # Remove individual actions that are no longer
    # part of any available pair.
    available_a = {
        pair_id.split("+")[0]
        for pair_id in legal_pairs
    }

    available_b = {
        pair_id.split("+")[1]
        for pair_id in legal_pairs
    }

    choices_a = {
        k: v for k, v in choices_a.items()
        if k in available_a
    }

    choices_b = {
        k: v for k, v in choices_b.items()
        if k in available_b
    }

    # Convert the LLM's selection into a game action.
    def build(answer):

        pair_id = answer.get("action_pair")

        if pair_id not in legal_pairs:
            raise InvalidChoice("Invalid action pair")

        payload = legal_pairs[pair_id]["payload"]

        # Log the actual action for debugging.
        print(f"[V1] Selected {pair_id}: {payload}", flush=True)

        return payload

    # Preserve the original fallback if it is safe.
    def fallback():

        original_action = original.fallback()

        for pair in legal_pairs.values():

            if pair["payload"] == original_action:
                return original_action

        return next(iter(legal_pairs.values()))["payload"]

    return Choice(

        kind="doubles_turn",

        prompt={
            "strategy": BATTLE_STRATEGY,

            "pokemon_a": slots[0].get("active"),
            "pokemon_b": slots[1].get("active"),

            "force_switch_a": slots[0].get("force_switch"),
            "force_switch_b": slots[1].get("force_switch"),

            "pokemon_a_actions": choices_a,
            "pokemon_b_actions": choices_b,

            "legal_action_pairs": list(legal_pairs),

            "instructions": (
                "Select one legal action_pair. "
                "For example, A0+B2 means Pokemon A "
                "uses action A0 and Pokemon B "
                "uses action B2."
            )
        },

        schema=object_schema({
            "action_pair": {
                "type": "string",
                "enum": list(legal_pairs)
            }
        }),

        build=build,
        fallback=fallback
    )


# ==================================================
# SECTION 7: CUSTOM POKEMON AGENT
# ==================================================

class PokemonAgent(LLMAgent):

    def _action_choice(self, state):

        choice = super()._action_choice(state)

        # Apply our teammate's type coverage strategy
        # during the draft.
        if state.phase == "draft":

            return replace(
                choice,
                prompt={
                    **choice.prompt,
                    "strategy": DRAFT_STRATEGY
                }
            )

        # Apply our complementary pair strategy
        # during team selection.
        if choice.kind == "select_lineup":

            return replace(
                choice,
                prompt={
                    **choice.prompt,
                    "strategy": LINEUP_STRATEGY
                }
            )

        # Battle decisions already use our custom adapter.
        return choice


# ==================================================
# SECTION 8: INITIALIZE THE AGENT
# ==================================================

def create_agent():

    load_dotenv(".env")

    adapters = dict(STRUCTURED_ADAPTERS)

    adapters["doubles_turn"] = strategic_doubles_choice

    print("[V1] Custom Pokemon agent initialized", flush=True)

    return PokemonAgent(
        provider_from_env(),
        adapters=adapters
    )
