
from dataclasses import replace
from collections import defaultdict

from examples.llm.base import object_schema

from agent.pokemon_v2 import (
    v2_doubles_choice,
    get_slot,
    identity,
    living,
    SPREAD_TARGETS
)

from agent.pokemon_v4 import (
    score_action_pair,
    combine_distributions,
    compact_actions
)

from agent.pokemon_damage_v10 import (
    estimate_damage,
    known_ability,
    known_item,
    prepare_move,
    normalize
)

from agent.pokemon_damage import estimate_stat

from agent.pokemon_turn_v9 import (
    get_move,
    acts_before,
    fake_out_expired,
    active_history
)


# ==================================================
# 1. OBJECTIVE FUNCTION WEIGHTS
# ==================================================

RECOIL_WEIGHT = 0.80
INTERRUPTION_WEIGHT = 0.35
STAT_DROP_WEIGHT = 0.08


RECOIL = {
    "flareblitz": 1 / 3,
    "woodhammer": 1 / 3,
    "wildcharge": 1 / 4,
    "wavecrash": 1 / 3,
    "bravebird": 1 / 3,
    "doubleedge": 1 / 3,
    "headsmash": 1 / 2,
    "takedown": 1 / 4
}

STAT_DROPS = {
    "dracometeor": 2,
    "overheat": 2,
    "leafstorm": 2,
    "fleurcannon": 2,
    "closecombat": 2,
    "headlongrush": 2,
    "superpower": 2,
    "hammerarm": 1,
    "makeitrain": 1,
    "scaleshot": 1
}

PROTECT_MOVES = {
    "protect",
    "detect",
    "spikyshield",
    "banefulbunker",
    "silktrap",
    "burningbulwark"
}


# ==================================================
# 2. ENRICH OUR INDIVIDUAL ACTIONS
# ==================================================

def enrich_actions_v8(
    choices,
    observation,
    slot,
    cards
):

    attacker = get_slot(
        observation.get("active_pokemon", []),
        slot
    )

    if not living(attacker):
        return choices

    moves = get_slot(
        observation.get("available_moves", []),
        slot
    ) or []

    lookup = {
        normalize(m.get("id")): m
        for m in moves
        if isinstance(m, dict)
    }

    result = {}

    for action_id, candidate in choices.items():

        item = dict(candidate)

        move_id = normalize(item.get("move"))

        move = lookup.get(move_id)

        if not move:
            result[action_id] = item
            continue

        # Fill in priority and other move metadata.

        move = {
            **(get_move(move_id) or {}),
            **move
        }

        move = prepare_move(
            move, attacker, observation, cards
        )

        item["priority"] = move.get("priority", 0)

        # Fake Out can only be used on the first
        # eligible turn after entering battle.

        if (
            move_id == "fakeout"
            and fake_out_expired(attacker, observation)
        ):
            item["v8_failed"] = "Fake Out expired"
            result[action_id] = item
            continue

        targets = []

        for target in item.get("actual_targets", []):

            side = target.get("side")

            roster_key = (
                "opponent_active_pokemon"
                if side == "opponent"
                else "active_pokemon"
            )

            defender = next(
                (
                    p for p in observation.get(roster_key, [])
                    if living(p)
                    and identity(p) == target.get("species")
                ),
                None
            )

            if defender is not None:
                targets.append((side, defender))

        spread = (
            0.75
            if move.get("target") in SPREAD_TARGETS
            and len(targets) > 1
            else 1.0
        )

        estimates = []

        for side, defender in targets:

            if (
                move_id == "pollenpuff"
                and side != "opponent"
            ):
                continue

            damage = estimate_damage(
                move,
                attacker,
                defender,
                observation,
                cards,
                spread=spread,
                own_target=(side != "opponent"),
                include_pmf=True
            )

            if damage is not None:

                estimates.append({
                    "side": side,
                    "target_species": identity(defender),
                    **damage
                })

        if estimates:
            item["damage_estimates"] = estimates

        # Identify attacks with a known ability immunity.

        if (
            len(estimates) == 1
            and estimates[0]["side"] == "opponent"
            and estimates[0].get("blocked_reason")
            and len(targets) == 1
        ):
            item["v8_failed"] = estimates[0]["blocked_reason"]

        # Approximate expected recoil.

        max_hp = (
            attacker.get("max_hp")
            or estimate_stat(attacker, "hp", cards)
        )

        recoil_fraction = 0.0

        if (
            move_id in RECOIL
            and max_hp
            and known_ability(attacker, cards)
            not in {"rockhead", "magicguard"}
        ):

            expected_damage = sum(
                m["expected_hp_damage"]
                for m in estimates
            )

            recoil_fraction = (
                expected_damage
                * RECOIL[move_id]
                / max_hp
            )

        if (

            any(
                m["expected_hp_damage"] > 0
                for m in estimates
            )

            and known_item(attacker, cards) == "lifeorb"

            and known_ability(attacker, cards)
            != "magicguard"
        ):

            recoil_fraction += (
                0.10 * move.get("accuracy", 1.0)
            )

        item["expected_recoil_fraction"] = recoil_fraction

        # Penalize stat drops only when the modeled
        # attack is expected to connect.

        positive_damage = any(
            m["expected_hp_damage"] > 0
            for m in estimates
        )

        ability = known_ability(attacker, cards)

        item["stat_drop_cost"] = (
            STAT_DROPS.get(move_id, 0)
            * move.get("accuracy", 1.0)
            if positive_damage
            and ability not in {"contrary"}
            else 0.0
        )

        result[action_id] = item

    return result


# ==================================================
# 3. IDENTIFY KNOWN OPPONENT ATTACKS
# ==================================================

def known_enemy_moves(enemy, cards):

    species = normalize(identity(enemy))

    card = cards.get(species, {})

    names = set()

    for source in (
        card.get("moves") or [],
        enemy.get("moves") or []
    ):

        for move in source:

            if isinstance(move, dict):
                move = move.get("id") or move.get("name")

            if move:
                names.add(normalize(move))

    result = []

    for name in names:

        move = get_move(name)

        if move and move["category"] in {
            "PHYSICAL", "SPECIAL"
        }:
            result.append(move)

    return result


# ==================================================
# 4. ESTIMATE EARLY INCOMING KO RISK
# ==================================================

def incoming_risk(
    defender,
    priority,
    observation,
    cards
):

    if not living(defender):
        return 0.0, 0.0

    pmfs = []
    current_hp = None
    max_hp = None

    enemies = observation.get(
        "opponent_active_pokemon", []
    )

    own_active = [
        p for p in observation.get("active_pokemon", [])
        if living(p)
    ]

    for enemy in enemies:

        if not living(enemy):
            continue

        best = None

        for move in known_enemy_moves(enemy, cards):

            move = prepare_move(
                move, enemy, observation, cards
            )

            if (
                move["id"] == "fakeout"
                and fake_out_expired(enemy, observation)
            ):
                continue

            target_kind = normalize(move.get("target"))

            spread_move = target_kind in {
                "alladjacentfoes",
                "alladjacent",
                "all"
            }

            if not spread_move and target_kind not in {
                "normal",
                "adjacentfoe",
                "randomnormal",
                "any"
            }:
                continue

            # Only consider attacks that are predicted
            # to execute before our selected move.

            if not acts_before(
                enemy,
                move["priority"],
                False,
                defender,
                priority,
                True,
                observation,
                cards
            ):
                continue

            target_count = len(own_active)

            if target_kind in {"alladjacent", "all"}:
                target_count += sum(
                    living(p) for p in enemies
                    if p is not enemy
                )

            spread = (
                0.75
                if spread_move and target_count > 1
                else 1.0
            )

            damage = estimate_damage(
                move,
                enemy,
                defender,
                observation,
                cards,
                spread=spread,
                own_target=True,
                include_pmf=True
            )

            if damage is None:
                continue

            threat = (
                damage["expected_hp_fraction_removed"]
                + 0.8 * damage["approx_ko_probability"]
            )

            if best is None or threat > best[0]:
                best = (threat, damage)

        # Each opponent contributes at most one attack.

        if best is not None:

            damage = best[1]

            pmfs.append(damage["damage_pmf"])

            current_hp = damage["estimated_current_hp"]
            max_hp = damage["estimated_max_hp"]

    if not pmfs or not current_hp or not max_hp:
        return 0.0, 0.0

    distribution = combine_distributions(pmfs)

    ko_probability = sum(
        probability
        for damage, probability in distribution.items()
        if damage >= current_hp
    )

    hp_removed = sum(
        min(damage, current_hp) * probability
        for damage, probability in distribution.items()
    ) / max_hp

    return min(1.0, ko_probability), hp_removed


# ==================================================
# 5. ADD PER-ACTION INTERRUPTION AND SUPPORT VALUE
# ==================================================

def add_risk_and_support(
    actions,
    observation,
    slot,
    cards
):

    pokemon = get_slot(
        observation.get("active_pokemon", []),
        slot
    )

    if not living(pokemon):
        return actions

    cache = {}

    def risk(priority):

        if priority not in cache:

            cache[priority] = incoming_risk(
                pokemon,
                priority,
                observation,
                cards
            )

        return cache[priority]

    result = {}

    for action_id, action in actions.items():

        item = dict(action)

        move_id = normalize(item.get("move"))

        pressure = sum(
            m["expected_hp_fraction_removed"]
            + 0.8 * m["approx_ko_probability"]
            for m in item.get("damage_estimates", [])
            if m["side"] == "opponent"
        )

        interruption = 0.0
        early_ko = 0.0
        support = 0.0

        if pressure > 0:

            early_ko, _ = risk(
                item.get("priority", 0)
            )

            interruption = early_ko * pressure

        # Modest reward for Protect under threat.
        # This is not an exact Protect-success model.

        if move_id in PROTECT_MOVES:

            ko, hp = risk(-8)

            history = active_history(
                pokemon, observation
            ) or {}

            repeated = (
                history.get("last_move") in PROTECT_MOVES
                and history.get("last_move_turn")
                == observation.get("turn", 0) - 1
            )

            if not repeated:
                support += 0.15 * ko + 0.10 * hp

        item["early_ko_probability"] = round(
            early_ko, 3
        )

        item["interruption_cost"] = interruption

        item["support_value"] = support

        result[action_id] = item

    return result


# ==================================================
# 6. NEW JOINT ACTION OBJECTIVE
# ==================================================

def score_pair_v8(pair_id, a, b):

    result = score_action_pair(
        pair_id, a, b
    )

    recoil = sum(
        x.get("expected_recoil_fraction", 0)
        for x in (a, b)
    )

    stat_drop = sum(
        x.get("stat_drop_cost", 0)
        for x in (a, b)
    )

    # Use the maximum individual interruption cost
    # rather than adding incompatible opponent
    # targeting scenarios together.

    interruption = max(
        a.get("interruption_cost", 0),
        b.get("interruption_cost", 0)
    )

    support = sum(
        x.get("support_value", 0)
        for x in (a, b)
    )

    base_score = result["score"]

    score = (
        base_score
        - RECOIL_WEIGHT * recoil
        - INTERRUPTION_WEIGHT * interruption
        - STAT_DROP_WEIGHT * stat_drop
        + support
    )

    return {
        **result,
        "base_score": base_score,
        "score": round(score, 4),
        "recoil_cost": round(recoil, 3),
        "interruption_cost": round(interruption, 3),
        "stat_drop_cost": round(stat_drop, 3),
        "support_value": round(support, 3)
    }


# ==================================================
# 7. LLM STRATEGIC GUIDANCE
# ==================================================

V8_GUIDANCE = """
Use the V10 joint action rankings.

Targeted damaging attacks against our own Pokemon
are excluded wherever safe alternatives exist.

Multi-hit moves such as Scale Shot and Icicle Spear
now have approximate damage distributions.

Do not invent a move's effects.

Prefer the highest-ranked action pair unless
there is a concrete strategic reason to deviate.

When comparing action pairs, consider whether
one attack is already sufficient to knock out
its target. Avoid unnecessary double targeting.

Consider switching when a Pokemon has severe
offensive stat reductions.

Do not waste Protect repeatedly when our last
remaining Pokemon needs to deal damage.

Damage estimates now account for several
ability-based immunities and defensive abilities.

A zero-damage attack against an immune target
should normally be avoided.

Do not use Fake Out after its first eligible turn.

The joint score also considers recoil damage,
future stat reductions and the risk of being
knocked out before our attack executes.

Incoming attack estimates are conservative
scenarios based on known opponent movesets.
They are NOT calibrated probabilities of what
the opponent will choose.

Do not assume an unknown opponent moveset
means there is no incoming threat.

Support moves, switching, redirection,
weather, terrain and longer-term strategies
are not fully modeled.

Prefer high-ranking pairs. Only make large
deviations when an important strategic reason
justifies them.

Consider Protect when one Pokemon is threatened
and its partner can apply offensive pressure.

Do not repeatedly use attacks that are ineffective
against the current target.

Select exactly one listed legal action_pair.

Your explanation must match the actual selected
moves and targets.
"""


# ==================================================
# 8. MAIN V8 BATTLE ADAPTER
# ==================================================

def v10_doubles_choice(action, state, cards):

    original = v2_doubles_choice(action, state)

    prompt = original.prompt

    required = (
        "pokemon_a_actions",
        "pokemon_b_actions",
        "legal_action_pairs"
    )

    if not all(key in prompt for key in required):
        return original

    observation = state.raw.get("observation") or {}

    print(

        "[V10 BOARD]",

        {
            key: [
                {
                    "species": identity(p),
                    "hp": p.get("current_hp_fraction"),
                    "ability": known_ability(p, cards),
                    "item": known_item(p, cards),
                    "boosts": p.get("boosts"),
                    "status": p.get("status")
                }

                for p in observation.get(key, [])

                if living(p)
            ]

            for key in (
                "active_pokemon",
                "opponent_active_pokemon"
            )
        },

        "weather=", observation.get("weather"),

        "fields=", observation.get("fields"),

        flush=True
    )

    a = enrich_actions_v8(
        prompt["pokemon_a_actions"],
        observation, 0, cards
    )

    b = enrich_actions_v8(
        prompt["pokemon_b_actions"],
        observation, 1, cards
    )

    a = add_risk_and_support(
        a, observation, 0, cards
    )

    b = add_risk_and_support(
        b, observation, 1, cards
    )

    original_pairs = list(
        prompt["legal_action_pairs"]
    )

    safe_pairs = []

    friendly_excluded = []

    for pair_id in original_pairs:

        id_a, id_b = pair_id.split("+")

        if (

            targeted_friendly_fire(a[id_a])

            or targeted_friendly_fire(b[id_b])
        ):

            friendly_excluded.append(pair_id)

        else:

            safe_pairs.append(pair_id)

    # Never remove every server-legal choice.
    # This fallback should be extremely rare.

    if not safe_pairs:

        print(
            "[V10 WARNING] No friendly-fire-free pair",
            flush=True
        )

        safe_pairs = original_pairs

    allowed = []
    excluded = []

    for pair_id in safe_pairs:

        id_a, id_b = pair_id.split("+")

        if (
            a[id_a].get("v8_failed")
            or b[id_b].get("v8_failed")
        ):

            excluded.append(pair_id)

        else:

            allowed.append(pair_id)

    # Do not restore targeted friendly fire
    # when all remaining attacks are ineffective.

    if not allowed:

        allowed = safe_pairs
        excluded = []

    if friendly_excluded:

        print(
            "[V10 SAFETY] Excluded",
            len(friendly_excluded),
            "targeted friendly-fire pairs",
            flush=True
        )

    rankings = []

    for pair_id in allowed:

        id_a, id_b = pair_id.split("+")

        rankings.append(
            score_pair_v8(
                pair_id,
                a[id_a],
                b[id_b]
            )
        )

    rankings.sort(
        key=lambda r: r["score"],
        reverse=True
    )

    if not rankings:
        return original

    best = rankings[0]

    print(
        f"[V10 BATTLE] Turn {observation.get('turn')}: "
        f"ranked {len(rankings)} pairs | "
        f"excluded {len(excluded)} ineffective pairs",
        flush=True
    )

    blocked = [
        (action_id, item.get("move"), item["v8_failed"])
        for action_id, item in {**a, **b}.items()
        if item.get("v8_failed")
    ]

    if blocked:
        print(f"[V10 BATTLE] Blocked actions: {blocked}", flush=True)

    print(
        f"[V10 BATTLE] Top pair: {best['action_pair']} "
        f"{best['actions']} | score={best['score']} | "
        f"base={best['base_score']} | "
        f"recoil={best['recoil_cost']} | "
        f"risk={best['interruption_cost']}",
        flush=True
    )

    print(
        f"[V10 BATTLE] Top 3 pairs: "
        f"{[(r['action_pair'], r['score']) for r in rankings[:3]]}",
        flush=True
    )

    def build(answer):

        from examples.llm.base import InvalidChoice

        selected_id = answer.get("action_pair")

        if selected_id not in allowed:
            raise InvalidChoice("Invalid V8 action pair")

        payload = original.build(answer)

        selected = next(
            r for r in rankings
            if r["action_pair"] == selected_id
        )

        print(
            f"[V10 BATTLE] Selected score={selected['score']} | "
            f"top score={best['score']}",
            flush=True
        )

        return payload

    def fallback():

        return original.build({
            "action_pair": best["action_pair"]
        })

    return replace(
        original,
        prompt={
            **prompt,
            "pokemon_a_actions": compact_actions(a),
            "pokemon_b_actions": compact_actions(b),
            "legal_action_pairs": allowed,
            "v10_guidance": V8_GUIDANCE,
            "top_joint_action_pairs": rankings[:8]
        },
        schema=object_schema({
            "action_pair": {
                "type": "string",
                "enum": allowed
            }
        }),
        build=build,
        fallback=fallback
    )



def targeted_friendly_fire(action):

    if action.get("type") != "move":
        return False

    target = action.get("target")

    if not isinstance(target, int) or target >= 0:
        return False

    move_id = normalize(action.get("move"))

    # Pollen Puff is a legitimate healing move
    # when intentionally targeted at an ally.

    if move_id == "pollenpuff":
        return False

    move = get_move(move_id) or {}

    category = str(

        action.get("category")
        or move.get("category")
        or ""

    ).upper()

    return category in {
        "PHYSICAL",
        "SPECIAL"
    }
