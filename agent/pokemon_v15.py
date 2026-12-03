"""V15: team-built integrated Pokémon VGC agent.
The LLM chooses among numerically competitive legal alternatives.
No benchmark opponent code is used in this agent.
"""
from dataclasses import replace
from itertools import combinations
from statistics import mean
from time import perf_counter
from dotenv import load_dotenv

from examples.llm.base import object_schema
from examples.llm_agent import STRUCTURED_ADAPTERS
from examples.llm.providers import provider_from_env
from agent.pokemon_v3 import PokemonAgentV3
from agent.pokemon_v7 import action_species_map
from agent.pokemon_draft_v10 import rank_draft_candidates
from agent.pokemon_lineup import rank_lineups
from agent.pokemon_v2 import v2_doubles_choice, get_slot, identity, living
from agent.pokemon_battle_v10 import targeted_friendly_fire
from agent.pokemon_battle_v8 import v8_doubles_choice
from agent.pokemon_support_v15 import add_support
from agent.pokemon_sim_v15 import Board, profile, predict, evaluate, normalize, effective_speed, PROTECT_MOVES, clamp

DRAFT_MARGIN = .055
LINEUP_MARGIN = .12
BATTLE_MARGIN = .20
MAX_LLM_CHOICES = 6
BATTLE_BUDGET = 8.0
PREVIEW_BUDGET = 18.0
PREVIEW_LEAD_LIMIT = 6


def ensure_card_memory(cards, observation):
    # The first player may have taken a card before this seat sees the pool.
    # Only remember fields publicly available in our observations; never invent sets.
    for p in observation.get('available_cards', []) or []:
        if isinstance(p,dict) and identity(p):cards[normalize(identity(p))]=dict(p)
    for name in ('your_roster','opponent_roster'):
        for p in observation.get(name, []) or []:
            if not isinstance(p,dict) or not identity(p):continue
            key=normalize(identity(p))
            card=cards.setdefault(key,{})
            for field in ('ability','item','moves','nature','level','evs','ivs'):
                value=p.get(field)
                if value and value!='unknown_item' and not card.get(field):card[field]=value


def near_best(rankings,margin,limit=MAX_LLM_CHOICES):
    if not rankings:return []
    return [r for r in rankings if r['score']>=rankings[0]['score']-margin][:limit]


def draft_choice(choice,state,cards):
    obs=dict(state.raw.get('observation') or {})
    rosters=obs.get('rosters') or {};seat=obs.get('current_seat')
    obs['your_roster']=rosters.get(seat,[])
    obs['opponent_roster']=[p for s,roster in rosters.items() if s!=seat for p in roster]
    ranks=rank_draft_candidates(obs,choice.prompt,cards)
    mapping=action_species_map(state,obs)
    if not ranks or not mapping or len(mapping)!=len(state.legal_actions):return choice
    ranked=[]
    for r in ranks:
        ids=[a for a,s in mapping.items() if s==r['species']]
        if ids:ranked.append({**r,'legal_action_ids':ids})
    if not ranked:return choice
    shortlisted=near_best(ranked,DRAFT_MARGIN,4)
    allowed=[aid for row in shortlisted for aid in row['legal_action_ids']]
    best_id=allowed[0]
    print(f'[V15 DRAFT] top: {[(r["species"],r["score"]) for r in ranked[:5]]}; eligible={allowed}',flush=True)
    def build(answer):
        selected=answer.get('action_id')
        if selected not in allowed:
            print(f'[V15 DRAFT] outside shortlist: {selected}; using {best_id}',flush=True)
            selected=best_id
        return choice.build({**answer,'action_id':selected})
    return replace(choice,prompt={**choice.prompt,'numerical_draft_rankings':shortlisted,'v15_guidance':'Choose one of the eligible action IDs. Consider complementary roles, field abilities, priority, and coverage. Use the rankings as primary quantitative support. Scores are heuristics, not win probabilities.','eligible_action_ids':allowed},schema=object_schema({'action_id':{'type':'string','enum':allowed}}),build=build,fallback=lambda:choice.build({'action_id':best_id}))


# Approximate initial weather/terrain and Intimidate using publicly drafted sets.
WEATHER={'drizzle':'raindance','drought':'sunnyday','sandstream':'sandstorm','snowwarning':'snow'}
TERRAIN={'electricsurge':'electricterrain','grassysurge':'grassyterrain','psychicsurge':'psychicterrain','mistysurge':'mistyterrain'}


def opening_board(leads,enemies,profiles,cards):
    groups=[[dict(profiles[n],boosts={}) for n in names] for names in (leads,enemies)]
    for s in (0,1):
        count=sum(p.get('ability')=='intimidate' for p in groups[1-s])
        for p in groups[s]:
            if not count:continue
            ability=p.get('ability')
            if ability in {'clearbody','whitesmoke','fullmetalbody','innerfocus','oblivious','owntempo','scrappy','hypercutter'} or p.get('item')=='clearamulet':continue
            p['boosts']['atk']=count if ability in {'defiant','contrary','guarddog'} else -count
            if ability=='competitive':p['boosts']['spa']=2*count
    # When setters conflict, the slower setter normally activates last.
    setters=sorted(groups[0]+groups[1],key=lambda p:effective_speed(p,{},cards,True) or 0,reverse=True)
    weather=None;terrain=None
    for p in setters:
        weather=WEATHER.get(p.get('ability'),weather)
        terrain=TERRAIN.get(p.get('ability'),terrain)
    return {'active_pokemon':groups[0],'opponent_active_pokemon':groups[1],'weather':weather or {},'fields':{terrain:True} if terrain else {},'side_conditions':{},'opponent_side_conditions':{},'turn':1}


def rank_lineups_v15(obs,prompt,cards):
    start=perf_counter()
    base=rank_lineups(obs,prompt,cards)
    if not base:return []
    profiles={}
    for s,name in enumerate(('your_roster','opponent_roster')):
        for p in obs.get(name,[]) or []:
            q=profile(p,cards,True,s)
            if q:profiles[q['species']]=q
    enemies=[normalize(identity(p)) for p in obs.get('opponent_roster',[]) if living(p)]
    if len(enemies)!=6 or any(x not in profiles for x in enemies):return base
    enemy_pairs=list(combinations(enemies,2));lead_sets=[]
    for r in base:
        leads=tuple(sorted(normalize(p) for p in r['leads']))
        if leads not in lead_sets:lead_sets.append(leads)
    results={}
    for leads in lead_sets[:PREVIEW_LEAD_LIMIT]:
        values=[]
        for foe in enemy_pairs:
            if perf_counter()-start>PREVIEW_BUDGET:break
            board=Board(opening_board(leads,foe,profiles,cards),cards,preview=True)
            options=board.pairs(0,limit=5)
            scenarios=predict(board,options,max_scenarios=4,preview=True)
            v=max(evaluate(board,pair,scenarios,preview=True)[0] for pair in options)
            values.append(v)
        # Never compare a complete lead assessment with a cherry-picked partial assessment.
        if len(values)!=len(enemy_pairs):break
        values.sort();results[leads]=(mean(values),mean(values[:4]),values[0])
    if not results:
        print('[V15 PREVIEW] simulation budget exhausted before full lead assessment; using base ranking',flush=True)
        return base
    ranked=[]
    for r in base:
        leads=tuple(sorted(normalize(p) for p in r['leads']))
        if leads not in results:continue
        avg,down,worst=results[leads]
        # Preserve V8's reserve/coverage and broad matchup estimate, but give opening-turn
        # performance substantial influence. Normalize simulated utility to comparable units.
        sim_score=.55*avg+.30*down+.15*worst
        score=.55*r['score']+.45*sim_score
        ranked.append({**r,'base_lineup_score':r['score'],'opening_mean':round(avg,3),'opening_downside':round(down,3),'opening_worst':round(worst,3),'score':round(score,4)})
    ranked.sort(key=lambda r:r['score'],reverse=True)
    print(f'[V15 PREVIEW] simulated {len(results)*len(enemy_pairs)} opening matchups in {perf_counter()-start:.2f}s',flush=True)
    return ranked or base


def lineup_choice(choice,state,cards):
    obs=state.raw.get('observation') or {}
    ensure_card_memory(cards,obs)
    ranks=rank_lineups_v15(obs,choice.prompt,cards)
    if not ranks:return choice
    eligible=near_best(ranks,LINEUP_MARGIN,5);top=eligible[0]
    print(f'[V15 PREVIEW] top lineup {top}; eligible={len(eligible)}',flush=True)
    def build(answer):
        bring,leads=answer.get('bring') or [],answer.get('leads') or []
        match=next((r for r in eligible if set(r['bring'])==set(bring) and set(r['leads'])==set(leads)),None)
        if not match:
            print('[V15 PREVIEW] LLM choice outside shortlist; choosing best',flush=True)
            bring,leads=top['bring'],top['leads']
        return choice.build({**answer,'bring':bring,'leads':leads})
    return replace(choice,prompt={**choice.prompt,'top_lineup_configurations':eligible,'v15_guidance':'Choose one complete shortlisted bring/leads combination. Opening values simulate opposing attacks, support, speed and KOs. They are approximate, not probabilities. Choose a lineup with robust offensive and defensive matchups and useful reserves.'},build=build,fallback=lambda:choice.build({'bring':top['bring'],'leads':top['leads']}))


def choose_v15(action,state,cards):
    start=perf_counter()
    original=v2_doubles_choice(action,state)
    prompt=original.prompt
    if not all(k in prompt for k in ('pokemon_a_actions','pokemon_b_actions','legal_action_pairs')):return original
    obs=state.raw.get('observation') or {}
    board=Board(obs,cards)
    # Integrate our teammate's heuristic long-term support scores into the one-turn simulator.
    raw_a=add_support(prompt['pokemon_a_actions'],obs,0,cards)
    raw_b=add_support(prompt['pokemon_b_actions'],obs,1,cards)
    a={k:board.action(0,v,k) for k,v in raw_a.items()};b={k:board.action(1,v,k) for k,v in raw_b.items()}
    all_pairs=[];safe=[];allowed=[]
    for pid in prompt['legal_action_pairs']:
        ka,kb=pid.split('+')
        pair=(a[ka],b[kb]);all_pairs.append((pid,pair))
        if targeted_friendly_fire(raw_a[ka]) or targeted_friendly_fire(raw_b[kb]):continue
        safe.append((pid,pair))
        if raw_a[ka].get('v8_failed') or raw_b[kb].get('v8_failed'):continue
        if any(x.name=='fakeout' and board.expired.get(board.active[x.slot],False) for x in pair):continue
        allowed.append((pid,pair))
    allowed=allowed or safe or all_pairs
    if not allowed:return original
    for x in list(a.values())+list(b.values()):x.prior=board.value(x)
    forced=obs.get('force_switch') or [False,False]
    if isinstance(forced,bool):forced=[forced,forced]
    # A post-KO replacement is not a normal battle turn; do not simulate enemy attacks.
    if any(forced) or all(all(x.kind in {'switch','pass'} for x in pair) for _,pair in allowed):
        ranks=[]
        for pid,pair in allowed:
            v=sum(board.position(x.slot,x.incoming) for x in pair if x.kind=='switch')
            ranks.append({'action_pair':pid,'actions':[x.name for x in pair],'score':round(v,4),'expected':round(v,4),'worst':round(v,4)})
    else:
        allowed.sort(key=lambda item:sum(x.prior for x in item[1]),reverse=True)
        scenarios=predict(board,[p for _,p in allowed],max_scenarios=8)
        print(f'[V15 OPPONENT] {[(tuple(x.name for x in pair),round(w,3)) for pair,w in scenarios]}',flush=True)
        ranks=[]
        # Evaluate strong actions first; promote at least one alternative for each tactical class.
        first=allowed[:8]
        for predicate in (lambda x:x.kind=='switch',lambda x:x.name in PROTECT_MOVES,lambda x:x.name in {'tailwind','trickroom','fakeout','helpinghand','followme','ragepowder'}):
            alt=next((r for r in allowed if any(predicate(x) for x in r[1])),None)
            if alt and alt not in first:first.append(alt)
        queue=first+[r for r in allowed if r not in first]
        for pid,pair in queue:
            if ranks and perf_counter()-start>BATTLE_BUDGET:break
            v,e,w=evaluate(board,pair,scenarios)
            ranks.append({'action_pair':pid,'actions':[x.name for x in pair],'score':round(v,4),'expected':round(e,4),'worst':round(w,4)})
    ranks.sort(key=lambda r:r['score'],reverse=True)
    if not ranks:return original
    eligible=near_best(ranks,BATTLE_MARGIN);ids=[r['action_pair'] for r in eligible];best=ids[0]
    print(f'[V15 BATTLE] Turn {obs.get("turn")}: evaluated {len(ranks)}/{len(allowed)} safe pairs in {perf_counter()-start:.3f}s | top={ranks[:3]}',flush=True)
    # Keep actual server-validated action payloads. The LLM gets only competitive options.
    used_a={pid.split('+')[0] for pid in ids};used_b={pid.split('+')[1] for pid in ids}
    def compact(raw):return {k:v for k,v in raw.items() if k not in {'damage_estimates'}}
    def build(answer):
        pid=answer.get('action_pair')
        if pid not in ids:
            print(f'[V15 BATTLE] rejected {pid}; using {best}',flush=True)
            pid=best
        print(f'[V15 BATTLE] selected {pid}: {next(r for r in eligible if r["action_pair"]==pid)}',flush=True)
        return original.build({'action_pair':pid})
    return replace(original,prompt={**prompt,'pokemon_a_actions':{k:compact(raw_a[k]) for k in used_a},'pokemon_b_actions':{k:compact(raw_b[k]) for k in used_b},'legal_action_pairs':ids,'top_joint_action_pairs':eligible,'v15_guidance':'Choose one eligible pair. The scores approximate the resulting turn after opponent responses, including speed order, protection, flinches, switching, support and knockouts. Favor the highest score, using strategic context for close alternatives. Do not infer a known opponent choice from these hypotheses.'},schema=object_schema({'action_pair':{'type':'string','enum':ids}}),build=build,fallback=lambda:original.build({'action_pair':best}))


def v15_doubles_choice(action,state,cards):
    try:return choose_v15(action,state,cards)
    except Exception as exc:
        # Log every fallback; use the unchanged proven V8 agent rather than forfeit.
        print(f'[V15 FALLBACK] battle {type(exc).__name__}: {exc}',flush=True)
        return v8_doubles_choice(action,state,cards)


class PokemonAgentV15(PokemonAgentV3):
    def _action_choice(self,state):
        obs=state.raw.get('observation') or {}
        ensure_card_memory(self.cards,obs)
        choice=super()._action_choice(state)
        try:
            if state.phase=='draft' and choice.kind=='choose_action':return draft_choice(choice,state,self.cards)
            if choice.kind=='select_lineup':return lineup_choice(choice,state,self.cards)
        except Exception as exc:
            print(f'[V15 FALLBACK] selection {type(exc).__name__}: {exc}',flush=True)
        return choice


def create_agent():
    load_dotenv('.env')
    cards={};adapters=dict(STRUCTURED_ADAPTERS)
    adapters['doubles_turn']=lambda action,state:v15_doubles_choice(action,state,cards)
    print('[V15] Integrated response-aware Pokémon agent initialized',flush=True)
    return PokemonAgentV15(provider_from_env(),adapters=adapters,cards=cards)
