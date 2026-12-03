"""Small battle policy refinement; no changes to V15 mechanics or preview."""
from statistics import mean


def clamp(x, lo, hi):
    return max(lo, min(hi, x))


def team_context(board):
    """Use our known live roster and publicly revealed opponent faint counts.
    Unrevealed opponents are presumed alive (four were brought to battle).
    HP comparison uses known living Pokémon only; unknown HP is not invented.
    """
    own = [v for k, v in board.initial_hp.items() if k.startswith('0:') and v > 0]
    enemy = [v for k, v in board.initial_hp.items() if k.startswith('1:') and v > 0]
    rows = board.obs.get('opponent_team') or {}
    rows = rows.values() if isinstance(rows, dict) else rows
    fainted = {p.get('species') or p.get('name') for p in rows
               if isinstance(p, dict) and p.get('fainted') and (p.get('species') or p.get('name'))}
    n_enemy = max(len(enemy), 4 - len(fainted))
    n_own = len(own)
    hp_edge = (mean(own) - mean(enemy)) if own and enemy else 0.0
    # One extra living Pokémon changes downside weighting by about 5 points.
    edge = clamp(n_own - n_enemy + .6 * hp_edge, -3, 3)
    risk = clamp(.20 + .05 * edge, .05, .35)
    # Speed-control stalling is useful only if the opponent has Tailwind and we do not.
    # Trick Room is ambiguous (it can help either team); do not assume it favors them.
    stall = bool(board.tail[1] and not board.tail[0])
    # Residual damage can be a real reason for a lone Pokémon to Protect.
    residual = any(str(board.pokemon.get(k, {}).get('status') or '').lower()
                   in {'brn','burn','psn','poison','tox','toxic'}
                   for k in board.active[2:] if k)
    return {'own': n_own, 'enemy': n_enemy, 'edge': edge, 'risk': risk,
            'stall': stall, 'residual': residual}


def protect_penalty(board, pair, context, protect_moves):
    guards = [a for a in pair if a.name in protect_moves and board.active[a.slot]]
    if not guards:
        return 0.0
    behind = max(0.0, -context['edge'])
    penalty = 0.0
    if len(guards) == 2:
        penalty += .28 + .10 * behind
        if context['stall'] or context['residual']:
            penalty *= .35
    if context['own'] == 1:
        # No teammate or bench can exploit a defensive turn. Still allow legitimate stalls.
        penalty += .85 if not (context['stall'] or context['residual']) else .18
    for a in guards:
        if board.protect_prob.get(board.active[a.slot], 1.0) < .99:
            penalty += .12 + .06 * behind
    return penalty


def adjusted_score(expected, worst, penalty, risk):
    return (1-risk)*expected + risk*worst - penalty
