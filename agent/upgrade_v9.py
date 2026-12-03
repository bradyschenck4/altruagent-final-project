
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PENDING = {}


def read(name):
    return (ROOT / name).read_text()


def patch(source, old, new):
    if source.count(old) != 1:
        raise RuntimeError(
            f"Expected exactly one occurrence of {old!r}; "
            "no files changed."
        )
    return source.replace(old, new, 1)


def stage(name, source):
    compile(source, name, "exec")
    PENDING[name] = source


# ==================================================
# 1. IMPROVE THE CORE DAMAGE FORMULA
# ==================================================

core = read("pokemon_damage.py")

core = patch(
    core,
    'or move_id in SPECIAL_MOVES',
    'or (move_id in SPECIAL_MOVES and move_id not in {"bodypress", "foulplay"})'
)

core = patch(
    core,
    '"atk" if physical else "spa"',
    '"def" if move_id == "bodypress" else ("atk" if physical else "spa")'
)

core = patch(
    core,
    '    attack = estimate_stat(\n        attacker,',
    '    attack_source = defender if move_id == "foulplay" else attacker\n'
    '    attack = estimate_stat(\n        attack_source,'
)

core = patch(
    core,
    '        attacker.get("boosts") or {}\n    ).get(attack_key, 0)',
    '        attack_source.get("boosts") or {}\n    ).get(attack_key, 0)'
)

core = patch(
    core,
    '    if critical:\n',
    '''    bypass = ability in {"moldbreaker", "teravolt", "turboblaze"} or move_id in {"sunsteelstrike", "moongeistbeam", "photongeyser"}

    if normalize(defender.get("ability")) == "unaware" and not bypass:
        attack_boost = 0

    if ability == "unaware":
        defense_boost = 0

    if critical:
'''
)

# Correct the Ruin ability mappings.

core = patch(
    core,
    '("spa", "beadsofruin")',
    '("spa", "vesselofruin")'
)

core = patch(
    core,
    '("spd", "vesselofruin")',
    '("spd", "beadsofruin")'
)

core = patch(
    core,
    '            attack_key == key\n',
    '            ("atk" if physical else "spa") == key\n'
)

# Account for held items and offensive abilities.

core = patch(
    core,
    '    base_damage = floor(',
    '''    item = normalize(attacker.get("item"))
    defender_item = normalize(defender.get("item"))

    if physical and item == "choiceband":
        attack *= 1.5

    if not physical and item == "choicespecs":
        attack *= 1.5

    if physical and ability in {"hugepower", "purepower"}:
        attack *= 2

    if physical and ability == "guts" and normalize(attacker.get("status")) not in {"", "none", "healthy"}:
        attack *= 1.5

    if defense_key == "spd" and defender_item == "assaultvest":
        defense *= 1.5

    base_damage = floor('''
)

stage("pokemon_damage_core_v9.py", core)


# ==================================================
# 2. FIX WEATHER AND SPEED CONDITION HANDLING
# ==================================================

turn = read("pokemon_turn.py")

turn = patch(
    turn,
    '    if isinstance(conditions, dict):\n        conditions = conditions.keys()',
    '''    if isinstance(conditions, str):
        conditions = [conditions]
    elif isinstance(conditions, dict):
        conditions = conditions.keys()'''
)

stage("pokemon_turn_v9.py", turn)


# ==================================================
# 3. CREATE THE SHARED V9 DAMAGE ESTIMATOR
# ==================================================

damage = read("pokemon_damage_v8.py")

damage = patch(
    damage,
    'from agent.pokemon_damage import (\n    estimate_damage as estimate_damage_v3,',
    'from agent.pokemon_damage_core_v9 import (\n    estimate_damage as estimate_damage_v3,'
)

damage = patch(
    damage,
    'from agent.pokemon_turn import MOVE_DATABASE',
    'from agent.pokemon_turn_v9 import MOVE_DATABASE, has_condition'
)

damage = patch(
    damage,
    '    metrics = estimate_damage_v3(',
    '''    # Include known Ruin abilities in draft and lineup estimates.

    active = [
        p
        for key in ("active_pokemon", "opponent_active_pokemon")
        for p in observation.get(key, [])
        if isinstance(p, dict) and p and not p.get("fainted")
    ]

    active = [
        {**p, "ability": known_ability(p, cards)}
        for p in active
    ]

    active += [
        p for p in (attacker, defender)
        if not any(
            normalize(identity(p)) == normalize(identity(q))
            for q in active
        )
    ]

    obs = {
        **observation,
        "active_pokemon": active,
        "opponent_active_pokemon": []
    }

    metrics = estimate_damage_v3('''
)

damage = patch(
    damage,
    '''        observation,
        cards,
        spread=spread,
        own_target=own_target,
        include_pmf=True
    )''',
    '''        obs,
        cards,
        spread=spread,
        own_target=own_target,
        include_pmf=True
    )'''
)

damage = patch(
    damage,
    '''    result = adjust_distribution(
        metrics,
        modifier,
        reasons
    )''',
    '''    extra, extra_reasons = field_modifier(
        move, attacker, defender, observation, cards, metrics
    )

    result = adjust_distribution(
        metrics,
        modifier * extra,
        reasons + extra_reasons
    )'''
)

damage += '''


# ==================================================
# 6. GROUNDED POKEMON
# ==================================================

def grounded(pokemon, observation, cards):

    if (
        has_field(observation, "gravity")
        or normalize(pokemon.get("item")) == "ironball"
    ):
        return True

    return (
        "flying" not in {
            normalize(t) for t in pokemon.get("types", [])
        }
        and known_ability(pokemon, cards) != "levitate"
        and normalize(pokemon.get("item")) != "airballoon"
    )


# ==================================================
# 7. WEATHER, TERRAIN AND HELD ITEMS
# ==================================================

def field_modifier(
    move, attacker, defender, observation, cards, metrics
):

    move_id = normalize(move.get("id"))
    typ = metrics["effective_move_type"]
    category = move.get("category")
    weather = observation.get("weather")

    item = normalize(attacker.get("item"))
    target_item = normalize(defender.get("item"))

    target_types = {
        normalize(t)
        for t in defender.get("types", [])
    }

    modifier = 1.0
    reasons = []

    def apply(value, reason):
        nonlocal modifier
        modifier *= value
        reasons.append(reason)

    # Type immunities.

    if metrics["type_multiplier"] == 0:
        return 0.0, ["type immunity"]

    if (
        typ == "ground"
        and target_item == "airballoon"
        and not has_field(observation, "gravity")
    ):
        return 0.0, ["air balloon"]

    active = [
        p
        for key in ("active_pokemon", "opponent_active_pokemon")
        for p in observation.get(key, [])
        if isinstance(p, dict)
        and p
        and not p.get("fainted")
    ]

    weather_suppressed = any(
        known_ability(p, cards) in {"cloudnine", "airlock"}
        for p in active + [attacker, defender]
    )

    # Weather modifiers.

    if not weather_suppressed:

        if any(
            has_condition(weather, w)
            for w in ("rain", "raindance")
        ):

            if typ in {"water", "fire"}:
                apply(
                    1.5 if typ == "water" else 0.5,
                    "rain"
                )

        if any(
            has_condition(weather, w)
            for w in ("sun", "sunnyday")
        ):

            if typ in {"water", "fire"}:
                apply(
                    1.5 if typ == "fire" else 0.5,
                    "sun"
                )

        special_defense = (
            category == "SPECIAL"
            and move_id not in {
                "psyshock", "psystrike", "secretsword"
            }
        )

        if (
            has_condition(weather, "sandstorm")
            and "rock" in target_types
            and special_defense
        ):
            apply(2 / 3, "sand special defense")

        if (
            any(
                has_condition(weather, w)
                for w in ("snow", "snowscape")
            )
            and "ice" in target_types
            and not special_defense
        ):
            apply(2 / 3, "snow defense")

    # Terrain damage boosts.

    if grounded(attacker, observation, cards):

        for field, boosted_type in (
            ("electricterrain", "electric"),
            ("grassyterrain", "grass"),
            ("psychicterrain", "psychic")
        ):

            if (
                has_field(observation, field)
                and typ == boosted_type
            ):
                apply(1.3, field)

    if grounded(defender, observation, cards):

        if (
            has_field(observation, "mistyterrain")
            and typ == "dragon"
        ):
            apply(0.5, "misty terrain")

        if (
            has_field(observation, "grassyterrain")
            and move_id in {
                "earthquake", "bulldoze", "magnitude"
            }
        ):
            apply(0.5, "grassy terrain")

        # Psychic Terrain prevents opposing priority moves.

        own = any(
            normalize(identity(defender)) == normalize(identity(p))
            for p in observation.get("active_pokemon", [])
        )

        attacker_own = any(
            normalize(identity(attacker)) == normalize(identity(p))
            for p in observation.get("active_pokemon", [])
        )

        if (
            own != attacker_own
            and has_field(observation, "psychicterrain")
            and move.get("priority", 0) > 0
        ):
            return 0.0, ["psychic terrain priority immunity"]

    # Held-item damage modifiers.

    if item == "lifeorb":
        apply(1.3, "life orb")

    elif (
        item == "expertbelt"
        and metrics["type_multiplier"] > 1
    ):
        apply(1.2, "expert belt")

    elif item == "muscleband" and category == "PHYSICAL":
        apply(1.1, "muscle band")

    elif item == "wiseglasses" and category == "SPECIAL":
        apply(1.1, "wise glasses")

    return modifier, reasons
'''

stage("pokemon_damage_v9.py", damage)


# ==================================================
# 4. IMPROVE LINEUP OPTIMIZATION
# ==================================================

lineup = read("pokemon_lineup_v9.py")

lineup = patch(
    lineup,
    'from agent.pokemon_damage_v8 import estimate_damage',
    'from agent.pokemon_damage_v9 import estimate_damage, known_ability'
)

lineup = patch(
    lineup,
    'from agent.pokemon_turn import (',
    'from agent.pokemon_turn_v9 import ('
)

lineup = patch(
    lineup,
    'def best_attack(attacker, defender, cards):',
    '''def best_attack(
    attacker, defender, cards, observation=None, own=True
):

    observation = observation or {}'''
)

lineup = patch(
    lineup,
    '        attacker, {}, cards, True',
    '        attacker, observation, cards, own'
)

lineup = patch(
    lineup,
    '        defender, {}, cards, False',
    '        defender, observation, cards, not own'
)

lineup = patch(
    lineup,
    '            defender,\n            {},\n            cards,',
    '            defender,\n            observation,\n            cards,'
)

lineup = patch(
    lineup,
    '''                lead_matchup(
                    leads,
                    enemies,
                    matrix
                )''',
    '''                contextual_lead_matchup(
                    leads, enemies, profiles, cards
                )'''
)

lineup += '''


# ==================================================
# 12. CONTEXTUAL LEAD MATCHUPS
# ==================================================

def contextual_lead_matchup(
    leads, enemies, profiles, cards
):

    # Build a hypothetical four-Pokemon opening board.

    board = {
        p: {
            **profiles[p],
            "boosts": dict(
                profiles[p].get("boosts") or {}
            ),
            "ability": known_ability(profiles[p], cards)
        }

        for p in (*leads, *enemies)
    }

    # Simulate entry Intimidate.

    for group, opposing in (
        (leads, enemies),
        (enemies, leads)
    ):

        n = sum(
            board[p]["ability"] == "intimidate"
            for p in opposing
        )

        if not n:
            continue

        for p in group:

            target = board[p]
            ability = target["ability"]

            if (
                ability in {
                    "clearbody",
                    "whitesmoke",
                    "fullmetalbody",
                    "innerfocus",
                    "oblivious",
                    "owntempo",
                    "scrappy",
                    "hypercutter"
                }
                or normalize(target.get("item")) == "clearamulet"
            ):
                continue

            if ability in {
                "contrary",
                "guarddog",
                "defiant"
            }:

                target["boosts"]["atk"] = min(6, n)

            else:

                target["boosts"]["atk"] = max(-6, -n)

                if ability == "competitive":
                    target["boosts"]["spa"] = min(6, 2 * n)

    # Weather-setting abilities.

    weather_map = {
        "drizzle": "raindance",
        "drought": "sunnyday",
        "sandstream": "sandstorm",
        "snowwarning": "snow"
    }

    terrain_map = {
        "electricsurge": "electricterrain",
        "grassysurge": "grassyterrain",
        "psychicsurge": "psychicterrain",
        "mistysurge": "mistyterrain"
    }

    weather = {
        weather_map[p["ability"]]
        for p in board.values()
        if p["ability"] in weather_map
    }

    terrain = {
        terrain_map[p["ability"]]
        for p in board.values()
        if p["ability"] in terrain_map
    }

    # If setters conflict, do not assume which wins.

    observation = {
        "active_pokemon": [
            board[p] for p in leads
        ],

        "opponent_active_pokemon": [
            board[p] for p in enemies
        ],

        "weather": (
            next(iter(weather))
            if len(weather) == 1
            else []
        ),

        "fields": (
            list(terrain)
            if len(terrain) == 1
            else []
        )
    }

    # Calculate all eight directed attack matchups
    # using the entire opening battlefield.

    matrix = {}

    for a in leads:

        for b in enemies:

            matrix[a, b] = best_attack(
                board[a],
                board[b],
                cards,
                observation,
                True
            )

            matrix[b, a] = best_attack(
                board[b],
                board[a],
                cards,
                observation,
                False
            )

    return lead_matchup(
        leads,
        enemies,
        matrix
    )
'''

stage("pokemon_lineup_v9.py", lineup)


# ==================================================
# 5. UPDATE DRAFTING
# ==================================================

draft = read("pokemon_draft_v9.py")

draft = patch(
    draft,
    'from agent.pokemon_turn import effective_speed',
    'from agent.pokemon_turn_v9 import effective_speed'
)

stage("pokemon_draft_v9.py", draft)


# ==================================================
# 6. IMPROVE BATTLE OPTIMIZATION
# ==================================================

battle = read("pokemon_battle_v8.py")

battle = patch(
    battle,
    'from agent.pokemon_damage_v8 import (',
    'from agent.pokemon_damage_v9 import ('
)

battle = patch(
    battle,
    'from agent.pokemon_turn import (',
    'from agent.pokemon_turn_v9 import ('
)

# Increase the influence of potential interruption.

battle = patch(
    battle,
    'INTERRUPTION_WEIGHT = 0.35',
    'INTERRUPTION_WEIGHT = 0.60'
)

# Account for Make It Rain's Special Attack reduction.

battle = patch(
    battle,
    '    "hammerarm": 1\n',
    '    "hammerarm": 1,\n    "makeitrain": 1\n'
)

# Account for Life Orb recoil.

battle = patch(
    battle,
    '        item["expected_recoil_fraction"] = recoil_fraction',
    '''        if (
            any(m["expected_hp_damage"] > 0 for m in estimates)
            and normalize(attacker.get("item")) == "lifeorb"
            and known_ability(attacker, cards)
            not in {"magicguard", "sheerforce"}
        ):

            recoil_fraction += (
                0.10 * move.get("accuracy", 1.0)
            )

        item["expected_recoil_fraction"] = recoil_fraction'''
)

# Evaluate execution-adjusted damage distributions.

battle = patch(
    battle,
    '''    result = score_action_pair(
        pair_id, a, b
    )''',
    '''    result = score_action_pair(
        pair_id, a, b
    )

    adjusted = score_action_pair(
        pair_id,
        execution_adjusted(a),
        execution_adjusted(b)
    )'''
)

# Remove the original interruption penalty so it
# is not counted twice.

battle = patch(
    battle,
    '''        base_score
        - RECOIL_WEIGHT * recoil
        - INTERRUPTION_WEIGHT * interruption''',
    '''        adjusted["score"]
        - RECOIL_WEIGHT * recoil'''
)

battle = patch(
    battle,
    '        "base_score": base_score,',
    '''        "base_score": base_score,
        "execution_adjusted_score": adjusted["score"],'''
)

battle = (
    battle
    .replace("v8_doubles_choice", "v9_doubles_choice")
    .replace("[V8]", "[V9 BATTLE]")
    .replace(
        "Use the V8 joint action rankings.",
        "Use the V9 joint action rankings. "
        "Weather, terrain, items and possible "
        "interruption are partially modeled."
    )
    .replace('"v8_guidance"', '"v9_guidance"')
)

battle += '''


# ==================================================
# 9. EXECUTION-ADJUSTED DAMAGE DISTRIBUTIONS
# ==================================================

def execution_adjusted(action):

    # Conservative incoming threats are not calibrated
    # opponent-choice probabilities.

    risk = max(
        0.0,
        min(
            1.0,
            action.get("early_ko_probability", 0.0)
        )
    )

    survive = 1.0 - INTERRUPTION_WEIGHT * risk

    estimates = []

    for m in action.get("damage_estimates", []):

        if "damage_pmf" not in m:
            continue

        pmf = [
            [d, p * survive]
            for d, p in m["damage_pmf"]
        ]

        # Probability that the attack never executes.

        pmf.append([0, 1 - survive])

        estimates.append({

            **m,

            "damage_pmf": pmf,

            "expected_hp_damage": (
                m["expected_hp_damage"] * survive
            ),

            "expected_hp_fraction_removed": (
                m["expected_hp_fraction_removed"] * survive
            ),

            "approx_ko_probability": (
                m["approx_ko_probability"] * survive
            )
        })

    return {
        **action,
        "damage_estimates": estimates
    }
'''


# ==================================================
# 7. ADD MORE DETAILED BATTLE LOGGING
# ==================================================

battle = patch(
    battle,
    '    a = enrich_actions_v8(',
    '''    print(

        "[V9 BOARD]",

        {
            key: [
                {
                    "species": identity(p),
                    "hp": p.get("current_hp_fraction"),
                    "ability": p.get("ability"),
                    "item": p.get("item"),
                    "boosts": p.get("boosts")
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

stage("pokemon_battle_v9.py", battle)


# ==================================================
# 8. CONNECT THE NEW BATTLE ADAPTER
# ==================================================

entry = read("pokemon_v9.py")

entry = patch(
    entry,
    'from agent.pokemon_battle_v8 import v8_doubles_choice',
    'from agent.pokemon_battle_v9 import v9_doubles_choice'
)

entry = patch(
    entry,
    'return v8_doubles_choice(',
    'return v9_doubles_choice('
)

stage("pokemon_v9.py", entry)


# ==================================================
# 9. ADD LINEUP COMPUTATION TIMING
# ==================================================

preview = read("pokemon_preview_v9.py")

preview = patch(
    preview,
    'from dataclasses import replace',
    'from dataclasses import replace\nfrom time import perf_counter'
)

preview = patch(
    preview,
    '        rankings = rank_lineups(',
    '        started = perf_counter()\n        rankings = rank_lineups('
)

preview = patch(
    preview,
    '        if not rankings:',
    '''        print(
            f"[V9 LINEUP] Computation: "
            f"{perf_counter() - started:.3f} seconds",
            flush=True
        )

        if not rankings:'''
)

preview = patch(
    preview,
    'Prioritize the V6 lineup rankings over the',
    'Prioritize the V9 lineup rankings over the'
)

stage("pokemon_preview_v9.py", preview)


# ==================================================
# 10. GENERATE MECHANICS UNIT TESTS
# ==================================================

stage("pokemon_test_v9_mechanics.py", '''
from math import isclose
from time import perf_counter

from agent.pokemon_lineup_v9 import (
    pokemon_profile,
    contextual_lead_matchup
)

from agent.pokemon_damage_v9 import estimate_damage

from agent.pokemon_turn_v9 import (
    get_move,
    has_condition
)

from agent.pokemon_battle_v9 import execution_adjusted


cards = {}


def p(species, **kw):

    result = pokemon_profile(
        {"species": species}, cards
    )

    assert result is not None, species

    return {**result, **kw}


def hit(move, a, d, obs=None):

    r = estimate_damage(
        get_move(move),
        a,
        d,
        obs or {},
        cards,
        include_pmf=True
    )

    assert r is not None, move

    assert isclose(
        sum(x[1] for x in r["damage_pmf"]),
        1.0,
        abs_tol=1e-8
    )

    return r["expected_hp_damage"]


a = p("arcanine", ability="intimidate", item="")
d = p("cresselia", ability="levitate", item="")


# Test 1: Immunities.

assert hit(
    "highhorsepower", p("irontreads"), d
) == 0

assert hit(
    "fakeout", a, p("fluttermane")
) == 0

print("PASS: Immunities")


# Test 2: Weather.

neutral = hit("flamethrower", a, d)

assert hit(
    "flamethrower", a, d,
    {"weather": "sunnyday"}
) > neutral

assert hit(
    "flamethrower", a, d,
    {"weather": "raindance"}
) < neutral

print("PASS: Weather")


# Test 3: Held items.

assert hit(
    "flamethrower",
    {**a, "item": "choicespecs"},
    d
) > neutral

assert hit(
    "flamethrower",
    a,
    {**d, "item": "assaultvest"}
) < neutral

print("PASS: Held items")


# Test 4: Ruin abilities.

assert hit(
    "flamethrower", a, d,
    {
        "active_pokemon": [
            p("chiyu", ability="beadsofruin")
        ]
    }
) > neutral

assert hit(
    "flamethrower", a, d,
    {
        "active_pokemon": [
            p("tinglu", ability="vesselofruin")
        ]
    }
) < neutral

print("PASS: Ruin abilities")


# Test 5: Body Press and Foul Play.

b = p("archaludon", ability="stamina")

assert hit(
    "bodypress",
    {**b, "boosts": {"def": 2}},
    d
) > hit("bodypress", b, d)

assert hit(
    "foulplay",
    a,
    {**d, "boosts": {"atk": 2}}
) > hit("foulplay", a, d)

print("PASS: Special move calculations")


# Test 6: Weather condition strings.

assert has_condition(
    "raindance", "raindance"
)

print("PASS: Weather condition handling")


# Test 7: Unaware.

assert hit(
    "moonblast",
    p("fluttermane", boosts={"spa": 2}),
    p("dondozo", ability="unaware")
) == hit(
    "moonblast",
    p("fluttermane"),
    p("dondozo", ability="unaware")
)

print("PASS: Unaware")


# Test 8: Execution-adjusted distributions.

r = estimate_damage(
    get_move("flamethrower"),
    a,
    d,
    {},
    cards,
    include_pmf=True
)

new = execution_adjusted({
    "early_ko_probability": 1.0,
    "damage_estimates": [r]
})["damage_estimates"][0]

assert (
    new["expected_hp_damage"]
    < r["expected_hp_damage"]
)

assert isclose(
    sum(x[1] for x in new["damage_pmf"]),
    1.0,
    abs_tol=1e-8
)

print("PASS: Execution-adjusted distributions")


# Test 9: Joint lead calculations.

profiles = {

    x["species"]: x

    for x in [
        p("chiyu", moves=["heatwave"]),
        p("incineroar", moves=["flareblitz"]),
        p("fluttermane", moves=["moonblast"]),
        p("baxcalibur", moves=["glaiverush"])
    ]
}

t = perf_counter()

result = contextual_lead_matchup(
    ("chiyu", "incineroar"),
    ("fluttermane", "baxcalibur"),
    profiles,
    cards
)

assert set(result) == {
    "offense",
    "incoming",
    "advantage"
}

print("PASS: Joint lead calculations")

print(
    "Lead matchup:",
    result,
    "seconds:",
    round(perf_counter() - t, 4)
)

print("V9 directional mechanics tests passed.")
''')


# ==================================================
# 11. WRITE ALL UPDATED FILES
# ==================================================

# No edits occur until every patch and syntax
# check above succeeds.

for name, source in PENDING.items():

    (ROOT / name).write_text(source)

    print("Updated", name)


print("\\nV9 upgrade complete.")
print("Run python -m agent.pokemon_test_v9_mechanics")
