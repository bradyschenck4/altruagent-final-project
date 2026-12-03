"""V15.1: V15 with a small, isolated battle policy update."""
from dataclasses import replace
from time import perf_counter
from dotenv import load_dotenv
from examples.llm.base import object_schema
from examples.llm_agent import STRUCTURED_ADAPTERS
from examples.llm.providers import provider_from_env
from agent.pokemon_v15 import (PokemonAgentV15, near_best, BATTLE_MARGIN, BATTLE_BUDGET, v15_doubles_choice)
from agent.pokemon_v2 import v2_doubles_choice
from agent.pokemon_battle_v10 import targeted_friendly_fire
from agent.pokemon_support_v15 import add_support
from agent.pokemon_sim_v15 import Board, predict, evaluate, PROTECT_MOVES
from agent.pokemon_policy_v15_1 import team_context, protect_penalty, adjusted_score

def choose_v15_1(action,state,cards):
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
        print(f'[V15.1 OPPONENT] {[(tuple(x.name for x in pair),round(w,3)) for pair,w in scenarios]}',flush=True)
        context=team_context(board)
        print(f'[V15.1 POLICY] {context}',flush=True)
        ranks=[]
        # Evaluate strong actions first; promote at least one alternative for each tactical class.
        first=allowed[:8]
        for predicate in (lambda x:x.kind=='switch',lambda x:x.name in PROTECT_MOVES,lambda x:x.name in {'tailwind','trickroom','fakeout','helpinghand','followme','ragepowder'}):
            alt=next((r for r in allowed if any(predicate(x) for x in r[1])),None)
            if alt and alt not in first:first.append(alt)
        queue=first+[r for r in allowed if r not in first]
        for pid,pair in queue:
            if ranks and perf_counter()-start>BATTLE_BUDGET:break
            _,e,w=evaluate(board,pair,scenarios)
            penalty=protect_penalty(board,pair,context,PROTECT_MOVES)
            v=adjusted_score(e,w,penalty,context['risk'])
            ranks.append({'action_pair':pid,'actions':[x.name for x in pair],'score':round(v,4),'expected':round(e,4),'worst':round(w,4),'protect_penalty':round(penalty,3)})
    ranks.sort(key=lambda r:r['score'],reverse=True)
    if not ranks:return original
    eligible=near_best(ranks,BATTLE_MARGIN);ids=[r['action_pair'] for r in eligible];best=ids[0]
    print(f'[V15.1 BATTLE] Turn {obs.get("turn")}: evaluated {len(ranks)}/{len(allowed)} safe pairs in {perf_counter()-start:.3f}s | top={ranks[:3]}',flush=True)
    # Keep actual server-validated action payloads. The LLM gets only competitive options.
    used_a={pid.split('+')[0] for pid in ids};used_b={pid.split('+')[1] for pid in ids}
    def compact(raw):return {k:v for k,v in raw.items() if k not in {'damage_estimates'}}
    def build(answer):
        pid=answer.get('action_pair')
        if pid not in ids:
            print(f'[V15.1 BATTLE] rejected {pid}; using {best}',flush=True)
            pid=best
        print(f'[V15.1 BATTLE] selected {pid}: {next(r for r in eligible if r["action_pair"]==pid)}',flush=True)
        return original.build({'action_pair':pid})
    return replace(original,prompt={**prompt,'pokemon_a_actions':{k:compact(raw_a[k]) for k in used_a},'pokemon_b_actions':{k:compact(raw_b[k]) for k in used_b},'legal_action_pairs':ids,'top_joint_action_pairs':eligible,'v15_1_guidance':'Choose one eligible pair. The scores approximate the resulting turn after opponent responses, including speed order, protection, flinches, switching, support and knockouts. Favor the highest score, using strategic context for close alternatives. The risk weight falls when behind; double or repeated Protect and lone-Pokemon Protect are penalized unless stalling has a strategic benefit. Look for offensive progress when behind. Do not infer a known opponent choice from these hypotheses.'},schema=object_schema({'action_pair':{'type':'string','enum':ids}}),build=build,fallback=lambda:original.build({'action_pair':best}))



def v15_1_doubles_choice(action,state,cards):
    try:
        return choose_v15_1(action,state,cards)
    except Exception as exc:
        print(f'[V15.1 FALLBACK] {type(exc).__name__}: {exc}; using V15',flush=True)
        return v15_doubles_choice(action,state,cards)


def create_agent():
    load_dotenv('.env')
    cards={};adapters=dict(STRUCTURED_ADAPTERS)
    adapters['doubles_turn']=lambda action,state:v15_1_doubles_choice(action,state,cards)
    print('[V15.1] Integrated response-aware agent with adaptive risk policy initialized',flush=True)
    return PokemonAgentV15(provider_from_env(),adapters=adapters,cards=cards)
