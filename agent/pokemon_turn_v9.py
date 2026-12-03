
import json
from pathlib import Path

from agent.pokemon_damage import (
    estimate_stat,
    stage_multiplier,
    estimate_damage,
    normalize
)

from agent.pokemon_v2 import (
    identity,
    living
)


# ==================================================
# 1. LOAD MOVE DATABASE
# ==================================================

MOVE_PATH = Path(__file__).with_name("pokemon_moves.json")

with MOVE_PATH.open() as file:
    MOVE_DATABASE = json.load(file)


def get_move(move_id):

    move_id = normalize(move_id)

    data = MOVE_DATABASE.get(move_id)

    if not data:
        return None

    accuracy = data.get("accuracy", 100)

    if accuracy is True:
        accuracy = 1.0
    else:
        accuracy = float(accuracy) / 100

    return {
        "id": move_id,
        "type": data.get("type", "").upper(),
        "category": data.get("category", "").upper(),
        "base_power": data.get("basePower", 0),
        "accuracy": accuracy,
        "priority": data.get("priority", 0),
        "target": data.get("target", "")
    }


# ==================================================
# 2. FIELD CONDITIONS
# ==================================================

def has_condition(conditions, condition):

    if isinstance(conditions, str):
        conditions = [conditions]
    elif isinstance(conditions, dict):
        conditions = conditions.keys()

    return normalize(condition) in {
        normalize(x)
        for x in (conditions or [])
    }


# ==================================================
# 3. EFFECTIVE SPEED
# ==================================================

def effective_speed(pokemon, observation, cards, own):

    speed = estimate_stat(
        pokemon,
        "spe",
        cards
    )

    if not speed:
        return None

    boosts = pokemon.get("boosts") or {}

    speed *= stage_multiplier(
        boosts.get("spe", 0)
    )

    status = normalize(pokemon.get("status"))

    ability = normalize(pokemon.get("ability"))

    item = normalize(pokemon.get("item"))

    # Paralysis.

    if status in {"par", "paralysis"}:
        if ability != "quickfeet":
            speed *= 0.5

    # Choice Scarf.

    if item == "choicescarf":
        speed *= 1.5

    # Tailwind.

    side_key = (
        "side_conditions"
        if own
        else "opponent_side_conditions"
    )

    if has_condition(
        observation.get(side_key),
        "tailwind"
    ):
        speed *= 2

    weather = observation.get("weather")

    # Weather-based Speed abilities.

    if ability == "swiftswim" and (
        has_condition(weather, "rain")
        or has_condition(weather, "raindance")
    ):
        speed *= 2

    if ability == "chlorophyll" and (
        has_condition(weather, "sun")
        or has_condition(weather, "sunnyday")
    ):
        speed *= 2

    if ability == "sandrush" and has_condition(
        weather, "sandstorm"
    ):
        speed *= 2

    if ability == "slushrush" and (
        has_condition(weather, "snow")
        or has_condition(weather, "snowscape")
    ):
        speed *= 2

    return speed


# ==================================================
# 4. DETERMINE WHICH MOVE EXECUTES FIRST
# ==================================================

def acts_before(
    pokemon_a,
    priority_a,
    own_a,
    pokemon_b,
    priority_b,
    own_b,
    observation,
    cards
):

    # Priority takes precedence over Speed.

    if priority_a != priority_b:
        return priority_a > priority_b

    speed_a = effective_speed(
        pokemon_a, observation, cards, own_a
    )

    speed_b = effective_speed(
        pokemon_b, observation, cards, own_b
    )

    # Do not assume an advantage if uncertain.

    if speed_a is None or speed_b is None:
        return False

    if has_condition(
        observation.get("fields"),
        "trickroom"
    ):
        return speed_a < speed_b

    return speed_a > speed_b


# ==================================================
# 5. READ BATTLE HISTORY
# ==================================================

def active_history(pokemon, observation):

    species = normalize(identity(pokemon))

    current_turn = 0

    slots = {}

    for line in observation.get("protocol_log", []):

        if not isinstance(line, str):
            continue

        parts = line.split("|")

        if len(parts) < 3:
            continue

        event = parts[1]

        if event == "turn":

            try:
                current_turn = int(parts[2])
            except ValueError:
                pass

        elif event in {"switch", "drag"} and len(parts) > 3:

            position = parts[2].split(":")[0]

            entered_species = normalize(
                parts[3].split(",")[0]
            )

            slots[position] = {
                "species": entered_species,
                "entry_turn": current_turn,
                "last_move": None,
                "last_move_turn": None
            }

        elif event == "move" and len(parts) > 3:

            position = parts[2].split(":")[0]

            if position in slots:

                slots[position]["last_move"] = normalize(
                    parts[3]
                )

                slots[position]["last_move_turn"] = (
                    current_turn
                )

    return next(
        (
            entry for entry in slots.values()
            if entry["species"] == species
        ),
        None
    )


# ==================================================
# 6. FAKE OUT TIMING
# ==================================================

def fake_out_expired(pokemon, observation):

    history = active_history(pokemon, observation)

    if history is None:
        return False

    turn = observation.get("turn", 0)

    # Clearly stayed active for a previous turn.

    if turn > history["entry_turn"] + 1:
        return True

    last_move_turn = history["last_move_turn"]

    if last_move_turn is not None and last_move_turn < turn:
        return True

    return False


# ==================================================
# 7. GET OPPONENT'S KNOWN MOVESET
# ==================================================

def opponent_moves(pokemon, cards):

    species = normalize(identity(pokemon))

    card = cards.get(species, {})

    names = set(
        normalize(m)
        for m in card.get("moves", [])
    )

    names.update(
        normalize(m)
        for m in pokemon.get("moves", [])
    )

    moves = []

    for name in sorted(names):

        move = get_move(name)

        if move and move["category"] in {
            "PHYSICAL", "SPECIAL"
        }:
            moves.append(move)

    return moves


# ==================================================
# 8. ESTIMATE OPPONENT ATTACK SCENARIOS
# ==================================================

def enemy_scenarios(
    enemy,
    defenders,
    observation,
    cards
):

    scenarios = []

    for move in opponent_moves(enemy, cards):

        # Fake Out will normally fail after its
        # first eligible turn.

        if move["id"] == "fakeout" and fake_out_expired(
            enemy, observation
        ):
            continue

        target_kind = normalize(move["target"])

        spread = target_kind in {
            "alladjacentfoes",
            "alladjacent",
            "all"
        }

        # Skip moves that don't normally target
        # opposing Pokemon directly.

        if not spread and target_kind not in {
            "normal",
            "adjacentfoe",
            "randomnormal",
            "any"
        }:
            continue

        living_defenders = [
            (slot, p)
            for slot, p in enumerate(defenders)
            if living(p)
        ]

        estimates = []

        for slot, defender in living_defenders:

            spread_factor = (
                0.75
                if spread and len(living_defenders) > 1
                else 1.0
            )

            damage = estimate_damage(
                move,
                enemy,
                defender,
                observation,
                cards,
                spread=spread_factor,
                own_target=True
            )

            if damage is not None:

                estimates.append({
                    "slot": slot,
                    "target": identity(defender),
                    "damage_fraction": damage[
                        "expected_hp_fraction_removed"
                    ],
                    "ko_probability": damage[
                        "approx_ko_probability"
                    ]
                })

        if not estimates:
            continue

        if spread:

            scenarios.append({
                "move": move["id"],
                "priority": move["priority"],
                "targets": estimates
            })

        else:

            # The opponent can target either slot,
            # but cannot use both single-target
            # attacks simultaneously.

            for estimate in estimates:

                scenarios.append({
                    "move": move["id"],
                    "priority": move["priority"],
                    "targets": [estimate]
                })

    return scenarios
