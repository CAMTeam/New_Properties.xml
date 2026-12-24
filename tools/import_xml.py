#!/usr/bin/env python3
"""Turn a new_properties.xml into the sources of src/, and compare two XML files by content.

    python tools/import_xml.py import FILE.xml [--src src]    rewrite all the sources from FILE.xml
    python tools/import_xml.py compare OLD.xml NEW.xml        list what differs, ignoring layout and number spelling

"import" replaces the files in src/: use it to take over a file edited by hand or a new upstream version, then review
the result with git diff.
"""
import argparse
import ast
import collections
import json
import pathlib
import re
import sys
import textwrap
import xml.dom.minidom

from sc4prop import (PROPERTY_ATTRS, RESERVED, ROOT, is_constant, number_text, parse_python, print_formula, steps)

SYMBOLS = {0x48D71EE0: 'jail_capacity', 0x48D71ED5: 'dispatches'}  # shorter than the official name
# First category of each file, in the order of the XML
FILES = [(0xEC8FBA75, '01-general'), (0x0C8FBB86, '02-residential'), (None, '03-commercial'), (None, '04-industrial'),
         (None, '05-mixed-use'), (0xCC8FBC2D, '06-ploppable'), (0x2C8FBC37, '07-education'), (None, '08-parks'),
         (None, '09-health'), (0x2CB2368C, '10-fire'), (0x6CB236A7, '11-police'), (0x4CB23866, '12-power'),
         (None, '13-waste'), (None, '14-water'), (None, '15-transportation'), (None, '16-landmarks'),
         (None, '17-rewards'), (None, '18-props'), (None, '19-lots')]
START_NAMES = {'03-commercial': 'Commercial Service', '04-industrial': 'Industrial', '05-mixed-use': 'Mixed-Use (R-C-I)',
               '08-parks': 'Park', '09-health': 'Hospital', '13-waste': 'Incinerator', '14-water': 'Water',
               '15-transportation': 'Transportation', '16-landmarks': 'Landmark', '17-rewards': 'Reward Menu',
               '18-props': 'Prop', '19-lots': 'Lots'}


def elements(node, tag=None):
    return [n for n in node.childNodes if n.nodeType == n.ELEMENT_NODE and tag in (None, n.tagName)]


def text_of(node):
    return ''.join(n.data for n in node.childNodes if n.nodeType in (n.TEXT_NODE, n.CDATA_SECTION_NODE)).strip()


def number(text):
    return int(text, 16) if text[:2].lower() == '0x' else int(text)


def plain(text):
    return re.sub(r'[^a-z0-9]', '', text.lower())


def quote(text):
    return json.dumps(text, ensure_ascii=False)


def slug(name):
    name = re.sub(r'\$+', lambda m: ' %s ' % ('low', 'medium', 'high')[min(len(m[0]), 3) - 1], name)
    name = name.replace('%', ' percent ').replace("'", '')
    name = re.sub(r'(?<=[a-z0-9])(?=[A-Z][a-z])', ' ', name)
    name = re.sub(r'\W+', '_', name, flags=re.A).strip('_').lower()
    name = re.sub(r'(?<![a-z0-9])([a-z]+)_\1(?![a-z0-9])', r'\1', name)  # "($) Low Wealth" is low_wealth
    return 'n' + name if not name or name[0].isdigit() else name


def bare(text):
    return text if re.fullmatch(r'-?(0[xX][0-9a-fA-F]+|\d+(\.\d+)?)|[A-Za-z_]\w*', text) else quote(text)


def comments(node):
    return [' '.join(line.split()) for line in node.data.splitlines() if line.strip()]


def literal(text, kind):
    """Constant of a Value or Set attribute -> source text"""
    if kind != 'String':
        items = [t.strip() for t in text.split(',')]
        if all(re.fullmatch(r'-?(0[xX][0-9a-fA-F]+|0|[1-9]\d*|\d+\.\d*|\d*\.\d+)|True|False', t) for t in items):
            items = [t.lower() if t in ('True', 'False') else '-' + number_text(t[1:]) if t[0] == '-' else number_text(t)
                     for t in items]
            return items[0] if len(items) == 1 else '[%s]' % ', '.join(items)
    return quote(text)


def assignment(left, tree, sign='='):
    table = steps(tree)
    if table:
        subject, branches, otherwise = table
        rows = [('below %s:' % print_formula(a, True), print_formula(v, True)) for a, v in branches]
        rows.append(('otherwise:', print_formula(otherwise, True)))
        width = max(len(a) for a, _ in rows)
        return ['%s %s by %s {' % (left, sign, print_formula(subject, True))] + \
               ['  %-*s %s' % (width, a, v) for a, v in rows] + ['}']
    return ['%s %s %s' % (left, sign, print_formula(tree, True))]


def wrap(line, indent):
    """Break a long list over several lines."""
    if len(indent + line) <= 118 or '[' not in line or '"' in line or not line.endswith(']'):
        return [indent + line]
    head, body = line.split('[', 1)
    return [indent + head + '['] + textwrap.wrap(body[:-1], 118, initial_indent=indent + '    ',
                                                 subsequent_indent=indent + '    ', break_long_words=False,
                                                 break_on_hyphens=False) + [indent + ']']


def shadowed(node):
    """PROPERTY elements without effect: the same ID and attribute come again later, and PIM-X keeps the last."""
    last = {}
    for e in elements(node, 'PROPERTY'):
        for k in e.attributes.keys():
            if k != 'ID':
                last[number(e.getAttribute('ID')), k] = e
    return [e for e in elements(node, 'PROPERTY') if e not in last.values()]


def rows_with_comments(node):
    """Child elements and comments; a comment on the line of an element is given with it."""
    out, same_line = [], False
    for n in node.childNodes:
        if n.nodeType == n.TEXT_NODE:
            same_line = same_line and '\n' not in n.data
        elif n.nodeType == n.COMMENT_NODE:
            lines = comments(n)
            if same_line and out[-1][1] is None and len(lines) == 1:
                out[-1][1] = lines[0]
            else:
                out += [[None, line] for line in lines]
        else:
            out.append([n, None])
            same_line = True
    return out


def unique_symbols(rows, first, longer, last):
    """rows -> {row: symbol}; names used twice get longer ones"""
    names = {r: first(r) for r in rows}
    for step in (longer, last):
        count = collections.Counter(names.values())
        names = {r: s if count[s] == 1 and s not in RESERVED else step(r) for r, s in names.items()}
    return names


def convert(xml_file):
    root = xml.dom.minidom.parse(str(xml_file)).documentElement
    files = {}
    defs = elements(elements(root, 'PROPERTIES')[0])

    def by_id(d):
        return '%s_%s' % (slug(d.getAttribute('Name')), d.getAttribute('ID').lower().replace('0x', ''))
    symbols = unique_symbols(range(len(defs)), lambda i: SYMBOLS.get(
        int(defs[i].getAttribute('ID'), 16) if defs[i].getAttribute('ID')[:2].lower() == '0x' else -1,
        slug(defs[i].getAttribute('Name'))), lambda i: by_id(defs[i]), lambda i: by_id(defs[i]))
    props, out = {}, ['# Exemplar properties: ID, name, type, allowed values and description.']
    for i, d in enumerate(defs):
        if d.getAttribute('ID')[:2].lower() == '0x':
            props[int(d.getAttribute('ID'), 16)] = (symbols[i], d)
        out += ['', 'property %s {' % symbols[i]]
        for key, name in sorted(PROPERTY_ATTRS, key=lambda a: a[0] != 'id'):
            if d.hasAttribute(name):
                value = d.getAttribute(name)
                value = quote(value) if key == 'name' else {'Y': 'yes', 'N': 'no'}[value] if key == 'hex' else bare(value)
                out.append('    %-10s = %s' % (key, value))
        opened = False
        for n in elements(d):
            is_option = n.tagName == 'OPTION'
            later = any(m.tagName == 'OPTION' for m in elements(d)[elements(d).index(n):]) if n.tagName == 'HELP' else 0
            if opened and not is_option and not later:
                out.append('    }')
                opened = False
            if is_option:
                if not opened:
                    out.append('    options {')
                    opened = True
                out.append('        %s = %s' % (bare(n.getAttribute('Value')), quote(n.getAttribute('Name'))))
            elif n.tagName == 'FORMAT':
                out.append('    format %s' % quote(n.getAttribute('Type')))
            else:
                out.append('%s%s %s' % ('        ' if opened else '    ',
                                        'help' if n.tagName == 'HELP' else 'format_help', quote(text_of(n))))
        out += (['    }'] if opened else []) + ['}']
    files['properties'] = out

    cats = elements(elements(root, 'CATEGORIES')[0], 'CATEGORY')
    numbers = [number(c.getAttribute('ID')) for c in cats]
    index = {n: i for i, n in enumerate(numbers)}
    parents = [index.get(number(c.getAttribute('ParentID'))) for c in cats]

    def path(i, whole):
        names = []
        while i is not None and parents[i] is not None and (whole or len(names) < 2):
            names.insert(0, slug(cats[i].getAttribute('Name')))
            i = parents[i]
        return '_'.join(names)
    cat_symbols = unique_symbols(range(len(cats)), lambda i: slug(cats[i].getAttribute('Name')),
                                 lambda i: path(i, False), lambda i: path(i, True))
    count = collections.Counter(cat_symbols.values())
    cat_symbols = {i: s if count[s] == 1 else '%s_%x' % (s, numbers[i]) for i, s in cat_symbols.items()}
    starts = {}
    for value, name in FILES:
        found = [index[value]] if value in index else [
            i for i, c in enumerate(cats) if c.getAttribute('Name') == START_NAMES.get(name)]
        if found:  # a renamed category stays in the file of the one before it
            starts[found[0]] = name
    out = None
    for i, c in enumerate(cats):
        if i in starts or out is None:
            out = files['categories/' + starts.get(i, '00-start')] = []
        else:
            out.append('')
        parent = parents[i]
        out += ['category %s%s {' % (cat_symbols[i], '' if parent is None else ' in ' + cat_symbols[parent]),
                '    id   = %s' % c.getAttribute('ID'), '    name = %s' % quote(c.getAttribute('Name'))]
        if c.hasAttribute('img'):
            out.append('    icon = %s' % quote(c.getAttribute('img')))
        for n in elements(c):
            if n.tagName == 'HELP':
                out.append('    help %s' % quote(text_of(n)))
            elif n.tagName == 'PRESET':
                assert not elements(elements(n)[0]), 'preset with properties'
                out.append('    preset %s type %s' % (quote(n.getAttribute('Name')), quote(n.getAttribute('Type'))))
            elif n.tagName == 'FILTERS':
                rows = []
                for e, note in rows_with_comments(n):
                    if e is None:
                        rows.append('# ' + note)
                        continue
                    symbol, d = props[number(e.getAttribute('ID'))]
                    needed = e.tagName == 'NEEDED'
                    if e.hasAttribute('Value'):
                        rows.append('%s %s %s' % (symbol, 'has' if needed else 'lacks',
                                                  number_text(e.getAttribute('Value'))))
                    else:
                        rows.append('%s %s' % (symbol, 'exists' if needed else 'missing'))
                    if note:
                        rows[-1] += '  # ' + note
                if len(rows) == 1 and '#' not in rows[0]:
                    out += ['', '    find { %s }' % rows[0]]
                else:
                    out += ['', '    find {'] + ['        ' + r for r in rows] + ['    }']
            else:
                last, dead = None, shadowed(n)
                for e, note in rows_with_comments(n):
                    if e in dead:
                        print('%s: %s given twice, first one dropped: %s' % (
                            c.getAttribute('Name'), e.getAttribute('ID'), e.toxml()))
                        continue
                    if e is None:
                        if last != 'comment':
                            out.append('')
                        out.append('    # ' + note)
                        last = 'comment'
                        continue
                    kind = 'let' if e.tagName == 'eval' else 'property'
                    if last not in (kind, 'comment'):
                        out.append('')
                    last = kind
                    if kind == 'let':
                        lines = assignment('let ' + e.getAttribute('name'), parse_python(e.getAttribute('value')))
                    else:
                        symbol, d = props[number(e.getAttribute('ID'))]
                        if note and plain(note) == plain(d.getAttribute('Name')):
                            note = None  # the build writes the official name by itself
                        mode, = [k for k in ('Eval', 'Set', 'Value', 'Remove') if e.hasAttribute(k)]
                        value = e.getAttribute(mode)
                        if mode == 'Remove':
                            assert int(value, 16) == number(e.getAttribute('ID')), 'Remove with another ID'
                            lines = ['remove ' + symbol]
                        elif mode == 'Eval':
                            tree = parse_python(value)
                            lines = assignment(symbol, tree, ':=' if is_constant(tree) else '=')
                        else:
                            value = 'IID' if value == 'IID' else literal(value, d.getAttribute('Type'))
                            lines = ['%s%s = %s' % ('default ' if mode == 'Set' else '', symbol, value)]
                    lines = [w for line in lines for w in wrap(line, '    ')]
                    if note:
                        lines[-1] += '  # ' + note
                    out += lines
        out.append('}')

    out = files['families'] = ['# Names of the prop families that Maxis ships without a readable name.', '', 'families {']
    for n in root.childNodes:
        if n.nodeType == n.COMMENT_NODE and not n.data.startswith('GENERATED'):
            out += ['    # ' + line for line in comments(n)]
    for e, note in rows_with_comments(elements(root, 'FAMILIES')[0]):
        out.append('    # ' + note if e is None else '    %s = %s' % (e.getAttribute('ID'), quote(e.getAttribute('Name'))))
    out.append('}')

    out = files['lot_creation'] = ['# Lots created by PIM-X: growth stage by density, zones and slopes.', '',
                                   'lot_creation {']
    for e in elements(elements(root, 'LOTCREATION')[0]):
        a = {k: v.strip() for k, v in e.attributes.items()}
        if e.tagName == 'STAGEvsDENSITY':
            out += ['    density %s wealth %s = [%s]' % (a['purpose'], a['wealth'], a['ratio'].replace(',', ', ')),
                    '        texture = %s' % a['baseTex']]
        elif e.tagName == 'ZONING':
            out.append('    zoning %s zone %s height %s = [%s]' % (a['purpose'], a['value'], a['height'],
                                                                   a['stages'].replace(',', ', ')))
        else:
            name = {'MaxSlopeAllowed': 'max_slope_allowed',
                    'MaxSlopeBeforeLotFoundation': 'max_slope_before_foundation'}[e.tagName]
            out += ['', '    %s = %s' % (name, print_formula(parse_python(a['value']), True))]
    out.append('}')
    return {name + '.sc4prop': '\n'.join(lines) + '\n' for name, lines in files.items()}


# --- comparison --------------------------------------------------------------------------------------------------
def value_key(text):
    """Value of a constant attribute, whatever its spelling"""
    out = []
    for t in text.split(','):
        t = t.strip()
        if re.fullmatch(r'-?0[xX][0-9a-fA-F]+', t):
            out.append(int(t, 16))
        elif re.fullmatch(r'-?\d+', t):
            out.append(int(t))
        elif re.fullmatch(r'-?(\d+\.\d*|\.\d+)', t):
            out.append(float(t))
        else:
            out.append(t)
    return repr(out)


def content(node, path=''):
    """Flat list of everything in the file that is not layout"""
    if node.nodeType == node.COMMENT_NODE:
        if not node.data.startswith('GENERATED'):
            yield from (('comment', c) for c in comments(node))
        return
    if node.nodeType != node.ELEMENT_NODE:
        if node.data.strip():
            yield path + '/text', node.data.strip()
        return
    path += '/' + node.tagName
    formula = {'Eval'} if node.tagName == 'PROPERTY' else {'value'} if node.tagName in (
        'eval', 'MaxSlopeAllowed', 'MaxSlopeBeforeLotFoundation') else set()
    row = []
    for k, v in sorted(node.attributes.items()):
        if '/CATEGORIES/' in path + '/' and k in ('ID', 'ParentID'):
            v = hex(number(v))
        elif k in formula:
            v = ast.dump(ast.parse(v.strip(), mode='eval'))
        elif '/CATEGORIES/' in path and k in ('Value', 'Set'):
            v = value_key(v)
        elif node.tagName == 'STAGEvsDENSITY':
            v = v.strip() if k != 'ratio' else value_key(v)
        row.append((k, v))
    yield path, tuple(row)
    dead = shadowed(node) if path == '/ExemplarProperties/CATEGORIES/CATEGORY/PROPERTIES' else []
    for n in node.childNodes:
        if n.nodeName == 'PROPERTIES' and not elements(n):  # says nothing, at most it holds comments
            for m in n.childNodes:
                yield from content(m, path)
        elif n not in dead:
            yield from content(n, path)
    yield path, 'end'


def compare(old, new):
    names = set()

    def load(f):
        root = xml.dom.minidom.parse(str(f)).documentElement
        names.update(plain(d.getAttribute('Name')) for d in elements(elements(root, 'PROPERTIES')[0]))
        rows = list(content(root))
        return ([r for r in rows if r[0] != 'comment'],
                collections.Counter(re.sub(r'-\s*(?=-)', '- ', r[1]) for r in rows if r[0] == 'comment'))
    (a, notes_a), (b, notes_b) = load(old), load(new)
    count = 0
    for x, y in zip(a, b):
        if x != y:
            count += 1
            if count <= 50:
                print('- %s\n+ %s' % (x, y))
    count += abs(len(a) - len(b))
    lost, added = ({k: v for k, v in (x - y).items() if plain(k) not in names}
                   for x, y in ((notes_a, notes_b), (notes_b, notes_a)))
    if count > 50:
        print('... only the first 50 are shown')
    for word, texts in (('lost', lost), ('added', added)):
        for text in texts:
            print('comment %s: %s' % (word, text))
    print('%d elements in the first file, %d in the second, %d differences, %d comments lost, %d added' % (
        len(a), len(b), count, sum(lost.values()), sum(added.values())))
    return not count and not lost and not added


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='command', required=True)
    p = sub.add_parser('import')
    p.add_argument('xml', type=pathlib.Path)
    p.add_argument('--src', type=pathlib.Path, default=ROOT / 'src')
    p = sub.add_parser('compare')
    p.add_argument('old', type=pathlib.Path)
    p.add_argument('new', type=pathlib.Path)
    args = ap.parse_args()
    if args.command == 'compare':
        sys.exit(0 if compare(args.old, args.new) else 1)
    files = convert(args.xml)
    for old in args.src.rglob('*.sc4prop'):
        old.unlink()
    for name, text in files.items():
        (args.src / name).parent.mkdir(parents=True, exist_ok=True)
        (args.src / name).write_text(text, encoding='utf-8', newline='\n')
    print('%d files written in %s' % (len(files), args.src))


if __name__ == '__main__':
    main()
