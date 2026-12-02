# Curated diagrams

**Status:** implemented 2026-08-17.
**Command:** `vizzle doc <paths|--dir>`, `vizzle doc --check`.

Every other spec here describes an **exhaustive** diagram: vizzle parses what
is there and draws all of it. This one describes the opposite mode — a diagram
whose *scope is chosen by a person* and whose *members are filled in by vizzle*
— and why both belong in the same tool.

## 1. Why a second mode exists

An exhaustive class diagram of h is 330 boxes. It is the right artifact for
orientation and a bad one for explanation: nobody puts 330 boxes in a design
doc. The diagram that goes in a document has 8 boxes, chosen because they carry
the story, with labelled edges a parser could never infer.

But a hand-drawn diagram rots. Member lists date fastest, so hand-writing them
is authoring instant drift.

**The split that resolves it**, and the whole idea of this mode:

| | Owned by | Because |
| --- | --- | --- |
| **Scope** — which symbols appear | a person | judgment; no parser can pick the 8 that matter |
| **Relations and their labels** | a person | `"merges env into"` is meaning, not syntax |
| **Notes, stereotype overrides** | a person | `<<Effect service>>` is not in the source |
| **Members** — fields, methods, signatures | **vizzle** | the part that goes stale |

Exhaustive mode answers *"what is this made of?"*. Curated mode answers *"here
is how this works"* and keeps answering it after a refactor.

## 2. Decision: adopt the existing manifest format

**Decided 2026-08-17.**

This mode is not new work invented here — it exists, in the
`code-comprehension` plugin, and it is already in use. `~/code/h` carries
**three managed class diagrams** (`docs/diagrams/{agent-cli,workflow-svc,h-cli}-class.md`),
each an HTML-comment manifest plus one generated mermaid fence.

**What was measured**, on `docs/diagrams/agent-cli-class.md`: 14 curated
entries against the ~40 symbols vizzle would draw for that package unprompted,
9 curated relations, 4 curated notes, 1 stereotype override.

**What was chosen.** vizzle reads the `gen:c4-code` manifest **as written**,
so those three documents work unedited. A new format would strand real
documents to gain nothing a reader would notice.

**What would change it.** A capability the format cannot express. Extend it
then, additively — the format tolerates unknown keys badly (it is JSON in an
HTML comment, so `--` is illegal anywhere inside), which is itself a
constraint worth respecting rather than fighting.

## 3. How an entry addresses a vizzle element

The manifest names a symbol by `file` + `symbol`; vizzle's graph keys on
`qualified`. The mapping is mechanical and already exists, and it is
language-specific. For Python and TypeScript, `parse::module_path` turns
`packages/js/agent-cli/src/invoker.ts` into
`packages.js.agent-cli.src.invoker`, so the entry resolves to
`packages.js.agent-cli.src.invoker.AgentInvokerService`. For Rust the key is
formed the way the Rust parser forms it (rust.md §5): the nearest `Cargo.toml`'s
package name plus the module path, joined with `::`. So
`crates/vizzle-core/src/model.rs` + `CodeGraph` resolves to
`vizzle_core::model::CodeGraph`. Both rules live in one place in the core, so a
manifest and the parser cannot disagree about a key.

**Resolution is always by `file` + `symbol`, never by bare symbol name.**
Looking a name up across the whole graph would let two crates or modules that
each define `Config` silently pick one — and a wrong edge is worse than a
missing one.

**An entry that resolves to nothing is an error, not an omission.** Silently
dropping it would let a rename quietly empty a diagram — precisely the drift
this mode exists to prevent. `--check` fails; a regenerate reports the entry
and the file it looked in, naming the qualified key it looked for.

## 4. What vizzle supplies, per kind

| `kind` | Members come from | Notes |
| --- | --- | --- |
| `interface`, `class` | vizzle's parsed members | §2.1 of class.md |
| `union` | the arms | needs class.md §2.3, shipped 2026-08-17 |
| `module` | the entry's `functions` list, filtered from vizzle's `«module»` box | class.md §2.4 |
| `const` | **nothing** for the body — the curated `note` is it — but its declared type becomes a `..\|>` edge | see below |
| `external` | **nothing** — fully curated | a peer service, a binary |
| `schema` | the `Schema.Struct` object literal, read syntactically | see §4.2 |

**Realization edges are derived, not curated.** `export const claudeStrategy:
AgentStrategy = …` realizes `AgentStrategy`, and the edge is drawn when that
type is also a box in the diagram. Dropping these silently cost h's
`agent-cli-class.md` four edges on the first regeneration — the four strategies
implementing the interface, which is most of what that diagram says. The
annotation is plain syntax, so vizzle now records exported module-level consts
with their declared type for exactly this purpose.

Two of those five need no parsing at all, which is why this mode was never
blocked on parser fidelity.

`module` is the interesting one: vizzle's `«module»` box lists *every* public
function, and a curated entry lists the three that matter. The manifest
selects; vizzle supplies signatures for the selection. A named function that
vizzle cannot find is the §3 error.

**`consts` reaches any public module-level name a manifest lists, not only
UPPER_SNAKE ones.** Decided 2026-11-18 (`docs/plans/impl/skill-set.md` D9): the
manifest format came from code-comprehension's toolkit, whose Python extractor
resolved any listed name, so a manifest moved over that named `registry` would
otherwise fail. vizzle's module box still holds only UPPER_SNAKE names, which is
what keeps ordinary assignment out of every class diagram, every `scope.path`
diagram and every diff. A lowercase public assignment (to a plain name, never a
tuple or an attribute) is kept aside in the graph's `module_values`, which
nothing draws or compares; a `consts` entry is the one way to reach it,
because listing a name is the author choosing it. A `const` entry's realization
edge reads the declared type from the same place. A module whose public surface
is only such assignments has no box, and its entry still resolves through
`consts`. A value set in an `else`, `elif`, `except` or `finally` branch (the
`except ImportError: tomllib = None` idiom) is kept aside the same way, whatever
its case, since those branches have never fed the box. The toolkit also printed a
string constant's value; vizzle does not.

**Any name a manifest lists explicitly reaches the member, an unexported one
included** (decided 2026-11-18 with Go support, `docs/languages/go.md` §8). The
`«module»` box hides an unchanged private helper from an exhaustive diagram,
because a helper is not module surface; but a curated entry that lists
`_helper` under `functions` is the author choosing it, the same principle as
`consts` above. An unlisted entry still draws only the box's surface, and a
name the module does not have is still the §3 error.

### 4.1 Decision: curated mode ignores the density heuristics

**Decided 2026-08-17, from a real miss.** Resolving h's
`agent-cli-class.md` against vizzle's graph, 9 of 10 parseable entries matched
with correct member counts. The one that missed was
`StopReason = "completed" | "usage-limited" | "timeout" | "failed"` — a
string-literal union, which class.md §2.3 deliberately **skips**, because
drawing every literal union would drown a 330-box diagram.

In a diagram about classifying stops, those four outcomes *are* the story. The
manifest asked for it by name.

**The fix turned out simpler than a parse/render split.** Measuring first
showed the cost was never the boxes: drawing every union adds 22 boxes to 330,
but pointing a dependency edge at every arm adds **83 edges to string literals
and primitives**. So class.md §2.3 now draws every union and only makes an
*edge* for a named arm — a box is cheap, a wrong edge violates §4. Literal
unions exist in the graph, so a manifest can name one, and no mode-dependent
filtering is needed at all.

The general form, worth holding onto: **vizzle's judgment about what to *show*
must not become a limit on what it can *find*.** Anything the manifest can
name, vizzle must be able to extract — and here that turned out to cost 22
boxes, not an architecture.

### 4.2 Decision: `schema` is syntactic after all

**Decided 2026-08-17, after measuring rather than assuming.** This section
first said an Effect Schema struct needed the TypeScript checker and could not
be served. That was wrong, and the correction matters because it removed the
only hard blocker to replacing the existing toolkit.

**Why it looked impossible.** `Trigger` is built by a call, not a declaration:

```ts
export const TriggerFields = { key: Schema.optional(Schema.String), … } as const;
export const Trigger = Schema.Struct(TriggerFields);
export type Trigger = Schema.Schema.Type<typeof Trigger>;
```

No type alias handling reaches that, and the alias is a checker-computed type
query.

**What was measured.** Across h: **73** declarations of the form
`export const X = Schema.Struct({ … })` with the literal inline, and **2** using
the indirection above. The field expressions are dominated by a handful —
`Schema.String` (264), `Schema.optional` (233), `Schema.Number` (80),
`Schema.Literal` (50).

**So it is syntax.** The keys are in an object literal; the combinators map to
the types they describe (`Schema.optional(Schema.String)` → `string?`); and the
indirection is a same-file lookup, not a symbol table. Compared field-for-field
against the compiler-API output for `WatchRow`, the syntactic reading produces
**the same eleven fields with the same types in the same order**.

**What it cost.** One framework-specific branch in a language-neutral parser —
the first in vizzle, and worth naming as such. It is justified by 7 of 16
entries in a real curated document and 73 declarations in a real repo, not by
Effect being popular. A second framework wanting the same treatment should have
to clear the same bar.

**What would change it.** A schema whose fields are genuinely computed —
spread from another struct, built in a loop. Those would need the checker, and
then §9's compiler-backed extractor becomes the answer rather than a wish.

### 4.3 Curated signatures carry names, not types

Measured by regenerating h's `h-cli-class.md`: a typer command rendered with
typed parameters is **~700 characters** on one line —
`+run(ctx: typer.Context, slug: Annotated~ str | None, typer.Option hel…, …)`
— against `+run(ctx, slug, param, local, …)` in the document it replaces.

An exhaustive diagram is scanned by a tool and wants the types. A curated one is
read by a person and wants the shape. So curated output renders parameter names
only, which is also the convention the managed documents already use.

## 5. The managed document

A markdown file containing an HTML-comment manifest and exactly one mermaid
fence. Regeneration replaces **the fence and nothing else** — prose around it
is the author's and is never touched.

**Never hand-edit a generated fence.** Edit the manifest or the code, then
regenerate. This is the same rule `code-comprehension` states, and it is the
only rule that makes `--check` meaningful.

## 5.1 Two ways to say what is in the diagram

A manifest either **curates** a list of symbols, or **scopes** a path. They are
mutually exclusive; carrying both is an error, because it would silently
describe two diagrams.

```json
{"classes": [{"id": "Shape", "kind": "class", "file": "src/shape.ts", "symbol": "Shape"}]}
{"scope":   {"path": "src/pkg", "lang": "python", "group": "module"}}
```

`scope` keys: `path` (required), `lang`, `group` (`none`/`module`/`component`),
`members`, `include`, `exclude`. `direction` sits at the top level for both.
`scope.path` may be a **directory or a single file**; a file scope diagrams that
file's classes, resolved by the same matcher a directory scope uses.

**Which to use.** They answer different questions, and both are authored — the
distinction §8 draws is between an author stating scope and vizzle *inferring*
it, and neither of these infers anything.

| | curated `classes` | scoped `path` |
|---|---|---|
| answers | "these eight are the story" | "everything here, kept honest" |
| for | a design document | a drift gate |
| catches a renamed member | yes | yes |
| catches an **added class** | **no** | yes |

That last row is the whole reason the second form exists. A class absent from a
curated manifest is absent from the diagram, so `--check` reports current and
the gate is silent about an addition it never knew to look for. A consumer
running a curated manifest as a lint gate discovered this the hard way and
worked around it with a bespoke regenerate-and-diff script; the scoped form is
that workaround, moved here.

## 5.2 The mermaid ceiling

Mermaid stops laying out past **50,000 characters** and renders an error
graphic instead of the diagram — it fails in the one way nobody reports.
`vizzle doc` therefore fails a document whose generated fence exceeds that, and
warns within 5,000 of it, whichever form the manifest takes.

A scoped manifest makes this easy to hit: a whole-tree class diagram measured
987,503 characters, 20x the ceiling. Narrowing the scope is the fix; vizzle
says how far over you are but not where to cut, which is a modelling decision.

## 5.3 An empty diagram is an error

A managed document whose regenerated diagram has **zero classes** is an error,
for both `vizzle doc` and `vizzle doc --check`, naming the document and the
scope or entries that matched nothing, with a non-zero exit. A scope `path`
naming a file or directory that holds no supported source — or one the
`exclude`/`lang` filters remove entirely — is the usual cause.

When `include` globs keep no source from a scope that has some, the `empty:`
line carries the selection's own reason instead (globs spelled against the
wrong base, with the corrected spelling when one works; or the language, the
excludes or the test exclusion removing what they matched; class.md §8).
Every document is still checked: the report lists each empty one, and the exit
status is the same non-zero one.

This is not pedantry. `--check` compares the document to a regenerated fence
and passes when they agree; an empty fence compared to an empty fence is
"current", so a green check on an empty diagram reports that a document drawing
nothing is up to date. That is the failure this mode exists to prevent: a lint
that is green when the diagram says nothing proves nothing.

## 6. `--check` is the point

```sh
vizzle doc --dir docs/diagrams          # regenerate every managed doc
vizzle doc --dir docs/diagrams --check  # exit non-zero if any would change
```

`--check` regenerates in memory and compares. Wire it into a repo's lint and a
refactor that changes a diagrammed contract fails the build until the diagram
catches up. Without it this mode is just a slower way to hand-draw.

This also closes `distribution.md` §2.4, which has been waiting on exactly
this and named it as the blocker.

## 7. CLI surface

```sh
vizzle doc <doc.md>...                  # regenerate the named docs
vizzle doc --dir <path>                 # every *.md under path carrying a manifest
vizzle doc --dir <path> --check         # verify, do not write
vizzle doc ... [--root DIR]             # repo root that manifest `file` paths resolve
                                        # against (default: the current directory)
vizzle doc ... [-I glob] [-E glob] [-l python|typescript|rust]   # narrow a scoped manifest's walk

vizzle render <doc.md|dir|src.mmd> <out-dir> [-f png|svg] [--theme light|dark|both]
```

`render` turns fences into images for the places that cannot render mermaid —
chat, a phone, a slide. The sources stay the truth, so the output directory is
produced on demand and usually gitignored.

Docs without a `gen:c4-code` marker are ignored, so a directory mixing
generated and hand-authored diagrams is fine — h's `docs/diagrams/` is exactly
that: 3 managed class diagrams among 14 hand-authored sequence, state and C4
documents. Only an HTML comment that opens with the marker is a manifest, so a
document that merely mentions `gen:c4-code` in prose — this one included — stays
hand-authored and is ignored too.

## 8. Out of scope

- **Curated component diagrams.** The same manifest idea applies one level up,
  but component detection is already manifest-driven and rarely needs
  narrowing. Revisit if a real repo wants it.
- ~~**Rendering to PNG.**~~ **Reversed 2026-08-17** — `vizzle render` exists.
  The original reasoning was that vizzle should not grow a browser dependency,
  and it still does not: `mmdc` is resolved from PATH or run through
  bunx/npx, nothing is vendored, and a repo that never renders never pays.
  What tipped it was owning the whole job rather than half of it — a caller
  told to "just use mmdc" also has to discover a Chrome, suppress puppeteer's
  redundant download, and know that a whole-repo diagram silently draws an
  error graphic past mermaid's 50,000-character cap. `vizzle render` carries
  all three, which is exactly the knowledge the tool has and the caller does
  not.
- **Inferring scope.** "Pick the 8 that matter" is the judgment this mode
  exists to preserve. A heuristic that guessed would remove the reason to use
  it.
- **Diff/change annotation on a curated diagram.** `ChangeKind` flows through
  the model and would work, but a design doc showing a change is usually
  showing a *proposed* one, which git cannot see.
