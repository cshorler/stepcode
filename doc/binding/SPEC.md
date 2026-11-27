# STEPcode bindings: Python and Tcl

Status: draft, 26 November 2026. Written from a design session with the
maintainer. The programs in section 3 are the acceptance tests for both
languages.

## 1. Goal

Bindings that are simple, powerful and idiomatic, in **Python** and in
**Tcl**. No C++ transliterated into either language. A user should be
able to read a product structure, follow it to geometry and joints, and
set up a simulation study in a few lines that read like the problem.

- **Python:** Python 3.10 or later. The `collections.abc` protocols,
  `pathlib`-style paths, generators, and the iteration and path idioms
  of ElementTree and lxml.
- **Tcl:** Tcl 8.5.9 with TclOO 1.0.2 and the user's shims, which bring
  it close to 8.6. Tcl 8.6 features relied on: `lmap`, `try`/`finally`,
  `zlib` (for `.stpZ`/`.stpxZ`; it needs a shim on 8.5), channel
  transforms, and `tdbc` (for database adapters; `pgtcl` on 8.5).
  The Tcl binding uses TclOO objects and ensembles, dicts and channels,
  and follows the same programs. It is built as an "AI factory" task
  from this spec.

**STEP was designed for this.** ISO 10303 defines four implementation
levels: exchange files (Part 21), a working form, a shared database and
knowledge bases. Levels 2 and 3 are SDAI (Part 22), with bindings in
Parts 23 to 27. We keep SDAI's concepts and drop its API style:

| SDAI (Part 22) | Here |
|---|---|
| repository | a source or sink: RDBMS, PLM API, file, archive |
| SDAI model | `Model` (in memory or streamed) |
| schema instance | product structure plus the representations it references |
| entity extent | `model[Type]`, including subtypes |
| validation functions | `model.validate()`: reports, never refuses to load |

## 2. Decisions

**Target AP242 edition 4** (ISO 10303-242:2025). Portability is the
reason: it is what we ask vendors to implement. Stepcode's
`data/ap242` is the WG12 draft N11521; edition 4 is checked at work.

**Encodings.**

| Content | Encoding | Files |
|---|---|---|
| Product structure | Part 28, AP242 Domain Model XML | `.stpx`, `.stpxZ` (compressed), `.stpA` (archive, `stpa.ini` lists roots) |
| Representations | Part 21 | `.stp`, `.stpZ` |
| Native CAD representations | referenced, opaque | `DataFormat 'CAD'` plus the Document Creation Property |

Rules from the MBx-IF Assembly Structure RP v4.0:
- Nested stpx files use the EER mechanism. "Specified reference" is
  deprecated from edition 4 and is not implemented.
- A reference always names the **uncompressed** file. The resolver finds
  `wheel.stpZ` when `wheel.stp` is referenced; user code never sees this.
- Instance names are explicit data (`Occurrence/Id`, mandatory). There is
  no `Name` on occurrences. Linkage is by `uid`/`uidRef` and containment,
  never by element order.

**Streams first, files last.**

```
  sources                        model                   sinks
  RDBMS / PLM API  --adapter-->                    +--> socket / HTTP / queue
  .stpx/.stpA      --reader--->  AP242 RP graph --writer--> pipe to a tool
                                  (streamed)       +--> file (last resort)
```

- The **unit of streaming** is one Part with everything it contains
  (versions, views, its occurrences, its children's NAUOs). Root objects
  may appear in any order (RP section 4.1.3), so parts stream one at a time.
- **Uids are deterministic**, derived from source keys (RP 4.1.1 style,
  e.g. `pv--4711`): the same database state gives byte-identical output.
- **Deltas come later:** a database change feed becomes RP `DeltaChange`
  messages. How far the RP supports this is still to be checked.

**Column-type codecs.** Adapters share a codec registry (Python:
psycopg adapters; Tcl: tdbc or pgtcl), not SQL:

| EXPRESS | Postgres | Note |
|---|---|---|
| `INTEGER`, `REAL`, `REAL(p)` | `bigint`, `float8`, `numeric(p)` | |
| `STRING`, `BINARY` | `text`, `bytea` | |
| `BOOLEAN` / `LOGICAL` | `boolean` / enum(true, false, unknown) | NULL means "unset", so it can't mean UNKNOWN |
| `ENUMERATION` | `CREATE TYPE … AS ENUM` | `EXTENSIBLE` maps to `ADD VALUE` |
| defined type + WHERE | `CREATE DOMAIN … CHECK` | complex rules stay in `validate()` |
| `SELECT` | type tag + value, or one FK per member + CHECK | |
| numeric `LIST`/`ARRAY`, control nets | `float8[]`, `float8[][][]` | |
| `SET`/`BAG` of references | junction table | keeps FK integrity |
| persistent id | `uuid` | |
| materialised path | `ltree` | encode `.` within labels |

Adapters **report** every lossy mapping (for example `float8` feeding
`REAL(15)`).

**Numeric arrays: one neutral form, adapters at the edge.** The client
may hold knots, control nets and weights in any format, so the binding
neither requires nor prefers numpy.
- *In:* anything with the buffer protocol, `__array__`, or nested
  sequences of numbers.
- *Out:* a small read-only `stepcode.Array` (shape, float64 storage in
  `array.array`) that is a `Sequence`, exports the buffer protocol and
  `__array__`, so `np.asarray(s.points)` is zero-copy without numpy
  being a dependency.
- *Adapters:* `ap242.open(src, arrays=numpy)` or a registered codec
  (torch, OCC, the client's own type) converts on the way out. This is
  the same codec registry as the database column types: one concept.
- *Tcl:* flat lists of doubles plus a shape, the form HyperMesh takes.

**Exact floats.** Writers emit `REAL` as shortest round-trip text
(`repr`), including `-0.0` and large exponents such as `1e+16`, so that
read(write(x)) is bit-identical. Clients such as mdiga hash canonical
values and depend on this. Store free-form data as `json`, not `jsonb`,
for the same reason.

**Digests are built on write, never on read.** Each Part and each
representation carries its own content digest, stored next to it. The
digest of an assembly is a hash of its children's sorted digests (a
Merkle tree), so the digest of an outgoing stream costs no more than
reading one row. mdiga already content-addresses its state, so its own
hashes may serve directly.

**Scale (5000 similar but different requests at once).** Immutable,
content-addressed pieces can be cached forever:
- each representation is serialised to Part 21 once per digest, kept in
  an object or blob store, and served with `ETag` = digest;
- each Part's Domain Model XML fragment is cached per digest, so a
  product-structure stream is assembled from cached fragments, and
  requests that differ only in selection, study or depth share most of
  them;
- the database answers only "which digests", which is one indexed query,
  not a join per representation;
- deterministic output makes HTTP, CDN and client caches valid.

**Array adapters to provide:** numpy, OpenCascade, VTK, NURBS-Python
(geomdl); in Tcl, VecTcl, and the HyperMesh C API for bulk I/O.

**Geometry is costly to use, not to store.** Exact NURBS parameters are
small. The cost is in what is done with them: trimming and relimiting,
B-rep topology, intersections, booleans and evaluation. A fully detailed
multi-disciplinary product in configuration is far beyond one machine.
That is why DMU and simulation tools work on tessellations: GPUs draw
triangles; a mesh is evaluated once and drawn many times, at bounded
cost per frame; levels of detail are easy; it hides design intent; and
an FE mesh is itself a tessellation. Consequences:
- A part has several representations: exact B-rep (Part 21), tessellated
  (AP242 `tessellated_shape_representation`) at several levels of
  detail, analysis forms, native CAD. The reader asks for what it needs,
  e.g. `part.shape(prefer=["tessellated"], lod=2)`; nothing loads until
  asked.
- **Derived representations are cache entries.** A tessellation, a
  defeatured solid or a midsurface is keyed by (input digest, operation,
  parameters), computed once, stored, and served like any other
  representation. Per-representation digests are needed for this.
- **Select before loading.** Requests are scoped by structure, study and
  space (bounding-volume index, e.g. mdiga bvol/obb), so a client never
  pulls the whole product.

**Digests come from the source when it has them.** mdiga (26 Nov 2026)
stores a content digest per representation, part and assembly (a tree,
ids excluded), apart from its identity hash, and looks up any digest by
one indexed read. The binding treats a source digest as an opaque cache
key and ETag; it computes its own only when the source has none.
Identity (uids, ids) and content (digest) stay separate.

**Access shape (mdiga author's intent).** The product structure is read
from the database as stpx through an adapter (an application component
or a database extension); representations are streamed on request over a
separate connection; the octree and spatial envelopes are queryable
remotely. The common part is thin and lives in stepcode itself (or a small
sibling project): the codec registry, the stream server with ETag/digest
caching, spatial-query pass-through, and a `Source` protocol. Each
application owns its own mapping as a plugin implementing `Source`
(mdiga first), registered through the `stepcode.sources` entry point.
stepcode never depends on an application. Tessellated and blob-held
representations wait until a need is demonstrated: with IGA, NURBS are
the analysis form and tessellation is only for rendering; results such
as deflections stay in the application.

**Database contract is SQL.** Language-neutral, as SDAI Part 22 was:
the application implements a fixed `step_source` schema as plain views
over its own tables (flat data: parts, usages, representations, digests);
the generic extension provides functions for walks and streams
(`step.stpx(product, scope)`, `step.p21(digest)`, `step.within(envelope)`,
`step.validate(product)`), since filters do not push into recursive
CTEs. No copies: the only stored derivatives are digest-keyed caches,
which cannot go stale. Every client language with a Postgres driver gets
access without a binding. Extension language is internal (prototype in
PL/Python, hot paths later in C or Rust/pgrx). The Python `Source`
protocol and a TclOO equivalent remain for non-database sources.

**Two layers.**
1. **Exact access** to the MIM (Part 21) and the Domain Model (Part 28),
   from a **data-driven runtime**. Proposed: `exp2python` emits a schema
   description plus `.pyi` stubs, not per-entity code; the runtime builds
   classes at import time.
2. **A practice layer**, written by hand: the RP templates (part,
   occurrence, feature, interface) as small functions. The programs below
   use this layer.

**Validation:** values are type-checked on assignment; WHERE rules run in
`validate()`. Files in the wild break rules and must still load.

## 3. Programs (acceptance tests)

### 3.1 Walk a product structure

```python
from stepcode import ap242

board = ap242.open("skateboard.stpA")        # .stpx, .stpxZ, .stpA alike

for occ in board.walk():                      # includes the root
    print(f"{occ.path!s:<28} {occ.part.id:<8} {occ.part.name}")
```

```
SKATEBOARD                   SK-100   Skateboard
SKATEBOARD/Deck.1            DK-200   Deck
SKATEBOARD/Axle.1            AX-300   Axle assembly
SKATEBOARD/Axle.1/Wheel.1    WH-400   Wheel
SKATEBOARD/Axle.1/Wheel.2    WH-400   Wheel
SKATEBOARD/Axle.2            AX-300   Axle assembly
SKATEBOARD/Axle.2/Wheel.1    WH-400   Wheel
SKATEBOARD/Axle.2/Wheel.2    WH-400   Wheel
```

An occurrence is one physical instance:

| Member | Meaning |
|---|---|
| `occ.path` | materialised path; `pathlib`-like (`.parent`, `.name`, `/`, `in`); `str()` gives the text |
| `occ.part` | the definition (shared by all four wheels) |
| `occ.name` | its own Id, e.g. `Wheel.1` |
| `occ.placement` | world transform, composed along the path |
| `occ.parent` | the occurrence above; `None` at the root |

Idioms, borrowed rather than invented:

| Idiom | From | Here |
|---|---|---|
| `for child in elem`, `len(elem)` | ElementTree | `for child in occ` |
| `elem.iter(tag)` | ElementTree | `occ.iter(part=…)`: all descendants, filtered |
| `find`, `findall("a/b")` | ElementPath | `board.find("Axle.2/Wheel.1")`, `board.findall("*/Wheel.*")` |
| `getparent()`, `getpath()` | lxml | `occ.parent`, `occ.path` |
| `.parent`, `/`, `.name` | pathlib | on `occ.path` |
| `iterparse` | both | `ap242.iterparse(stream)` yields parts as they arrive |

### 3.2 Representations

```python
axle = board.find("Axle.2")
for rep in axle.part.representations:        # CATIA: RepReferences
    print(rep.format, rep.file)              # STEP AP242  axle.stp
    if rep.is_step:
        shape = rep.load()                   # Part 21, parsed lazily
    else:
        print(rep.creating_system)           # native CAD: opaque, described
```

### 3.3 Interfaces between occurrences

```python
for joint in board.interfaces:
    a, b = joint.sides                       # each side: occurrence + feature
    print(joint.method, a.occurrence.path, a.feature,
          "<->", b.occurrence.path, b.feature)
```

Interfaces attach to **occurrences**, not definitions: each axle
instance joins the deck in a different place. In AP242 they use the
Interface module (from AP239, also in AP242): connector definitions and
occurrences, `Interface_connection`, and `Interface_specification` for
n-ary joints. The mapping is still open (section 5).

### 3.4 Method and idealisation

Both types come from a **catalogue** in the database, not Python
classes. The catalogue records refinement and changes as the design
matures.

```python
joint.method                       # None: nothing known yet
joint.method = catalogue["fastener_row"](fastener="HL10-6", count=23,
                                         pitch=25*mm)
joint.method.type.is_a("fastened") # True: fastener_row refines fastened
joint.method.stage                 # detail
joint.method.params                # {fastener: HL10-6, count: 23, pitch: 25 mm}
board.interfaces.where(type="fastened")   # includes refinements
```

Idealisations are **derived**, several at once, one per model kind:

```python
ideal = joint.idealise(models["structural.global"])
ideal                              # spring(k = 2.0e7 N/m)
ideal.source                       # rule fastened → structural.global
                                   #   (inherited from fastener_row)
```

Resolution:
1. an **explicit** idealisation set on this joint;
2. the **most specific rule** for the pair (method kind, model kind),
   walking up both refinement trees. A tie between rules is **reported**
   as an ambiguity, never silently resolved;
3. the **generic default** for the model kind: tie or glue. This applies
   before the method is known.

| Rule | Method | Model | Idealisation |
|---|---|---|---|
| default | `joined` | `fem` | tie |
| A | `fastened` | `fem.structural.global` | spring(k) |
| B | `fastener_row` | `fem.structural.detail` | fasteners |
| C | `fastened` | `fem.dynamics` | spring(k, damping) |

**Model kinds** are a catalogue taxonomy (`fem.structural.global`,
`fem.dynamics.nvh`, `fem.thermal`, …). A new kind is one catalogue
entry, and it inherits its parent's rules until a more specific rule
exists.

### 3.5 Local refinement and representation choice

```python
model = analysis.model("structural.global")
zone = model.refine(
    board.interfaces.where(near=frame_24, within=500*mm)
    | board.features.where(near=frame_24, within=500*mm),
    to="structural.detail.bearing-bypass",
)

model.represent(part)              # chooses a stored representation
model.represent(joint)             # derives an idealisation (3.4)
```

- A zone is a **selection**: by path, type or proximity (`near`, answered
  by a bounding-volume index where one exists). It selects interfaces
  **and** features (skin and doublers around the fasteners).
- Zones nest; the **innermost** zone containing an item sets its model kind.
- For a part, a finer model kind selects a different stored
  representation (several RepReferences per Reference; AP242 defining
  and auxiliary geometric models). For a joint, it changes the rule
  lookup. Callers don't need to know which.

### 3.6 Study (simulation configuration)

```python
study = board.study("frame-24 bearing/bypass")
study.change(".../frame-24#skin",
             method=catalogue["fastener_row"](count=30, rows=2))
study.model("structural.global")
study.refine(study.interfaces.where(near=frame_24, within=500*mm),
             to="structural.detail.bearing-bypass")

for joint in study.interfaces:
    print(joint.path, study.represent(joint))
```

- A study is an **overlay**: a child state holding only the changes,
  plus a model kind, zones and (later) load cases. The base design is
  never modified.
- A study is storable, shareable and **streamable as a delta**.
- AP243 (MoSSEC) covers simulation studies and their configurations. Its
  fit is unverified; check it before inventing an encoding.

### 3.7 Receive, audit and accept

The case: exports from suppliers and vendors (mdiga is one more sender).
No rule engine in the application's path; Python idioms only.

```python
# Building: constructors refuse bad data, like datetime(2026, 13, 1)
ap242.Usage(child=wheel, name="Wheel.1", at=[[1, 0], [0]])
# ValueError: placement must be a 4x4 or 3x4 matrix

# Quiet (default): loads, says nothing, keeps what loading noticed
board = ap242.open("supplier.stpx")
board.problems                      # also occ.problems, part.problems

# Audit: check everything, skip nothing, keep a record
board = ap242.open("supplier.stpx", audit="supplier-v3")
a = board.audit
a.accepted                          # judged against the named policy
print(a)                            # human summary
a.save("supplier.stpx.audit.json")  # or into the database, by digest
a.check()                           # ExceptionGroup if rejected

try:
    a.check()
except* ap242.StructureError as eg:
    reply_to_supplier(eg.exceptions)
except* ap242.GeometryError as eg:
    send_to_healing(eg.exceptions)
```

```
Audit of supplier.stpx  (digest 3f9a..., policy supplier-v3 @ 81c2...,
                         rules 2026.1)
Sender: ACME Aero / exporter X 2025x / 2026-11-26
REJECTED: 2 errors, 1 warning, 1 not evaluated
  error    /Skateboard/Axle.2   same name used twice under Skateboard
  error    Wheel rev B          shape file 'wheel.stp' not found
  warning  Deck                 no units on the shape context
  waived   styled_item WR3      guard can never hold in AP242 2025
```

- Messages are in domain terms; the EXPRESS rule and RP section ride as
  an exception note (PEP 678 `add_note`) for experts.
- Quiet mode checks only what loading must anyway; it costs nothing.
- An audit is a record: sender (from the header), input digest, merged
  policy digest, rule-set version. Same input and rules give the same
  audit, so it is cached and stored beside the data. A sender (mdiga)
  may audit its own stream and ship the audit digest.
- Part 11 outcomes: FALSE is a violation, UNKNOWN is not (a note), and a
  check the runtime cannot evaluate is reported `not evaluated`, never
  passed silently.

**Policies are TOML files**, so users and deployers change and add them
the standard way:

```toml
# policies/supplier-v3.toml
extends = "ap242-rp-4.0"       # shipped with stepcode
description = "Supplier deliveries, programme X"

[require]
units = "mm"
formats = ["STEP AP242"]       # native CAD representations not accepted

[severity]                     # error | warning | ignore
"structure.duplicate-name" = "error"
"geometry.missing-units"   = "warning"
"presentation.*"           = "ignore"

[waive]                        # a waiver needs a reason
"schema.styled_item.WR3" = "guard can never hold in AP242 2025 (PE056)"
```

- Search path, later wins: shipped with stepcode; installed by packages
  (entry point `stepcode.policies`); `/etc/stepcode/policies`;
  `~/.config/stepcode/policies`; `./policies`; `STEPCODE_POLICY_PATH`.
  A file path also works.
- `extends` keeps deployment policies to their differences.
- Check names are documented, stable domain names
  (`structure.duplicate-name`); single EXPRESS rules are addressable as
  `schema.<entity>.<rule>`. Naming scheme still to settle.
- CLI: `stepcode policy list`, `stepcode policy show NAME` (merged, with
  sources), `stepcode audit FILE --policy NAME` (exit status for CI).
- WHERE and global rules are compiled from the EXPRESS AST of the
  parser rewrite: the main dependency on that work.

Tcl: strict failures raise with `-errorcode {AP242 STRUCTURE}` etc.,
caught by `try ... trap`; `$board problems`; `$board audit` returns a
dict; `ap242 audit format $a`. Tcl 8.5 has no standard TOML reader, so
the Tcl factory supplies a small one for the subset used by policies.

## 4. Programs still to design

1. **Write** an mdiga-shaped product from a database adapter: parts,
   placed instances (one part instanced twice), NURBS skins
   (`b_spline_surface_with_knots`), features as `shape_aspect`s, one
   interface.

   ```python
   def from_db(db):                          # adapter: rows in, RP objects out
       for part in db.parts():
           yield ap242.Part(id=part.id, version=part.state, name=part.name,
                            usages=[...], representations=[...])

   with ap242.writer(sink) as out:           # socket, HTTP body, gzip, file
       for obj in from_db(db):
           out.send(obj)
   ```
2. **Round trip:** write, read back, and get the same structure, paths,
   placements, `connected`/`near` answers, and content hash.
4. **Compare studies** (open): the same zone under three fastener
   configurations. Three studies, or one study with variants?

## 5. Open questions

- **Reuse by design phase.** Concept: dozens of similar structures,
  sized differently, rarely sharing parts. Correspondence across
  concepts is by *role* (same path, e.g. `/Wing/Rib.3`) and by template
  provenance, not by identity; `diff` across concepts then shows the
  sizing differences that drive trade studies. Later phases: real reuse
  of parts and major components, by identity across products, with a
  `where_used` query, component sub-streams keyed by subtree digest and
  uids derived from the definition. Deferred until mdiga reaches that
  phase.

| Question | Note |
|---|---|
| Domain Model source: EXPRESS (via our parser, Part 28 configuration) or the published XSD | the `.stpx` namespace is under `standards.iso.org/iso/ts/10303/-4442/`; check what is published there |
| Edition 4 MIM long form: can it be redistributed in `data/`? | the maintainer checks at work |
| Interface module: MIM and DM-XML mapping | the ARM is clear; in the WG12 draft MIM, `interface_connection` is a subtype of `group` |
| T-splines | Part 42 has no T-spline entity: multiple NURBS patches, or a native file |
| Tcl 8.5 compression | no `zlib` before 8.6: shim needed for `.stpZ`/`.stpxZ` |
| Catalogue in the stream: carried (self-describing) or named (ExternalClassSystem) | |
| Class naming | PEP 8 (`Circle`) proposed; EXPRESS is case-insensitive |

## 6. Findings (seed for standards and project feedback)

1. **AP242 edition 4, `styled_item` WR3.** `styled_item_target` is a
   SELECT of `geometric_representation_item`, `mapped_item`,
   `representation` and `topological_representation_item`, with no
   `BASED_ON` extension. The branch guarded by
   `'…SET_REPRESENTATION_ITEM' IN TYPEOF(item)` can therefore never be
   true. The WG12 draft N11521 still lists `set_representation_item` in
   the SELECT. Report to WG12.
2. **Stepcode PE056.** A QUERY source that is not provably an aggregate
   should be a **warning**, not an error: ISO 10303-11:2004 §12.6.7(b)
   says the source "shall *evaluate* to an aggregate value". `TREAT`
   (develop, PR #13) is not part of ISO 10303-11:2004.
3. **exp2python on develop** generates `from SCL import …`, but the
   runtime package is now `stepcode`, so generated modules do not import.
4. **`stepcode.Model.__init_`** has a typo (a single trailing
   underscore), so the constructor never runs.
5. **No bridge** from the Part 21 parser (generic `SimpleEntity` tree) to
   the generated classes: a `.stp` file cannot be opened as objects.
- **AP209 has no isogeometric analysis.** In the repo's AP209 MIM
  (WG12 N8334, TS 10303-409) an element is a fixed shape
  (`volume_3d_element_shape`: hexahedron, wedge, tetrahedron, pyramid;
  `element_2d_shape`) of `element_order` linear, quadratic or cubic:
  Lagrange-type elements. No spline or Bernstein basis; NURBS appear only
  as geometry linked via `element_geometric_relationship`. An IGA model
  (NURBS geometry is the analysis basis; results as control-point
  fields) has no STEP home. Not checked against the published ed.2/ed.3.
- **Long-term archiving (LOTAR, EN/NAS 9300) is out of scope for now**
  (mdiga is not work, and archiving is only potentially needed later).
  Kept in mind: recompute-on-demand does not survive decades; retention
  by reachability from pinned roots; digests name their algorithm.
