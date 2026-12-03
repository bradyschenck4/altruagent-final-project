
from pathlib import Path

agent = Path(__file__).resolve().parent

def create_version(source, destination, replacements):

    code = (agent / source).read_text()

    for old, new in replacements:
        if old not in code:
            raise ValueError(
                f"Could not find expected code in {source}: {old}"
            )

        code = code.replace(old, new)

    target = agent / destination

    if target.exists():
        raise FileExistsError(target)

    compile(code, str(target), "exec")
    target.write_text(code)

    print(f"Created {destination}")


# 1. Ability-aware lineup calculations

create_version(
    "pokemon_lineup.py",
    "pokemon_lineup_v9.py",
    [
        (
            """from agent.pokemon_damage import (
    estimate_damage,
    estimate_stat,
    normalize
)""",
            """from agent.pokemon_damage import estimate_stat, normalize
from agent.pokemon_damage_v8 import estimate_damage"""
        )
    ]
)


# 2. Ability-aware draft calculations

create_version(
    "pokemon_draft.py",
    "pokemon_draft_v9.py",
    [
        (
            "from agent.pokemon_lineup import",
            "from agent.pokemon_lineup_v9 import"
        )
    ]
)


# 3. Updated lineup agent

create_version(
    "pokemon_v6.py",
    "pokemon_preview_v9.py",
    [
        (
            "from agent.pokemon_lineup import",
            "from agent.pokemon_lineup_v9 import"
        ),
        ("[V6]", "[V9 LINEUP]")
    ]
)


# 4. Updated drafting agent

create_version(
    "pokemon_v7.py",
    "pokemon_selection_v9.py",
    [
        (
            "from agent.pokemon_v6 import",
            "from agent.pokemon_preview_v9 import"
        ),
        (
            "from agent.pokemon_draft import",
            "from agent.pokemon_draft_v9 import"
        ),
        ("[V7]", "[V9 DRAFT]")
    ]
)


# 5. Final V9 agent
# Retain the successful V8 battle adapter.

create_version(
    "pokemon_v8.py",
    "pokemon_v9.py",
    [
        (
            "from agent.pokemon_v7 import",
            "from agent.pokemon_selection_v9 import"
        ),
        (
            "[V8] Pokemon advanced battle agent initialized",
            "[V9] Pokemon integrated optimization agent initialized"
        )
    ]
)


# 6. V9 versus V8 comparison agent

create_version(
    "pokemon_compare_v8.py",
    "pokemon_compare_v9.py",
    [
        ("v8", "v9"),
        ("V8", "V9"),
        ("v7", "v8"),
        ("V7", "V8")
    ]
)

print("\nV9 modules created successfully.")
