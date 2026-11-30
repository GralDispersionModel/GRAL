"""Add the resumable-kernel code to gpu/runtime/generated.cu (the resumable kernel of GpuRuntimeServer).

Usage: make_resumable.py <generated.cu> [<output>]   (no output: rewrites the input)

Every inserted text is enclosed in /*resume{*/ ... /*}resume*/. The tool first removes these spans, which gives the kernel
without resume code, and then inserts the code again, so it can be rerun after any change of the kernel. Each edit
is asserted to match exactly once:
- State: adds `Arr<unsigned char,2> ParticleResume; int ResumeStepBudget;` after ParticleSliceScratch.
- Adds the device symbols gral_resume_unfinished (pause counter, written by the kernel) and gral_resume_row_bytes
  (bytes per particle the host must allocate in ParticleResume). The counter cannot be a State field: on HIP the
  State lives in constant memory.
- For each of the two trajectory functions: after the trace_slot line, an entry block (status DONE by default; a
  PAUSED particle restores the saved locals, rebuilds the two scratch rows without clearing and jumps to
  MOVE_FORWARD); at the head of the step loop and of the reflection loop, a pause block (after ResumeStepBudget steps
  or reflection passes since entry: save the locals, set PAUSED, count it, return without the REMOVE_PARTICLE epilogue).
- Saved locals: every hoisted scalar local that is live at a pause point (liveness.py); locals set once from run
  constants in the prologue are recomputed instead (replay.py). The Arr and Tuple temporaries are not saved; kko and
  ReceptorConcentration are rebuilt from the same launch slot.
- After the wet-deposition drop-drift loop, its iterations are charged to the budget (1 unit per 1024 iterations).
  The loop itself has no pause point, so one step with heavy drift is not bounded.
- ResumeStepBudget <= 0 disables all of it (no status reads or writes).
Saved-state layout per launch slot s, capacity c = ParticleResume.d[0] (structure of arrays):
  status int [c] (region of 8*c bytes, so the doubles stay 8-byte aligned) | doubles [ND][c] | floats [NF][c] | ints (int, bool, short) [NI][c] | unsigned ints [NU][c]
Status: 0 new (host clears it per launch range), 1 paused at the step loop, 3 paused at the reflection loop, 2 done.
"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from liveness import live_at_head  # noqa: E402
from replay import replayable  # noqa: E402

FUNCS = [
    ('fresh', '__device__ void Zeitschleife_Calculate(int nteil) {'),
    ('residual', '__device__ void ZeitschleifeNonSteadyState_ParticleDriver(int i,int j,int k,int SG,float TransConcentration,int splitIndex,int trace_index) {'),
]
GROUP = {'double': 'd', 'float': 'f', 'int': 'i', 'bool': 'i', 'short': 'i', 'unsigned int': 'u'}
SKIP = re.compile(r'^(Arr<|Tuple\d<)')
DECL = re.compile(r'^(.+) ([A-Za-z_][A-Za-z_0-9]*)\{\};$')
OPEN, CLOSE = '/*resume{*/', '/*}resume*/'


def mark(text):
    return OPEN + text + CLOSE


def strip(src):
    return re.sub(re.escape(OPEN) + '.*?' + re.escape(CLOSE), '', src, flags=re.S)


def once(text, old, new):
    n = text.count(old)
    if n != 1:
        raise SystemExit('expected exactly one match, found %d: %r' % (n, old[:120]))
    return text.replace(old, new)


def build(src):
    src = once(src, 'Arr<int,2> ParticleSliceScratch; int ParticleWindowFirst;',
               'Arr<int,2> ParticleSliceScratch; ' + mark('Arr<unsigned char,2> ParticleResume; int ResumeStepBudget; ') + 'int ParticleWindowFirst;')
    row_bytes = 0
    for name, header in FUNCS:
        start = src.index(header)
        # the function ends before the next top-level definition (inner blocks also close with '}' at column 0)
        end = min(i for i in (src.find('\n__device__ ', start + 1), src.find('\nextern ', start + 1)) if i > 0)
        lines = src[start:end].split('\n')
        trace_at = next(i for i, l in enumerate(lines) if l.startswith('int trace_slot='))
        groups = {'d': [], 'f': [], 'i': [], 'u': []}
        types, aggregates = {}, []
        for l in lines[1:trace_at]:
            m = DECL.match(l)
            if not m:
                raise SystemExit('%s: unexpected declaration line %r' % (name, l))
            cpp, var = m.group(1), m.group(2)
            if SKIP.match(cpp):
                aggregates.append(var)
                continue
            if cpp not in GROUP:
                raise SystemExit('%s: unsupported local type %s %s' % (name, cpp, var))
            groups[GROUP[cpp]].append(var)
            types[var] = cpp
        heads = [i for i, l in enumerate(lines) if l == 'MOVE_FORWARD: ;']
        if len(heads) != 1 or not re.match(r'^while \(timestep_number_\d+ <= Max_Loops_\d+\) \{$', lines[heads[0] + 1]):
            raise SystemExit('%s: loop head not found' % name)
        head = heads[0]
        refls = [i for i, l in enumerate(lines) if re.match(r'^while \(back_\d+ == 1\) \{$', l)]
        if len(refls) != 1 or refls[0] - 1 <= head + 1:
            raise SystemExit('%s: reflection loop not found' % name)
        refl = refls[0]
        drifts = [i for i, l in enumerate(lines) if re.match(r'^depoiko_\d+ = cs_cast<int>', l)]
        if len(drifts) != 1 or 'unsigned int depoDriftIter = 0;' not in lines[:drifts[0]] or drifts[0] - 1 in (refl - 1, refl, head + 1, trace_at):
            raise SystemExit('%s: drop-drift loop end not found' % name)
        # Two pause points: the step-loop head, and the reflection loop inside a step (one step can make up to
        # Max_Reflections passes). A paused reflection resumes at the reflection loop's own header (label RS_REFLECT just
        # before `while (back == 1)`), reached through the step-loop header: a jump into the middle of a loop would make
        # the control flow irreducible (measured: 8x slower kernel). The live sets come from the function with that label.
        probe = lines[:refl] + ['RS_REFLECT: ;'] + lines[refl:]
        scratch = [a for a in aggregates if re.match(r'^(kko|ReceptorConcentration)_\d+$', a)]
        live = {}
        for point, label in (('head', 'MOVE_FORWARD'), ('reflect', 'RS_REFLECT')):
            lv = live_at_head(probe, list(types) + aggregates, label)
            bad = sorted(a for a in lv if a in aggregates and a not in scratch)
            if bad:
                raise SystemExit('%s: Arr/Tuple locals live at %s, cannot be saved: %s' % (name, point, bad))
            live[point] = {v for v in lv if v in types}
        # the receptor row is rebuilt from receptorCount on resume, so it must be recomputed or restored even where the
        # loop itself only reads the row
        counts = [v for v in types if re.match(r'^receptorCount_\d+$', v)]
        if len(counts) != 1:
            raise SystemExit('%s: receptorCount local not found' % name)
        for point in live:
            live[point].add(counts[0])
        union = live['head'] | live['reflect']
        params = re.findall(r'(\w+)[,)]', header[header.index('('):])
        pure, replay_lines = replayable(lines, sorted(union), params)
        for g in groups:
            groups[g] = [v for v in groups[g] if v in union and v not in pure]
        nd, nf, ni, nu = (len(groups[g]) for g in 'dfiu')
        row_bytes = max(row_bytes, 8 + nd * 8 + nf * 4 + ni * 4 + nu * 4)
        # the two scratch rows, rebuilt on resume from the prologue's own assignments (without clearing)
        kko = [l for l in lines if re.match(r'^kko_\d+ = ParticleScratchRow<false>\(P\.ParticleSliceScratch,P\.NS\);$', l)]
        rec = [l for l in lines if re.match(r'^ReceptorConcentration_\d+ = ParticleScratchRow<true>\(P\.ParticleReceptorScratch,receptorCount_\d+\);$', l)]
        if len(kko) != 1 or len(rec) != 1:
            raise SystemExit('%s: scratch row assignments %d/%d' % (name, len(kko), len(rec)))
        rebuild = kko[0] + rec[0].replace('ParticleScratchRow<true>', 'ParticleScratchRow<false>')

        def ref(g, k):
            return 'rs_%s[%du*rs_c+rs_s]' % (g, k)

        def save_restore(point):
            save, restore = [], []
            for g in 'dfiu':
                for k, var in enumerate(groups[g]):
                    if var not in live[point]:
                        continue
                    cpp = types[var]
                    if cpp == 'bool':
                        save.append('%s=%s?1:0;' % (ref(g, k), var)); restore.append('%s=%s!=0;' % (var, ref(g, k)))
                    elif cpp == 'short':
                        save.append('%s=%s;' % (ref(g, k), var)); restore.append('%s=(short)%s;' % (var, ref(g, k)))
                    else:
                        save.append('%s=%s;' % (ref(g, k), var)); restore.append('%s=%s;' % (var, ref(g, k)))
            return save, restore
        save_h, restore_h = save_restore('head')
        save_r, restore_r = save_restore('reflect')
        o_d = 8
        o_f = o_d + nd * 8
        o_i = o_f + nf * 4
        o_u = o_i + ni * 4
        entry = ('// Resumable kernel (make_resumable.py): the status of launch slot rs_s is done by default. A paused particle\n'
                 '// (1 = at the step-loop head, 3 = at the reflection-loop head) recomputes its run constants, restores its saved\n'
                 '// locals and its scratch rows (same slot, not cleared) and continues where it paused.\n'
                 'const int rs_budget=P.ResumeStepBudget;int rs_work=0;\n'
                 'unsigned long long rs_c=(unsigned long long)P.ParticleResume.d[0],rs_s=(unsigned long long)blockIdx.x*blockDim.x+threadIdx.x;\n'
                 'unsigned char* rs_b=P.ParticleResume.p;int* rs_st=(int*)rs_b;double* rs_d=(double*)(rs_b+%du*rs_c);'
                 'float* rs_f=(float*)(rs_b+%du*rs_c);int* rs_i=(int*)(rs_b+%du*rs_c);unsigned int* rs_u=(unsigned int*)(rs_b+%du*rs_c);\n'
                 'bool rs_refl=false;\n'
                 'if(rs_budget>0){int rs_prev=rs_st[rs_s];if(rs_prev==2)return;rs_st[rs_s]=2;if(rs_prev==1||rs_prev==3){\n%s\n'
                 'if(rs_prev==1){\n%s\n}else{\n%s\nrs_refl=true;\n}\n%s\ngoto MOVE_FORWARD;}}'
                 % (o_d, o_f, o_i, o_u, '\n'.join(replay_lines), '\n'.join(restore_h), '\n'.join(restore_r), rebuild))
        pause_h = ('if(rs_budget>0&&++rs_work>rs_budget){\n%s\nrs_st[rs_s]=1;atomicAdd(&gral_resume_unfinished,1u);return;}'
                   % '\n'.join(save_h))
        pause_r = ('if(rs_budget>0&&++rs_work>rs_budget){\n%s\nrs_st[rs_s]=3;atomicAdd(&gral_resume_unfinished,1u);return;}'
                   % '\n'.join(save_r))
        # A new line goes at the end of the line before it, inside the markers, so the line numbers of the rest stay put.
        lines[trace_at] += mark('\n' + entry)
        # the step loop is entered once more for a paused reflection whatever its condition says now: that step had begun
        lines[head + 1] = lines[head + 1].replace('while (', 'while (' + mark('rs_refl || ('), 1).replace(') {', mark(')') + ') {', 1)
        lines[head + 1] += mark('\nif(rs_refl){rs_refl=false;goto RS_REFLECT;}\n' + pause_h)
        lines[refl - 1] += mark('\nRS_REFLECT: ;')
        lines[refl] += mark('\n' + pause_r)
        # wet-deposition drop drift can loop up to GRAL_DROP_DRIFT_MAX_ITER times per drop class within one step and has no
        # pause point: charge its iterations to the step budget (1 unit per 1024), so the next step pauses earlier
        lines[drifts[0] - 1] += mark('\nrs_work+=(int)(depoDriftIter>>10);')
        src = src[:start] + '\n'.join(lines) + src[end:]
    src = once(src, 'extern "C" {__device__ State P;}\n',
               'extern "C" {__device__ State P;}' + mark(
                   '\n// Resumable kernel: number of particles that paused in the last launch (the host clears it before each launch),\n'
                   '// and the bytes per launch slot of State.ParticleResume (make_resumable.py).\n'
                   'extern "C" {__device__ unsigned int gral_resume_unfinished;__device__ int gral_resume_row_bytes=%d;}' % row_bytes) + '\n')
    return src


def main():
    path = Path(sys.argv[1])
    raw = path.read_bytes().decode('utf8')
    crlf = '\r\n' in raw
    out = build(strip(raw.replace('\r\n', '\n')))
    if crlf:
        out = out.replace('\n', '\r\n')
    Path(sys.argv[2] if len(sys.argv) > 2 else path).write_bytes(out.encode('utf8'))


main()
