"""V15 approximate one-turn doubles simulator, written for the team's own agent.
No Ace Trainer source is imported. Enemy actions are hypotheses, not oracle data.
"""
from dataclasses import dataclass, field
from itertools import product
from math import exp
from statistics import mean
from time import perf_counter

from agent.pokemon_damage_v10 import estimate_damage, known_ability, known_item, prepare_move, grounded, normalize
from agent.pokemon_turn_v9 import get_move, effective_speed, has_condition, active_history, fake_out_expired
from agent.pokemon_lineup import pokemon_profile, proxy_moves
from agent.pokemon_v2 import identity, living, get_types, get_slot
from agent.pokemon_battle_v10 import RECOIL, STAT_DROPS, targeted_friendly_fire
from agent.pokemon_support_v15 import add_support, PROTECT_MOVES, REDIRECT_MOVES, SPEED_DROP_MOVES, STATUS_MOVES

# All scores are utility units, not probabilities of victory.
KO_WEIGHT = 1.0
LOSS_WEIGHT = 1.12
RISK_WEIGHT = 0.20
SPREAD = {'alladjacentfoes', 'alladjacent', 'all'}
SINGLE = {'normal', 'adjacentfoe', 'any', 'randomnormal'}
FIELD_MOVES = {'tailwind', 'trickroom'}
SUPPORT_MOVES = PROTECT_MOVES | REDIRECT_MOVES | FIELD_MOVES | set(STATUS_MOVES) | {'helpinghand', 'wideguard', 'quickguard', 'nastyplot', 'swordsdance', 'recover', 'roost', 'moonlight', 'synthesis', 'slackoff', 'pollenpuff', 'lightscreen', 'reflect', 'auroraveil', 'taunt', 'encore'}
SAMPLES = (0.12, 0.50, 0.88)
CONTACT = {'surgingstrikes','closecombat','aquajet','wickedblow','drainpunch','waterfall','wavecrash','flareblitz','woodhammer','wildcharge','knockoff','headlongrush','liquidation','glaiverush','sacredsword','ironhead','fakeout','suckerpunch','extremespeed','poisonjab','uturn','bodypress'}


def clamp(x, lo=0.0, hi=1.0):
    return max(lo, min(hi, x))


def moves_known(p, cards):
    rows = list((cards.get(normalize(identity(p)), {}).get('moves') or [])) + list(p.get('moves') or [])
    return sorted({normalize(m.get('id') or m.get('name') if isinstance(m, dict) else m) for m in rows if m})


def profile(p, cards, preview=False, side=0):
    if not living(p):
        return None
    base = pokemon_profile(p, cards) or {}
    q = {**base, **p}
    for k in ('types','base_stats','moves'):
        if not q.get(k):
            q[k] = base.get(k) or ([] if k != 'base_stats' else {})
    q['species'] = normalize(identity(p))
    q['ability'] = known_ability(q, cards)
    q['item'] = known_item(q, cards)
    q['moves'] = moves_known(q, cards)
    if preview:
        q.update(current_hp_fraction=1.0, current_hp=base.get('max_hp'), max_hp=base.get('max_hp'), boosts=dict(p.get('boosts') or {}), status=None, fainted=False)
    else:
        frac = p.get('current_hp_fraction')
        q['current_hp_fraction'] = clamp(float(frac)) if isinstance(frac,(int,float)) else 1.0
        if side==1 or not q.get('max_hp'):
            q['max_hp'] = base.get('max_hp') or 1
    return q


def rows(value):
    return list(value.values()) if isinstance(value,dict) else (value if isinstance(value,list) else [])


@dataclass
class Action:
    slot: int
    kind: str = 'pass'
    move: dict = field(default_factory=dict)
    target: int | None = None  # absolute slot 0/1 = ours, 2/3 = theirs
    incoming: str | None = None
    support: float = 0.0
    prior: float = 0.0
    id: str = ''

    @property
    def name(self):
        return self.move.get('id','') if self.kind == 'move' else (self.incoming or self.kind)

    @property
    def damage(self):
        return self.kind == 'move' and self.move.get('category') in {'PHYSICAL','SPECIAL'}


def contact(move):
    flags = move.get('flags') or {}
    return ('contact' in flags) or move.get('id') in CONTACT


def priority(a, p):
    if a.kind == 'switch':
        return 6
    base = a.move.get('priority') or 0
    if a.move.get('category') == 'STATUS' and p.get('ability') == 'prankster':
        base += 1
    return base


def side(slot):
    return slot // 2


def flipped(obs):
    return {**obs, 'active_pokemon': obs.get('opponent_active_pokemon', []),
            'opponent_active_pokemon': obs.get('active_pokemon', []),
            'side_conditions': obs.get('opponent_side_conditions', {}),
            'opponent_side_conditions': obs.get('side_conditions', {}),
            'available_switches': [[],[]]}


class Board:
    def __init__(self, observation, cards, preview=False):
        self.cards = cards
        self.obs = dict(observation)
        self.preview = preview
        self.pokemon = {}
        self.active = [None]*4
        self.bench = [[],[],[],[]]
        self.damage_cache = {}
        self.speed = {}
        self.protect_prob = {}
        self.expired = {}
        self.max_hp = {}
        self.position_cache = {}
        self.initial_hp = {}
        self.trick = has_condition(observation.get('fields'), 'trickroom')
        self.tail = [has_condition(observation.get(key),'tailwind') for key in ('side_conditions','opponent_side_conditions')]
        for s,key in enumerate(('active_pokemon','opponent_active_pokemon')):
            for i in range(2):
                p = profile(get_slot(observation.get(key,[]),i),cards,preview,s)
                if p and p['current_hp_fraction'] > 0:
                    self.active[2*s+i] = self.add(p,s)
        if not preview:
            for i in range(2):
                for p in get_slot(observation.get('available_switches',[]), i) or []:
                    q=profile(p,cards,False,0)
                    if q and q['current_hp_fraction']>0:
                        k=self.add(q,0)
                        if k not in self.active and k not in self.bench[i]:self.bench[i].append(k)
            # Only public, revealed opposing bench members are considered.
            for p in rows(observation.get('opponent_team')):
                if not isinstance(p,dict) or not p.get('revealed') or p.get('active'):continue
                q=profile(p,cards,False,1)
                if q and q['current_hp_fraction']>0:
                    k=self.add(q,1)
                    if k not in self.active:
                        for i in (2,3):
                            if k not in self.bench[i]:self.bench[i].append(k)
        # Replace shallow/incomplete active information for the damage model.
        self.obs['active_pokemon']=[self.pokemon.get(k) for k in self.active[:2]]
        self.obs['opponent_active_pokemon']=[self.pokemon.get(k) for k in self.active[2:]]
        for k,p in self.pokemon.items():
            s=int(k[0]); sp=effective_speed(p,self.obs,cards,s==0) or 1
            self.speed[k]=sp/(2 if self.tail[s] else 1)
            self.expired[k]=False if self.preview else fake_out_expired(p,self.obs)
            self.max_hp[k]=(p.get('max_hp') if s==0 else (pokemon_profile(p,self.cards) or {}).get('max_hp')) or 1
            hist=active_history(p,self.obs) or {}
            repeated=hist.get('last_move') in PROTECT_MOVES and hist.get('last_move_turn')==self.obs.get('turn',0)-1
            self.protect_prob[k]=1/3 if repeated else 1.0

    def add(self,p,s):
        k=f'{s}:{p["species"]}'
        # Do not replace active observations with less complete bench data.
        if k not in self.pokemon:
            self.pokemon[k]=p
            self.initial_hp[k]=p['current_hp_fraction']
        return k

    def action(self,slot,raw,aid=''):
        typ=raw.get('type') or 'pass'
        k=self.active[slot]
        sup=float(raw.get('support_value') or 0)
        if typ=='switch':
            incoming=f'{side(slot)}:{normalize(raw.get("species"))}'
            return Action(slot,'switch',incoming=incoming,support=sup,id=aid)
        if typ!='move' or not k:
            return Action(slot,id=aid)
        name=normalize(raw.get('move'))
        observed={}
        if slot<2 and not self.preview:
            observed=next((m for m in get_slot(self.obs.get('available_moves',[]),slot) or [] if normalize(m.get('id'))==name),{})
        move={**(get_move(name) or {}),**observed}
        if not move:
            move={'id':name,'category':raw.get('category'),'priority':raw.get('priority') or 0,'type':raw.get('move_type'),'target':raw.get('target_kind'),'base_power':raw.get('base_power'),'accuracy':raw.get('accuracy')}
        move=prepare_move(move,self.pokemon[k],self.obs,self.cards)
        t=raw.get('target')
        absolute=None
        if isinstance(t,int) and t in (-2,-1,1,2):
            absolute=(2*(1-side(slot))+(t-1)) if t>0 else (2*side(slot)+abs(t)-1)
        return Action(slot,'move',move,absolute,support=sup,id=aid)

    def metrics(self,a,source,target,spread,ally):
        if source is None or target is None:return None
        move=a.move
        key=(source,target,str(move.get('id')),str(move.get('type')),move.get('base_power'),move.get('accuracy'),spread,ally)
        if key in self.damage_cache:return self.damage_cache[key]
        p,q=self.pokemon[source],self.pokemon[target]
        # own_target in V10 also means friendly fire for Telepathy.
        # For cross-team damage always False, then use actual own HP if known.
        m=estimate_damage(move,p,q,self.obs,self.cards,spread=spread,own_target=ally,include_pmf=True)
        if m is None and a.damage and isinstance(move.get('base_power'),(int,float)) and move['base_power']>0:
            # Conservative proxy for a special mechanic not modeled by V10.
            proxy={**move,'id':'type_proxy','base_power':min(move['base_power'],100)*0.70}
            m=estimate_damage(proxy,p,q,self.obs,self.cards,spread=spread,own_target=ally,include_pmf=True)
        if m is None:
            result=None
        else:
            max_hp=self.max_hp[target] if target.startswith('0:') or ally else (m.get('estimated_max_hp') or self.max_hp[target])
            pmf=sorted((float(d)/max_hp,float(pr)) for d,pr in m.get('damage_pmf',[]) if pr>0)
            quantiles={}
            for u in SAMPLES:
                cum=0.
                for d,pr in pmf:
                    cum+=pr
                    if u<=cum:
                        quantiles[u]=d;break
                else:quantiles[u]=pmf[-1][0] if pmf else 0.
            result=(quantiles, sum(min(self.initial_hp[target],d)*pr for d,pr in pmf),sum(pr for d,pr in pmf if d>=self.initial_hp[target]))
        self.damage_cache[key]=result
        return result

    def targets(self,a,active,hp):
        enemies=[i for i in range(4) if side(i)!=side(a.slot) and active[i] and hp.get(active[i],0)>0]
        kind=normalize(a.move.get('target'))
        if kind in SPREAD:
            return enemies+([i for i in range(4) if side(i)==side(a.slot) and i!=a.slot and active[i] and hp.get(active[i],0)>0] if kind!='alladjacentfoes' else [])
        if a.target is not None:
            if active[a.target] and hp.get(active[a.target],0)>0:return [a.target]
            if side(a.target)!=side(a.slot) and enemies:return enemies[:1]
        return []

    def position(self,slot,key):
        if not key or key not in self.pokemon:return 0.
        ck=(slot,key)
        if ck in self.position_cache:return self.position_cache[ck]
        def pressure(source,target,source_slot):
            p=self.pokemon[source]
            moves=[get_move(m) for m in p.get('moves',[])]
            moves=[m for m in moves if m and m.get('category') in {'PHYSICAL','SPECIAL'} and normalize(m.get('target')) in SINGLE|SPREAD and m.get('id')!='fakeout']
            if not moves and p.get('types'):moves=proxy_moves(p,self.cards)
            values=[]
            for m in moves:
                a=Action(source_slot,'move',prepare_move(m,p,self.obs,self.cards))
                metric=self.metrics(a,source,target,.75 if normalize(m.get('target')) in SPREAD else 1.,False)
                if metric:values.append(metric[1]+.8*metric[2])
            return max(values,default=0.)
        enemies=[(i,k) for i,k in enumerate(self.active) if side(i)!=side(slot) and k]
        offense=max((pressure(key,k,slot) for i,k in enemies),default=0.)
        defense=max((pressure(k,key,i) for i,k in enemies),default=0.)
        score=offense-.8*defense+.15*self.initial_hp[key]
        self.position_cache[ck]=score
        return score

    def value(self,a):
        k=self.active[a.slot]
        if a.kind=='switch':
            if a.incoming not in self.pokemon:return -2
            old=self.active[a.slot]
            return .10 + .25*clamp(a.support,-1,1) + .30*self.position(a.slot,a.incoming) - (.30*self.position(a.slot,old) if old else 0)
        if not k:return 0
        if not a.damage:
            if a.name in PROTECT_MOVES:return .20*self.protect_prob[k]+.25*max(0,a.support)
            if a.name in FIELD_MOVES:return .15+max(0,a.support)*.60
            if a.name=='helpinghand':return .35
            return .10+max(0,a.support)*.6 if a.name in SUPPORT_MOVES else 0
        ts=self.targets(a,self.active,self.initial_hp)
        spread=.75 if normalize(a.move.get('target')) in SPREAD and len(ts)>1 else 1
        total=0
        for t in ts:
            key=self.active[t]
            m=self.metrics(a,k,key,spread,side(t)==side(a.slot))
            if m:
                value=m[1]+KO_WEIGHT*m[2]
                total += value if side(t)!=side(a.slot) else -1.25*value
        return total+(.25 if a.name=='fakeout' else 0)+.25*a.support

    def generated(self,slot,limit=7):
        k=self.active[slot]
        if not k:
            return [Action(slot,'switch',incoming=x) for x in self.bench[slot]] or [Action(slot)]
        p=self.pokemon[k]
        mvs=[get_move(m) for m in p.get('moves',[])]
        mvs=[m for m in mvs if m]
        if not any(m.get('category') in {'PHYSICAL','SPECIAL'} for m in mvs):
            mvs+=proxy_moves(p,self.cards) if p.get('types') else []
        out=[]
        for m in mvs:
            m=prepare_move(m,p,self.obs,self.cards)
            name=m.get('id'); kind=normalize(m.get('target'))
            if name=='fakeout' and self.expired.get(k,False):continue
            if name=='tailwind' and self.tail[side(slot)]:continue
            if m.get('category') in {'PHYSICAL','SPECIAL'} or name in STATUS_MOVES or name in {'taunt','encore'}:
                if kind in SPREAD:
                    out.append(Action(slot,'move',m))
                elif kind in SINGLE or name in STATUS_MOVES or name in {'taunt','encore'}:
                    for t in range(4):
                        if side(t)!=side(slot) and self.active[t]:out.append(Action(slot,'move',m,t))
            elif name in SUPPORT_MOVES:
                out.append(Action(slot,'move',m))
        out += [Action(slot,'switch',incoming=x) for x in self.bench[slot]]
        if not out:return [Action(slot)]
        # Use teammate's per-action evaluations for the opposing side as well.
        # In preview avoid expensive repeated support estimates; simulation still models interactions.
        if not self.preview:
            raw={str(i):{'type':a.kind,'move':a.name if a.kind=='move' else '', 'species':a.incoming.split(':',1)[1] if a.incoming else None, 'target':(a.target%2+1 if a.target is not None and side(a.target)!=side(slot) else None), 'priority':priority(a,p)} for i,a in enumerate(out)}
            obs=self.obs if slot<2 else flipped(self.obs)
            obs={**obs,'available_switches':[[self.pokemon[x] for x in self.bench[slot]] if i==slot%2 else [] for i in range(2)]}
            annotated=add_support(raw,obs,slot%2,self.cards)
            for i,a in enumerate(out):
                a.support=float(annotated.get(str(i),{}).get('support_value',0) or 0)
            out=[a for i,a in enumerate(out) if not annotated.get(str(i),{}).get('v8_failed')] or out
        for a in out:a.prior=self.value(a)
        out.sort(key=lambda a:a.prior,reverse=True)
        # Keep strong attacks and at least one of each important defensive alternative.
        kept=out[:limit]
        for criterion in (lambda a:a.name in PROTECT_MOVES,lambda a:a.kind=='switch',lambda a:a.name in FIELD_MOVES,lambda a:a.name=='helpinghand',lambda a:a.name=='fakeout',lambda a:a.name in REDIRECT_MOVES):
            if not any(criterion(a) for a in kept):
                match=next((a for a in out if criterion(a)),None)
                if match:kept.append(match)
        return kept

    def simulate(self,ours,theirs,sample=1,detail=False):
        """Approximate sequential turn with fixed common-random quantiles.
        Attacks against switched-in targets use their own cached damage distributions.
        """
        active=list(self.active); hp=dict(self.initial_hp); tail=list(self.tail); trick=self.trick
        actions={a.slot:a for a in (*ours,*theirs)}
        protected=set(); wide=set(); quick=set(); helping=set(); redirect={}; flinched=set(); acted=set(); drops={}; weakened={}; attack_mult={}; asleep=set()
        future=[0.,0.]; original_active=list(active)
        # Deterministic quantiles; vary across actions and targets, use same samples across choices.
        def roll(s,salt=0):
            return SAMPLES[(sample+s+salt)%len(SAMPLES)]
        def live(k):return k is not None and hp.get(k,0)>1e-8
        def speed(k):return self.speed.get(k,1)*(2 if tail[int(k[0])] else 1)*drops.get(k,1)
        def support_credit(a, factor=0.5):
            future[side(a.slot)]+=factor*clamp(a.support,-1.5,1.5)
        def damage_sample(m,u):
            return m[0].get(u,0.) if m else 0.
        # Switches happen before normal attacks; HP is tracked for the entire public roster.
        for s,a in actions.items():
            if a.kind!='switch':continue
            old=active[s]; new=a.incoming
            if new not in active and live(new):
                active[s]=new;support_credit(a,.12)
                if self.pokemon[new].get('ability')=='intimidate':
                    for t,k in enumerate(active):
                        if side(t)==side(s) or not live(k):continue
                        ability=self.pokemon[k].get('ability')
                        if ability in {'clearbody','whitesmoke','fullmetalbody','innerfocus','oblivious','owntempo','scrappy','hypercutter'} or self.pokemon[k].get('item')=='clearamulet':continue
                        if ability in {'contrary','guarddog','defiant'}:attack_mult[k]=1.5
                        else:attack_mult[k]=2/3
                # Entry positioning: reward a useful incoming matchup even on forced replacements.
                position_gain=self.position(s,new)-(self.position(s,old) if old else 0)
                future[side(s)]+=.15*clamp(position_gain,-1.5,1.5)-(.06 if live(old) else 0)
            acted.add(s)
        pending=set(actions)-acted
        while pending:
            def order(s):
                k=active[s];p=self.pokemon.get(k,{})
                v=speed(k) if live(k) else 0
                return (priority(actions[s],p),-v if trick else v,((s+sample)%4))
            s=max(pending,key=order);pending.remove(s);a=actions[s];k=active[s]
            if not live(k) or s in flinched or a.kind!='move':acted.add(s);continue
            p=self.pokemon[k];name=a.name;team=side(s); foe=1-team
            status=normalize(p.get('status'))
            if k in asleep or (status in {'slp','sleep'} and roll(s)<.67) or (status in {'par','paralysis'} and roll(s)<.25) or (status in {'frz','freeze'} and roll(s)<.8):acted.add(s);continue
            if name in PROTECT_MOVES:
                if roll(s)<self.protect_prob[k]:protected.add(s)
                support_credit(a,.08)
            elif name=='wideguard':wide.add(team)
            elif name=='quickguard':quick.add(team)
            elif name in REDIRECT_MOVES:redirect[team]=(s,name)
            elif name=='helpinghand':helping.add(s^1)
            elif name=='tailwind':
                if not tail[team]:
                    tail[team]=True; support_credit(a,.85)
                    future[team]+=.04
            elif name=='trickroom':
                trick=not trick
                if not any(actions[j].name=='trickroom' and side(j)==team for j in acted):support_credit(a,.70)
                else:future[team]-=.70*clamp(a.support,-1.5,1.5)
            elif name in {'recover','roost','moonlight','synthesis','slackoff'}:
                hp[k]=min(1.,hp[k]+.5)
            elif name in {'nastyplot','swordsdance'}:
                future[team]+=.22*hp[k]
            elif name in {'lightscreen','reflect','auroraveil','taunt','encore'}:
                future[team]+=.12
            elif not a.damage and name in STATUS_MOVES:
                t=a.target
                if t is not None and live(active[t]) and t not in protected:
                    target=self.pokemon[active[t]]; ability=target.get('ability');types=get_types(target)
                    immune=ability in {'goodasgold','purifyingsalt','magicbounce'} or (p.get('ability')=='prankster' and 'dark' in types and side(t)!=team)
                    if name=='spore':immune |= 'grass' in types or ability in {'overcoat','insomnia','vitalspirit'} or target.get('item')=='safetygoggles'
                    if name=='thunderwave':immune |= 'electric' in types or 'ground' in types or ability in {'limber','voltabsorb','lightningrod','motordrive'}
                    if name=='willowisp':immune |= 'fire' in types or ability in {'waterveil','waterbubble','flashfire','wellbakedbody'}
                    if not immune and normalize(target.get('status')) in {'','none'} and roll(s,1)<(a.move.get('accuracy') or 1):
                        if name=='spore':asleep.add(active[t])
                        elif name=='thunderwave':drops[active[t]]=.5
                        else:weakened[active[t]]=.5
                        support_credit(a,.7)
            elif a.damage:
                ts=self.targets(a,active,hp)
                kind=normalize(a.move.get('target'));is_spread=kind in SPREAD
                if name=='suckerpunch' and (not ts or ts[0] in acted or not actions.get(ts[0],Action(ts[0])).damage):acted.add(s);continue
                if name=='fakeout' and self.expired.get(k,False):acted.add(s);continue
                if not is_spread and len(ts)==1 and side(ts[0])!=team and foe in redirect:
                    r,rname=redirect[foe]
                    if live(active[r]) and p.get('ability') not in {'stalwart','propellertail'} and not (rname=='ragepowder' and ('grass' in get_types(p) or p.get('ability')=='overcoat' or p.get('item')=='safetygoggles')):ts=[r]
                spread=.75 if is_spread and len(ts)>1 else 1.
                dealt=0.;hit=False
                for t in ts:
                    target=active[t]
                    if not live(target):continue
                    q=self.pokemon[target]; enemy=side(t)!=team
                    if name=='pollenpuff' and not enemy:
                        hp[target]=min(1.,hp[target]+.5);continue
                    bypass=p.get('ability')=='unseenfist' and contact(a.move)
                    if t in protected and not bypass:continue
                    if side(t) in wide and is_spread:continue
                    if enemy and priority(a,p)>0:
                        if side(t) in quick:continue
                        if any(live(active[j]) and self.pokemon[active[j]].get('ability') in {'armortail','queenlymajesty','dazzling'} for j in range(4) if side(j)==side(t)):continue
                        if has_condition(self.obs.get('fields'),'psychicterrain') and grounded(q,self.obs,self.cards):continue
                    m=self.metrics(a,k,target,spread,not enemy)
                    d=damage_sample(m,roll(s,t+1))
                    if s in helping:d*=1.5
                    if a.move.get('category')=='PHYSICAL' and name not in {'bodypress','foulplay'}:d*=attack_mult.get(k,1)*weakened.get(k,1)
                    if d<=0:continue
                    old=hp[target]; hp[target]=max(0.,old-d)
                    # Approximate full-HP sash/sturdy protection for a single hit only.
                    if old>=.999 and hp[target]<=0 and (q.get('item')=='focussash' or q.get('ability')=='sturdy') and name not in {'scaleshot','iciclespear','surgingstrikes','rockblast','bulletseed','doublehit','dualwingbeat'}:
                        hp[target]=.005
                    dealt+=max(0.,old-hp[target])*self.max_hp[target]
                    hit=True
                    if name=='fakeout' and t not in acted and q.get('ability') not in {'innerfocus','shielddust'} and q.get('item')!='covertcloak':flinched.add(t)
                    if name in SPEED_DROP_MOVES and q.get('ability') not in {'clearbody','whitesmoke','fullmetalbody','contrary','defiant','competitive'} and q.get('item')!='clearamulet' and roll(s,2)<SPEED_DROP_MOVES[name]:drops[target]=drops.get(target,1)*2/3
                if hit:
                    max_hp=self.max_hp[k]
                    if name in RECOIL and p.get('ability') not in {'rockhead','magicguard'}:hp[k]=max(0.,hp[k]-RECOIL[name]*dealt/max_hp)
                    if p.get('item')=='lifeorb' and p.get('ability')!='magicguard':hp[k]=max(0.,hp[k]-.1)
                    if name=='drainpunch':hp[k]=min(1.,hp[k]+.5*dealt/max_hp)
                    if name in STAT_DROPS and p.get('ability')!='contrary':future[team]-=.06*STAT_DROPS[name]
                    if name in SPEED_DROP_MOVES:support_credit(a,.5)
            acted.add(s)
        # Utility credits actual HP and KO changes, not theoretical damage from canceled attacks.
        gains=[0.,0.];kos=[0,0]
        for k,start in self.initial_hp.items():
            s=int(k[0]);gains[s]+=start-hp[k]
            kos[s]+=int(start>0 and hp[k]<=1e-8)
        score=gains[1]+KO_WEIGHT*kos[1]-LOSS_WEIGHT*(gains[0]+KO_WEIGHT*kos[0])+future[0]-future[1]
        if detail:return score,{'opponent_hp':round(gains[1],3),'own_hp':round(gains[0],3),'opponent_kos':kos[1],'own_kos':kos[0]}
        return score

    def pairs(self,s,limit=12):
        a,b=[self.generated(i) for i in (2*s,2*s+1)]
        out=[(x,y) for x,y in product(a,b) if not (x.kind==y.kind=='switch' and x.incoming==y.incoming)]
        if not out:return [(Action(2*s),Action(2*s+1))]
        out.sort(key=lambda pair:sum(x.prior for x in pair),reverse=True)
        kept=out[:limit]
        for cond in (lambda a:a.name in PROTECT_MOVES, lambda a:a.kind=='switch',lambda a:a.name in FIELD_MOVES,lambda a:a.name=='helpinghand',lambda a:a.name=='fakeout',lambda a:a.name in REDIRECT_MOVES):
            alt=next((p for p in out if any(cond(x) for x in p)),None)
            if alt and alt not in kept:kept.append(alt)
        return kept


def predict(board,our_pairs,max_scenarios=8,preview=False):
    """Rank hypothesized enemy pairs against several plausible own actions.
    Softmax weights are intentionally heuristic; not fitted opponent probabilities.
    """
    enemies=board.pairs(1,limit=6 if preview else 15)
    # Consider plausible own actions, including offensive and defensive candidates.
    our_order=sorted(our_pairs,key=lambda p:sum(board.value(a) for a in p),reverse=True)
    probes=our_order[:(2 if preview else 3)] or [(Action(0),Action(1))]
    scores=[]
    for pair in enemies:
        v=-mean(board.simulate(p,pair,1) for p in probes)
        scores.append((v,pair))
    scores.sort(key=lambda x:x[0],reverse=True)
    keep=scores[:max_scenarios]
    if not preview:
        for cond in (lambda a:a.name in PROTECT_MOVES,lambda a:a.kind=='switch',lambda a:a.name in FIELD_MOVES,lambda a:a.name=='helpinghand'):
            alternative=next((r for r in scores if any(cond(a) for a in r[1])),None)
            if alternative and alternative not in keep:keep.append(alternative)
    high=keep[0][0];weights=[exp(clamp((v-high)/.65,-8,0)) for v,_ in keep];total=sum(weights)
    return [(p,w/total) for (_,p),w in zip(keep,weights)]


def evaluate(board,pair,scenarios,preview=False):
    values=[(mean(board.simulate(pair,enemy,i) for i in ((1,) if preview else range(3))),w) for enemy,w in scenarios]
    expected=sum(v*w for v,w in values)
    # A modest lower-tail penalty without allowing one unlikely hypothesis to dominate.
    worst=min(v for v,w in values)
    return (1-RISK_WEIGHT)*expected+RISK_WEIGHT*worst,expected,worst
