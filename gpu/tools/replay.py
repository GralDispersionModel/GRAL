"""Prologue statements a resume can replay instead of restoring (make_resumable.py).

A live local X is replayed (not saved) when the prologue (between trace_slot and MOVE_FORWARD) has, at the function's
top brace level, a statement `X = <expr>;` that is the only write of X in the whole function, and <expr> reads only
State fields (P.<name>, incl. arrays), literals, the function parameters, already replayed locals and side-effect-free
math helpers. On resume the statement runs again with the same inputs, so X gets the same value; and the compiler keeps
seeing X as a function of run constants. This matters for the specialized HIP kernel, where `P.<name>` becomes a
literal: a value loaded from the resume buffer would no longer fold. Statements read by the specialization rewrites
(P.SourceType, P.ParticleMode, AdaptiveRoughnessMax, TransientDepoMode) are never replayed, so the rewrites still match
exactly once.
"""
import re

from liveness import tokenize

PURE_CALLS = {'sqrtf', 'sqrt', 'Program_Pow2', 'Program_Pow3', 'Program_FloatMax', 'gral_max', 'gral_min', 'gral_clamp',
              'gral_abs', 'sinf', 'cosf', 'sin', 'cos', 'logf', 'log', 'expf', 'exp', 'powf', 'pow', 'fabsf', 'fabs',
              '__int_as_float', 'ParticleIndex', 'cs_cast', 'size', 'upper'}
TYPES = {'float', 'double', 'int', 'unsigned', 'long', 'short', 'bool', 'true', 'false'}
EXCLUDE = re.compile(r'P\.SourceType|P\.ParticleMode|AdaptiveRoughnessMax|TransientDepoMode|Conz|ReceptorConc|EmissionPerSG|Depo_conz|LogReflexions|Log_Timesteps|Trace|Scratch|ParticleResume')
WRITE_OPS = {'=', '+=', '-=', '*=', '/=', '%=', '&=', '|=', '^=', '<<=', '>>='}


def replayable(lines, live, params):
    trace_at = next(i for i, l in enumerate(lines) if l.startswith('int trace_slot='))
    head = lines.index('MOVE_FORWARD: ;')
    names = set(live)
    # writes per local over the function body
    writes = {}
    body_toks = tokenize('\n'.join(lines[trace_at:]))
    for k, t in enumerate(body_toks):
        if t in names:
            nxt = body_toks[k + 1] if k + 1 < len(body_toks) else ''
            prv = body_toks[k - 1] if k > 0 else ''
            if nxt in WRITE_OPS or nxt in ('++', '--') or prv in ('++', '--'):
                writes[t] = writes.get(t, 0) + 1
    pure, statements = set(), []
    depth = 0
    for i in range(trace_at + 1, head):
        line = lines[i]
        at_top = depth == 0
        depth += line.count('{') - line.count('}')
        if not at_top or '{' in line or '}' in line or EXCLUDE.search(line):
            continue
        for text in line.split(';'):
            stmt = tokenize(text)
            if len(stmt) >= 3 and stmt[0] in names and stmt[1] == '=' and writes.get(stmt[0]) == 1:
                x, expr, ok = stmt[0], stmt[2:], True
                for k, t2 in enumerate(expr):
                    prev = expr[k - 1] if k else ''
                    if prev in ('.', '->'):
                        continue  # field name
                    if re.match(r'[A-Za-z_]', t2):
                        call = k + 1 < len(expr) and expr[k + 1] == '('
                        if t2 == 'P' or t2 in TYPES or t2 in params or t2 in pure or (call and t2 in PURE_CALLS):
                            continue
                        ok = False
                        break
                if ok:
                    pure.add(x)
                    statements.append(text.strip() + ';')
    return pure, statements
