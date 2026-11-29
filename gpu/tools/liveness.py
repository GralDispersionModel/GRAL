"""Live-at-loop-head analysis of the hoisted locals of the two trajectory functions in generated.cu (make_resumable.py).

Why: the translator hoisted every C# local to the top of the function. The compiler of the unchanged kernel still sees
that a step temporary is dead at the step-loop head. Saving such a temporary at the pause point would make it live
through the whole loop; v1 save-all raised the fresh kernel's local memory from 320 to 2688 bytes and made the
unpaused run about 2.5x slower. Only the locals that are live at the loop head (MOVE_FORWARD) are saved and restored.

How: the function body (after the hoisted declarations) is parsed into statements (blocks, if/else, for, while,
goto/labels, return, break, continue, expression statements) and a control-flow graph; a standard backward dataflow
gives the locals live on entry to the MOVE_FORWARD label. It is conservative:
- a statement defines (kills) a local only in the form `name = <expr>` where the whole statement is that assignment;
  `++`, `+=`, calls that take a reference, and any other write count as reads;
- every other occurrence of a name (not after `.` or `->`) is a read;
- one exception: in `if (GridCellLookup(i,j,r))` the out-parameter r counts as written by the test (the kernel reads
  r only inside that if).
The caller may pass any label: make_resumable.py also asks for the live set at a label it puts before the reflection
loop (`while (back == 1)`).
Byte identity of paused runs (any step budget) against unpaused runs is the end-to-end check.
"""
import re

TOKEN = re.compile(r'\s*(?:(?P<num>(?:0[xX][0-9a-fA-F]+|\d+\.?\d*(?:[eE][-+]?\d+)?|\.\d+(?:[eE][-+]?\d+)?)[uUlLfF]*)'
                   r'|(?P<id>[A-Za-z_]\w*)|(?P<op>->|\+\+|--|<<=|>>=|<<|>>|<=|>=|==|!=|&&|\|\||[-+*/%&|^]=|::|[{}()\[\];,.?:<>=!~+\-*/%&|^]))')
KEYWORDS = {'if', 'else', 'for', 'while', 'goto', 'return', 'break', 'continue'}


def tokenize(text):
    out, pos = [], 0
    text = re.sub(r'//[^\n]*', '', text)
    while pos < len(text):
        m = TOKEN.match(text, pos)
        if not m or m.end() == pos:
            if text[pos:].strip() == '':
                break
            raise SyntaxError('cannot tokenize near %r' % text[pos:pos + 60])
        out.append(m.group('num') or m.group('id') or m.group('op'))
        pos = m.end()
    return out


class Graph:
    def __init__(self, names):
        self.names = set(names)
        self.uses, self.defs, self.succ = [], [], []
        self.labels = {}
        self.exit = self.node(set(), set(), [])

    def node(self, uses, defs, succ):
        self.uses.append(uses); self.defs.append(defs); self.succ.append(list(succ))
        return len(self.uses) - 1

    def refs(self, toks):
        return {t for i, t in enumerate(toks) if t in self.names and not (i > 0 and toks[i - 1] in ('.', '->'))}

    def expr_node(self, toks, succ):
        if len(toks) >= 2 and toks[0] in self.names and toks[1] == '=':
            return self.node(self.refs(toks[2:]), {toks[0]}, [succ])
        return self.node(self.refs(toks), set(), [succ])

    def label(self, name):
        if name not in self.labels:
            self.labels[name] = self.node(set(), set(), [])
        return self.labels[name]


class Parser:
    def __init__(self, toks, graph):
        self.t, self.i, self.g = toks, 0, graph

    def peek(self, k=0):
        return self.t[self.i + k] if self.i + k < len(self.t) else None

    def take(self, expect=None):
        tok = self.t[self.i]
        if expect is not None and tok != expect:
            raise SyntaxError('expected %r, got %r at token %d (%s)' % (expect, tok, self.i, ' '.join(self.t[self.i - 8:self.i + 8])))
        self.i += 1
        return tok

    def until(self, stop):
        """Tokens up to (not including) `stop` at paren/bracket/brace depth 0."""
        out, depth = [], 0
        while True:
            tok = self.peek()
            if tok is None:
                raise SyntaxError('unexpected end looking for %r' % stop)
            if depth == 0 and tok == stop:
                return out
            if tok in '([{':
                depth += 1
            elif tok in ')]}':
                depth -= 1
            out.append(self.take())

    def parse_block_items(self, end_token):
        items = []
        while self.peek() != end_token:
            items.append(self.statement())
        return items

    def statement(self):
        tok = self.peek()
        if tok == '{':
            self.take('{')
            items = self.parse_block_items('}')
            self.take('}')
            return ('block', items)
        if tok == ';':
            self.take(';')
            return ('empty',)
        if tok == 'if':
            self.take('if'); self.take('(')
            cond = self.until(')'); self.take(')')
            then = self.statement()
            other = None
            if self.peek() == 'else':
                self.take('else')
                other = self.statement()
            return ('if', cond, then, other)
        if tok == 'while':
            self.take('while'); self.take('(')
            cond = self.until(')'); self.take(')')
            return ('while', cond, self.statement())
        if tok == 'for':
            self.take('for'); self.take('(')
            init = self.until(';'); self.take(';')
            cond = self.until(';'); self.take(';')
            incr = self.until(')'); self.take(')')
            return ('for', init, cond, incr, self.statement())
        if tok == 'goto':
            self.take('goto'); name = self.take(); self.take(';')
            return ('goto', name)
        if tok == 'return':
            self.take('return'); val = self.until(';'); self.take(';')
            return ('return', val)
        if tok in ('break', 'continue'):
            self.take(); self.take(';')
            return (tok,)
        if tok not in KEYWORDS and self.peek(1) == ':' and self.peek(2) != ':':
            name = self.take(); self.take(':')
            return ('label', name)
        toks = self.until(';'); self.take(';')
        if any(t in KEYWORDS for t in toks):
            raise SyntaxError('keyword inside an expression statement: ' + ' '.join(toks[:20]))
        return ('expr', toks)


def build(g, st, succ, brk, cont):
    kind = st[0]
    if kind == 'block':
        cur = succ
        for item in reversed(st[1]):
            cur = build(g, item, cur, brk, cont)
        return cur
    if kind == 'empty':
        return succ
    if kind == 'expr':
        return g.expr_node(st[1], succ)
    if kind == 'if':
        then = build(g, st[2], succ, brk, cont)
        other = build(g, st[3], succ, brk, cont) if st[3] is not None else succ
        # `if (GridCellLookup(i,j,r))`: r is an out-parameter (the generated kernel reads it only where the call returned
        # true), so the test defines r instead of reading it
        cond, outs = st[1], set()
        if len(cond) >= 4 and cond[0] == 'GridCellLookup' and cond[-1] == ')' and cond[-2] in g.names:
            outs = {cond[-2]}
        return g.node(g.refs(cond) - outs, outs, [then, other])
    if kind == 'while':
        c = g.node(g.refs(st[1]), set(), [])
        body = build(g, st[2], c, succ, c)
        g.succ[c] = [body, succ]
        return c
    if kind == 'for':
        c = g.node(g.refs(st[2]), set(), [])
        inc = g.expr_node(st[3], c) if st[3] else c
        body = build(g, st[4], inc, succ, inc)
        g.succ[c] = [body, succ]
        return g.expr_node(st[1], c) if st[1] else c
    if kind == 'goto':
        return g.node(set(), set(), [g.label(st[1])])
    if kind == 'label':
        lab = g.label(st[1])
        g.succ[lab] = [succ]
        return lab
    if kind == 'return':
        return g.node(g.refs(st[1]), set(), [g.exit])
    if kind == 'break':
        return g.node(set(), set(), [brk])
    if kind == 'continue':
        return g.node(set(), set(), [cont])
    raise ValueError(kind)


def live_at_head(lines, names, label='MOVE_FORWARD'):
    """lines: the function text split in lines, line 0 = header; the hoisted declarations end before `int trace_slot=`."""
    trace_at = next(i for i, l in enumerate(lines) if l.startswith('int trace_slot='))
    text = '\n'.join(lines[trace_at:])
    end = text.rstrip().rfind('}')
    toks = tokenize(text[:end])  # without the closing brace of the function
    g = Graph(names)
    p = Parser(toks, g)
    items = p.parse_block_items(None)
    build(g, ('block', items), g.exit, None, None)
    if label not in g.labels:
        raise SyntaxError('no label ' + label)
    n = len(g.uses)
    live_in = [set() for _ in range(n)]
    changed = True
    while changed:
        changed = False
        for v in range(n - 1, -1, -1):
            out = set()
            for s in g.succ[v]:
                out |= live_in[s]
            new = g.uses[v] | (out - g.defs[v])
            if new != live_in[v]:
                live_in[v] = new
                changed = True
    return live_in[g.labels[label]]


def dead_locals(lines, names):
    live = live_at_head(lines, names)
    return {n: 'dead' for n in names if n not in live}
