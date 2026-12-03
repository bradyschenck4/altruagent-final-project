
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PENDING = {}


def read(name):
    return (ROOT / name).read_text()


def patch(source, old, new):
    if source.count(old) != 1:
        raise RuntimeError(
            f"Expected exactly one occurrence of {old!r}"
        )

    return source.replace(old, new, 1)


def stage(name, source):

    if (ROOT / name).exists():
        raise FileExistsError(name)

    compile(source, name, "exec")
    PENDING[name] = source


# ==================================================
# 1. MULTI-HIT DAMAGE DISTRIBUTIONS
# ==================================================

core = read("pokemon_damage_core_v9.py")

core = patch(
    core,
    'move_id not in {"bodypress", "foulplay"}',
    '''move_id not in {
            "bodypress",
            "foulplay",
            "facade",
            "scaleshot",
            "iciclespear",
            "rockblast",
            "bulletseed",
            "doublehit",
            "dualwingbeat"
        }'''
)

# Facade ignores the usual burn damage penalty.

core = patch(
    core,
    'if physical and burned and ability != "guts"',
    'if physical and burned and ability != "guts" and move_id != "facade"'
)

start = core.index(
    '    hits = (\n'
)

end = core.index(
    '    total = sum(distribution.values())',
    start
)

core = (
    core[:start]
    + '''    # Probability distribution for number of hits,
    # conditional on the attack connecting.

    variable_hit_moves = {
        "scaleshot",
        "iciclespear",
        "rockblast",
        "bulletseed"
    }

    if move_id == "surgingstrikes":

        hit_counts = {3: 1.0}

    elif move_id in {"doublehit", "dualwingbeat"}:

        hit_counts = {2: 1.0}

    elif move_id in variable_hit_moves:

        if ability == "skilllink":

            hit_counts = {5: 1.0}

        elif item == "loadeddice":

            hit_counts = {
                4: 0.50,
                5: 0.50
            }

        else:

            hit_counts = {
                2: 0.35,
                3: 0.35,
                4: 0.15,
                5: 0.15
            }

    else:

        hit_counts = {1: 1.0}

    # Convolve the independent damage rolls
    # for each possible number of hits.

    distribution = Counter()

    conditional = Counter({0: 1.0})

    for n in range(1, max(hit_counts) + 1):

        updated = Counter()

        for damage, probability in conditional.items():

            for roll in rolls:

                updated[damage + roll] += (
                    probability / len(rolls)
                )

        conditional = updated

        if n in hit_counts:

            for damage, probability in conditional.items():

                distribution[damage] += (
                    probability * hit_counts[n]
                )

'''
    + core[end:]
)

stage(
    "pokemon_damage_core_v10.py",
    core
)


# ==================================================
# 2. IMPROVED BATTLE DAMAGE ESTIMATOR
# ==================================================

damage = read("pokemon_damage_v9.py")

damage = patch(
    damage,
    'from agent.pokemon_damage_core_v9 import (',
    'from agent.pokemon_damage_core_v10 import ('
)

damage = patch(
    damage,
    '    metrics = estimate_damage_v3(',
    '''    attacker = {
        **attacker,
        "item": known_item(attacker, cards)
    }

    defender = {
        **defender,
        "item": known_item(defender, cards)
    }

    move = prepare_move(
        move, attacker, observation, cards
    )

    metrics = estimate_damage_v3('''
)

damage += '''


# ==================================================
# 8. IDENTIFY KNOWN HELD ITEMS
# ==================================================

def known_item(pokemon, cards):

    item = pokemon.get("item")

    # An explicit unknown-item marker is different
    # from an item that has already been consumed.

    if normalize(item) != "unknownitem":
        return normalize(item)

    card = cards.get(
        normalize(identity(pokemon)), {}
    )

    return normalize(
        card.get("item")
        or card.get("held_item")
        or item
    )


# ==================================================
# 9. CONDITIONAL MOVE MECHANICS
# ==================================================

def prepare_move(
    move, attacker, observation, cards
):

    move = dict(move)

    move_id = normalize(move.get("id"))

    attacker = {
        **attacker,
        "item": known_item(attacker, cards)
    }

    weather = observation.get("weather")

    active = [

        p

        for key in (
            "active_pokemon",
            "opponent_active_pokemon"
        )

        for p in observation.get(key, [])

        if isinstance(p, dict)
        and p
        and not p.get("fainted")
    ]

    suppressed = any(

        known_ability(p, cards)
        in {"cloudnine", "airlock"}

        for p in active + [attacker]
    )

    rain = (

        not suppressed

        and any(
            has_condition(weather, w)
            for w in ("rain", "raindance")
        )
    )

    sun = (

        not suppressed

        and any(
            has_condition(weather, w)
            for w in ("sun", "sunnyday")
        )
    )

    # Hurricane and Thunder ignore normal
    # accuracy checks in rain.

    if move_id in {"hurricane", "thunder"}:

        if rain:
            move["accuracy"] = 1.0

        elif sun:
            move["accuracy"] = 0.5

    # Blizzard in snow.

    if (

        move_id == "blizzard"

        and not suppressed

        and any(
            has_condition(weather, w)
            for w in ("snow", "snowscape")
        )
    ):

        move["accuracy"] = 1.0

    # Grassy Glide has priority only when
    # the attacker is grounded in Grassy Terrain.

    if move_id == "grassyglide":

        move["priority"] = int(

            grounded(attacker, observation, cards)

            and has_field(
                observation,
                "grassyterrain"
            )
        )

    # Facade doubles its power when the user
    # is burned, poisoned or paralyzed.

    if move_id == "facade":

        status = normalize(
            attacker.get("status")
        )

        if status in {
            "brn", "burn",
            "psn", "poison",
            "tox", "toxic",
            "par", "paralysis"
        }:

            # Assign directly so repeated calls
            # do not double the power again.

            move["base_power"] = 140

    return move
'''

stage(
    "pokemon_damage_v10.py",
    damage
)


# ==================================================
# 3. TEAM COMPATIBILITY
# ==================================================

stage("pokemon_compat_v10.py", '''
from agent.pokemon_damage import normalize


PRIORITY_MOVES = {

    "fakeout",
    "extremespeed",
    "aquajet",
    "iceshard",
    "bulletpunch",
    "machpunch",
    "suckerpunch",
    "shadow_sneak",
    "shadowsneak",
    "quickattack",
    "grassyglide",
    "vacuumwave"
}


TERRAIN_SETTERS = {

    "grassysurge",
    "psychicsurge",
    "electricsurge",
    "mistysurge"
}


WEATHER_SETTERS = {

    "drizzle",
    "drought",
    "sandstream",
    "snowwarning"
}


def move_names(pokemon):

    result = set()

    for move in pokemon.get("moves") or []:

        if isinstance(move, dict):
            move = move.get("id") or move.get("name")

        result.add(normalize(move))

    return result


def compatibility_cost(a, b):

    ability_a = normalize(a.get("ability"))
    ability_b = normalize(b.get("ability"))

    moves_a = move_names(a)
    moves_b = move_names(b)

    cost = 0.0

    # Psychic Terrain can block the partner's
    # priority attacks against grounded enemies.

    if (
        ability_a == "psychicsurge"
        and moves_b & PRIORITY_MOVES
    ):
        cost += 0.10

    if (
        ability_b == "psychicsurge"
        and moves_a & PRIORITY_MOVES
    ):
        cost += 0.10

    # Competing weather and terrain setters.

    if (
        ability_a in TERRAIN_SETTERS
        and ability_b in TERRAIN_SETTERS
        and ability_a != ability_b
    ):
        cost += 0.04

    if (
        ability_a in WEATHER_SETTERS
        and ability_b in WEATHER_SETTERS
        and ability_a != ability_b
    ):
        cost += 0.04

    return cost
''')


# ==================================================
# 4. RESTORE THE V8 LINEUP ARCHITECTURE
# ==================================================

lineup = read("pokemon_lineup.py")

lineup = (
    "from agent.pokemon_compat_v10 import "
    "compatibility_cost\n" + lineup
)

# Keep the original V8 matchup matrix and
# objective function. Add compatibility costs.

lineup = patch(
    lineup,
    '            rankings.append({',
    '''            lead_conflict = compatibility_cost(
                profiles[leads[0]],
                profiles[leads[1]]
            )

            roster_conflict = max(

                compatibility_cost(
                    profiles[a],
                    profiles[b]
                )

                for a, b in combinations(bring, 2)
            )

            conflict_cost = (
                lead_conflict
                + 0.5 * roster_conflict
            )

            score -= conflict_cost

            rankings.append({'''
)

lineup = patch(
    lineup,
    '                "score": round(score, 4),',
    '''                "score": round(score, 4),

                "compatibility_cost": round(
                    conflict_cost, 3
                ),'''
)

stage(
    "pokemon_lineup_v10.py",
    lineup
)


# ==================================================
# 5. RESTORE V8 DRAFTING WITH COMPATIBILITY
# ==================================================

draft = read("pokemon_draft.py")

draft = (
    "from agent.pokemon_compat_v10 import "
    "compatibility_cost\n" + draft
)

draft = patch(
    draft,
    'from agent.pokemon_lineup import (',
    'from agent.pokemon_lineup_v10 import ('
)

draft = patch(
    draft,
    '        rankings.append({',
    '''        conflict = max(

            (
                compatibility_cost(candidate, teammate)

                for teammate in own.values()
            ),

            default=0.0
        )

        score -= 0.5 * conflict

        rankings.append({'''
)

draft = patch(
    draft,
    '            "score": round(score, 4),',
    '''            "score": round(score, 4),

            "compatibility_cost": round(
                0.5 * conflict, 3
            ),'''
)

stage(
    "pokemon_draft_v10.py",
    draft
)


# ==================================================
# 6. CONNECT DRAFTING AND LINEUP MODULES
# ==================================================

preview = read("pokemon_v6.py")

preview = patch(
    preview,
    'from agent.pokemon_lineup import rank_lineups',
    'from agent.pokemon_lineup_v10 import rank_lineups'
)

preview = (
    preview
    .replace("[V6]", "[V10 LINEUP]")
    .replace(
        "Prioritize the V6 lineup rankings",
        "Prioritize the V10 lineup rankings"
    )
)

stage(
    "pokemon_preview_v10.py",
    preview
)


selection = read("pokemon_v7.py")

selection = patch(
    selection,
    'from agent.pokemon_v6 import PokemonAgentV6',
    'from agent.pokemon_preview_v10 import PokemonAgentV6'
)

selection = patch(
    selection,
    'from agent.pokemon_draft import (',
    'from agent.pokemon_draft_v10 import ('
)

selection = (
    selection
    .replace("[V7]", "[V10 DRAFT]")
    .replace(
        "Use the V7 numerical draft rankings",
        "Use the V10 numerical draft rankings"
    )
)

stage(
    "pokemon_selection_v10.py",
    selection
)


# ==================================================
# 7. RESTORE V8 BATTLE OPTIMIZATION
# ==================================================

battle = read("pokemon_battle_v8.py")

battle = patch(
    battle,
    'from agent.pokemon_damage_v8 import (',
    'from agent.pokemon_damage_v10 import ('
)

battle = patch(
    battle,
    '    known_ability,',
    '    known_ability,\n    known_item,\n    prepare_move,'
)

battle = patch(
    battle,
    'from agent.pokemon_turn import (',
    'from agent.pokemon_turn_v9 import ('
)

# Keep the V8 weights:
#
# RECOIL_WEIGHT = 0.80
# INTERRUPTION_WEIGHT = 0.35
# STAT_DROP_WEIGHT = 0.08

battle = patch(
    battle,
    '    "hammerarm": 1\n',
    '    "hammerarm": 1,\n    "makeitrain": 1,\n    "scaleshot": 1\n'
)

# Apply conditional priority and accuracy
# before calculating action values.

battle = patch(
    battle,
    '        item["priority"] = move.get("priority", 0)',
    '''        move = prepare_move(
            move, attacker, observation, cards
        )

        item["priority"] = move.get("priority", 0)'''
)

battle = patch(
    battle,
    '        for move in known_enemy_moves(enemy, cards):',
    '''        for move in known_enemy_moves(enemy, cards):

            move = prepare_move(
                move, enemy, observation, cards
            )'''
)

# Pollen Puff heals allies rather than
# dealing damage to them.

battle = patch(
    battle,
    '        for side, defender in targets:',
    '''        for side, defender in targets:

            if (
                move_id == "pollenpuff"
                and side != "opponent"
            ):
                continue'''
)

# Include Life Orb recoil.

battle = patch(
    battle,
    '        item["expected_recoil_fraction"] = recoil_fraction',
    '''        if (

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

        item["expected_recoil_fraction"] = recoil_fraction'''
)


# ==================================================
# 8. HARD FILTER TARGETED FRIENDLY FIRE
# ==================================================

battle += '''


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
'''

start = battle.index(
    '    allowed = []\n'
)

end = battle.index(
    '    rankings = []\n',
    start
)

battle = (

    battle[:start]

    + '''    original_pairs = list(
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

'''

    + battle[end:]
)


# ==================================================
# 9. UPDATE LLM STRATEGIC GUIDANCE
# ==================================================

battle = (

    battle

    .replace(
        "v8_doubles_choice",
        "v10_doubles_choice"
    )

    .replace(
        "[V8]",
        "[V10 BATTLE]"
    )

    .replace(
        '"v8_guidance"',
        '"v10_guidance"'
    )

    .replace(
        "Use the V8 joint action rankings.",
        """Use the V10 joint action rankings.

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
remaining Pokemon needs to deal damage."""
    )
)


# ==================================================
# 10. BATTLE DIAGNOSTICS
# ==================================================

battle = patch(
    battle,
    '    a = enrich_actions_v8(',
    '''    print(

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

    a = enrich_actions_v8('''
)

stage(
    "pokemon_battle_v10.py",
    battle
)


# ==================================================
# 11. MAIN V10 AGENT
# ==================================================

entry = read("pokemon_v8.py")

entry = patch(
    entry,
    'from agent.pokemon_v7 import PokemonAgentV7',
    'from agent.pokemon_selection_v10 import PokemonAgentV7'
)

entry = patch(
    entry,
    'from agent.pokemon_battle_v8 import v8_doubles_choice',
    'from agent.pokemon_battle_v10 import v10_doubles_choice'
)

entry = patch(
    entry,
    'return v8_doubles_choice(',
    'return v10_doubles_choice('
)

entry = entry.replace(
    "[V8] Pokemon advanced battle agent initialized",
    "[V10] Pokemon hybrid optimization agent initialized"
)

stage(
    "pokemon_v10.py",
    entry
)


# ==================================================
# 12. V10 VS V8 COMPARISON
# ==================================================

comparison = read("pokemon_compare_v9.py")

comparison = (

    comparison

    .replace("pokemon_v9", "pokemon_v10")

    .replace("create_v9", "create_v10")

    .replace("v9_seat", "v10_seat")

    .replace("V9", "V10")
)

stage(
    "pokemon_compare_v10.py",
    comparison
)


# ==================================================
# 13. WRITE ALL NEW MODULES
# ==================================================

# No files are written until all patches
# and syntax checks have succeeded.

for name, source in PENDING.items():

    (ROOT / name).write_text(source)

    print("Created", name)


print("\\nV10 hybrid agent created successfully.")
