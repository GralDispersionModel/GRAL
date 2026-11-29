"""Generate the resumable kernel gpu/runtime/generated.cu from gpu/tools/generated.pristine.cu.

Usage: make_resumable.py <pristine generated.cu> <output generated.cu> [<report.json>]

Rerun after every change of generated.pristine.cu (check_generated.py compares the result with gpu/runtime/generated.cu).
What it does, each edit asserted to match exactly once:
- State: adds `Arr<unsigned char,2> ParticleResume; int ResumeStepBudget;` after ParticleSliceScratch.
- Adds the device symbols gral_resume_unfinished (pause counter, written by the kernel) and gral_resume_row_bytes
  (bytes per particle the host must allocate in ParticleResume). The counter cannot be a State field: on HIP the
  State lives in constant memory.
- For each of the two trajectory functions: after the trace_slot line, an entry block (status DONE by default; a
  PAUSED particle restores the saved locals, rebuilds the two scratch rows without clearing and jumps to
  MOVE_FORWARD); at the head of the step loop, a pause block (after ResumeStepBudget steps since entry: save the
  locals, status PAUSED, count it, return without the REMOVE_PARTICLE epilogue).
- Saved locals: every hoisted scalar local (float, double, int, unsigned int, bool, short) that is live at the loop
  head (liveness.py, a conservative dataflow over the parsed function). Option --save-all saves all of them instead
  (correct too, but it keeps every temporary live through the loop: about 2.5x slower on Boiler).
  The Arr and Tuple temporaries are not saved; kko and ReceptorConcentration are rebuilt from the same launch slot.
- After the wet-deposition drop-drift loop, its iterations are charged to the budget (1 unit per 1024 iterations).
  The loop itself has no pause point, so one step with heavy drift is not bounded.
- ResumeStepBudget <= 0 disables all of it (no status reads or writes).
Saved-state layout per launch slot s, capacity c = ParticleResume.d[0] (structure of arrays):
  status int [c] (region of 8*c bytes, so the doubles stay 8-byte aligned) | doubles [ND][c] | floats [NF][c] | ints (int, bool, short) [NI][c] | unsigned ints [NU][c]
Status: 0 new (host clears it per launch range), 1 paused, 2 done.
"""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from liveness import live_at_head  # noqa: E402
from replay import replayable  # noqa: E402

SAVE_ALL = '--save-all' in sys.argv
if SAVE_ALL:
    sys.argv.remove('--save-all')

FUNCS = [
    # name, header, scratch rebuild lines (kko, receptor row) derived from the prologue
    ('fresh', '__device__ void Zeitschleife_Calculate(int nteil) {'),
    ('residual', '__device__ void ZeitschleifeNonSteadyState_ParticleDriver(int i,int j,int k,int SG,float TransConcentration,int splitIndex,int trace_index) {'),
]
GROUP = {'double': 'd', 'float': 'f', 'int': 'i', 'bool': 'i', 'short': 'i', 'unsigned int': 'u'}
SKIP = re.compile(r'^(Arr<|Tuple\d<)')
DECL = re.compile(r'^(.+) ([A-Za-z_][A-Za-z_0-9]*)\{\};$')


def once(text, old, new):
    n = text.count(old)
    if n != 1:
        raise SystemExit('expected exactly one match, found %d: %r' % (n, old[:120]))
    return text.replace(old, new)


def build(src):
    report = {}
    src = once(src, 'Arr<int,2> ParticleSliceScratch; int ParticleWindowFirst;',
               'Arr<int,2> ParticleSliceScratch; Arr<unsigned char,2> ParticleResume; int ResumeStepBudget; int ParticleWindowFirst;')
    row_bytes = 0
    for name, header in FUNCS:
        start = src.index(header)
        # the function ends before the next top-level definition (inner blocks also close with '}' at column 0)
        end = min(i for i in (src.find('\n__device__ ', start + 1), src.find('\nextern ', start + 1)) if i > 0)
        body = src[start:end]
        lines = body.split('\n')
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
        if len(refls) != 1:
            raise SystemExit('%s: reflection loop not found' % name)
        refl = refls[0]
        # Two pause points: the step-loop head, and the reflection loop inside a step (one step can make up to
        # Max_Reflections passes). A paused reflection resumes at the reflection loop's own header (label RS_REFLECT just
        # before `while (back == 1)`), reached through the step-loop header: a jump into the middle of a loop would make
        # the control flow irreducible (measured: 8x slower kernel). The live sets come from the pristine function with
        # that label inserted.
        probe = lines[:refl] + ['RS_REFLECT: ;'] + lines[refl:]
        scratch = [a for a in aggregates if re.match(r'^(kko|ReceptorConcentration)_\d+$', a)]
        live = {}
        for point, label in (('head', 'MOVE_FORWARD'), ('reflect', 'RS_REFLECT')):
            if SAVE_ALL:
                live[point] = set(types)
                continue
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
        dead = [v for v in types if v not in union]
        # live locals that a prologue statement of run constants sets once are recomputed on resume (replay.py)
        params = re.findall(r'(\w+)[,)]', header[header.index('('):])
        pure, replay_lines = (set(), []) if SAVE_ALL else replayable(lines, sorted(union), params)
        for g in groups:
            groups[g] = [v for v in groups[g] if v in union and v not in pure]
        nd, nf, ni, nu = (len(groups[g]) for g in 'dfiu')
        rb = 8 + nd * 8 + nf * 4 + ni * 4 + nu * 4
        row_bytes = max(row_bytes, rb)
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
        entry = ('// Resumable kernel (v1, make_resumable.py): the status of launch slot rs_s is done by default. A paused particle\n'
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
        lines.insert(refl + 1, pause_r)
        lines.insert(refl, 'RS_REFLECT: ;')
        # the step loop is entered once more for a paused reflection whatever its condition says now: that step had begun
        lines[head + 1] = lines[head + 1].replace('while (', 'while (rs_refl || (', 1).replace(') {', ')) {', 1)
        lines.insert(head + 2, 'if(rs_refl){rs_refl=false;goto RS_REFLECT;}\n' + pause_h)
        lines.insert(trace_at + 1, entry)
        # wet-deposition drop drift can loop up to GRAL_DROP_DRIFT_MAX_ITER times per drop class within one step and has no
        # pause point: charge its iterations to the step budget (1 unit per 1024), so the next step pauses earlier
        drifts = [i for i, l in enumerate(lines) if re.match(r'^depoiko_\d+ = cs_cast<int>', l)]
        if len(drifts) != 1 or 'unsigned int depoDriftIter = 0;' not in lines[:drifts[0]]:
            raise SystemExit('%s: drop-drift loop end not found' % name)
        lines.insert(drifts[0], 'rs_work+=(int)(depoDriftIter>>10);')
        src = src[:start] + '\n'.join(lines) + src[end:]
        report[name] = {'doubles': nd, 'floats': nf, 'ints': ni, 'uints': nu, 'row_bytes': rb,
                        'saved_locals': nd + nf + ni + nu, 'live_head': len(live['head']), 'live_reflect': len(live['reflect']),
                        'not_saved_dead': len(dead), 'replayed': len(pure)}
    src = once(src, 'extern "C" {__device__ State P;}\n',
               'extern "C" {__device__ State P;}\n'
               '// Resumable kernel: number of particles that paused in the last launch (the host clears it before each launch),\n'
               '// and the bytes per launch slot of State.ParticleResume (make_resumable.py).\n'
               'extern "C" {__device__ unsigned int gral_resume_unfinished;__device__ int gral_resume_row_bytes=%d;}\n' % row_bytes)
    # an entry point that reads the row-size symbol, so the compiler keeps it (the host reads it with cuModuleGetGlobal)
    src = once(src, 'extern "C" __global__ void gral_state_size(unsigned long long* result){*result=sizeof(State);}',
               'extern "C" __global__ void gral_state_size(unsigned long long* result){*result=sizeof(State);}\n'
               'extern "C" __global__ void gral_resume_layout(int* result){*result=gral_resume_row_bytes;}')
    report['row_bytes'] = row_bytes
    return src, report


def main():
    raw = Path(sys.argv[1]).read_bytes().decode('utf8')
    crlf = '\r\n' in raw
    out, report = build(raw.replace('\r\n', '\n'))
    if crlf:
        out = out.replace('\n', '\r\n')
    Path(sys.argv[2]).write_bytes(out.encode('utf8'))
    if len(sys.argv) > 3:
        Path(sys.argv[3]).write_text(json.dumps(report, indent=1), encoding='utf8')
    print(json.dumps(report))


main()
