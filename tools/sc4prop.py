#!/usr/bin/env python3
"""Build new_properties.xml from the readable sources in src/ (syntax: docs/source-format.md).

    python tools/sc4prop.py build            write new_properties.xml
    python tools/sc4prop.py check            fail if new_properties.xml is not what src/ gives
    python tools/sc4prop.py build --out X    write another file

Only the Python standard library (3.10+) is needed. Errors are reported as file:line: message.
"""
import argparse
import ast
import json
import keyword
import os
import pathlib
import re
import sys
import warnings
from xml.sax.saxutils import escape

ROOT = pathlib.Path(__file__).resolve().parent.parent
HEADER = 'GENERATED FILE: edit the sources in src/ and run "python tools/sc4prop.py build" (see docs/source-format.md)'

# Names the formulas can use without a "let": source name -> PIM-X name.
MODEL = {'volume': 'Volume', 'height': 'Height', 'width': 'Width', 'depth': 'Depth',
         'lot_size_x': 'LotSizeX', 'lot_size_y': 'LotSizeY'}
FUNCTIONS = {'int', 'round', 'min', 'max', 'abs', 'sqrt', 'ceil', 'floor', 'pow'}
PIMX_CONSTANT = re.compile(r'(ItemOrderFor|QueryFor|SCCS|CannotCreate)\w+')  # sc4pimx/settings.py
RESERVED = {'id', 'name', 'icon', 'help', 'find', 'let', 'default', 'remove', 'preset', 'in', 'by', 'category',
            'property'}
NOT_FOR_LET = RESERVED | {'Test', 'LessThan', 'true', 'false', 'True', 'False', 'IID', 'below', 'otherwise'}
TYPES = {'Uint8', 'Uint32', 'Sint32', 'Sint64', 'Float32', 'Bool', 'String'}
HEX_ID = re.compile(r'0[xX][0-9a-fA-F]{1,8}')
WHOLE = re.compile(r'-?(0[xX][0-9a-fA-F]+|\d+)')
NOT_XML = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]')  # what XML 1.0 forbids
HEX_WIDTH = {'Uint32': 8, 'Sint32': 8, 'Uint8': 2, 'Sint64': 16}
PROPERTY_ATTRS = [('name', 'Name'), ('id', 'ID'), ('type', 'Type'), ('count', 'Count'), ('default', 'Default'),
                  ('min', 'MinValue'), ('max', 'MaxValue'), ('step', 'Step'), ('min_length', 'MinLength'),
                  ('max_length', 'MaxLength'), ('hex', 'ShowAsHex')]


class SourceError(Exception):
    def __init__(self, where, message):
        super().__init__('%s:%d: %s' % (where[0], where[1], message))


# --- formulas ----------------------------------------------------------------------------------------------------
# A formula is held as a Python syntax tree: PIM-X evaluates Python, so both notations print the same tree.
BINARY = {ast.Add: ('+', 1), ast.Sub: ('-', 1), ast.Mult: ('*', 2), ast.Div: ('/', 2), ast.Pow: ('^', 4)}
UNARY = 3


def number_text(text):
    """Shortest spelling of a numeric literal with the same value and type: 0x00001500 -> 0x1500, 10. -> 10.0"""
    if text[:2].lower() == '0x':
        return '0x%X' % int(text, 16)
    if re.fullmatch(r'\d*\.\d*', text):
        whole, _, fraction = text.partition('.')
        return '%s.%s' % (whole or '0', fraction.rstrip('0') or '0')
    return text


def pad_hex(text, width):
    sign, digits = ('-', text[1:]) if text.startswith('-') else ('', text)
    return sign + '0x' + digits[2:].zfill(width) if digits.startswith('0x') else text


def parse_python(text):
    """Python expression -> tree whose constants carry their spelling in .text"""
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        tree = ast.parse(text.strip(), mode='eval').body
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant):
            if isinstance(node.value, bool):
                node.text = str(node.value)
            elif isinstance(node.value, (int, float)):
                node.text = number_text(ast.get_source_segment(text.strip(), node))
            else:
                raise ValueError('strings are not allowed in a formula')
        elif isinstance(node, ast.BinOp):
            if type(node.op) not in BINARY:
                raise ValueError('operator not supported in a formula')
        elif isinstance(node, ast.UnaryOp):
            if not isinstance(node.op, ast.USub):
                raise ValueError('operator not supported in a formula')
        elif isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.keywords:
                raise ValueError('call not supported in a formula')
        elif not isinstance(node, (ast.Name, ast.Tuple, ast.expr_context, ast.operator, ast.unaryop)):
            raise ValueError('%s is not supported in a formula' % type(node).__name__)
    return tree


def print_formula(node, source, pad=0, level=0):
    """Tree -> text, in the source notation or (source=False) in the Python notation of the XML."""
    def go(n, lvl=0, p=0):
        return print_formula(n, source, p, lvl)
    if isinstance(node, ast.Constant):
        return node.text.lower() if source and isinstance(node.value, bool) else pad_hex(node.text, pad)
    if isinstance(node, ast.Name):
        if source:
            return {v: k for k, v in MODEL.items()}.get(node.id, node.id)
        return MODEL.get(node.id, node.id)
    if isinstance(node, ast.Tuple):
        items = [go(n, 0, 0 if source else pad or 8 if len(getattr(n, 'text', '')) > 4 else pad) for n in node.elts]
        if source:
            return '[%s]' % ', '.join(items)
        text = ','.join(items) + (',' if len(items) == 1 else '')
        return '(%s)' % text if level else text
    if isinstance(node, ast.Call):
        return '%s(%s)' % (node.func.id, (', ' if source else ',').join(go(a, 0 if source else 0.5) for a in node.args))
    if isinstance(node, ast.UnaryOp):
        text, own = '-' + go(node.operand, UNARY, pad), UNARY
    else:
        sign, own = BINARY[type(node.op)]
        if sign == '^':  # right associative; a minus sign needs no brackets on its right
            left, right = go(node.left, own + 1), go(node.right, UNARY)
            text = '%s %s %s' % (left, sign, right) if source else '%s**%s' % (left, right)
        else:
            left, right = go(node.left, own), go(node.right, own + 1)
            text = ('%s %s %s' if source else '%s%s%s') % (left, sign, right)
    return '(%s)' % text if own < level else text


def is_constant(node):
    """A number, true/false, or a list of them"""
    if isinstance(node, ast.Tuple):
        return all(is_constant(n) for n in node.elts)
    return isinstance(node.operand if isinstance(node, ast.UnaryOp) else node, ast.Constant)


def steps(node):
    """Test(LessThan(x,a),v, Test(LessThan(x,b),w, z)) -> (x, [(a, v), (b, w)], z), else None"""
    subject, branches = None, []
    while isinstance(node, ast.Call) and node.func.id == 'Test' and len(node.args) == 3:
        test = node.args[0]
        if not (isinstance(test, ast.Call) and test.func.id == 'LessThan' and len(test.args) == 2):
            break
        if subject is not None and ast.dump(test.args[0]) != ast.dump(subject):
            break
        subject = test.args[0]
        branches.append((test.args[1], node.args[1]))
        node = node.args[2]
    return (subject, branches, node) if branches else None


def call(name, *args):
    return ast.Call(ast.Name(name, ast.Load()), list(args), [])


# --- reader ------------------------------------------------------------------------------------------------------
TOKEN = re.compile(r'''(?P<space>[ \t\r]+)|(?P<comment>\#[^\n]*)|(?P<newline>\n)|(?P<string>"(?:\\.|[^"\\\n])*")
    |(?P<number>0[xX][0-9a-fA-F]+\b|\d+\.(?![\w.])|(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?\b)|(?P<word>[A-Za-z_]\w*)
    |(?P<op>:=|[-+*/^=,:(){}\[\]])''', re.X)


class Reader:
    def __init__(self, text, label):
        self.label, self.tokens, self.pos = label, [], 0
        line, at, depth = 1, 0, 0
        while at < len(text):
            m = TOKEN.match(text, at)
            if not m:
                raise SourceError((label, line), 'unexpected character %r' % text[at])
            kind, value, at = m.lastgroup, m.group(), m.end()
            if NOT_XML.search(value):
                raise SourceError((label, line), 'control characters are not allowed')
            if kind == 'op':
                depth += (value in '([') - (value in ')]')
            if kind == 'newline':
                line += 1
                if depth <= 0:
                    self.tokens.append(('newline', '\n', line - 1))
            elif kind == 'comment':
                if depth <= 0:
                    self.tokens.append((kind, value[1:].strip(), line))
            elif kind != 'space':
                self.tokens.append((kind, value, line))
        self.tokens += [('newline', '\n', line), ('end', 'end of file', line)]

    @property
    def tok(self):
        return self.tokens[self.pos]

    @property
    def where(self):
        return self.label, self.tok[2]

    def fail(self, message):
        raise SourceError(self.where, message)

    def next(self):
        self.pos += 1
        return self.tokens[self.pos - 1]

    def at(self, value):
        return self.tok[1] == value and self.tok[0] in ('op', 'word')

    def expect(self, value):
        if not self.at(value):
            self.fail('expected "%s", found "%s"' % (value, self.tok[1].strip() or 'end of line'))
        return self.next()

    def take(self, kind, what):
        if self.tok[0] != kind:
            self.fail('expected %s, found "%s"' % (what, self.tok[1].strip() or 'end of line'))
        return self.next()[1]

    def string(self):
        where, text = self.where, self.take('string', 'a text in double quotes')
        try:
            value = json.loads(text)
        except ValueError:
            raise SourceError(where, 'bad escape in %s (write a backslash as \\\\)' % text) from None
        if NOT_XML.search(value):
            raise SourceError(where, '%s contains a character that XML does not allow' % text)
        return value

    def hex_id(self):
        where, text = self.where, self.take('number', 'an ID')
        if not HEX_ID.fullmatch(text):
            raise SourceError(where, 'an ID is written 0x and up to 8 digits, not "%s"' % text)
        return text

    def whole(self):
        where, text = self.where, self.take('number', 'a number')
        if not text.isdigit():
            raise SourceError(where, 'expected a whole decimal number, found "%s"' % text)
        return text

    def end_statement(self):
        """End of a statement; returns the comment on the same line, if any."""
        comment = self.next()[1] if self.tok[0] == 'comment' else None
        if self.tok[0] == 'newline':
            self.next()
        elif not self.at('}'):
            self.fail('unexpected "%s"' % self.tok[1])
        return comment

    def skip_blank(self):
        while self.tok[0] in ('newline', 'comment'):
            self.next()

    def block(self):
        """Iterate over the statements of a { } block; comments on their own line are yielded as text."""
        self.expect('{')
        fresh = False
        while not self.at('}'):
            kind = self.tok[0]
            if kind == 'end':
                self.fail('missing "}"')
            elif kind == 'newline':
                self.next()
                fresh = True
            elif kind == 'comment':
                text = self.next()[1]
                yield text if fresh else None
            else:
                fresh = True
                yield self
        self.next()

    def raw(self):
        """A value copied as it is written: text, number or word."""
        if self.tok[0] == 'string':
            return self.string()
        sign = self.next()[1] if self.at('-') else ''
        if self.tok[0] not in ('number', 'word'):
            self.fail('expected a value')
        return sign + self.next()[1]

    def formula(self):
        """Formula, list or "by" table -> tree."""
        where = self.where
        if self.at('by'):
            self.next()
            subject, branches, otherwise = self.formula(), [], None
            for item in self.block():
                if item is not self:
                    continue
                if otherwise is not None:
                    self.fail('"otherwise" must be the last line of the table')
                if self.at('below'):
                    self.next()
                    limit = self.formula()
                    self.expect(':')
                    branches.append((limit, self.formula()))
                else:
                    self.expect('otherwise')
                    self.expect(':')
                    otherwise = self.formula()
                self.end_statement()
            if not branches or otherwise is None:
                raise SourceError(where, 'a "by" table needs at least one "below" line and an "otherwise" line')
            limits = [-b.operand.value if isinstance(b, ast.UnaryOp) else b.value for b, _ in branches if is_constant(b)
                      and not isinstance(b, ast.Tuple)]
            if limits != sorted(set(limits)):
                raise SourceError(where, 'the "below" limits must grow from line to line')
            for limit, value in reversed(branches):
                otherwise = call('Test', call('LessThan', subject, limit), value, otherwise)
            return otherwise
        out, depth = [], 0
        while self.tok[0] in ('number', 'word', 'op'):
            kind, value, _ = self.tok
            if value in ('{', '}', '=', ':=', ':') or (value == ',' and depth == 0):
                break
            depth += (value in '([') - (value in ')]')
            if depth < 0:
                self.fail('unbalanced "%s"' % value)
            if value == '[' and (out or depth > 1):
                self.fail('a list cannot be part of a formula')
            if value == '*' and out and out[-1] == '*':
                self.fail('write powers with ^')
            out.append({'^': '**', 'true': 'True', 'false': 'False'}.get(value, value))
            self.next()
        if not out:
            self.fail('expected a value or a formula')
        is_list = out[0] == '['
        if is_list and out[-1] != ']':
            raise SourceError(where, 'a list cannot be part of a formula')
        try:
            text = ' '.join(out)
            tree = parse_python('(%s,)' % text[1:-1].strip().rstrip(',') if is_list else text)
        except RecursionError:
            raise SourceError(where, 'formula too long') from None
        except (SyntaxError, ValueError) as e:
            raise SourceError(where, 'formula not valid: %s' % (e.msg if isinstance(e, SyntaxError) else e)) from None
        if not is_list and isinstance(tree, ast.Tuple):
            raise SourceError(where, 'write lists in square brackets')
        if any(isinstance(n, ast.Tuple) and n is not tree for n in ast.walk(tree)):
            raise SourceError(where, 'a list cannot contain another list')
        for n in ast.walk(tree):
            if isinstance(n, ast.Name) and n.id in MODEL.values():
                raise SourceError(where, 'write "%s" in lower case' % n.id)
            if isinstance(n, ast.Call) and n.func.id not in FUNCTIONS:
                raise SourceError(where, 'unknown function "%s"' % n.func.id)
            if isinstance(n, ast.Name) and n.id in MODEL:
                n.id = MODEL[n.id]
        return tree


def read_property(r):
    p = {'where': r.where, 'attrs': {}, 'items': []}
    p['symbol'] = r.take('word', 'the name of the property')
    known = dict(PROPERTY_ATTRS)
    for item in r.block():
        if item is not r:
            continue
        where, key = r.where, r.take('word', 'an attribute')
        if key == 'help' or key == 'format_help':
            p['items'].append(('HELP' if key == 'help' else 'FORMATHELP', r.string()))
        elif key == 'format':
            p['items'].append(('FORMAT', r.string()))
        elif key == 'options':
            for option in r.block():
                if option is r:
                    if r.at('help'):
                        r.next()
                        p['items'].append(('HELP', r.string()))
                    else:
                        at, value = r.where, r.raw()
                        if not (WHOLE.fullmatch(value.strip()) or value.startswith('Col:')):
                            raise SourceError(at, 'the value of an option is a whole number, not "%s"' % value)
                        r.expect('=')
                        p['items'].append(('OPTION', value, r.string()))
                    r.end_statement()
        elif key in known:
            if key in p['attrs']:
                raise SourceError(where, '"%s" is given twice' % key)
            r.expect('=')
            p['attrs'][key] = r.raw()
        else:
            raise SourceError(where, 'unknown attribute "%s"' % key)
        r.end_statement()
    for key in ('id', 'name', 'type'):
        if key not in p['attrs']:
            raise SourceError(p['where'], 'property %s has no %s' % (p['symbol'], key))
    a = p['attrs']
    if not re.fullmatch(r'0[xX][0-9a-fA-F]{1,8}|[A-Za-z_]\w*', a['id']):
        raise SourceError(p['where'], 'an ID is written 0x and up to 8 digits, not "%s"' % a['id'])
    if a['type'] not in TYPES:
        raise SourceError(p['where'], 'unknown type "%s": use %s' % (a['type'], ', '.join(sorted(TYPES))))
    if not re.fullmatch(r'-?\d+', a.get('count', '1')):
        raise SourceError(p['where'], 'count is a whole decimal number, not "%s"' % a['count'])
    for key in ('min', 'max'):
        if not WHOLE.fullmatch(a.get(key, '0')):
            raise SourceError(p['where'], '%s is a whole number, not "%s"' % (key, a[key]))
    if p['attrs'].get('hex', 'yes') not in ('yes', 'no'):
        raise SourceError(p['where'], 'hex must be yes or no')
    return p


def read_category(r):
    c = {'where': r.where, 'parent': None, 'filters': None, 'help': None, 'icon': None, 'body': [], 'presets': []}
    c['symbol'] = r.take('word', 'the name of the category')
    if r.at('in'):
        r.next()
        c['parent'] = r.take('word', 'the parent category')
    for item in r.block():
        if item is not r:
            if item is not None:
                c['body'].append(('comment', item))
            continue
        where = r.where
        if r.at('id') or r.at('name') or r.at('icon'):
            key = r.next()[1]
            if c.get(key) is not None:
                raise SourceError(where, '"%s" is given twice' % key)
            r.expect('=')
            c[key] = r.string() if key != 'id' else r.hex_id()
            r.end_statement()
        elif r.at('help'):
            r.next()
            if c['help'] is not None:
                raise SourceError(where, '"help" is given twice')
            c['help'] = r.string()
            r.end_statement()
        elif r.at('find'):
            r.next()
            c['filters'] = c['filters'] or []
            for f in r.block():
                if f is not r:
                    if f is not None:
                        c['filters'].append(('comment', f))
                    continue
                at, key = r.where, r.next()
                word = r.take('word', '"has", "lacks", "exists" or "missing"')
                if key[0] not in ('word', 'number') or word not in ('has', 'lacks', 'exists', 'missing'):
                    raise SourceError(at, 'a filter is: property has value / lacks value / exists / missing')
                value = r.take('number', 'a number') if word in ('has', 'lacks') else None
                if value and not re.fullmatch(r'0[xX][0-9a-fA-F]+|\d+', value):
                    raise SourceError(at, 'a filter needs a whole number')
                c['filters'].append(('filter', at, key[1], word, value, r.end_statement()))
            r.end_statement()
        elif r.at('preset'):
            r.next()
            name = r.string()
            r.expect('type')
            c['presets'].append((name, r.string()))
            r.end_statement()
        elif r.at('let'):
            r.next()
            name = r.take('word', 'a name')
            r.expect('=')
            tree = r.formula()
            c['body'].append(('let', where, name, tree, r.end_statement()))
        elif r.at('remove'):
            r.next()
            c['body'].append(('remove', where, r.next()[1], None, r.end_statement()))
        else:
            mode = 'default' if r.at('default') else 'assign'
            if mode == 'default':
                r.next()
            if r.tok[0] not in ('word', 'number'):
                r.fail('expected a property')
            key = r.next()[1]
            if r.at(':='):
                if mode == 'default':
                    r.fail('"default" takes "="')
                mode = 'computed'
                r.next()
            else:
                r.expect('=')
            if r.tok[0] == 'string':
                value = r.string()
            elif mode == 'default' and r.at('IID'):
                value = r.next()[1]
            else:
                value = r.formula()
            c['body'].append((mode, where, key, value, r.end_statement()))
    for key in ('id', 'name'):
        if c.get(key) is None:
            raise SourceError(c['where'], 'category %s has no %s' % (c['symbol'], key))
    return c


def read_lots(r):
    rows, seen = [], set()
    for item in r.block():
        if item is not r:
            continue
        where, word = r.where, r.take('word', 'a rule')

        def numbers():
            tree = r.formula()
            items = tree.elts if isinstance(tree, ast.Tuple) else [tree]
            if not all(isinstance(n, ast.Constant) and re.fullmatch(r'\d+' if word == 'zoning' else r'\d+(\.\d+)?', n.text)
                       for n in items):
                raise SourceError(where, 'expected a list of %snumbers' % ('whole ' if word == 'zoning' else ''))
            return ','.join(n.text for n in items)
        if word == 'density':
            purpose = r.take('word', 'a purpose')
            r.expect('wealth')
            wealth = r.whole()
            r.expect('=')
            ratio = numbers()
            r.end_statement()
            r.skip_blank()
            r.expect('texture')
            r.expect('=')
            rows.append(('STAGEvsDENSITY', [('purpose', purpose), ('wealth', wealth), ('ratio', ratio),
                                            ('baseTex', r.hex_id())]))
        elif word == 'zoning':
            purpose = r.take('word', 'a purpose')
            r.expect('zone')
            zone = r.whole()
            r.expect('height')
            height = r.whole()
            r.expect('=')
            rows.append(('ZONING', [('purpose', purpose), ('value', zone), ('stages', numbers()), ('height', height)]))
        elif word in ('max_slope_before_foundation', 'max_slope_allowed'):
            r.expect('=')
            if word in seen:
                raise SourceError(where, '"%s" is given twice' % word)
            seen.add(word)
            tag = 'MaxSlopeAllowed' if word == 'max_slope_allowed' else 'MaxSlopeBeforeLotFoundation'
            rows.append((tag, [('value', print_formula(r.formula(), False))]))
        else:
            raise SourceError(where, 'unknown rule "%s"' % word)
        r.end_statement()
    return rows


def read_sources(folder):
    files = sorted(pathlib.Path(folder).rglob('*.sc4prop'), key=lambda p: p.relative_to(folder).as_posix())
    if not files:
        raise SystemExit('no .sc4prop files in %s' % folder)
    texts = []
    for f in files:
        label = f.relative_to(folder.parent).as_posix()
        try:
            texts.append((label, f.read_text(encoding='utf-8-sig')))
        except UnicodeDecodeError as e:
            raise SourceError((label, f.read_bytes()[:e.start].count(b'\n') + 1), 'the file is not UTF-8') from None
    return read_texts(texts)


def read_texts(texts):
    model = {'properties': [], 'categories': [], 'families': [], 'lots': []}
    families = set()
    for label, text in texts:
        r = Reader(text, label)
        r.skip_blank()
        while r.tok[0] != 'end':
            word = r.next()[1]
            if word == 'property':
                model['properties'].append(read_property(r))
            elif word == 'category':
                model['categories'].append(read_category(r))
            elif word == 'families':
                for item in r.block():
                    if item is r:
                        where, value = r.where, r.hex_id()
                        if int(value, 16) in families:
                            raise SourceError(where, 'family %s is given twice' % value)
                        families.add(int(value, 16))
                        r.expect('=')
                        model['families'].append((value, r.string()))
                        r.end_statement()
                    elif item is not None:
                        model['families'].append((None, item))
            elif word == 'lot_creation':
                model['lots'] += read_lots(r)
            else:
                r.pos -= 1
                r.fail('expected property, category, families or lot_creation, found "%s"' % word)
            r.skip_blank()
    return model


# --- checks ------------------------------------------------------------------------------------------------------
def check_replacement(category, chain, lets):
    """PIM-X replaces the names of the lets one after the other as plain text, also inside longer words ("Cost" in
    "CostFactor"). It does no harm when the longer name is replaced first: repeat what PIM-X does and compare."""
    formulas, made = [], set()
    for node in chain:
        for row in node['body']:
            if row[0] in ('assign', 'computed') and isinstance(row[3], ast.AST) and row[2] not in made:
                made.add(row[2])
                formulas.append(row)
    words = set()
    for row in formulas + list(lets.values()):
        words.update(re.findall(r'\w+', print_formula(row[3], False)))
    risky = {name: word for name in lets for word in sorted(words) if name in word and name != word}
    if not risky:
        return
    texts = [(name, '(%s)' % print_formula(row[3], False)) for name, row in lets.items()]
    for row in formulas:
        expected = print_formula(row[3], False)
        found = expected
        while True:
            before = found
            for name, text in texts:
                found = found.replace(name, text)
            if found == before or len(found) > 1000000:
                break
        while True:
            before = expected
            expected = re.sub(r'\b[A-Za-z_]\w*', lambda m: '(%s)' % print_formula(lets[m[0]][3], False)
                              if m[0] in lets else m[0], expected)
            if expected == before:
                break
        if found != expected and not category['below'] & set(re.findall(r'[A-Za-z_]\w*', expected)):
            # (with names that only the children define, the check is made on the children)
            name, word = next(((n, w) for n, w in risky.items() if n in re.findall(r'\w+', ' '.join(
                t for _, t in texts)) or w in words))
            raise SourceError(row[1], 'PIM-X would compute "%s" of %s wrongly: it replaces names as plain text and '
                              '"%s" is part of "%s". Choose another name' % (row[2], category['symbol'], name, word))


def check(model):
    """Resolve the names and stop on mistakes that PIM-X would report late, badly or not at all."""
    props = {}
    ids = {}
    for p in model['properties']:
        key = p['attrs']['id']
        key = int(key, 16) if HEX_ID.fullmatch(key) else key
        if p['symbol'] in props or p['symbol'] in RESERVED:
            raise SourceError(p['where'], 'property name "%s" is reserved or already used' % p['symbol'])
        if key in ids:
            raise SourceError(p['where'], 'ID %s is already used by %s' % (p['attrs']['id'], ids[key]['symbol']))
        props[p['symbol']] = ids[key] = p

    def resolve(where, key):
        if key[0].isdigit():
            if not HEX_ID.fullmatch(key):
                raise SourceError(where, 'an ID is written 0x and up to 8 digits, not "%s"' % key)
            number = int(key, 16)
            if number not in ids:
                raise SourceError(where, 'property %s is not defined' % key)
            return number, ids[number]
        if key not in props:
            raise SourceError(where, 'unknown property "%s"' % key)
        if not HEX_ID.fullmatch(props[key]['attrs']['id']):
            raise SourceError(where, '"%s" has no numeric ID and cannot be used here' % key)
        return int(props[key]['attrs']['id'], 16), props[key]

    cats, cat_ids = {}, {}
    for c in model['categories']:
        if c['symbol'] in cats:
            raise SourceError(c['where'], 'category "%s" is already defined' % c['symbol'])
        number = int(c['id'], 16)
        if number in cat_ids:
            raise SourceError(c['where'], 'ID %s is already used by %s' % (c['id'], cat_ids[number]))
        if c['parent'] is None and cats:
            raise SourceError(c['where'], 'category "%s" needs a parent ("in ..."): only the first one is the root'
                              % c['symbol'])
        if c['parent'] is not None and c['parent'] not in cats:  # PIM-X reads the file once, parents first
            raise SourceError(c['where'], 'parent category "%s" is not defined before this one' % c['parent'])
        cats[c['symbol']], cat_ids[number] = c, c['symbol']
        c['lets'], c['below'] = {}, set()
        seen = set()
        for row in c['body']:
            if row[0] == 'let':
                if row[2] in c['lets']:
                    raise SourceError(row[1], '"%s" is given twice in this category' % row[2])
                if row[2] in NOT_FOR_LET or keyword.iskeyword(row[2]) or row[2] in MODEL or row[2] in MODEL.values() or row[2] in FUNCTIONS or PIMX_CONSTANT.fullmatch(row[2]):
                    raise SourceError(row[1], '"%s" is a built-in name' % row[2])
                c['lets'][row[2]] = row
            elif row[0] != 'comment':
                number, _ = resolve(row[1], row[2])
                if number in seen:
                    raise SourceError(row[1], '"%s" is given twice in this category' % row[2])
                seen.add(number)
        parent = c['parent']
        while parent:
            cats[parent]['below'].update(c['lets'])
            parent = cats[parent]['parent']

    def names(tree):
        return {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}

    for c in model['categories']:
        chain, node = [], c
        while node:
            chain.append(node)
            node = cats.get(node['parent'])
        lets = {}  # nearest definition first: the order in which PIM-X replaces them
        for node in chain:
            for name, row in node['lets'].items():
                lets.setdefault(name, row)
        for row in c['body']:
            if row[0] == 'comment' or not isinstance(row[3], ast.AST):
                continue
            for name in names(row[3]):
                if not (name in lets or name in c['below'] or name in MODEL.values() or name in FUNCTIONS
                        or name in ('Test', 'LessThan') or PIMX_CONSTANT.fullmatch(name)):
                    raise SourceError(row[1], 'unknown name "%s"' % name)
        done = set()

        def visit(name, path):
            if name in path:  # PIM-X would never finish
                raise SourceError(lets[name][1], '"%s" is computed from itself (in %s)' % (name, c['symbol']))
            if name in lets and name not in done:
                for other in names(lets[name][3]):
                    visit(other, path + (name,))
                done.add(name)
        for name in lets:
            visit(name, ())
        check_replacement(c, chain, lets)
    return resolve, cats


# --- XML ---------------------------------------------------------------------------------------------------------
def attr(text):
    return '"%s"' % escape(text, {'"': '&quot;', '\n': '&#10;', '\t': '&#9;', '\r': '&#13;'})


def comment(text):
    text = re.sub(r'-(?=-)', '- ', text)  # "--" cannot appear in an XML comment
    return '<!--%s-->' % (text + ' ' if text.endswith('-') else text)


def constant(tree, width):
    items = tree.elts if isinstance(tree, ast.Tuple) else [tree]
    return ','.join(print_formula(n, False, width) for n in items)


def to_xml(model):
    resolve, cats = check(model)
    out = ['<?xml version="1.0" encoding="UTF-8"?>', '<ExemplarProperties>', comment(HEADER), '<PROPERTIES>']
    for p in model['properties']:
        a = dict(p['attrs'])
        if 'hex' in a:
            a['hex'] = 'Y' if a['hex'] == 'yes' else 'N'
        out.append('  <PROPERTY %s>' % ' '.join('%s=%s' % (x, attr(a[k])) for k, x in PROPERTY_ATTRS if k in a))
        for item in p['items']:
            if item[0] == 'OPTION':
                out += ['    <OPTION Value=%s Name=%s>' % (attr(item[1]), attr(item[2])), '    </OPTION>']
            elif item[0] == 'FORMAT':
                out.append('    <FORMAT Type=%s/>' % attr(item[1]))
            else:
                out += ['    <%s>' % item[0], escape(item[1]), '</%s>' % item[0]]
        out.append('  </PROPERTY>')
    out += ['</PROPERTIES>', '', '<CATEGORIES>', '']
    for c in model['categories']:
        parent = cats[c['parent']]['id'] if c['parent'] else '0x00000000'
        img = ' img=%s' % attr(c['icon']) if c['icon'] is not None else ''
        out.append('<CATEGORY Name=%s ID="%s" ParentID="%s"%s>' % (attr(c['name']), c['id'], parent, img))
        if c['help'] is not None:
            out += ['<HELP>', escape(c['help']), '</HELP>']
        if c['filters'] is not None:
            out.append('<FILTERS>')
            for f in c['filters']:
                if f[0] == 'comment':
                    out.append(' ' + comment(f[1]))
                    continue
                number, p = resolve(f[1], f[2])
                value = ''
                if f[4] is not None:
                    value = ' Value="%s"' % pad_hex(number_text(f[4]), HEX_WIDTH.get(p['attrs']['type'], 0))
                out.append(' <%s ID="0x%08X"%s/>%s' % ('NEEDED' if f[3] in ('has', 'exists') else 'NOT', number, value,
                                                       comment(f[5]) if f[5] else ''))
            out.append('</FILTERS>')
        if c['body']:
            out.append('<PROPERTIES>')
            for row in c['body']:
                if row[0] == 'comment':
                    out.append(' ' + comment(row[1]))
                    continue
                mode, where, key, value, note = row
                if mode == 'let':
                    text = print_formula(value, False)
                    out.append(' <eval name="%s" value=%s/>%s' % (key, attr(text), comment(note) if note else ''))
                    continue
                number, p = resolve(where, key)
                width = HEX_WIDTH.get(p['attrs']['type'], 0)
                if mode == 'remove':
                    kind, text = 'Remove', '%08X' % number
                elif isinstance(value, str):
                    if mode == 'computed':
                        raise SourceError(where, '":=" needs a number or a list')
                    kind, text = 'Set' if mode == 'default' else 'Value', value
                elif is_constant(value) and mode != 'computed':
                    kind, text = 'Set' if mode == 'default' else 'Value', constant(value, width)
                elif mode == 'default':
                    raise SourceError(where, '"default" needs a constant, not a formula')
                else:
                    kind, text = 'Eval', print_formula(value, False, width)
                out.append(' <PROPERTY ID="0x%08X" %s=%s/>%s' % (number, kind, attr(text),
                                                                 comment(note or p['attrs']['name'])))
            out.append('</PROPERTIES>')
        for name, kind in c['presets']:
            out += ['<PRESET Name=%s Type=%s>' % (attr(name), attr(kind)), '  <PROPERTIES/>', '</PRESET>']
        out += ['</CATEGORY>', '']
    out += ['</CATEGORIES>', '', '  <FAMILIES>']
    out += ['    ' + (comment(name) if number is None else '<FAMILY ID="%s" Name=%s/>' % (number, attr(name)))
            for number, name in model['families']]
    out += ['  </FAMILIES>', '<LOTCREATION>']
    out += ['<%s %s/>' % (tag, ' '.join('%s=%s' % (k, attr(v)) for k, v in attrs)) for tag, attrs in model['lots']]
    return '\n'.join(out + ['</LOTCREATION>', '</ExemplarProperties>', ''])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('command', choices=['build', 'check'])
    ap.add_argument('--src', type=pathlib.Path, default=ROOT / 'src')
    ap.add_argument('--out', type=pathlib.Path, default=ROOT / 'new_properties.xml')
    args = ap.parse_args()
    try:
        text = to_xml(read_sources(args.src.resolve()))
    except SourceError as e:
        sys.exit('error: %s' % e)
    except RecursionError:
        sys.exit('error: a formula is too long')
    if args.command == 'build':
        temporary = args.out.with_name(args.out.name + '.tmp')
        temporary.write_bytes(text.encode('utf-8'))
        os.replace(temporary, args.out)
        print('%s written' % args.out.name)
    elif not args.out.exists() or args.out.read_bytes().replace(b'\r\n', b'\n') != text.encode('utf-8'):
        sys.exit('%s is not what src/ gives: change src/ and run "python tools/sc4prop.py build"' % args.out.name)
    else:
        print('%s matches src/' % args.out.name)


if __name__ == '__main__':
    main()
