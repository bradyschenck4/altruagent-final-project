"""Our Werewolf agent, built on the starter's LLM agent (examples/llm_agent.py).

    python -m agent --match --agent agent.werewolf_agent
    python -m agent --tournament --agent agent.werewolf_agent

What it adds for Werewolf (every other game falls through to the starter agent):
- Small prompts: instead of the raw game state it sends the observation text,
  a "facts" block computed in code (roles of the dead, wolves left, who voted
  for whom, who claimed seer) and the whole discussion tagged by day. Keeps us
  under Groq's free-tier token limits.
- Strategy from agent/werewolf_strategy.md in the system prompt.
- Rate-limit handling: waits and retries on HTTP 429 instead of failing.
- Optional second model for chat (OPENAI_CHAT_MODEL) so chat and votes use
  separate per-model rate limits.
- Legal-action checks: no Abstain on day votes, and a wolf never gets its own
  allies as vote options. The LLM still picks the target.
- Saves a few raw states to logs/state_samples.jsonl so we can check formats.

.env settings: OPENAI_API_KEY, OPENAI_MODEL, OPENAI_BASE_URL (as before), plus
optional OPENAI_CHAT_MODEL and OPENAI_REASONING_EFFORT (low/medium/high).
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
import time
from pathlib import Path

import httpx
from dotenv import load_dotenv

import examples.llm_agent as base
from examples.llm.base import Choice
from examples.llm.providers import DEFAULT_OPENAI_BASE_URL, DEFAULT_OPENAI_MODEL, ProviderError

STRATEGY_FILE = Path(__file__).with_name("werewolf_strategy.md")
SAMPLE_FILE = Path("logs") / "state_samples.jsonl"
SAMPLES_PER_GAME = 12
OBSERVATION_CHARS = 4000
DISCUSSION_CHARS = 5000


# -- model provider -------------------------------------------------------------

class RetryingProvider:
    """OpenAI-compatible chat completions (Groq, OpenAI, Gemini...) with strict
    JSON output, that waits and retries on rate limits (HTTP 429) and server
    errors. The key only goes in the Authorization header, never in logs."""

    def __init__(self, api_key: str, model: str, base_url: str, *, reasoning_effort: str | None,
                 max_wait: float = 40.0, log=print) -> None:
        self.model = model
        self._effort = reasoning_effort
        self._max_wait = max_wait
        self._log = log
        self._http = httpx.Client(base_url=base_url.rstrip("/"),
                                  headers={"Authorization": f"Bearer {api_key}"}, timeout=60.0)

    def __repr__(self) -> str:
        return f"RetryingProvider(model={self.model!r})"

    def complete_structured(self, messages, schema_name, schema, *, timeout=None, max_wait=None):
        body = {
            "model": self.model,
            "messages": messages,
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": schema_name, "strict": True, "schema": schema}},
        }
        if self._effort:
            body["reasoning_effort"] = self._effort
        extra = {"timeout": timeout} if timeout is not None else {}
        budget = self._max_wait if max_wait is None else max_wait
        if timeout is not None:  # a game with a clock (Pokemon): never wait past it
            budget = min(budget, max(timeout - 5.0, 0.0))
        waited, delay = 0.0, 2.0
        while True:
            try:
                response = self._http.post("/chat/completions", json=body, **extra)
                status = response.status_code
            except httpx.HTTPError as exc:
                response, status = None, type(exc).__name__
            if status == 200:
                break
            retryable = status == 429 or (isinstance(status, int) and status >= 500) or response is None
            if not retryable:
                raise ProviderError(f"model request failed (HTTP {status})")
            pause = delay
            if response is not None:
                try:
                    pause = max(delay, float(response.headers.get("retry-after", delay)))
                except ValueError:
                    pass
            if waited + pause > budget:
                raise ProviderError(f"model request failed (HTTP {status}, gave up after {waited:.0f}s of retries)")
            self._log(f"[ww] rate limited / server busy (HTTP {status}) on {self.model}, retrying in {pause:.0f}s")
            time.sleep(pause)
            waited += pause
            delay = min(delay * 2, 16.0)
        try:
            message = response.json()["choices"][0]["message"]
            data = json.loads(message.get("content") or "")
        except (ValueError, KeyError, IndexError, TypeError):
            raise ProviderError("the model's reply was not valid JSON") from None
        if not isinstance(data, dict):
            raise ProviderError("the model's reply was not a JSON object")
        return data


def _provider(model: str, *, max_wait: float) -> RetryingProvider:
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY is not set: add it to the starter's .env.")
    effort = os.environ.get("OPENAI_REASONING_EFFORT") or ("low" if "gpt-oss" in model else None)
    return RetryingProvider(api_key, model, os.environ.get("OPENAI_BASE_URL") or DEFAULT_OPENAI_BASE_URL,
                            reasoning_effort=effort, max_wait=max_wait)


# -- reading the game state -----------------------------------------------------

def _players(state) -> tuple[dict[int, str], dict[str, int]]:
    by_seat, by_name = {}, {}
    for p in state.raw.get("players") or []:
        if isinstance(p, dict) and isinstance(p.get("position"), int):
            name = str(p.get("name") or f"Player{p['position']}")
            by_seat[p["position"]] = name
            by_name[name] = p["position"]
            by_name[f"Player{p['position']}"] = p["position"]
    return by_seat, by_name


def _seat(value, by_name) -> int | None:
    """A seat number from a display name, 'PlayerN', or an int."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    text = str(value)
    if text in by_name:
        return by_name[text]
    match = re.fullmatch(r"(?:Player)?(\d+)", text.strip())
    return int(match.group(1)) if match else None


def _role(observation: str) -> str:
    match = re.search(r"role\s*[:=]?\s*(?:is\s+)?(?:a\s+|the\s+)?(werewolf|wolf|seer|villager)", observation, re.I)
    if not match:
        return "unknown"
    word = match.group(1).lower()
    return "wolf" if word in ("wolf", "werewolf") else word


def _votes(vote_history, by_name) -> list[tuple[int, int, int | None]]:
    """Normalise vote_history into (day, voter_seat, target_seat or None for abstain).
    The exact server format isn't documented, so accept the likely shapes."""
    out = []

    def add(day, voter, target):
        v = _seat(voter, by_name)
        if v is None:
            return
        t = None if target is None or str(target).lower() in ("abstain", "none", "") else _seat(target, by_name)
        out.append((int(day) if str(day).isdigit() else 0, v, t))

    def entry(day, item):
        if isinstance(item, dict):
            day = item.get("day", day)
            votes = item.get("votes", item.get("ballots"))
            if isinstance(votes, dict):
                for voter, target in votes.items():
                    add(day, voter, target)
                return
            if isinstance(votes, list):
                for v in votes:
                    entry(day, v)
                return
            voter = next((item[k] for k in ("voter", "from", "player", "by") if k in item), None)
            target = next((item[k] for k in ("target", "vote", "for", "votee", "choice") if k in item), None)
            if voter is not None:
                add(day, voter, target)
                return
            for voter, target in item.items():  # plain {voter: target}
                if voter not in ("day", "result", "eliminated", "tally"):
                    add(day, voter, target)
        elif isinstance(item, list):
            for i in item:
                entry(day, i)

    if isinstance(vote_history, dict):
        for day, item in vote_history.items():
            entry(day, item)
    elif isinstance(vote_history, list):
        for i, item in enumerate(vote_history, start=1):
            entry(i, item)
    return out


class Game:
    """What we know about one match, rebuilt from each state."""

    def __init__(self) -> None:
        self.allies: set[int] = set()
        self.role = "unknown"
        self.discussion_rows: list[dict] = []

    def facts(self, state) -> dict:
        by_seat, by_name = _players(state)
        me = state.raw.get("your_position")
        gs = state.raw.get("game_state") or {}
        obs = state.observation or ""
        if self.role == "unknown":
            self.role = _role(obs)
        sub_phase = gs.get("phase")

        # learn roles from the actions we are offered
        options = {_seat(a.action_id, by_name) for a in state.legal_actions if (a.label or "") != "Abstain"}
        alive = {s for s in (_seat(n, by_name) for n in gs.get("alive") or []) if s is not None}
        if sub_phase == "night_wolf" and state.legal_actions:
            self.role = "wolf"
            self.allies = {s for s in alive - options if s != me}
        elif sub_phase == "night_seer" and state.legal_actions:
            self.role = "seer"
        if self.role == "wolf" and not self.allies:
            for line in obs.splitlines():  # e.g. "Fellow wolves: Player3, Player9"
                if re.search(r"wolf|wolves|pack", line, re.I) and not re.search(r"killed|eliminated|died|dead|voted", line, re.I):
                    self.allies |= {int(n) for n in re.findall(r"Player(\d+)", line)} - {me}
        allies_alive = sorted(self.allies & alive) if alive else sorted(self.allies)

        dead = []
        dead_role: dict[int, str] = {}
        voted_out: set[int] = set()
        for d in gs.get("dead") or []:
            if isinstance(d, dict):
                s = _seat(d.get("player"), by_name)
                role = str(d.get("role") or "?").lower()
                role = "wolf" if "wolf" in role else role
                if s is not None:
                    dead_role[s] = role
                    if d.get("cause") == "vote":
                        voted_out.add(s)
                dead.append(f"P{s} day{d.get('day')} {d.get('cause')} -> {role}")

        checks = {}
        found = re.search(r"Your investigations:\s*(.+)", obs)
        if found:
            for seat_txt, result in re.findall(r"Player(\d+) is (\w+)", found.group(1)):
                checks[int(seat_txt)] = "wolf" if "wolf" in result.lower() else result.lower()

        n = len(by_seat) or len(alive) + len(dead)
        wolves_total = 2 if n <= 11 else 3 if n <= 15 else 4
        wolves_dead = sum(1 for r in dead_role.values() if r == "wolf")
        wolves_left = max(wolves_total - wolves_dead, 0)

        votes = _votes(gs.get("vote_history"), by_name)
        record: dict[int, list[str]] = {}
        bad: dict[int, int] = {}
        good: dict[int, int] = {}
        for day, voter, target in votes:
            if target is None:
                record.setdefault(voter, []).append(f"d{day}:abstain")
                continue
            tag = dead_role.get(target)
            record.setdefault(voter, []).append(f"d{day}:P{target}" + (f"({tag})" if tag else ""))
            if target not in voted_out:
                continue
            if tag == "wolf":
                good[voter] = good.get(voter, 0) + 1
            elif tag in ("villager", "seer"):
                bad[voter] = bad.get(voter, 0) + 1

        claim = re.compile(r"\b(i am|i'm|im|as)( the)? seer\b|\bmy (investigation|check|result)|"
                           r"\bi (checked|investigated|inspected|looked at)\b|"
                           r"\bi (already )?know (?:P|Player\s?)\d+ is\b|\b(?:not|haven't been|hasn't been) (?:yet )?investigated\b|"
                           r"\b(?:P|Player\s?)\d+ is (?:a |the )?(?:confirmed |cleared )?villager\b|\b(?:P|Player\s?)\d+ is (?:a )?confirmed wolf\b", re.I)
        claim_rows = [m for m in self.discussion_rows if m["to"] == "all" and claim.search(m["text"])]
        seer_claims = sorted({int(m["from"][1:]) for m in claim_rows})
        claimed_wolf_on_me = sorted({m["from"] for m in claim_rows if re.search(r"wolf", m["text"], re.I)
                                     and re.search(rf"\b(?:P|Player\s?){me}\b", m["text"], re.I)})

        others = sorted(s for s in alive if s != me)

        # today's chat pressure: which living players are being named as suspects / vote targets
        today = gs.get("day")
        pressure: dict[int, int] = {}
        raw_mentions: dict[int, int] = {}  # includes style-only noise: bots often vote on it
        on_me: list[str] = []
        accuse = re.compile(r"vote|wolf|suspic|suspect|eliminat|lynch|lying|liar|sus\b|out\b", re.I)
        for row in self.discussion_rows:
            if row.get("day") != today or row["to"] != "all" or not accuse.search(row["text"]):
                continue
            sender = int(row["from"][1:])
            named = {int(x) for x in re.findall(r"\b(?:P|Player\s?)(\d+)\b", row["text"], re.I)}
            if me in named:
                on_me.append(row["from"])
            for t in named & alive - {sender}:
                raw_mentions[t] = raw_mentions.get(t, 0) + 1
            if is_noise(row["text"]):
                continue  # "they're quiet" style suspicion doesn't count as pressure
            for t in named & alive - {sender}:
                pressure[t] = pressure.get(t, 0) + 1
        # one short line per living player who has voted (keeps the prompt small)
        alive_summary = {}
        for s in others:
            if record.get(s):
                alive_summary[f"P{s}"] = (" ".join(record[s]) + f" | voted out villagers:{bad.get(s, 0)}"
                                          + f" wolves:{good.get(s, 0)}")
        facts = {
            "you": f"P{me}", "your_role": self.role, "day": gs.get("day"), "sub_phase": sub_phase,
            "table_size": n, "alive_count": len(alive),
            "wolves_at_start_estimate": wolves_total, "wolves_left_estimate": wolves_left,
            "alive": [f"P{s}" for s in sorted(alive)],
            "dead": dead, "seer_claims_in_chat": [f"P{s}" for s in seer_claims],
            "vote_record_of_living_players": alive_summary,
        }
        mine = [r["text"] for r in self.discussion_rows if r.get("day") == today and r["from"] == f"P{me}" and r["to"] == "all"]
        my_targets = []
        for text in mine:
            for x in re.findall(r"\b(?:P|Player\s?)(\d+)\b", text, re.I):
                if int(x) in alive and int(x) != me and f"P{x}" not in my_targets:
                    my_targets.append(f"P{x}")
        if my_targets:
            facts["players_you_accused_today"] = my_targets
        if seer_claims:
            facts["likely_seer_signals"] = [f"{m['from']}: {m['text'][:160]}" for m in claim_rows[-4:]]
            piling = sorted({r["from"] for r in self.discussion_rows if r.get("day") == today and r["to"] == "all"
                             and any(re.search(rf"\b(?:P|Player\s?){c}\b", r["text"], re.I) for c in seer_claims)
                             and accuse.search(r["text"]) and int(r["from"][1:]) not in seer_claims})
            if piling:
                facts["players_attacking_a_likely_seer_today"] = piling
        if pressure:
            ranked = sorted(pressure.items(), key=lambda kv: -kv[1])
            facts["todays_chat_pressure"] = {f"P{t}": n for t, n in ranked[:6]}
        if on_me:
            facts["players_accusing_you_today"] = sorted(set(on_me))
        if self.role == "wolf" and claimed_wolf_on_me:
            facts["you_are_exposed"] = (
                f"{', '.join(claimed_wolf_on_me)} claimed a Seer result calling YOU a wolf. If you do nothing you "
                "will be voted out. Counter-claim now: say YOU are the real Seer and that you checked "
                f"{claimed_wolf_on_me[0]}: WOLF, so they are lying to frame you. Stay calm and confident, "
                f"and vote for {claimed_wolf_on_me[0]}.")
        if self.role == "wolf":
            facts["your_fellow_wolves_alive"] = [f"P{s}" for s in allies_alive]
            facts["wolf_secrecy"] = ("Never reveal in public chat that you or your allies are wolves. "
                                     "Do not say 'my ally', do not name your allies as suspects or defend them hard.")
        if checks:
            wolves_alive = [f"P{s}" for s, r in checks.items() if r == "wolf" and s in alive]
            facts["your_investigations"] = {f"P{s}": r + ("" if s in alive else " (dead)") for s, r in checks.items()}
            facts["living_wolves_you_found"] = wolves_alive
            facts["living_players_not_yet_investigated"] = [f"P{s}" for s in others if s not in checks]
            if wolves_alive:
                facts["seer_priority"] = (f"You KNOW {', '.join(wolves_alive)} is a wolf and alive. Say it clearly in chat "
                                          "with all your results and vote for them. Dead players no longer matter.")
            if not wolves_alive and not seer_claims:
                facts["seer_priority"] = ("No living wolf found yet. Keep your Seer role hidden for now (the wolves "
                                          "would kill you tonight). Don't push a random player: back the suspect "
                                          "with the strongest reasons in chat.")
            pushed_cleared = [t for t in others if checks.get(t) == "villager"
                              and any(re.search(rf"\b(?:P|Player\s?){t}\b", r["text"], re.I)
                                      for r in self.discussion_rows if r.get("day") == today and r["to"] == "all"
                                      and r["from"] != f"P{me}" and accuse.search(r["text"]))]
            if pushed_cleared and not wolves_alive:
                names = ", ".join(f"P{t}" for t in pushed_cleared)
                facts["seer_priority"] = (f"{names} is being accused today, but YOU checked them: villager. Losing them "
                                          "helps the wolves. Steer the vote away: in chat, argue clearly against "
                                          f"eliminating {names} and point the table at a better suspect. If the vote is "
                                          f"still landing on {names}, claim Seer with your results to save them.")
            if wolves_alive and len(wolves_alive) >= wolves_left:
                facts["seer_priority"] = facts.get("seer_priority", "") + " These are all the wolves left."
        if wolves_left and len(alive) - wolves_left - wolves_left <= 2:
            facts["warning"] = "Wolves are close to parity: a wrong elimination today could lose the game."

        # check each seer claim's stated results against the roles revealed so far
        claim_check: dict[str, list[str]] = {}
        claim_wolf_targets: dict[int, int] = {}
        contradicted: set[int] = set()
        result_pats = [
            re.compile(r"(?:P|Player\s?)(\d+)\s*(?:is|was|=|:|-)\s*(?:a |an |the )?(?:confirmed |cleared )?"
                       r"(villager|wolf|werewolf|innocent|good)\b", re.I),
            re.compile(r"(?:investigated|checked|inspected)\s+(?:P|Player\s?)(\d+)[^.;]{0,25}?"
                       r"(?:they are|they're|he is|she is|is|was|:)\s*(?:a |an )?(villager|wolf|werewolf|innocent|good)\b", re.I),
        ]
        claim_clears: dict[int, int] = {}
        for m in claim_rows:
            c = int(m["from"][1:])
            found_results = {r for pat in result_pats for r in pat.findall(m["text"])}
            for seat_txt, word in found_results:
                t = int(seat_txt)
                if t == c:
                    continue
                said = "wolf" if "wolf" in word.lower() else "villager"
                truth = dead_role.get(t)
                truth = "villager" if truth == "seer" else truth
                note = f"said P{t} {said}"
                if truth:
                    ok = truth == said
                    note += f" -> revealed {truth} {'(consistent)' if ok else '(CONTRADICTED: likely lying)'}"
                    if not ok:
                        contradicted.add(c)
                elif said == "wolf" and t in alive:
                    claim_wolf_targets[t] = c
                elif t in alive:
                    claim_clears[t] = c
                if note not in claim_check.setdefault(f"P{c}", []):
                    claim_check[f"P{c}"].append(note)
        if claim_check:
            facts["seer_claim_check"] = claim_check

        if self.role == "wolf" and me in contradicted:
            facts.pop("you_are_exposed", None)
            facts["your_claim_is_contradicted"] = (
                "A revealed role now contradicts your Seer claim, so the table can see it was false. Don't repeat or "
                "defend that result. Shift the discussion to concrete vote-record points against a villager, and if "
                "pressed, say briefly that you misread the situation, then move on.")

        # situation-specific leads computed from the record (suggestions, the model decides)
        credible_claims = [c for c in seer_claims if c not in contradicted and c in alive]
        reveal_at = {3: 8, 2: 6, 1: 5}.get(min(wolves_left, 3), 0) if wolves_left else 0
        if (self.role == "seer" and checks and not facts.get("living_wolves_you_found")
                and len(alive) <= reveal_at):
            facts["seer_priority"] = (f"Only {len(alive)} players alive with ~{wolves_left} wolves left: it's time to "
                                      "claim Seer and put ALL your results on the table so the village can use them.")
        if self.role == "seer" and len(set(on_me)) >= 2 and not facts.get("living_wolves_you_found"):
            facts["seer_priority"] = (f"You are being accused by {', '.join(sorted(set(on_me)))}. Claim Seer now with ALL "
                                      "your results; if you are voted out, your information dies with you.")
        if self.role != "wolf":
            named_wolves = [f"P{t}" for t, c in claim_wolf_targets.items() if c in credible_claims or c not in contradicted]
            if named_wolves and self.role != "seer":
                facts["strong_lead"] = (f"A seer claim that the record has not contradicted names {', '.join(named_wolves)} "
                                        "as a wolf. Unless you have hard evidence against the claimant, this is the "
                                        "best target today.")
        if self.role == "seer":
            cand = [t for t in others if t not in checks]
            def inv_score(t):
                return (2 * bad.get(t, 0) + pressure.get(t, 0) + (3 if t in contradicted else 0)
                        + (2 if f"P{t}" in facts.get("players_attacking_a_likely_seer_today", []) else 0)
                        + (1 if t in seer_claims else 0))
            ranked_inv = sorted(cand, key=lambda t: -inv_score(t))[:3]
            if ranked_inv:
                facts["suggested_investigations"] = [f"P{t}" for t in ranked_inv]
        if self.role == "wolf":
            non_allies = [t for t in others if t not in self.allies]
            seerish = [t for t in non_allies if t in seer_claims]
            accusers = sorted({int(x[1:]) for x in on_me if int(x[1:]) in alive} - self.allies)
            kill = seerish + [t for t in sorted(non_allies, key=lambda t: -good.get(t, 0)) if t not in seerish
                              and pressure.get(t, 0) == 0][:2]
            if kill:
                facts["wolf_kill_suggestions"] = [f"P{t}" for t in dict.fromkeys(kill)][:3]
            blend = [t for t in sorted(non_allies, key=lambda t: -raw_mentions.get(t, 0)) if raw_mentions.get(t, 0) > 0]
            if raw_mentions:
                top_t, top_n = max(raw_mentions.items(), key=lambda kv: kv[1])
                facts["table_target_today"] = f"P{top_t} (named {top_n}x today, all messages counted)"
                if top_t in self.allies and top_n >= 3:
                    facts["ally_in_danger"] = (f"The table is converging on your ally P{top_t}. If you can't realistically "
                                               "move the majority, vote with the table (it makes you look like a "
                                               "villager); don't argue for them.")
            others_alive = len(alive) - wolves_left
            if wolves_left and wolves_left >= others_alive - 1 and others_alive > wolves_left:
                facts["win_now"] = ("If a villager is eliminated today, wolves reach parity and win immediately. "
                                    "Back the villager the table is already closest to eliminating; if the table "
                                    "is on your ally instead, compare: can you swing enough votes to save them?")
            if blend:
                facts["blend_in_vote_suggestion"] = (f"P{blend[0]} is today's most-pushed non-ally: voting with that "
                                                     "majority keeps you hidden, unless you can push a likely Seer out.")
            if accusers:
                facts["your_accusers"] = [f"P{t}" for t in accusers]

        # an evidence-based suspicion ranking (code's best guess; pressure counts for little)
        if self.role != "wolf":
            score: dict[int, float] = {}
            attackers = {int(x[1:]) for x in facts.get("players_attacking_a_likely_seer_today", [])}
            for t in others:
                if self.role == "seer" and checks.get(t) == "villager":
                    continue
                v = 2.0 * bad.get(t, 0) - 2.0 * good.get(t, 0) + 0.3 * pressure.get(t, 0)
                v += 2.0 if t in attackers else 0
                v += 3.0 if t in contradicted else 0
                if t in claim_wolf_targets and claim_wolf_targets[t] not in contradicted:
                    v += 4.0
                if self.role == "seer" and checks.get(t) == "wolf":
                    v += 10.0
                if t in seer_claims and t not in contradicted:
                    v -= 2.0
                if t in claim_clears and claim_clears[t] not in contradicted:
                    v -= 2.0
                score[t] = v
            ranked = sorted(score.items(), key=lambda kv: -kv[1])[:5]
            if ranked and ranked[0][1] > 0:
                facts["evidence_ranking"] = {f"P{t}": round(v, 1) for t, v in ranked}
        return facts

    def suspicion(self, seat: int, facts: dict) -> int:
        ranking = facts.get("evidence_ranking") or {}
        if f"P{seat}" in ranking:
            return ranking[f"P{seat}"]
        line = facts.get("vote_record_of_living_players", {}).get(f"P{seat}", "")
        found = re.search(r"villagers:(\d+) wolves:(\d+)", line)
        return 0 if not found else 2 * int(found.group(1)) - 2 * int(found.group(2))


# -- the agent ------------------------------------------------------------------

class WerewolfAgent(base.LLMAgent):
    def __init__(self, provider, chat_provider, strategy: str, **kwargs) -> None:
        super().__init__(provider, **kwargs)
        self._chat_provider = chat_provider
        self._strategy = strategy.strip()
        self._game = Game()
        self._samples = 0
        self._opened_day = None
        self._model_msgs: dict = {}
        self._message_calls = int(os.environ.get("WW_MESSAGE_CALLS") or 2)
        self._logged: set[int] = set()

    # remember every message, tagged by day
    def _remember(self, state) -> None:
        day = (state.raw.get("game_state") or {}).get("day")
        for message in state.new_messages:
            if message.index in self._seen_messages:
                continue
            self._seen_messages.add(message.index)
            if not (message.content or "").strip():
                continue  # a "terminate" (done talking), not a chat
            row = {"day": day, "from": f"P{message.sender}",
                   "to": [f"P{r}" for r in message.recipients] or "all", "text": message.content}
            self._transcript.append(row)
            self._game.discussion_rows.append(row)

    def choose_message(self, state, context):
        """First chance each day, before anyone else has spoken: post a short
        opener instead of ending our turn (ending = silent all day) or spending
        a model call with nothing to react to. The model handles every reply."""
        if (context.game_type or "") == "werewolf":
            self._remember(state)
            day = (state.raw.get("game_state") or {}).get("day")
            if day != self._opened_day:
                self._opened_day = day
                me = f"P{state.raw.get('your_position')}"
                spoken = [r for r in self._transcript if r.get("day") == day and r["from"] != me]
                try:
                    facts = self._game.facts(state)
                except Exception:
                    facts = {}
                urgent = facts.get("living_wolves_you_found") or facts.get("you_are_exposed")
                if not spoken and not urgent:
                    text = OPENERS[(day or 1) % len(OPENERS)]
                    self._log(f"[ww {me}] message (opener, no model call): {text}")
                    return base.SendMessage(text)
        # model calls per day: wolves need extra for private coordination, the seer
        # for answering pushes; villagers keep it lean to save tokens
        extra = 1  # everyone gets one more chance to answer accusations later in the window
        base.MESSAGE_REQUESTS_PER_ROUND = self._message_calls + extra
        return super().choose_message(state, context)

    def _log_chat(self) -> None:
        for i, row in enumerate(self._transcript):
            if i in self._logged:
                continue
            self._logged.add(i)
            to = "" if row["to"] == "all" else f" -> {','.join(row['to'])} (private)"
            self._log(f"[chat] D{row['day']} {row['from']}{to}: {row['text']}")

    # legal-action checks: drop Abstain on day votes, never offer a wolf its allies
    def _action_choice(self, state) -> Choice:
        if not _is_werewolf(state):
            return super()._action_choice(state)
        actions = list(state.legal_actions)
        sub_phase = (state.raw.get("game_state") or {}).get("phase")
        facts = self._game.facts(state)
        if sub_phase == "day_vote":
            no_abstain = [a for a in actions if (a.label or "") != "Abstain"]
            actions = no_abstain or actions
            if self._game.role == "wolf":
                # never vote an ally, unless that ally is clearly the table's top target
                # (then joining in makes us look innocent)
                _, by_name = _players(state)
                doomed = set()
                if facts.get("ally_in_danger"):
                    found = re.match(r"P(\d+)", facts.get("table_target_today", ""))
                    if found:
                        doomed = {int(found.group(1))}
                not_ally = [a for a in actions if _seat(a.action_id, by_name) not in self._game.allies - doomed]
                actions = not_ally or actions
        choice = base._discrete_choice(actions)
        if sub_phase == "day_vote" and len(actions) > 1:  # better fallback than "first seat"
            _, by_name = _players(state)
            ranked = sorted(actions, key=lambda a: -self._game.suspicion(_seat(a.action_id, by_name) or -1, facts))
            choice.fallback = lambda: ranked[0]
        return choice

    def choose_action(self, state, context):
        result = super().choose_action(state, context)
        summary = getattr(result, "reasoning_summary", None)
        if (context.game_type or "") == "werewolf" and self._game.role == "wolf" and summary:
            named = [s for s in self._game.allies if re.search(rf"\b(?:P|Player\s?){s}\b", summary, re.I)]
            if LEAK.search(summary) or named or re.search(r"\bally|allies|kill\b|\bmy side\b|\bmy team\b|against me|"
                                                           r"\bfake claim|\bmy claim\b", summary, re.I):
                result = base.WithReasoning(result.action, "Decided from today's discussion and the vote record.")
        return result

    def _ask(self, choice, state, context, *, counter):
        if (context.game_type or "") != "werewolf":
            return super()._ask(choice, state, context, counter=counter)
        self._sample(state)
        if choice.kind != "message":
            self._log_chat()  # so the log shows what everyone said before each move
        try:
            facts = self._game.facts(state)
        except Exception as exc:  # never let analysis bugs cost a move
            self._log(f"[ww] facts failed ({type(exc).__name__}: {exc}); sending raw state")
            facts = {"raw_state": base._state_json(state)[:6000]}
        self._log(f"[ww P{context.seat_position}] {choice.kind}: role={facts.get('your_role')} day={facts.get('day')} "
                  f"wolves_left~{facts.get('wolves_left_estimate')} allies={facts.get('your_fellow_wolves_alive', '-')}")
        is_chat = choice.kind == "message"
        if is_chat and self._game.role == "wolf":
            alive_names = (state.raw.get("game_state") or {}).get("alive") or []
            _, by_name = _players(state)
            living = {_seat(n, by_name) for n in alive_names}
            choice = _guard_wolf_chat(choice, (self._game.allies & living) if living else self._game.allies)
        if is_chat:
            choice = _guard_repeats(choice, [r["text"] for r in self._transcript
                                             if r["from"] == f"P{context.seat_position}"
                                             and r.get("day") == (state.raw.get("game_state") or {}).get("day")])
        if is_chat:
            # the first model message of the day must actually say something: ending
            # here would leave us silent all day and unable to answer accusations
            day = (state.raw.get("game_state") or {}).get("day")
            if self._model_msgs.get(day, 0) == 0:
                schema = json.loads(json.dumps(choice.schema))
                schema["properties"]["decision"]["enum"] = ["send"]
                prompt = dict(choice.prompt)
                prompt["instructions"] = (prompt.get("instructions", "") + " This time you must send one message: "
                                          "your current best suspect by seat with one concrete reason from facts "
                                          "(or, on Day 1 with no evidence, a short neutral read without accusing "
                                          "anyone for being quiet). If someone accused you, answer them first.")
                choice = dataclasses.replace(choice, schema=schema, prompt=prompt)
            self._model_msgs[day] = self._model_msgs.get(day, 0) + 1
        provider = self._chat_provider if is_chat else self._provider
        messages = [
            {"role": "system", "content": f"{base._SYSTEM_PROMPT}\n\nHow to play Werewolf (your strategy):\n{self._strategy}"},
            {"role": "user", "content": json.dumps({
                "game_type": "werewolf", "your_seat": context.seat_position, "decision": choice.kind,
                **choice.prompt,
                "facts": facts,
                "observation": _clip_middle(state.observation or "", OBSERVATION_CHARS),
                "discussion": _discussion(self._transcript, DISCUSSION_CHARS, me=f"P{context.seat_position}"),
            }, ensure_ascii=False, default=str)},
        ]
        max_wait = 25.0 if is_chat else 45.0  # chat window is ~2 min; votes time out after ~2 min idle
        for attempt in range(1, base.MAX_ATTEMPTS + 1):
            setattr(self, counter, getattr(self, counter) + 1)
            try:
                answer = provider.complete_structured(messages, choice.kind, choice.schema, max_wait=max_wait)
                return choice.build(answer), answer
            except (ProviderError, base.InvalidChoice) as exc:
                self._log(f"[llm] {choice.kind}: invalid model response (attempt {attempt}/{base.MAX_ATTEMPTS}): {exc}")
                messages.append({"role": "user", "content": f"That answer was invalid: {exc}. Answer again using only the given options."})
        return None, None

    def _sample(self, state) -> None:
        """Save a few raw states so we can check the server's formats."""
        if self._samples >= SAMPLES_PER_GAME:
            return
        self._samples += 1
        try:
            SAMPLE_FILE.parent.mkdir(exist_ok=True)
            if SAMPLE_FILE.exists() and SAMPLE_FILE.stat().st_size > 3_000_000:
                return
            with SAMPLE_FILE.open("a", encoding="utf-8") as f:
                f.write(json.dumps(state.raw, ensure_ascii=False, default=str) + "\n")
        except OSError:
            pass


# short, low-key first messages: staying silent gets you suspected, but sounding
# like you're running the discussion does too (bots accuse "steering")
OPENERS = [
    "No solid read on anyone yet. Checking yesterday's votes against the revealed roles before I pick.",
    "Here. No strong read yet, I'll go with a concrete reason over who's quiet.",
    "Still reading. I'll weigh votes and revealed roles, then pick.",
]

LEAK = re.compile(r"\b(my|fellow|our|other) (ally|allies|partner|teammate|pack|wolf|wolves|wolf partner)\b"
                  r"|\bwe wolves\b|\bi(?:'|’)?m (?:a |the )?(?:were)?wolf\b|\bi am (?:a |the )?(?:were)?wolf\b", re.I)


def _guard_wolf_chat(choice: Choice, allies: set[int]) -> Choice:
    """Code check on a wolf's public messages: refuse ones that give the team
    away, so the model is asked again. Private messages to an ally are fine."""
    build = choice.build

    def checked(answer):
        value = build(answer)
        if value is base.TERMINATE_MESSAGING:
            return value
        if value.recipients and set(value.recipients) <= allies:
            return value
        text = value.content
        named = [s for s in allies if re.search(rf"\b(?:P|Player\s?){s}\b", text, re.I)]
        if LEAK.search(text) or named:
            raise base.InvalidChoice("that public message gives away that you or your ally are wolves "
                                     f"(it mentions {'your ally ' + str(named) if named else 'your team'}). "
                                     "Write a message that blends in as a villager, or end your turn.")
        return value

    return dataclasses.replace(choice, build=checked)


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def _guard_repeats(choice: Choice, earlier: list[str]) -> Choice:
    """Refuse a public message that mostly repeats one we already sent today."""
    if not earlier:
        return choice
    build = choice.build

    def checked(answer):
        value = build(answer)
        if value is base.TERMINATE_MESSAGING or value.recipients:
            return value
        new = _words(value.content)
        for old in earlier:
            prev = _words(old)
            if new and prev and len(new & prev) / len(new | prev) > 0.6:
                raise base.InvalidChoice("that message repeats what you already said today. Say something new "
                                         "(answer a new point, give a new reason, or respond to someone) or end your turn.")
        return value

    return dataclasses.replace(choice, build=checked)


def _is_werewolf(state) -> bool:
    return state.raw.get("game_type") == "werewolf" or "game_state" in state.raw and "vote_history" in (state.raw.get("game_state") or {}) \
        or bool(re.search(r"werewolf", state.observation or "", re.I))


def _clip_middle(text: str, limit: int) -> str:
    """Keep the start (role, private info) and the end (latest events)."""
    if len(text) <= limit:
        return text
    head = limit // 3
    return text[:head] + "\n...(earlier record cut)...\n" + text[-(limit - head):]


LOW_INFO = re.compile(r"quiet|silent|silence|(?:haven'?t|hasn'?t|not)\s+(?:been\s+)?(?:spoken|said|contribut|talk|shar)|"
                      r"evasive|nervous|eager|steer|dominat|lead(?:ing)? the (?:discussion|conversation)|holding back|"
                      r"spoken (?:much|little)|said (?:much|little)|repeating|odd on day|seem(?:s)? (?:off|odd|weird)|"
                      r"feels? off|hiding something|vote patterns? (?:is|are) unclear|voting (?:is|seems) unclear|"
                      r"without (?:any )?evidence|no evidence|shifting blame|accusing others|\bwierd\b|\bweird\b", re.I)
EVIDENCE = re.compile(r"\bvoted\b|\bvote for\b|\bvoting for\b|revealed|turned out|innocent|villager|confirmed|"
                      r"claim|checked|investigat|\bseer\b|contradict|\blied\b|lying about|result", re.I)


def is_noise(text: str) -> bool:
    """A suspicion based only on style (quiet, eager, evasive...) with no reference
    to votes, roles, claims or results. Medium bots produce a lot of these."""
    return bool(LOW_INFO.search(text)) and not EVIDENCE.search(text)


def _discussion(rows: list[dict], limit: int, me: str | None = None) -> list[str]:
    """Chat for the model, newest kept first. Style-only suspicions ("they're quiet")
    and repeats are collapsed into one summary line per day; anything mentioning
    you, private messages, and anything citing evidence is kept word for word."""
    lines, noise, seen = [], {}, set()
    for r in rows:
        key = (r["day"], r["from"], r["text"].strip().lower())
        if key in seen:
            continue  # exact repeat
        seen.add(key)
        mentions_me = bool(me) and re.search(rf"\b(?:P|Player\s?){me[1:]}\b", r["text"], re.I)
        if r["to"] == "all" and r["from"] != me and not mentions_me and is_noise(r["text"]):
            day = noise.setdefault(r["day"], {"n": 0, "named": {}})
            day["n"] += 1
            for x in re.findall(r"\b(?:P|Player\s?)(\d+)\b", r["text"], re.I):
                day["named"][f"P{x}"] = day["named"].get(f"P{x}", 0) + 1
            continue
        lines.append((r["day"], f"D{r['day']} {r['from']}" + ("" if r["to"] == "all" else f"->{','.join(r['to'])}(private)")
                      + f": {r['text']}"))
    for day, info in noise.items():
        named = ", ".join(f"{k} x{v}" for k, v in sorted(info["named"].items(), key=lambda kv: -kv[1])[:5])
        summary = (f"D{day} [{info['n']} low-info messages hidden: suspicion based only on quietness/style, "
                   f"not evidence. Named: {named or 'nobody'}]")
        idx = max([i for i, (d, _) in enumerate(lines) if d == day], default=-1) + 1
        lines.insert(idx, (day, summary))
    lines = [text for _, text in lines]
    out, size = [], 0
    for line in reversed(lines):  # newest first until the budget runs out
        size += len(line)
        if size > limit:
            out.append("...(older messages cut)")
            break
        out.append(line)
    return list(reversed(out))


def create_agent() -> WerewolfAgent:
    load_dotenv()
    # model calls per discussion day (the opener is free). Pinned here so a change to
    # examples/llm_agent.py doesn't silently raise our token use.
    base.MESSAGE_REQUESTS_PER_ROUND = int(os.environ.get("WW_MESSAGE_CALLS") or 2)
    model = os.environ.get("OPENAI_MODEL") or DEFAULT_OPENAI_MODEL
    chat_model = os.environ.get("OPENAI_CHAT_MODEL") or model
    strategy = STRATEGY_FILE.read_text(encoding="utf-8")
    return WerewolfAgent(_provider(model, max_wait=45.0), _provider(chat_model, max_wait=25.0), strategy)
