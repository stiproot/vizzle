---
name: vizzle-diagrams
description: Orient yourself in code with vizzle instead of reading files: a component diagram of a whole repository costs about 1.5k tokens. Use before you start work in a repository or subsystem you have not seen, when you need its module graph or a scoped class diagram for your own reasoning, after you change code to see whether your change rewired anything, and when keeping a committed diagram current with vizzle doc. When a person asks how code works, use explain-code; to design a change or produce a diagram for people, use design-diagrams.
---

# Reading a codebase with vizzle

`vizzle` parses a repository and prints its shape as a Mermaid diagram. For an
agent it is an orientation tool: it answers *"what is this made of, and what
depends on what"* for a fraction of what reading the files costs.

## Why to reach for it

Measured on a real 358-file repository:

| What you do | Cost |
| --- | --- |
| `vizzle component` — the whole repo's module graph | **~1.5k tokens** |
| `vizzle class` — every named type, unscoped | ~30k tokens |
| Reading the repo to learn the same thing | tens of thousands |

A component diagram is cheap enough to run *before* you have a specific
question. Reach for it at the start of work in an unfamiliar repo, the way you
would `ls` — not as a last resort.

**Prefer Mermaid over any JSON export.** Mermaid is 3–6× cheaper for the same
graph and needs no parsing step. This is the opposite of the usual instinct.
(`-f json` is for designing a change; see the `design-diagrams` skill.)

## First: can vizzle see this repo?

**vizzle parses Python, TypeScript, Rust and Go.** This is the one thing that will
waste your time if you skip it.

Components are found from manifests (`package.json`, `pyproject.toml`,
`Cargo.toml`), but **a component containing no file vizzle parses is dropped**.
So a Java or C# repository produces an empty or near-empty diagram even though
its manifests were found — that is by design, not a failure. In Go a component
is a **package** (a directory), not a `go.mod`; see *Reading the output*.

Check before running:

```sh
git ls-files | grep -cE '\.(py|ts|tsx|mts|cts|rs|go)$'
```

If that count is zero or tiny, read files instead. Do not report an empty
diagram as a finding about the architecture.

## The ladder — go in this order

### 1. Always start here: the component diagram

```sh
uvx vizzle component <path>
```

One box per build-level module, one dashed arrow per dependency derived from
imports. Prints to **stdout** — no output file needed, no cleanup.

Useful additions:

- `--weights` — label each edge with how many files import across it, so you
  can see which dependencies are load-bearing and which are incidental.
- `--externals` — add a node per external package (npm/PyPI).
- Tests are excluded by default, and the selection trailer says so once: `tests excluded` (or `exclude apps/**; tests excluded` with `-E 'apps/**'`). Use `--tests` to draw them; the phrase then goes away, leaving only your own globs.

**Pointing at something.** When the diagram is there to make a point — an
incident's code path, the two classes a change is about — say so, and let
vizzle light them instead of appending your own styling to the mermaid:

```sh
uvx vizzle class <path> --no-members --highlight LaunchRunRequest,TaskAgent   # lit; the rest dimmed
uvx vizzle class <path> --around TaskAgent --depth 1                          # only it and its neighbours
uvx vizzle component <path> --highlight persistence --around orchestrator     # same for components
```

An unknown name errors and lists what exists. Works for `-f html` too.

### 2. Then, only if you need class-level detail: scope it

```sh
uvx vizzle class <path> -I 'src/the/part/you/care/about/**'
```

An unscoped `class` diagram on a large repo is ~30k tokens. **Always scope it
with `-I`** unless the repo is small or you have budgeted for it. `-I` globs are
relative to `<path>`, not to the repository root: globs that keep nothing from a
tree that has sources are an error that suggests the right spelling. Cheaper still:

- `--no-members` — classes and relations without fields and methods.
- `-l python` / `-l typescript` / `-l rust` — one language only.
- `--group-by component` — one `namespace` per package, so the diagram reads as
  "what is each component made of". `--group-by module` is finer (one namespace
  per file) and reads better when the scope is already a single package.
- `--group-by component --split <dir>` — for a package that is one manifest but
  many subsystems: each direct child of `<dir>` gets its own `namespace`, the
  same split `vizzle component --split` draws. Mermaid output only; refused
  without `--group-by component` or with `-f html|json`, where it would change
  nothing.

### Keeping a diagram true: `vizzle doc`

A diagram committed to a repository goes stale. `vizzle doc` regenerates one
from a manifest, and `--check` verifies without writing, which is what belongs
in a lint chain:

```sh
uvx vizzle doc --dir docs/architecture            # regenerate
uvx vizzle doc --dir docs/architecture --check    # verify; non-zero if stale
```

A managed document is markdown carrying a manifest comment and one mermaid
fence. **Only the fence is rewritten** — prose around it is the author's. The
manifest either lists symbols by hand, or names a path:

```
<!-- gen:c4-code {"scope":{"path":"src/pkg","lang":"python","group":"module"}} -->
```

Prefer the path form for a gate: a hand-listed manifest cannot catch a *new*
class, because a class absent from the manifest is absent from the diagram and
the check reports current. A path catches it.

Exit codes: `0` current, `1` stale or too large for mermaid to render, `2` the
command could not run. A caller that wants to fail open on a broken environment
while still blocking on real drift keys off that split.

The class diagram covers classes, interfaces, enums, dataclasses, and the
TypeScript `type` aliases that carry structure (an object literal, or a union
of named types). It does **not** include module-level functions unless you ask:
`--modules` adds one `«module»` box per module listing its public functions,
which on a large repo is another ~90 KB, so ask for it only when the functions
are the question.

### 3. After making changes: what did they do?

```sh
uvx vizzle diff <path> --type component                  # working tree vs HEAD, scoped to <path>
uvx vizzle diff <path> --base main --type component
uvx vizzle diff packages/my-module --type component      # focus on one module
uvx vizzle diff <path> --type component -E '**/tests/fixtures/**'   # drop fixture "components"
uvx vizzle diff <path> --type component --classes        # include class detail in HTML
uvx vizzle diff <path> --type component -o d.mmd --stats verdict.json   # + machine-readable verdict
uvx vizzle diff <path> --type component --split <path>/src/<pkg> --focus  # one-manifest service: see below
uvx vizzle diff <path> --type component --split <dir> --focus -o shape.mmd --zoom inside.mmd   # + the classes that changed
```

**One manifest, many subsystems?** If the repo (or the path) is a single
Python package whose real architecture is its subpackages, a component diff
shows one box, and every PR reads as "the service changed". Say where the
subsystems live with `--split <dir>`: each direct child of `<dir>` becomes a
component, and `pkg.sub.mod` imports resolve to `sub`. Then add `--focus` to a
diff so it draws the changed components and the neighbours whose edge to them
changed (added, removed, or modified); the rest are counted in `omitted`.
`vizzle component <path> --split <dir>` shows the same split without a diff.

Then `--zoom FILE` writes a second diagram: the changed classes inside the
changed components, changed members only, one namespace per component, every
box naming its file on the stereotype line (`<<enumeration · run.py>>`). A
method whose *body* changed counts as changed, so a bug fix that touches no
signature still shows where it landed. The `--stats` sidecar's `edges` block
says whether any dependency was added or removed; when none was, the zoom is
the review and the component diagram only says "nothing rewired".

`--base` is resolved to the fork point (`git merge-base`) automatically, so
`--base main` on a branch describes the branch, not what `main` gained since.

`-I`/`-E`/`-l` mean exactly what they mean on `component`: a component whose
files are all filtered out is never drawn — on either revision, so nothing
reads as added or removed because of the filter. An excluded component is
dropped even if it would have been a «boundary» neighbour (and the edge into it
goes with it), and a change confined to excluded paths renders as no structural
change. The active selection is stated in the HTML legend and in a
`%% vizzle: selection:` trailer on the Mermaid, which reads `tests excluded` by default, `exclude apps/**; tests excluded` with `-E 'apps/**'`, and only the caller globs with `--tests`.

`--type component` is the interesting one: it shows whether your change
*rewired* the application — an added or removed dependency edge between modules
is a much bigger deal than a changed method, and it renders loudest. The diagram
is scoped to the path you give it, keeping only components in that subtree plus
any out-of-scope neighbours that share edges (marked distinctly as «boundary»
nodes to show structural coupling at the scope boundary).

For HTML output, `--no-classes` is the default for **component diffs** (`vizzle
diff --type component`), because class bodies are heavy and omitted to keep the
artifact lean. `vizzle component` (non-diff) defaults to `--classes`. Use
`--classes` in a diff to embed drill-down detail, or `--no-classes` in the
non-diff command to produce a leaner page.

Drop `--type component` for a class-level diff of what you touched.

**If a script acts on the result, give it `--stats FILE` and read that.** It is
JSON: `changed` (bool), `changes` (`added`/`removed`/`modified` counts),
`chars` (rendered size) and, for mermaid, `mermaidLimit` and `oversized`. Never
decide "did anything change" or "will this fit in a comment" by searching the
diagram text for `diffAdded` or a `✚`: those are rendering choices and can
change in any release, and a script keyed on them fails silently as "no
change".

`tests` (`added`/`removed`/`modified`/`unit:"files"`) counts test files changed between the revisions, regardless of `--tests`; a test-only PR reads `changed: false, tests.modified: 1`.

## Reading the output

**Component diagrams** are a Mermaid `flowchart`. `«component»` boxes are
modules; `subgraph` blocks group siblings by parent directory; dashed arrows are
dependencies pointing from importer to imported.

**Go** reads a little differently. Each package (directory) is a box, named by its
path below its module (`lease`, `cli/render`), inside one block per `go.mod`;
`«main»` marks a `package main`, the entry points. Component edges come from
exact import paths, so they are never a guess, and the standard library is never
drawn, even with `--externals`. `--split` is not needed. In a class diagram, a Go type
carries the methods from every file of its package, embedding is drawn as
inheritance, and `..|>` to an interface is **inferred** from method sets (Go never
declares it); `-f json` says whether it holds for the value or only the pointer
(`"via"`).

**Class diagrams** are a Mermaid `classDiagram` with stereotypes
(`<<interface>>`, `<<dataclass>>`, `<<type>>`, `<<union>>`, `<<module>>`),
typed members, and inheritance, association, and dependency edges. A
`<<union>>` box lists its arms as members and draws a dependency edge to each
one it could resolve.

**Diff output** marks every element: `✚` added, `✖` removed, `✱` modified.
A member is modified when its signature *or its body* changed, so a method
rewritten behind the same signature is `✱`; a docstring-only edit is not.
Unchanged elements in touched files appear as context so the change keeps its
surroundings.

A caveat worth carrying into any conclusion you draw: vizzle resolves edges
best-effort and **prefers a missing edge to a wrong one**. Ambiguous references
resolve to nothing. Treat the graph as a reliable floor, not an exhaustive
inventory — an absent edge is weak evidence, a present one is strong.

## Do not

- **Do not use `--format html` or `-o page.html` for yourself.** The HTML view
  is ~500 KB and its entire value — zoom, drag, expand a component into its
  classes, filter — needs a human with a browser. It is inert to you. (For the
  human, it is the right output: see publishing in `design-diagrams`.)
- **Do not write a file when you only want to read.** Omit `-o` and read stdout.
  If you do write one, put it somewhere disposable, not in the user's repo.
- **Do not run an unscoped `class` diagram on a large repo** without deciding
  the tokens are worth it. Start with `component`, then scope.

## The other two skills in this plugin

- **`explain-code`**: someone asked how a piece of code works. It picks the
  level, gets the diagram from the commands above, and writes the answer around it.
- **`design-diagrams`**: a picture of code that does not exist yet (`overlay`),
  an architecture picture a person lays out (`hybrid`), a sequence or state
  diagram you draw yourself in vizzle's colours, and publishing any diagram as an
  image or a page for people.

## Requirements

`uvx` (from [uv](https://docs.astral.sh/uv/)) and `git` on PATH. Nothing is
installed into the repository being examined. If `uvx` is unavailable, install
once with `uv tool install vizzle` or `pipx install vizzle`.
