# Class diagram

**Status:** implemented, except where §5.4 marks a decision as pending.
**Command:** `vizzle class <repo>` (+ `vizzle diff`, `vizzle serve`), and the
per-component drill-down in the [component diagram](component.md#53-drill-down-the-class-diagram-inside-a-component).

The class diagram answers *"what is the shape of the code?"* — the types a
codebase defines, what they hold, and how they relate. It is the most
zoomed-in of vizzle's diagram types, and the one the component diagram renders
inside an exploded component.

This document was written after the implementation rather than before it (the
class diagram predates the spec-first practice in CLAUDE.md). It records the
model as built, and — in §5.4 — a decision about ownership notation that the
code has *not* yet acted on.

## 1. Two lenses, comprehension first

Same rule as every diagram type: **comprehension is primary**. `vizzle class`
needs no git, no base revision, no repository even — just source files.
`vizzle diff` layers a change annotation over the identical diagram, fading
unchanged elements to context so the change carries the eye. See
[component.md §1.1](component.md#11-two-lenses-comprehension-first).

## 2. Elements

### 2.1 Class

Every named type the parsers recognise: classes, interfaces, enums,
dataclasses, and the structural type aliases of §2.3.

| Attribute | Meaning |
|---|---|
| `name` | Bare name (`AgentRunner`); nested classes read `Outer.Inner` |
| `qualified` | Unique key: `<module>.<name>` for Python/TypeScript; `<crate>::<module-path>::<Type>` for Rust |
| `module` | Non-empty dotted path derived from the file path; Rust crate roots use the crate identifier |
| `annotation` | UML stereotype: `interface`, `abstract`, `enumeration`, `dataclass`, `type`, `union`, `schema`, `module` |
| `members` | Fields and methods (§2.2) |
| `change` | `ChangeKind`, shared with every other diagram type |

Stereotypes are inferred from the source, not declared: a Python `Protocol` or
`@runtime_checkable` is an interface, `ABC`/`@abstractmethod` is abstract, an
`Enum` subclass is an enumeration, `@dataclass` is a dataclass; a TypeScript
`interface` and `abstract class` map directly. On h: 74 interfaces, 15
dataclasses, 1 enumeration, 112 plain classes.

**One element type, more stereotypes.** §2.3, §2.4 and §2.5 add new *kinds* of box,
not new kinds of element: they are `Class` values carrying a different
`annotation`. That is deliberate — the relation extraction (§5), the diff
(§7), `export::class_json`, and both renderers then work on them unchanged,
and a diff still keys on `qualified`. A second element type would have meant
touching all of that twice.

### 2.2 Member

| Attribute | Meaning |
|---|---|
| `name` | Member name |
| `visibility` | `+` public, `#` protected, `-` private |
| `detail` | A field's type, or a method's parameter list (`cfg: Config, retries`) |
| `returns` | A method's return type |
| `type_refs` | Type expressions this member mentions — the raw material for §5 |
| `is_method` / `is_static` / `is_abstract` | Rendered as UML classifiers `$` and `*` |

Visibility comes from TypeScript accessibility modifiers and `#private`
fields, and from Python's `_protected` / `__private` naming convention.
Fields include TypeScript constructor parameter properties and Python
attributes assigned to `self` in `__init__`; `@property` reads as a field, not
a method. Dunder methods are skipped as noise.

### 2.3 Decision: which type aliases earn a box

**Decided and implemented 2026-08-17.** A TypeScript `type` declaration is a named type, so
§2.1 always implied it belonged here — but drawing all of them would drown
the diagram, so the question is which.

**What was measured** — the 183 exported `type` aliases in h:

| Shape | Count | Drawn? |
|---|---|---|
| `type X = { … }` — object literal with members | **61** | yes, `<<type>>` |
| `type X = A \| B \| C` — any union | **18** | yes, `<<union>>` |
| references a named type but has no drawable structure | ~100 | no |
| opens neither a literal nor a union | rest | no |

**What was chosen.** A type alias earns a box when it carries structure this
parser can actually see:

1. **An object literal** gets a `<<type>>` box with its fields as members. This
   is the load-bearing case: `type Config = { … }` is an `interface Config`
   in all but keyword, and h has 61 of them against 73 interfaces. Drawing one
   and not the other is a distinction no reader cares about, and omitting them
   was the single biggest hole in the class model.
2. **Every union** gets a `<<union>>` box with its arms as members — including
   `StopReason = "completed" | "timeout"`, which is an enumeration in all but
   keyword. **But only a *named* arm becomes an edge.** Measured on h: drawing
   every union costs 22 boxes, while pointing a dependency at every arm would
   add 83 edges to literals and primitives. A box is cheap; a wrong edge
   violates §4.
3. **Everything else is skipped.** `type Env = Effect<A, B, C>`, mapped types,
   conditionals, `keyof` — resolving those needs a type checker, and §9 says
   we do not have one. A box with a truncated type string in it is noise.

Case 3 is the only exclusion, and it is a limit of the parser rather than a
density judgment — which matters, because `curated-diagrams.md` §4.1 requires
that anything a manifest can *name*, vizzle can *find*.

**What it produced.** 139 new boxes on h — 100 `<<type>>` and 39 `<<union>>` —
taking the class diagram from 213 boxes to 352 and its relations from 156 to
277. More than the table predicts, because the table counted only `export`ed
aliases while the parser draws unexported ones too, exactly as it already does
for interfaces.

**What would change it.** A JSON input path fed by the TypeScript compiler
(§9) would resolve cases 3 exactly, at which point the selection rule can
loosen. Until then, guessing at them would violate §4's stance: a wrong
element is worse than a missing one.

**Python** has no equivalent worth drawing today: h has **zero** `TypeAlias`
or `type X = …` declarations across 124 files. The parser accepts them for
symmetry when they are object-shaped, and nothing more.

### 2.4 Effect Schema structs

**Implemented 2026-08-17.** `export const X = Schema.Struct({ … })` declares a
named type with fields, so it draws as one — stereotype `schema`, fields typed
by reading the combinator (`Schema.optional(Schema.String)` → `string?`).

This is the parser's **only framework-specific branch**, and the exception is
argued in `curated-diagrams.md` §4.2 rather than here: 73 declarations in h, and
without it a real curated document cannot be regenerated. On h it adds 75 boxes,
taking the class diagram to 427.

### 2.5 Module-level functions, and why they are opt-in

**Implemented 2026-08-17.**

Neither language puts everything in a class, and h is the proof: **143
exported TypeScript functions across 80 files, and 152 public Python
module-level functions across 44 files**, against 213 classes. A class diagram
of a functional codebase that shows none of them is describing a minority of
the code.

They are modelled as **one `<<module>>` box per module**, its public
module-level functions, exported typed consts (TypeScript), UPPER_SNAKE module
constants (Python), and free functions, constants, and statics (Rust) as members
(a lowercase Python assignment never joins the box: only a curated manifest that
names it reaches it, curated-diagrams.md §4)
— not one box per function, which would add
295 boxes rather than 177, and would say nothing about which file a function
lives in.

Measured on h once built: **177 module boxes**, taking the diagram from 330
classes to 507 and the Mermaid from 111 KB to 201 KB.

**Opt-in, behind `--modules`.** Unlike §2.3 and §2.4, these are not named types, and
177 extra boxes changes every existing diagram and nearly doubles what an
agent pays to read one (§2.6 of `docs/distribution.md`). The
default stays "named types"; `--modules` says "and the functions too".

**Private module-level functions are parsed but not drawn** (2026-09-22). A
leading-underscore `def` is not module surface, so a comprehension diagram
leaves it out. It *is* code a change can touch — on kikimora PR #17759 two of
the three files that changed most did so only in private helpers — so the
parser keeps it with its visibility, and a renderer draws it only under the
diff lens when it changed (`Class::drawn_members`). TypeScript's non-exported
functions are still dropped at parse time; the same treatment is the obvious
follow-up when a diff misses one.

## 3. Extraction

tree-sitter parses each file into an AST; one extractor per language walks it.
Nothing here evaluates a build system or a type checker — this is a
best-effort syntactic model, and §4 says what that costs.

Both extractors also record the file's imports, which the component diagram
consumes; a class graph and an import graph come out of one parse.

Rust extraction decisions are specified separately in
[`docs/languages/rust.md`](../languages/rust.md).

## 4. Resolution, and its deliberate limits

A type named in source is resolved to a class in the graph by looking in the
same module first, then for a globally unique name. **Ambiguous names resolve
to nothing.** vizzle has no symbol table and no imports-to-definitions map, so a
name matching three classes could point at any of them.

> The standing rule for every resolver in this codebase: **a wrong edge is
> worse than a missing one.** A missing edge understates the coupling; a wrong
> edge sends the reader to the wrong file.

Unresolved base types are rendered as `«external»` stubs under `--externals`;
unresolved member types produce no edge at all. On h, 92 of 151 relations
point at external types (`Error`, framework base classes) — visible only when
you ask for them.

## 5. Relations

### 5.1 What is drawn today

| Kind | Derived from | Mermaid | Line |
|---|---|---|---|
| Inheritance | `extends`, Python base classes | `--\|>` | solid, hollow head |
| Implements | `implements`, `Protocol` | `..\|>` | dashed, hollow head |
| Association | A **field's** type names another class | `-->` | solid, open head |
| Dependency | A **method signature's** parameter or return type names another class | `..>` | dashed, open head |

Association and dependency are derived from `Member.type_refs`: every type
expression a member mentions is tokenised (so `Map~string, Repo~` yields
`Repo`) and resolved by §4.

Two rules keep the graph honest rather than dense:

1. **One edge per pair**, keeping the strongest kind. A class holding three
   fields of one type gets one arrow, and a type both held and passed reads as
   an association.
2. **Inheritance wins.** A subclass that also holds a field of its base
   renders as inheritance only.

On h this yields 9 inheritance, 1 implements, 24 association, 25 dependency
internal edges across 202 classes.

### 5.2 Why the graph is sparser than you might expect

h defines 202 classes and only 10 inheritance relations between them. That is
not a parser failure — it is what a TypeScript/Python codebase built from
interfaces and small services actually looks like. Member-derived edges are
what make the diagram informative there, which is why they exist.

### 5.3 Not drawn

- **Multiplicity** (`1..*`, `0..1`). A field's cardinality is often
  syntactically visible (`Foo[]`, `List[Foo]`) but the interesting half —
  whether a collection is required, bounded, or keyed — is not.
- **Relation labels** (role names). Available in principle from the field
  name; omitted because a label on every edge costs more legibility than it
  buys at 200 classes.
- **Call graphs.** vizzle draws structure, not behaviour.

### 5.4 Decision: aggregation and composition diamonds

**Status: decided, not yet implemented.**

UML distinguishes a plain association from **aggregation** (hollow diamond at
the owner: "has-a", shared, independent lifetime) and **composition** (filled
diamond: the owner controls the object's lifetime). The question is whether
vizzle can put a diamond on an edge honestly.

**The rendering is not the problem.** Mermaid has native syntax (`*--`, `o--`),
the d3 view needs a diamond marker at the container end, and the model needs
two more `RelationKind` variants. That is an hour of work.

**Detection is the problem, and it splits by language.**

- Languages that encode ownership *in the type system* — Rust's `Foo` versus
  `&Foo`/`Rc<Foo>`, C++'s by-value member versus `unique_ptr` versus
  `shared_ptr`/raw pointer — make the distinction **derivable**. The compiler
  already knows; vizzle would just read it. **vizzle parses neither language
  today.**
- TypeScript and Python — the two vizzle does parse — hold every field by
  reference. **No syntax distinguishes owning from borrowing.** The only
  available signal is behavioural: does the owner *construct* the object
  (`this.x = new Foo()`, `self.x = Foo()`, a dataclass `field(default_factory=Foo)`)
  or merely *hold* one it was given?

**Evidence.** Measured across h: **3** fields constructed into an owner (1
TypeScript, 2 Python) and **0** constructor-injected class-typed fields, out of
202 classes. h is interface-dominated, and interfaces have no constructors and
no ownership semantics at all. A pure inference approach would draw three
diamonds in the whole repository.

**Decision.** Adopt the common modelling **convention**, and be explicit in the
UI and the docs that it is a convention rather than an inference:

| Notation | Rule | Basis |
|---|---|---|
| **Composition** (filled diamond) | The owner constructs the object into its own field | Direct evidence in the AST |
| **Aggregation** (hollow diamond) | A field holds another class, with no construction evidence | Convention: a held reference is a "has-a" |
| **Dependency** (dashed arrow) | The type appears only in a method signature | Direct evidence |
| **Association** (plain arrow) | Retained as the neutral fallback for a structural relation a future extractor can see but cannot classify | — |

Rationale: the filled diamond — the strong claim, that this object's lifetime
is controlled here — is only ever drawn from direct construction evidence, so
it never over-claims. The hollow diamond restates a fact we already have (this
class holds that one) in the notation a UML reader expects, which costs nothing
in accuracy. This lights up roughly 24 edges on h instead of 3.

**Consequences.**

- The spec, the legend, and the `--help` text must call aggregation a
  convention. If a reader believes vizzle *inferred* shared ownership, the
  diagram has lied to them.
- Composition requires new extraction: constructor bodies and field
  initialisers (`this.x = new T()`, `self.x = T()` in `__init__`/`__post_init__`,
  `field(default_factory=T)`). The parsers already walk `self` assignments for
  field discovery but discard the right-hand side.
- `RelationKind` ordering must keep composition stronger than aggregation for
  the one-edge-per-pair rule in §5.1.

**What would change this decision.** Adding Rust or C++ support. There
ownership is derivable rather than conventional, and both diamonds could be
drawn from evidence — at which point the convention should be reconsidered, and
possibly confined to the languages that need it. That is the version where
diamonds genuinely earn their place.

## 6. Rendering

**Mermaid** (`classDiagram`): boxes with a stereotype line and member rows,
`--group-by module|component` gathering classes into `namespace` blocks (one
per file, or one per detected component; `--group` survives as a deprecated
alias for `--group-by module`). `--split DIR` refines the components exactly as
it does for the component diagram (component.md §3.4), so a single-manifest
package groups by subsystem instead of into one namespace. It changes nothing
but component ownership, so `class` refuses it without `--group-by component`
or with `-f html|json` (where grouping does not apply) rather than accept a
flag that draws nothing different.

**Colours are `style` lines, one per coloured class, after every class and
relation** (`style <id> fill:…,stroke:…`, properties from `palette.rs`). Not
`classDef` + `cssClass`/`:::`: Mermaid accepts `classDef` in a `classDiagram`
only from 11.4.1 and rejects the whole diagram before that. Measured
2026-11-20 on every release from 10.2 to 12.2
(`docs/plans/impl/class-style-statements.md`):

| Mermaid | `classDef` form (before 0.19) | `style` form |
|---|---|---|
| ≤ 10.1 | fails at `namespace` | fails at `namespace` |
| 10.2 – 10.6 | fails | fails |
| 10.7 – 11.3 | fails | renders |
| 11.4.1 + | renders | renders, same drawn colours |

So vizzle's class diagrams need **Mermaid 10.7.0** or later.
`scripts/check-mermaid-floor.sh` renders the fixtures in
`tests/fixtures/mermaid-floor/` on mermaid-cli 10.9.1 and 12.0.0; the core test
`assert_class_diagram_floor` keeps `classDef`, `cssClass` and `:::` out of class
diagrams in CI. Externals are never coloured.

**Decision: neither grouping is the default.** Component grouping reuses the
component detector's module→component map rather than re-deriving ownership.
Which grouping reads well depends on the shape of the scope, which only the
caller knows — measured on a 33-package Python tree (2,479 classes):

| scope | `--group-by module` | `--group-by component` |
|---|--:|--:|
| whole tree (33 packages) | 533 namespaces | **34 namespaces** |
| one package (29 files) | **29 namespaces** | 1 namespace |

So the flag earns its keep in both directions, and no grouping (`none`) stays
the default.

**Interactive HTML**: a force layout with weak per-module gravity, ticked
synchronously so the page opens settled, with zoom, pan, drag, a filter box,
and a viewport that survives live-reload. The box itself is drawn by
`viz-core.js` (`classBoxLayout` / `drawClassBox`) — one renderer, shared with
the component diagram's exploded view, so a class looks the same wherever you
meet it.

Change colors come from vizzle-core's palette in both formats (see
[component.md §9.1](component.md#91-implementation-notes)).

## 7. Diff semantics

| Element | Added | Removed | Modified |
|---|---|---|---|
| Class | only at head | only at base | same key, different fingerprint |
| Member | new name | gone at head | same name, changed signature **or body** |

Classes are keyed by qualified name and fingerprinted over their members,
bases, stereotype and language; members are fingerprinted over their signature
**and a hash of their defining source text** (`Member::body_hash`).

Why the body counts (decided 2026-09-22, on kikimora PR #17759): a bug fix
rarely touches a signature. That PR changed 25 definitions in 13 files across
7 components; a signature-only fingerprint saw 5 of them, drew five of the
seven components as changed with nothing inside, and left out `worker.py`,
the file that changed most. The body hash is the raw text of the definition
(a method's `def` through its last line; a field's assignment) **with the
docstring left out**: a docstring edit is documentation, not behaviour, and two
of the six `✱` methods on #17759 were docstring-only noise. The rest is *not*
normalised: whitespace is significant in Python, and a reformatted member did
change — the diff reports what happened, not what it guesses the author
meant. Comments stay in the hash; they sit among the statements they explain.
Removed members are re-attached to the class so the diagram can show them
struck through. Unchanged classes in touched files render as context.

`vizzle diff` parses only the files git reports as changed — unlike the
component diff, which needs both revisions in full.

## 7b. The reader's lens: `--highlight` and `--around`

**Observed 2026-09-22**, in a consumer explaining an incident with
`vizzle class <pkg> --no-members`: two of 25 classes mattered, and the reader
saw 25 identical boxes. The agent appended its own `classDef`/`cssClass` layer
to the mermaid, which meant knowing vizzle's ids, hoping the text stayed
appendable, and re-inventing a palette vizzle owns. So the lens is vizzle's:

- **`--highlight NAME`** (repeatable, comma-separable; names or globs matched
  against the short and the qualified name) lights the named classes in the
  palette's `HIGHLIGHT` blue and draws every other class as `CONTEXT` grey —
  the same grey the diff lens uses for unchanged elements, so "not the
  subject" reads the same everywhere. The diagram carries the question it
  answers.
- **`--around NAME --depth N`** (repeatable; `N` defaults to 1) prunes to the
  classes within `N` relations of the centre, undirected, ignoring relations
  to external types; the centre is lit. For the case where dimming forty
  boxes is still forty boxes.
- **An unknown name is an error** that names what exists (`no class matches
  \`Nope\`; available: Alone, Base, Leaf, Mid`), so a typo is caught rather
  than drawn as an empty lens.
- **Both formats.** Mermaid carries the lens as one `style` line per class
  (the highlight or context properties from `palette.rs`, §6); with a diff, the
  lens colour replaces the change colour and the label keeps its change glyph.
  The JSON export gains
  `"highlight": bool` per class and `stats.highlight`, and the HTML page lights
  and dims with the same palette and adds a legend line.
- **Component diagrams take the same options** (`component.md` §7), matching
  a component's display name or path, walking dependency edges for `--around`.

Until 0.19 the lens rode the class line (`:::highlight`) with `classDef`s, and
the diff used `cssClass` lines. Both need Mermaid 11.4.1 in a class diagram, so
both became `style` lines (§6). The component flowchart keeps `:::`, which every
Mermaid accepts.

Not a diff: `--highlight`/`--around` are for `class` and `component`;
`diff` has `--focus` (component.md §6.3) for the same job with the change as
the centre.

## 8. CLI surface

```sh
vizzle class <repo> [-o out.mmd|out.html] [-I glob] [-E glob] [-l python|typescript|rust]
                   [--no-members] [--group-by none|module|component [--split DIR]] [--externals]
                   [--direction LR] [--title]
                   [--modules]                        # §2.5, off by default
                   [--highlight NAME,…] [--around NAME --depth N]   # §7b, the reader's lens
vizzle diff <repo> [--base REV] [--head REV] [flags]  # --type class is the default
                   [--stats verdict.json]            # changed / counts / size as JSON, for tooling
vizzle serve <repo> [--diff] [--base REV] [--head REV] [--host] [--port] [--open] [flags]
```

`[flags]` is the selection and rendering set `class` takes (`-I/-E/-l`,
`--no-members`, `--modules`, `--externals`, `--title`; `diff` also `--group-by`,
`--direction`, `-f`), so a filter written for `class` means the same on `diff`
and `serve`. `--group-by component` is refused on `diff`, where the parsed set
is the touched files and component ownership would be a guess.

**Selecting nothing is an error, not an empty diagram.** On every command that
walks a directory (`class`, `component`, `serve`, `doc`, whose manifests carry
the same selection, and each pass of `hybrid`), `-I` globs are matched against
paths relative to the walked directory. When they keep no source from a tree
that has some, the error names the rule that emptied the selection, found by
dropping one rule at a time (on the error path only):

| The globs | The error says |
|---|---|
| match nothing under the directory | how many sources there were, that globs are relative to the directory, and, when a glob spells the directory's own path first (`apps/api/src/**` under `apps/api`, or an absolute path under it), the stripped spelling, offered only if it selects something and never empty |
| match only sources the language restriction removes | the language restriction |
| match only sources the caller's own excludes remove | the exclude globs |
| match only test sources | the default test exclusion |

`class`, `component` and `hybrid` fail with that message (a `hybrid` pass is
reported as a pass that could not run). `doc` reports it as an `empty:`
document and carries on, so one bad scope does not hide the rest
(curated-diagrams.md §5.3). `serve` shows it on the page, which reloads when
the files change. A tree with no sources at all, or one emptied by `-E` or `-l`
alone, still draws an empty diagram: there the selection did what it said.
Why an error: a blank diagram reads as "this code has no structure", and the
real cause, a glob written from the repository root, was invisible
(2026-12-02: `component apps/backend -I 'apps/backend/src/…'` drew 0
components and exited 0). `diff` already refused a selection that filtered
every changed file away (`select_both`), so every command now agrees.

Test sources (`test_*.py`, `*_test.py`, `tests/`, `conftest.py`; `*.test.ts(x)`, `*.spec.ts(x)`, `__tests__/`, `__snapshots__/`, `*.test.mts`) are excluded by default. Use `--tests` to include them. The default test set is `DEFAULT_TEST_GLOBS` in `vizzle-core`, not the CLI: the trailer and legend describe that rule as the single phrase `tests excluded` (after the caller's own `exclude <glob>` entries, before `lang`/`split`) instead of eleven `exclude` clauses that bury the caller's own globs. The core owns it because it is the layer that applies the rule, so only it can describe the rule truthfully; `--tests` drops the phrase. The CLI reads the same list (`_core.default_test_globs()`) for `--stats`. Measured on a six-PR release range of a TypeScript + Python monorepo with `--focus --zoom`: 14 zoom classes / 6,120 chars with tests; 8 / 2,720 without. `vizzle diff --stats FILE` reports `tests.modified` (unit: files) regardless of `--tests`, so a test-only PR reads `changed: false, tests.modified: 1` rather than "no structural change".

`--stats` exists so a consumer never reads the verdict off the diagram: the
JSON export's `stats.changes` (tallied over classes) and `stats.diff` carry it,
and the sidecar repeats them beside the rendered file with its size. The
component spec §6 has the shape.

## 9. Out of scope

- Type inference of any kind: no symbol table, no import resolution, no
  checker. §4 is the ceiling. This is what bounds §2.3 to type aliases whose
  structure is *syntactically* visible.
- Generic parameters as first-class model elements (they are rendered as part
  of the type string, and tokenised for resolution).
- Languages beyond Python and TypeScript — see §5.4 for why Rust and C++ are
  the most interesting next ones. (Rust has since shipped, in `class`,
  `component` and, since 0.16.0, `diff`; Go in 0.17.0, specified in
  `docs/languages/go.md`; C++ is still out.)
- **A JSON input path.** Accepting a graph built elsewhere — by the TypeScript
  compiler API, which resolves everything §2.3 case 3 skips — is the obvious
  way past the ceiling above, and is deliberately not built. A format you
  *accept* is a promise to everyone who generates it, and there is no second
  producer yet to shape it; designing one now means guessing. Revisit when a
  real consumer is pushing against the limit.
