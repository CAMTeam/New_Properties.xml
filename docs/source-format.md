# Source format of new_properties.xml

`new_properties.xml` is generated from the files in `src/`. PIM-X and the iLive Reader still read the XML; the sources
are what people edit.

```sh
python tools/sc4prop.py build      # src/ -> new_properties.xml
python tools/sc4prop.py check      # fails if the XML is not what src/ gives
```

Python 3.10 or later, nothing to install. A mistake stops the build with `file:line: message`.

## Files

| Path | Content |
|---|---|
| `src/properties.sc4prop` | Every exemplar property: ID, name, type, options, description |
| `src/categories/*.sc4prop` | Categories and generators, read in the order of the file names (a parent comes before its children, and a specific category before a general one: PIM-X takes the first that matches) |
| `src/families.sc4prop` | Names of the Maxis prop families |
| `src/lot_creation.sc4prop` | Growth stages, zones and slopes of new lots |

## A category

```
category police_station in police {
    id   = 0x6CB236CD
    name = "Police Station"

    find { occupant_groups has 0x1500 }

    let inmates = 40 * int(0.2 * (2 * volume) ^ 0.55 / 10)

    jail_capacity    = inmates
    catalog_capacity = inmates
    dispatches       = int(0.025 * sqrt(2 * volume))

    occupant_groups = by volume {
      below 5000:  [0x1005, 0x1500, 0x1516, 0x1A01]          # kiosk
      below 15000: [0x1005, 0x1500, 0x150E, 0x1A01, 0x1942]  # small
      otherwise:   [0x1005, 0x1500, 0x150D, 0x1A01, 0x1942]  # large
    }
}
```

(An example of the notation: the real category, in `src/categories/11-police.sc4prop`, sets more properties.)

`police_station` is the name used by the sources (`in police_station`); `name` is what PIM-X shows. `icon` and
`help "..."` are optional. A category without `in` is the root.

### Filters

| Source | XML |
|---|---|
| `x has 0x1500` | `NEEDED` with a value |
| `x lacks 0x1500` | `NOT` with a value |
| `x exists` | `NEEDED` without a value |
| `x missing` | `NOT` without a value |

One filter per line inside `find { }`.

### Assignments

| Source | XML | Effect in PIM-X |
|---|---|---|
| `x = 1 + volume` | `Eval` | computed |
| `x = 5` | `Value` | constant |
| `x := 5` | `Eval` | constant, but written as a formula. The imported file has many; new ones can use `=` |
| `default x = 5` | `Set` | only if the building does not have the property yet |
| `remove x` | `Remove` | the property is taken away (only in this category, not in its children) |

- Properties are called by their name in `src/properties.sc4prop`; an ID (`0x48D71ED5 = 1`) works too.
- Lists go in square brackets and can continue on the next lines.
- `default exemplar_id = IID` writes the instance ID of the new exemplar.
- Hexadecimal numbers are written without leading zeros; the build pads them to the size of the property.

### Formulas

- Operators `+ - * / ^` and round brackets; `^` is the power and binds tighter than a minus sign, as in Python.
- Functions `int round min max abs sqrt ceil floor pow`.
- The model: `volume height width depth lot_size_x lot_size_y`.
- `let` gives a name to a formula. Child categories see the names of their parents and can redefine them, and a parent
  can use a name that only its children define (`MCost` in Police).
- The PIM-X settings `ItemOrderFor...`, `QueryFor...`, `SCCS...` (a name that does not exist is found by
  `tools/check_pimx.py`, not by the build).
- `by x { below a: ... otherwise: ... }` picks the first line whose limit is above `x`.

PIM-X replaces the `let` names as plain text, also inside longer words: `Cost` would damage `CostFactor`. The build
repeats that replacement and stops if a result would change; choose another name when it does. It also stops on names
computed from themselves, which would freeze PIM-X.

### Comments

`# text` up to the end of the line. Comments in a category, on their own line or after a filter, a `let` or a property,
are copied to the XML. The others (inside a list or a `by` table, after `{`, `id`, `name`, `icon`, `help` or `preset`,
outside the categories) stay in the sources. XML does not allow `--` in a comment: it becomes `- -`. A property
without a comment gets its official name in the XML.

## A property

```
property jail_capacity {
    id         = 0x48d71ee0
    name       = "Jail, Inmate Capacity"
    type       = Sint32
    default    = 0
    hex        = yes
    help "Number of inmates"
    options {
        0x0 = "None"
    }
}
```

Attributes: `id name type count default min max step min_length max_length hex`, copied to the XML as they are written.
Texts use double quotes, with `\"` and `\\` inside them.

## The workflow

`.github/workflows/build-properties.yml` runs on pull requests and on pushes to `staging` that touch `src/`,
`tools/`, the XML or the workflow, and can be started by hand:

1. tests of the converter;
2. `new_properties.xml` must be what `src/` gives, or gave when the XML was last changed: a manual edit stops this and
   every later run until the change is made in `src/` and the XML is built again;
3. conversion, and check of every generator with the PIM-X code (`tools/check_pimx.py`);
4. the XML is attached to the run and, on `staging`, committed if it changed.

So a change can be made in `src/` alone, also from the GitHub site. If `staging` is protected, allow GitHub Actions to
push to it or commit the built XML with the change.

## Releases

`.github/workflows/release.yml` runs only on pushes to `master`. If the version in `VERSION` has no tag yet, it repeats
the checks, then creates the tag and the release with `new_properties.xml` and `tropod_Properties.xml`, with notes
written by GitHub from the merged pull requests. If the version is already released, it publishes nothing.

To release: change `VERSION` (for example `4.1.0`) on `staging`, wait until the build workflow has finished there, and
merge `staging` into `master`.

## Taking over an XML edited by hand

```sh
python tools/import_xml.py import FILE.xml             # rewrites everything in src/
python tools/sc4prop.py build
python tools/import_xml.py compare FILE.xml new_properties.xml
```

`import` replaces the sources: comments outside the categories and names changed by hand are lost, so review the
result with `git diff`. `compare` ignores layout, comments that only repeat the name of a property, the spelling of
numbers (`0x00000005` and `0x5`), and a property given twice in a category (PIM-X uses the last one). It lists the
other differences.
