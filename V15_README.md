# V15 — integrated Pokémon agent

Requires the existing Pokémon project (pokemon branch), including V8, V9 and V10 modules. The bundle adds files only; it does not replace or modify earlier agents. The support module is adapted from the teammate's supplied `pokemon_support.py`. No Ace Trainer implementation is incorporated into V15. The optional comparison wrapper imports the existing local Ace bridge only when requested.

## Install and validate

From the project root, with its existing virtual environment active:

```bash
unzip -n ~/Downloads/pokemon_v15.zip -d .
python -m agent.pokemon_test_v15
python -m agent --check-tournament --agent agent.pokemon_v15
```

The offline test exercises synthetic sequencing and recorded draft, team preview and battle requests; it does not need model calls. Fix failures before starting a live test. A live integration test is still necessary. The new modules were syntax-compiled, and the synthetic sequencing checks were exercised using mocked dependencies. The full replay suite has not been executed in the actual local project environment.

## Test comparisons (only Testing)

```bash
V15_SEAT=0 V15_OPPONENT=ace python -m agent --match --agent agent.pokemon_compare_v15
V15_SEAT=1 V15_OPPONENT=ace python -m agent --match --agent agent.pokemon_compare_v15
V15_SEAT=0 V15_OPPONENT=v8 python -m agent --match --agent agent.pokemon_compare_v15
```

Create each dashboard match with both seats set to Mine (self-hosted). Stop the prior process before changing seat or opponent. Count only fresh completed matches. Ace Trainer must already have a working code-only bridge. Comparison mode is explicitly not for tournament matches.

## Architecture and limitations

- Draft: V10's compatibility-aware variant of the V7 ranker, with a near-best shortlist.
- Preview: V8's lineup rankings shortlist up to six candidate lead pairs. For each completed candidate, approximate one-turn simulation evaluates all 15 opposing lead pairs, including entry weather/terrain and Intimidate; mixed base and simulated score chooses lineups. A time budget can reduce the number of fully evaluated lead pairs.
- Battle: V10's damage distributions, teammate support heuristics, bounded opposing action hypotheses, three deterministic damage quantiles, sequential action execution, HP and knockout utility, lower-tail penalty, and legal action validation. Explicit handling of forced replacements, switches into known threats, Protect, Fake Out, Helping Hand, redirection, speed control, common status and support moves. An LLM chooses among near-best ranked alternatives; fallback uses the best legal alternative.
- No exact simulator: hypotheses use known/revealed information only and cannot know unrevealed opposing reserves or exact unknown sets. Damage samples, joint probabilities, future support weights, repeated Protect odds, contact flags, switch-entry effects, status, dynamic field/stat/item effects, and unusual move/ability interactions are approximations. Does not run multi-turn lookahead. Damage and opponent response estimates are not calibrated probabilities of winning. Tunable weights are provisional, not empirically optimized. Board simulation may hit its soft time budget; the code logs partial evaluations and explicit fallbacks. Neither improved win rate nor tournament readiness is established.
- Log markers: `[V15 DRAFT]`, `[V15 PREVIEW]`, `[V15 OPPONENT]`, `[V15 BATTLE]`, `[V15 FALLBACK]`. Review fallback logs and actual submitted payloads. The LLM's explanation is not authoritative.
