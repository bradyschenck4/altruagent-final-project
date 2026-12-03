"""Adapted from the team member's pokemon_support.py; V15 uses per-action heuristics only."""


from agent.pokemon_v2 import get_slot, identity, living, get_types
from agent.pokemon_v4 import WEIGHTS
from agent.pokemon_turn_v9 import (
    get_move, effective_speed, fake_out_expired, active_history,
    has_condition,
)
from agent.pokemon_damage_v10 import (
    estimate_damage, known_ability, adjust_distribution, normalize,
)
from agent.pokemon_lineup import pokemon_profile, proxy_moves


# ==================================================
# 1. TUNING (adjust with the compare harness)
# ==================================================

TUNING = {
    "speed_flip_per_turn": 0.09,   # value of moving first in one matchup, per turn
    "future_discount": 0.85,       # later turns are worth less
    "fake_out_realisation": 0.75,  # share of a flinched enemy's threat actually removed
    "protect_avoid_share": 0.35,   # share of a blocked hit counted as value
    "enemy_fake_out_rate": 0.45,   # chance an enemy Fake Out hits a given slot
    "enemy_protect_rate": 0.30,    # chance a threatened enemy with Protect uses it
    "proxy_confidence": 0.6,       # trust in guessed movesets vs revealed ones
    "switch_tempo_cost": 0.12,     # cost of spending a turn switching
}

PROTECT_MOVES = {"protect", "detect", "spikyshield", "banefulbunker",
                 "silktrap", "burningbulwark", "kingsshield"}
REDIRECT_MOVES = {"followme", "ragepowder"}
SPEED_DROP_MOVES = {"icywind": 1.0, "electroweb": 1.0, "bulldoze": 1.0,
                    "rocktomb": 1.0, "bleakwindstorm": 0.3}  # move: chance
STATUS_MOVES = {"spore": 1.0, "thunderwave": 0.9, "willowisp": 0.85}
SPREAD = {"alladjacentfoes", "alladjacent", "all"}


# ==================================================
# 2. HELPERS
# ==================================================

def full(pokemon, cards):
    """Observation dict with species data filled in where missing."""
    profile = pokemon_profile(pokemon, cards) or {}
    return {**profile, **{k: v for k, v in pokemon.items()
                          if v not in (None, [], {}) or k == "item"}}


def actives(observation, own):
    key = "active_pokemon" if own else "opponent_active_pokemon"
    return [p for p in observation.get(key, []) if living(p)]


def known_moves(pokemon, cards):
    card = cards.get(normalize(identity(pokemon)), {})
    names = set()
    for move in (card.get("moves") or []) + (pokemon.get("moves") or []):
        if isinstance(move, dict):
            move = move.get("id") or move.get("name")
        if move:
            names.add(normalize(move))
    return names


def target_of(item, observation):
    """The enemies a move hits (one target, or both for spread moves)."""
    pos = item.get("target")
    foes = observation.get("opponent_active_pokemon", [])
    if isinstance(pos, int) and pos > 0:
        foe = get_slot(foes, pos - 1)
        return [foe] if living(foe) else []
    move = get_move(item.get("move")) or {}
    if normalize(move.get("target")) in SPREAD:
        return [f for f in foes if living(f)]
    return []


def grounded(pokemon, cards):
    return ("flying" not in get_types(pokemon)
            and known_ability(pokemon, cards) != "levitate")


def turns(n):
    """Sum of discounted future turns."""
    return sum(TUNING["future_discount"] ** t for t in range(1, n + 1))


# ==================================================
# 3. HOW DANGEROUS IS AN ENEMY?
# ==================================================

def threat(enemy, defenders, observation, cards,
           physical_only=False, scale=1.0, single_target=False):
    """Best damage one enemy can do to one of `defenders`, as a value
    (1.25 x HP fraction + 1.0 x KO chance, same as V4's weights)."""
    moves = [get_move(m) for m in known_moves(enemy, cards)]
    moves = [m for m in moves if m and m["category"] in {"PHYSICAL", "SPECIAL"}]
    confidence = 1.0
    if not moves:
        profile = pokemon_profile(enemy, cards)
        moves = proxy_moves(profile, cards) if profile else []
        confidence = TUNING["proxy_confidence"]

    best = 0.0
    for move in moves:
        if physical_only and move["category"] != "PHYSICAL":
            continue
        if single_target and normalize(move.get("target")) in SPREAD:
            continue
        if move["id"] == "fakeout" and fake_out_expired(enemy, observation):
            continue
        for defender in defenders:
            dmg = estimate_damage(move, full(enemy, cards),
                                  full(defender, cards), observation, cards,
                                  own_target=False, include_pmf=scale != 1.0)
            if dmg is None:
                continue
            if scale != 1.0:
                dmg = adjust_distribution(dmg, scale, ["scaled"])
            best = max(best,
                       WEIGHTS["friendly_damage"] * dmg["expected_hp_fraction_removed"]
                       + WEIGHTS["friendly_ko"] * dmg["approx_ko_probability"])
    return best * confidence


# ==================================================
# 4. WHO MOVES FIRST? (Tailwind, Trick Room, speed drops)
# ==================================================

def order_balance(observation, cards, our_mult=1.0, their_mult=None,
                  trick_room=None):
    """+1 for each (ours, theirs) matchup we move first in, -1 otherwise."""
    their_mult = their_mult or {}
    if trick_room is None:
        trick_room = has_condition(observation.get("fields"), "trickroom")
    total = 0
    for ours in actives(observation, own=True):
        s1 = effective_speed(full(ours, cards), observation, cards, True)
        for theirs in actives(observation, own=False):
            s2 = effective_speed(full(theirs, cards), observation, cards, False)
            if not s1 or not s2:
                continue
            a, b = s1 * our_mult, s2 * their_mult.get(identity(theirs), 1.0)
            if a != b:
                total += 1 if ((a < b) if trick_room else (a > b)) else -1
    return total


def speed_value(observation, cards, n_turns, **change):
    flips = (order_balance(observation, cards, **change)
             - order_balance(observation, cards)) / 2
    return flips * TUNING["speed_flip_per_turn"] * turns(n_turns)


# ==================================================
# 5. VALUE OF EACH SUPPORT MOVE
#    Each returns (value, notes, reason_it_fails_or_None).
# ==================================================

def fake_out_value(item, observation, cards):
    foes = target_of(item, observation)
    if not foes:
        return 0.0, [], None
    target = foes[0]
    if "ghost" in get_types(target):
        return 0.0, [], "Fake Out: Ghost-type target is immune"
    if known_ability(target, cards) in {"innerfocus", "shielddust"}:
        return 0.0, ["Target cannot flinch; damage still possible"], None
    if (has_condition(observation.get("fields"), "psychicterrain")
            and grounded(target, cards)):
        return 0.0, [], "Fake Out blocked by Psychic Terrain"
    if any(known_ability(p, cards) in {"armortail", "queenlymajesty", "dazzling"}
           for p in actives(observation, own=False)):
        return 0.0, [], "Fake Out blocked by an opposing ability"

    value = TUNING["fake_out_realisation"] * threat(
        target, actives(observation, own=True), observation, cards)
    if known_moves(target, cards) & {"tailwind", "trickroom"}:
        value += 0.25  # also stops their speed control
    return value, [f"flinch removes ~{value:.2f} of threat"], None


def protect_value(user, observation, cards):
    history = active_history(user, observation) or {}
    repeated = (history.get("last_move") in PROTECT_MOVES
                and history.get("last_move_turn") == observation.get("turn", 0) - 1)

    # Count the biggest enemy threat fully, the second at half.
    threats = sorted((threat(e, [user], observation, cards)
                      for e in actives(observation, own=False)), reverse=True)
    value = TUNING["protect_avoid_share"] * sum(
        t * (1.0 if i == 0 else 0.5) for i, t in enumerate(threats))

    notes = []
    if has_condition(observation.get("opponent_side_conditions"), "tailwind"):
        value += 0.15
        notes.append("stalls their Tailwind")
    if (has_condition(observation.get("fields"), "trickroom")
            and order_balance(observation, cards) < 0):
        value += 0.15
        notes.append("stalls a Trick Room that favours them")
    if repeated:
        value /= 3
        notes.append("consecutive Protect: 1/3 success")
    return value, notes, None


def redirect_value(item, slot, observation, cards):
    partner = get_slot(observation.get("active_pokemon", []), 1 - slot)
    user = get_slot(observation.get("active_pokemon", []), slot)
    if not living(partner):
        return 0.0, [], "Redirection is useless without a partner"
    value = 0.0
    for enemy in actives(observation, own=False):
        if normalize(item.get("move")) == "ragepowder" and (
                "grass" in get_types(enemy)
                or known_ability(enemy, cards) == "overcoat"):
            continue
        if known_ability(enemy, cards) in {"stalwart", "propellertail"}:
            continue
        saved = threat(enemy, [partner], observation, cards, single_target=True)
        taken = threat(enemy, [user], observation, cards, single_target=True)
        value += 0.6 * saved - 0.4 * taken
    return max(0.0, value), ["draws attacks off the partner"], None


def field_speed_value(item, observation, cards):
    move_id = normalize(item.get("move"))
    if move_id == "tailwind":
        if has_condition(observation.get("side_conditions"), "tailwind"):
            return 0.0, [], "Tailwind is already active"
        return speed_value(observation, cards, 3, our_mult=2.0), \
            ["doubles our Speed for 3 turns"], None
    # Trick Room: using it while active ends it.
    active = has_condition(observation.get("fields"), "trickroom")
    return speed_value(observation, cards, 4, trick_room=not active), \
        ["ends Trick Room" if active else "reverses turn order for 4 turns"], None


def speed_drop_value(item, observation, cards):
    move_id = normalize(item.get("move"))
    value = 0.0
    for foe in target_of(item, observation):
        ability = known_ability(foe, cards)
        if ability in {"clearbody", "whitesmoke", "fullmetalbody"}:
            continue
        if ability in {"defiant", "competitive"}:
            value -= 0.45  # the drop powers them up
            continue
        value += speed_value(observation, cards, 2,
                             their_mult={identity(foe): 2 / 3})
    return value * SPEED_DROP_MOVES[move_id], ["lowers their Speed"], None


def status_value(item, observation, cards):
    move_id = normalize(item.get("move"))
    foes = target_of(item, observation)
    if not foes:
        return 0.0, [], None
    target = foes[0]
    types = get_types(target)
    ability = known_ability(target, cards)

    if normalize(target.get("status")) not in {"", "none"}:
        return 0.0, [], "Target already has a status"
    if ability in {"goodasgold", "purifyingsalt", "magicbounce"}:
        return 0.0, [], f"Target's {ability} blocks status moves"

    accuracy = STATUS_MOVES[move_id]
    ours = actives(observation, own=True)

    if move_id == "spore":
        if "grass" in types or ability in {"overcoat", "insomnia", "vitalspirit"}:
            return 0.0, [], "Target cannot be put to sleep by Spore"
        return threat(target, ours, observation, cards) * turns(2), \
            ["sleep removes ~2 turns of actions"], None

    if move_id == "thunderwave":
        if "electric" in types or "ground" in types:
            return 0.0, [], "Target is immune to Thunder Wave"
        speed = speed_value(observation, cards, 3,
                            their_mult={identity(target): 0.5})
        para = 0.25 * threat(target, ours, observation, cards) * turns(3)
        return (speed + para) * accuracy, ["halves Speed, 25% full para"], None

    # Will-O-Wisp
    if "fire" in types or ability in {"guts", "flareboost", "waterveil"}:
        return 0.0, [], "Burning this target does not help"
    before = threat(target, ours, observation, cards, physical_only=True)
    after = threat(target, ours, observation, cards, physical_only=True, scale=0.5)
    value = (before - after) * turns(3) * 0.6 + 0.0625 * turns(3)
    return value * accuracy, ["halves physical damage"], None


def switch_value(item, slot, observation, cards):
    current = get_slot(observation.get("active_pokemon", []), slot)
    bench = get_slot(observation.get("available_switches", []), slot) or []
    incoming = next((p for p in bench if identity(p) == item.get("species")), None)
    if not living(current) or not living(incoming):
        return 0.0, [], None

    enemies = actives(observation, own=False)
    avoided = sum(threat(e, [current], observation, cards) for e in enemies)
    taken = sum(threat(e, [incoming], observation, cards) for e in enemies)
    value = avoided - taken - TUNING["switch_tempo_cost"]
    notes = [f"avoids {avoided:.2f}, takes {taken:.2f} coming in"]

    if known_ability(full(incoming, cards), cards) == "intimidate":
        ours = actives(observation, own=True)
        drop = sum(
            (threat(e, ours, observation, cards, physical_only=True)
             - threat(e, ours, observation, cards, physical_only=True, scale=2 / 3))
            * turns(2) * 0.6
            for e in enemies
            if known_ability(e, cards) not in {"defiant", "competitive"})
        value += drop
        notes.append(f"Intimidate worth {drop:.2f}")
    if "fakeout" in known_moves(incoming, cards):
        value += 0.10
        notes.append("brings in a fresh Fake Out")
    return value, notes, None


# ==================================================
# 6. MAIN FUNCTION 1: SCORE EACH ACTION
# ==================================================

def add_support(actions, observation, slot, cards):
    """Add support_value / support_notes to each action. Moves that
    cannot work get v8_failed, so V8 drops them like immune attacks."""
    user = get_slot(observation.get("active_pokemon", []), slot)
    if not living(user):
        return actions
    user = full(user, cards)

    # Could an enemy Fake Out flinch us before a slow support move?
    fake_out_risk = 0.0
    if (known_ability(user, cards) != "innerfocus"
            and "ghost" not in get_types(user)
            and any("fakeout" in known_moves(e, cards)
                    and not fake_out_expired(e, observation)
                    for e in actives(observation, own=False))):
        fake_out_risk = TUNING["enemy_fake_out_rate"]

    result = {}
    for action_id, action in actions.items():
        item = dict(action)
        move_id = normalize(item.get("move"))
        value, notes, failed = 0.0, [], None
        try:
            if item.get("type") == "switch":
                value, notes, failed = switch_value(item, slot, observation, cards)
            elif move_id == "fakeout":
                value, notes, failed = fake_out_value(item, observation, cards)
            elif move_id in PROTECT_MOVES:
                value, notes, failed = protect_value(user, observation, cards)
            elif move_id in REDIRECT_MOVES:
                value, notes, failed = redirect_value(item, slot, observation, cards)
            elif move_id in {"tailwind", "trickroom"}:
                value, notes, failed = field_speed_value(item, observation, cards)
            elif move_id in SPEED_DROP_MOVES:
                value, notes, failed = speed_drop_value(item, observation, cards)
            elif move_id in STATUS_MOVES:
                value, notes, failed = status_value(item, observation, cards)
            elif move_id == "helpinghand":
                notes = ["scored with the partner's attack (1.5x damage)"]
        except (TypeError, ValueError, KeyError, ZeroDivisionError) as exc:
            value, notes, failed = 0.0, [f"support model error: {exc}"], None

        if (fake_out_risk and value > 0 and (item.get("priority") or 0) < 3
                and move_id not in PROTECT_MOVES and item.get("type") != "switch"):
            value *= 1 - fake_out_risk
            notes.append("discounted for enemy Fake Out")

        if failed:
            item["v8_failed"] = failed
        item["support_value"] = round(value, 4)
        if notes:
            item["support_notes"] = notes
        result[action_id] = item
    return result


