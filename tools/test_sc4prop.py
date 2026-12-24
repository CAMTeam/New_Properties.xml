"""Tests of the converter: python -m unittest discover -s tools -p 'test_*.py'"""
import pathlib
import sys
import tempfile
import unittest
import xml.dom.minidom

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import import_xml  # noqa: E402
import sc4prop  # noqa: E402

BASE = '''
property jail_capacity { id = 0x48D71EE0
  name = "Jail, Inmate Capacity"
  type = Uint32 }
property catalog_capacity { id = 0x4AA60EBC
  name = "Catalog Capacity"
  type = Uint32 }
property dispatches { id = 0x48D71ED5
  name = "Police Station, Total Dispatches"
  type = Sint32 }
property occupant_groups { id = 0xAA1DD396
  name = "OccupantGroups"
  type = Uint32 }
category police { id = 0x6CB236A7
  name = "Police" }
'''
POLICE = '''
category police_station in police {
    id   = 0x6CB236CD
    name = "Police Station"

    find { occupant_groups has 0x1500 }

    let inmates = 10 * int(0.2 * (2 * volume) ^ 0.55 / 10)

    jail_capacity    = inmates
    catalog_capacity = inmates
    dispatches       = int(0.025 * sqrt(2 * volume))

    occupant_groups = by volume {
      below 5000:  [0x1005, 0x1500, 0x1516, 0x1A01]                  # kiosk
      below 15000: [0x1005, 0x1500, 0x150E, 0x1A01, 0x1942]          # small
      below 45000: [0x1005, 0x1500, 0x150D, 0x1A01, 0x1942]          # large
      otherwise:   [0x1005, 0x1500, 0x150D, 0x1515, 0x1A01, 0x1942]  # deluxe
    }
  }
'''


def build(text, base=BASE):
    return sc4prop.to_xml(sc4prop.read_texts([('test', base + text)]))


def body(lines):
    return build('category x in police {\nid = 0x1\nname = "X"\n%s\n}' % lines)


class Conversion(unittest.TestCase):
    def test_police_station(self):
        text = build(POLICE)
        xml.dom.minidom.parseString(text.encode())
        for line in ('<CATEGORY Name="Police Station" ID="0x6CB236CD" ParentID="0x6CB236A7">',
                     '<NEEDED ID="0xAA1DD396" Value="0x00001500"/>',
                     '<eval name="inmates" value="10*int(0.2*(2*Volume)**0.55/10)"/>',
                     '<PROPERTY ID="0x48D71EE0" Eval="inmates"/><!--Jail, Inmate Capacity-->',
                     '<PROPERTY ID="0x48D71ED5" Eval="int(0.025*sqrt(2*Volume))"/>',
                     'Eval="Test(LessThan(Volume,5000),(0x00001005,0x00001500,0x00001516,0x00001A01),Test('):
            self.assertIn(line, text)

    def test_kinds_of_assignment(self):
        self.assertIn('Value="0x00000005"', body('dispatches = 0x5'))
        self.assertIn('Eval="0x00000005"', body('dispatches := 0x5'))
        self.assertIn('Set="0x00000005,7"', body('default dispatches = [0x5, 7]'))
        self.assertIn('Remove="48D71ED5"', body('remove dispatches'))
        self.assertIn('Eval="1+Volume"', body('dispatches = 1 + volume'))

    def test_formula_keeps_its_meaning(self):
        for text in ('a-(b-c)', '-a**2', '(-a)**2', 'a/(b*c)', 'a**b**c', '(a**b)**c', '2**-a', '-(a+b)*c', 'a/b/c',
                     'min(a,-b)*2.', '(a+b)*c', 'a*(b/c)', '-(-a)', '-(a*b)', '(-a)*b'):
            tree = sc4prop.parse_python(text)
            source = sc4prop.print_formula(tree, True)
            again = sc4prop.Reader(source, 't').formula()
            result = sc4prop.parse_python(sc4prop.print_formula(again, False))
            self.assertEqual(sc4prop.ast.dump(tree), sc4prop.ast.dump(result), '%s -> %s' % (text, source))

    def test_comments_and_escapes(self):
        text = body('# a -- b\ndispatches = 1  # it\'s "< &" ok-')
        xml.dom.minidom.parseString(text.encode())
        self.assertIn('<!--a - - b-->', text)
        self.assertIn('<!--it\'s "< &" ok- -->', text)

    def test_import_gives_the_same_xml(self):
        # on a fixed text: the sources of src/ may use names and spacing that an import would write differently
        text = build(POLICE + '''
category twin in police { id = 0x2
  name = "Police Station" }
families { 0xA0000001 = "Lawn" }
lot_creation { density R wealth 0 = [4.8, 6]
  texture = 0x261a0000
  zoning R zone 1 height 25 = [1, 2]
  max_slope_allowed = min(8 + lot_size_x, 90) }
''')
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder, 'x.xml')
            path.write_text(text, encoding='utf-8')
            files = import_xml.convert(path)
        self.assertEqual(sc4prop.to_xml(sc4prop.read_texts(sorted(files.items()))), text)

    def test_numbers(self):
        self.assertIn('Eval="1.0+Volume"', body('dispatches = 1. + volume'))
        self.assertIn('Eval="--5"', body('dispatches = - -5'))
        self.assertIn('Value="-5"', body('dispatches = -5'))


class Mistakes(unittest.TestCase):
    def fails(self, text, message):
        with self.assertRaises(sc4prop.SourceError) as e:
            body(text)
        self.assertIn(message, str(e.exception))

    def test_messages(self):
        self.fails('dispatchs = 1', 'unknown property "dispatchs"')
        self.fails('dispatches = Foo * 2', 'unknown name "Foo"')
        self.fails('dispatches = foo(2)', 'unknown function')
        self.fails('dispatches = 1\ndispatches = 2', 'given twice')
        self.fails('let A = B\nlet B = A\ndispatches = A', 'computed from itself')
        self.fails('dispatches = 2 ** 3', 'write powers with ^')
        self.fails('dispatches = 1 +', 'formula not valid')
        self.fails('default dispatches = 1 + volume', 'needs a constant')
        self.fails('dispatches = by volume {\nbelow 9: 1\nbelow 5: 2\notherwise: 3\n}', 'must grow')
        self.fails('dispatches = by volume {\nbelow 9: 1\n}', 'otherwise')
        self.fails('dispatches = 1 name = 2', 'not valid')

    def test_review_findings(self):
        self.fails('1.5 = 3', 'an ID is written')
        self.fails('remove 1.5', 'an ID is written')
        self.fails('dispatches = [(1,2),3]', 'cannot contain another list')
        self.fails('let Test = 3', 'built-in name')
        self.fails('let true = 3', 'built-in name')
        self.fails('default dispatches = 1\ndispatches = 2', 'given twice')
        self.fails('help "a"\nhelp "b"', 'given twice')
        self.fails('jail_capacity = "a\\u0001"', 'does not allow')
        self.fails('jail_capacity = "\\ud800"', 'does not allow')
        self.fails('dispatches = by volume {\nbelow -1: 1\nbelow -5: 2\notherwise: 3\n}', 'must grow')
        for text, message in (
                ('category b { id = 0x5\nname = "B" }', 'needs a parent'),
                ('category b in police { id = 123\nname = "B" }', 'an ID is written'),
                ('property b { id = 0x048d71ed5\nname = "B"\ntype = Uint32 }', 'an ID is written'),
                ('property b { id = 0x48d71ed5\nname = "B"\ntype = Uint32 }', 'already used'),
                ('property b { id = 0x5\nname = "B"\ntype = Unit32 }', 'unknown type'),
                ('property b { id = 0x5\nname = "B"\ntype = Uint32\ncount = 0x3 }', 'count'),
                ('property b { id = 0x5\nname = "B"\ntype = Uint32\noptions { Tuning = "T" } }', 'option'),
                ('lot_creation { zoning R zone 0x1 height 5 = [1] }', 'whole decimal')):
            with self.assertRaises(sc4prop.SourceError, msg=text) as e:
                build(text)
            self.assertIn(message, str(e.exception))

    def test_name_defined_by_children(self):
        base = BASE.replace('name = "Police" }', 'name = "Police"\nlet Rate = 2\ndispatches = RateX * Rate }')
        good = 'category a in police { id = 0x5\nname = "A"\nlet RateX = 3 }'
        build(good, base)
        with self.assertRaisesRegex(sc4prop.SourceError, 'part of "RateX"'):
            build(good.replace('let RateX = 3', 'let Rate = 4\nlet RateX = 3'), base)

    def test_text_replacement_of_pimx(self):
        self.fails('let Cost = 2\nlet CostFactor = 3\ndispatches = Cost * CostFactor', 'part of "CostFactor"')
        body('let CostFactor = 3\nlet Cost = 2\ndispatches = Cost * CostFactor')  # longer name first: no harm

    def test_line_number(self):
        with self.assertRaisesRegex(sc4prop.SourceError, r'^test:3: '):
            build('category a {\nid = 0x1\nname 5\n}', base='')


if __name__ == '__main__':
    unittest.main()
