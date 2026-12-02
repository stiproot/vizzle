"""vizzle command-line interface."""

from __future__ import annotations

import fnmatch
import json
import sys
from pathlib import Path

import click

from . import _core, git, managed
from . import render as render_mod
from .html import build_component_html, build_html, summarize, summarize_components

GROUPINGS = ("none", "module", "component")


def _split_test_globs() -> tuple[tuple[str, ...], frozenset[str]]:
    """Derive filename patterns and directory names from the core's test globs
    (`--stats` counts changed files against the same set selection excludes).

    PurePosixPath.match() wants a component before `**`, so a root-level
    `conftest.py` or `tests/x.py` would slip past it; matching names and
    directory components directly has no such blind spot.
    """
    names: list[str] = []
    dirs: set[str] = set()
    for glob in _core.default_test_globs():
        parts = glob.split("/")
        if parts[-1] == "**":
            dirs.add(parts[-2])
        else:
            names.append(parts[-1])
    return tuple(names), frozenset(dirs)


_TEST_FILE_PATTERNS, _TEST_DIR_NAMES = _split_test_globs()


def _is_test_path(path: str) -> bool:
    *directories, name = path.split("/")
    return any(fnmatch.fnmatch(name, pattern) for pattern in _TEST_FILE_PATTERNS) or any(
        d in _TEST_DIR_NAMES for d in directories
    )


def _without_tests(files: list[tuple[str, str]], tests: bool) -> list[tuple[str, str]]:
    """Drop test sources from a changed-file set unless --tests opted them in.

    The core errors when a selection removes every changed file, which is the
    right answer for the caller's own -E but wrong for a test-only change: that
    is a valid diff with nothing production-side to draw.
    """
    return files if tests else [(p, c) for p, c in files if not _is_test_path(p)]


def _test_file_stats(root: Path, base: str, head: str | None) -> dict[str, object]:
    """Changed test files between base and head, counted whatever --tests draws.

    The drawing hides test sources by default; this count is what lets a
    consumer tell a test-only change from no change at all.
    """
    counts = {"added": 0, "removed": 0, "modified": 0}
    for changed in git.changed_files(root, base, head, None):
        if not (_is_test_path(changed.path) or (changed.old_path and _is_test_path(changed.old_path))):
            continue
        counts[{"A": "added", "D": "removed"}.get(changed.status, "modified")] += 1
    return {**counts, "unit": "files"}


def _grouping(group_by: str | None, group: bool) -> str:
    """Resolve the grouping from the current flag and the deprecated one.

    `--group` predates `--group-by` and meant "per module". It stays as an
    alias so existing invocations and manifests keep working; `--group-by`
    wins when both are given.
    """
    if group_by is not None:
        return group_by
    return "module" if group else "none"


def _render_kwargs(
    members: bool,
    modules: bool,
    grouping: str,
    externals: bool,
    direction: str | None,
    title: str | None,
) -> dict:
    return {
        "show_members": members,
        "show_modules": modules,
        "grouping": grouping,
        "include_externals": externals,
        "direction": direction,
        "title": title,
    }


def _component_render_kwargs(
    group: bool, weights: bool, externals: bool, direction: str | None, title: str | None
) -> dict:
    return {
        "group": group,
        "weights": weights,
        "include_externals": externals,
        "direction": direction,
        "title": title,
    }


def _selection_kwargs(include: tuple[str, ...], exclude: tuple[str, ...], lang: tuple[str, ...], tests: bool) -> dict:
    return {"include": list(include), "exclude": list(exclude), "tests": tests, "langs": list(lang)}


def _component_scope_path(path: Path) -> str:
    """Compute scope path for component diff: "" if path is repo root, else relative path.

    Raises ClickException if the path is inside a component root but not rooted at one
    (i.e. no manifest file sits directly in the given directory).
    """
    root = _repo_root(path)
    resolved = path.resolve()
    try:
        relative = resolved.relative_to(root)
    except ValueError as exc:
        raise click.ClickException(f"path is outside the repository root {root}: {path}") from exc
    if resolved == root:
        return ""
    rel_str = relative.as_posix()
    if _is_component_root(resolved):
        return rel_str
    # Path is not a component root — find the nearest enclosing one.
    parent = resolved.parent
    while parent != root:
        if _is_component_root(parent):
            parent_rel = parent.relative_to(root).as_posix()
            raise click.ClickException(
                f"no component is rooted at {rel_str}\nThe nearest enclosing component is {parent_rel}"
            )
        parent = parent.parent
    raise click.ClickException(f"no component is rooted at {rel_str}\nNo enclosing component found in the repository")


def _is_component_root(path: Path) -> bool:
    """True when a manifest file sits directly in `path`, making it a component root."""
    return any((path / name).exists() for name in git.MANIFEST_NAMES)


def _effective_classes_for_diff(classes: bool | None) -> bool:
    """Default for --classes in component diff/serve-diff mode: False (lean page)."""
    return classes if classes is not None else False


def _resolve_format(fmt: str | None, output: Path | None) -> str:
    if fmt:
        return fmt
    if output and output.suffix.lower() in (".html", ".htm"):
        return "html"
    if output and output.suffix.lower() == ".json":
        return "json"
    return "mermaid"


def _emit(content: str, output: Path | None, summary: str) -> None:
    if output:
        # Explicit utf-8: diagrams carry «guillemets» and ✚✖✱ glyphs, and the
        # platform default encoding would mangle or refuse them.
        output.write_text(content, encoding="utf-8")
        click.echo(f"wrote {output}  ({summary})", err=True)
    else:
        click.echo(content)


def _write_diff_stats(
    path: Path | None,
    *,
    diagram_type: str,
    fmt: str,
    content: str,
    changes: dict[str, int],
    edges: dict[str, int] | None = None,
    omitted: int | None = None,
    zoom: dict[str, object] | None = None,
    tests: dict[str, object] | None = None,
) -> None:
    """The verdict behind a diff, for a consumer that must not read the drawing.

    A CI script deciding between "post the diagram" and "say nothing" needs to
    know whether anything changed and whether the mermaid fits where it is
    going. Reading that off the diagram text couples the script to class names
    and glyphs that are free to change between releases; this file is the
    contract instead. `chars` is the rendered size; for mermaid the ceiling it
    is measured against comes along, so the consumer only has to compare.
    `edges` (component diffs) counts the dependency edges alone, so a consumer
    can tell "the application was rewired" from "a component changed inside".
    `tests` counts changed test files apart from the drawing, so a test-only
    change reads `changed: false` with `tests.modified` above zero.
    """
    if path is None:
        return
    stats: dict[str, object] = {
        "type": diagram_type,
        "format": fmt,
        "changed": any(changes.values()),
        "changes": changes,
        "chars": len(content),
    }
    if fmt == "mermaid":
        stats["mermaidLimit"] = managed.MERMAID_LIMIT
        stats["oversized"] = len(content) > managed.MERMAID_LIMIT
    if edges is not None:
        stats["edges"] = edges
    if omitted is not None:
        stats["omitted"] = omitted
    if zoom is not None:
        stats["zoom"] = zoom
    if tests is not None:
        stats["tests"] = tests
    path.write_text(json.dumps(stats, indent=2) + "\n", encoding="utf-8")


def _emit_mermaid(diagram: str, output: Path | None) -> None:
    marker = next((line for line in diagram.splitlines() if line.startswith("%% vizzle:")), "")
    _emit(diagram, output, marker.removeprefix("%% vizzle: "))


def _compose(*options):
    """Apply a set of click options as one decorator, declared in one place."""

    def decorate(fn):
        for option in reversed(options):
            fn = option(fn)
        return fn

    return decorate


# Which files to read. Shared by every command that walks a tree.
select_options = _compose(
    click.option("-I", "--include", multiple=True, help="Glob of relative paths to include (repeatable)."),
    click.option("-E", "--exclude", multiple=True, help="Glob of relative paths to exclude (repeatable)."),
    click.option(
        "-l",
        "--lang",
        multiple=True,
        type=click.Choice(_core.languages()),
        help="Restrict languages (repeatable).",
    ),
    click.option(
        "--tests",
        "tests",
        is_flag=True,
        help="Include test sources (default: excluded). Use with diff, class, component, doc, serve.",
    ),
)

split_option = click.option(
    "--split",
    "split",
    multiple=True,
    metavar="DIR",
    help=(
        "Treat each direct child directory of DIR as a component of its own "
        "(repeatable). For a package that is one manifest but many subsystems. "
        "Spec: component.md §3.4."
    ),
)


def _split_paths(root: Path, split: tuple[str, ...], *, scope: str = "") -> list[str]:
    """Split directories as the core wants them: relative to `root`.

    Accepts each entry spelled relative to the root, relative to the scope
    (so a flag written for `component <scope>` means the same on `diff <scope>`,
    like `-E`), or as any path that resolves under the root.
    """
    out: list[str] = []
    for given in split:
        # Spellings tried in order: relative to the root, relative to the scope,
        # then as the shell would resolve it (absolute or from the current
        # directory) provided it lands under the root.
        candidates = [root / given]
        if scope:
            candidates.append(root / scope / given)
        candidates.append(Path(given))
        for target in candidates:
            if target.is_dir():
                try:
                    out.append(target.resolve().relative_to(root.resolve()).as_posix())
                except ValueError as exc:
                    raise click.ClickException(f"--split {given}: not under {root}") from exc
                break
        else:
            raise click.ClickException(f"--split {given}: no such directory under {root}")
    return out


# The reader's lens: light what a question is about, or cut down to a
# neighbourhood. Shared by `class` and `component`; spec class.md §7b.
lens_options = _compose(
    click.option(
        "--highlight",
        "highlight",
        multiple=True,
        metavar="NAME",
        help=(
            "Light these classes/components (names or globs, comma-separable, repeatable) "
            "and dim everything else. Unknown names are an error naming what exists."
        ),
    ),
    click.option(
        "--around",
        "around",
        multiple=True,
        metavar="NAME",
        help="Keep only this element and its neighbours within --depth hops (repeatable); the centre is lit.",
    ),
    click.option(
        "--depth",
        default=1,
        show_default=True,
        type=click.IntRange(min=0),
        help="Hops kept around each --around centre.",
    ),
)


def _lens_kwargs(highlight: tuple[str, ...], around: tuple[str, ...], depth: int) -> dict:
    split = lambda values: [v.strip() for value in values for v in value.split(",") if v.strip()]  # noqa: E731
    return {"highlight": split(highlight), "around": split(around), "depth": depth}


# Where the diagram goes and what it is called. Shared by every command that emits one.
output_options = _compose(
    click.option(
        "--direction",
        type=click.Choice(["TB", "BT", "LR", "RL"]),
        default=None,
        help="Layout direction (mermaid only).",
    ),
    click.option("--title", default=None, help="Diagram title."),
    click.option(
        "-f",
        "--format",
        "fmt",
        type=click.Choice(["mermaid", "html", "json"]),
        default=None,
        help=(
            "Output format. json is the graph the page is drawn from, for `vizzle overlay` "
            "and `vizzle draw`. Defaults from the output file's suffix (.html, .json), else mermaid."
        ),
    ),
    click.option(
        "-o",
        "--output",
        type=click.Path(dir_okay=False, path_type=Path),
        default=None,
        help="Write the diagram to a file instead of stdout.",
    ),
)

# Class-diagram rendering choices, plus the shared output set.
render_options = _compose(
    click.option("--members/--no-members", default=True, show_default=True, help="Render fields and methods."),
    click.option(
        "--modules",
        is_flag=True,
        help="Add one «module» box per module holding its public module-level functions.",
    ),
    click.option(
        "--group-by",
        "group_by",
        type=click.Choice(GROUPINGS),
        default=None,
        help=(
            "Gather classes into namespace blocks (mermaid only): per module, "
            "per detected component, or not at all. [default: none]"
        ),
    ),
    click.option(
        "--group/--no-group",
        "group",
        default=False,
        help="Deprecated alias for --group-by module.",
    ),
    click.option("--externals", is_flag=True, help="Show inheritance edges to types outside the parsed set."),
    output_options,
)


class _CoreErrorsAreUserErrors(click.Group):
    """The Rust core reports every failure as a ValueError with the full anyhow
    context (an invalid glob, a selection that filters everything). Those are
    the user's inputs, so they come out as a one-line `Error:`, not a traceback.
    """

    def invoke(self, ctx: click.Context):
        try:
            return super().invoke(ctx)
        except ValueError as exc:
            raise click.ClickException(str(exc)) from exc


@click.group(cls=_CoreErrorsAreUserErrors)
@click.version_option(package_name="vizzle")
def main() -> None:
    """UML visualization for git: class diagrams from code, as Mermaid or interactive HTML."""


@main.command("class")
@click.argument("path", type=click.Path(exists=True, path_type=Path), default=".")
@select_options
@split_option
@lens_options
@render_options
def class_diagram(
    path: Path,
    include: tuple[str, ...],
    exclude: tuple[str, ...],
    lang: tuple[str, ...],
    tests: bool,
    split: tuple[str, ...],
    highlight: tuple[str, ...],
    around: tuple[str, ...],
    depth: int,
    members: bool,
    modules: bool,
    group_by: str | None,
    group: bool,
    externals: bool,
    direction: str | None,
    title: str | None,
    fmt: str | None,
    output: Path | None,
) -> None:
    """Generate a class diagram for the codebase at PATH.

    --highlight lights the named classes and dims the rest; --around NAME
    --depth N keeps only NAME and its neighbours. Both for the reader who
    wants the diagram to carry the question it answers. --split DIR, with
    --group-by component, nests each class under the subsystem it belongs to.
    """
    resolved_fmt = _resolve_format(fmt, output)
    lens = _lens_kwargs(highlight, around, depth)
    grouping = _grouping(group_by, group)
    # A split only changes which component owns a class, so anywhere else it
    # would be accepted and draw nothing different: refuse it instead.
    if split and (resolved_fmt != "mermaid" or grouping != "component"):
        raise click.ClickException("--split on class needs --group-by component and mermaid output (class.md §6)")
    if resolved_fmt in ("html", "json"):
        graph_json = _core.graph_json_from_dir(
            str(path), include=list(include), exclude=list(exclude), tests=tests, langs=list(lang), **lens
        )
        if resolved_fmt == "json":
            _emit(graph_json, output, summarize(graph_json))
            return
        page = build_html(
            graph_json,
            title=title or f"{path.resolve().name} — class diagram",
            show_members=members,
            show_modules=modules,
            include_externals=externals,
        )
        _emit(page, output, summarize(graph_json, show_modules=modules))
        return

    diagram = _core.class_diagram_from_dir(
        str(path),
        include=list(include),
        exclude=list(exclude),
        tests=tests,
        langs=list(lang),
        splits=_split_paths(path, split),
        **lens,
        **_render_kwargs(members, modules, grouping, externals, direction, title),
    )
    _emit_mermaid(diagram, output)


@main.command("doc")
@click.argument("docs", nargs=-1, type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option(
    "--dir",
    "directory",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    default=None,
    help="Regenerate every managed document under this directory.",
)
@click.option(
    "--root",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    default=Path("."),
    show_default=True,
    help="Repo root that manifest `file` paths resolve against.",
)
@click.option("--check", "check", is_flag=True, help="Fail if any document is out of date; write nothing.")
@select_options
def doc_command(
    docs: tuple[Path, ...],
    directory: Path | None,
    root: Path,
    check: bool,
    include: tuple[str, ...],
    exclude: tuple[str, ...],
    lang: tuple[str, ...],
    tests: bool,
) -> None:
    """Regenerate managed diagram documents from their gen:c4-code manifest.

    A managed document is markdown carrying a manifest comment and one mermaid
    fence; only the fence is rewritten. `--check` reports drift and writes
    nothing, which is what belongs in a lint chain.
    Spec: docs/curated-diagrams.md.
    """
    if not docs and directory is None:
        raise click.UsageError("give document paths, or --dir to scan a directory")

    paths = list(docs) + (managed.discover(directory) if directory else [])
    stale: list[Path] = []
    oversized: list[Path] = []
    empty: list[tuple[Path, str]] = []
    managed_count = 0
    written = 0
    for path in paths:
        try:
            doc = managed.read(path)
        except managed.ManagedDocError as err:
            raise click.ClickException(str(err)) from err
        if doc is None:
            continue
        managed_count += 1

        try:
            scope = managed.scope_of(doc.manifest)
            if scope is None:
                diagram = _core.curated_diagram_from_dir(
                    str(root),
                    doc.manifest,
                    include=list(include),
                    exclude=list(exclude),
                    tests=tests,
                    langs=list(lang),
                )
            else:
                diagram = _core.class_diagram_from_dir(
                    str(root / scope.path),
                    include=list(include) + list(scope.include),
                    exclude=list(exclude) + list(scope.exclude),
                    tests=tests,
                    langs=list(lang) or ([scope.lang] if scope.lang else []),
                    **_render_kwargs(scope.members, False, scope.group, False, scope.direction, None),
                )
            updated = doc.with_diagram(diagram)
        except _core.EmptySelectionError as err:
            # Reported with the other empty documents, so one bad scope does not
            # hide the rest from a `--check` run. Spec: curated-diagrams.md §5.3.
            empty.append((path, str(err)))
            continue
        except (ValueError, managed.ManagedDocError) as err:
            raise click.ClickException(f"{path}: {err}") from err

        # A diagram with no boxes is not a diagram: `--check` would call an
        # empty fence current. Reject it before the equality test, for both
        # modes. Spec: docs/curated-diagrams.md §5.3.
        if managed.class_count(diagram) == 0:
            why = f"scope `{scope.path}` matched no classes" if scope is not None else "the manifest curates no classes"
            empty.append((path, why))
            continue

        # A diagram past the ceiling is broken whether or not it drifted, so
        # this is checked before the equality test, not after it.
        if len(diagram) > managed.MERMAID_LIMIT:
            oversized.append(path)
        elif len(diagram) > managed.MERMAID_WARN:
            click.echo(
                f"{path}: {len(diagram):,} characters, "
                f"{managed.MERMAID_LIMIT - len(diagram):,} short of mermaid's "
                f"{managed.MERMAID_LIMIT:,} limit; narrow its scope before it crosses",
                err=True,
            )

        if updated == doc.text:
            continue
        if check:
            stale.append(path)
        else:
            path.write_text(updated, encoding="utf-8")
            click.echo(f"regenerated {path}", err=True)
            written += 1

    for path in oversized:
        click.echo(
            f"too large: {path} exceeds mermaid's {managed.MERMAID_LIMIT:,}-character "
            f"limit, which renders an error graphic instead of the diagram",
            err=True,
        )
    for path, why in empty:
        click.echo(f"empty: {path}: {why}", err=True)
    for path in stale:
        click.echo(f"out of date: {path}", err=True)
    if stale or oversized or empty:
        parts = []
        if stale:
            parts.append(f"{len(stale)} document(s) need regenerating")
        if oversized:
            parts.append(f"{len(oversized)} too large")
        if empty:
            parts.append(f"{len(empty)} empty (nothing matched)")
        raise click.ClickException("; ".join(parts) + "; run `vizzle doc`")
    if check:
        click.echo(f"{managed_count} managed document(s) checked, all current", err=True)
    elif not written:
        click.echo("nothing to regenerate", err=True)


@main.command("render")
@click.argument("src", type=click.Path(exists=True, path_type=Path))
@click.argument("out_dir", type=click.Path(file_okay=False, path_type=Path))
@click.option("-f", "--format", "fmt", type=click.Choice(["png", "svg"]), default="png", show_default=True)
@click.option("--scale", default=2, show_default=True, help="Pixel density multiplier (png only).")
@click.option(
    "--background",
    default=None,
    help="Page background colour. Default: white, or GitHub's dark canvas for a dark render.",
)
@click.option(
    "--theme",
    type=click.Choice(["light", "dark", "both"]),
    default="light",
    show_default=True,
    help="Render as a light- or dark-mode reader sees it. `both` adds <name>.dark.<fmt> beside each image.",
)
def render_command(src: Path, out_dir: Path, fmt: str, scale: int, background: str | None, theme: str) -> None:
    """Render mermaid sources under SRC to images in OUT_DIR.

    SRC is a `.md` (every fence in it), a `.mmd`, or a directory of them
    (README.md excluded). Sources stay the truth — GitHub and IDEs render fences
    natively — so images are produced on demand and usually gitignored.

    Uses mermaid-cli, resolved from PATH or run through bunx/npx; nothing is
    installed. The whole-repo `maxTextSize` limit is raised for you.

    GitHub draws a fence in the reader's theme, so look at `--theme both`
    before posting a diagram that sets its own colours.
    """
    themes = ["light", "dark"] if theme == "both" else [theme]
    try:
        written = [
            path
            for source in render_mod.sources(src)
            for each in themes
            for path in render_mod.render(source, out_dir, fmt=fmt, scale=scale, background=background, theme=each)
        ]
    except render_mod.RenderError as err:
        raise click.ClickException(str(err)) from err
    for path in written:
        click.echo(f"rendered {path}", err=True)
    if not written:
        click.echo("nothing rendered", err=True)


@main.command("palette")
@click.option("-f", "--format", "fmt", type=click.Choice(["text", "json"]), default="text", show_default=True)
def palette_command(fmt: str) -> None:
    """Print the colours to use in a diagram you draw yourself.

    Sequence-diagram block tints (`rect <tint>` … `end`) for a before/after
    diagram, the diff colours as `style` properties for a class diagram, and
    the diff `classDef` block for a flowchart, so a hand-drawn diagram reads
    the same as a generated one. The tints are translucent so the text on them
    stays readable in light and dark themes. Class diagrams take `style` lines
    because Mermaid accepts `classDef` there only from 11.4.1.
    """
    tints = [{"name": n, "meaning": m, "rect": f"rect {rgba}"} for n, m, rgba in _core.sequence_tints()]
    classdefs = _core.diff_classdefs()
    styles = _core.diff_class_styles()
    if fmt == "json":
        payload = {"sequence": tints, "classStyles": dict(styles), "classDefs": classdefs.strip().splitlines()}
        click.echo(json.dumps(payload, indent=2))
        return
    click.echo("sequenceDiagram tints — wrap a segment in one, close it with `end`:")
    for tint in tints:
        click.echo(f"  {tint['name']:<7} {tint['rect']:<34} {tint['meaning']}")
    click.echo("\nclassDiagram diff colours — one `style <Name> <properties>` line per class, after the classes:")
    for name, style in styles:
        click.echo(f"  {name:<13} {style}")
    click.echo("\nflowchart diff classes — attach with `<id>:::diffAdded`, and put these lines last:")
    click.echo(classdefs.rstrip())


@main.command("component")
@click.argument("path", type=click.Path(exists=True, path_type=Path), default=".")
@select_options
@split_option
@lens_options
@click.option(
    "--group/--no-group",
    "group",
    default=True,
    show_default=True,
    help="Wrap sibling components in a block per parent directory.",
)
@click.option("--weights", is_flag=True, help="Label edges with their weight (distinct importing files).")
@click.option(
    "--classes/--no-classes",
    "classes",
    default=True,
    show_default=True,
    help="Embed each component's classes so they can be opened in the page (html only).",
)
@click.option("--externals", is_flag=True, help="Show one node per external package (npm/PyPI).")
@click.option(
    "--overlay",
    "overlay_path",
    type=click.Path(dir_okay=False, allow_dash=True, path_type=Path),
    default=None,
    metavar="FILE",
    help=(
        "Draw planned parts over the real code: extract, `vizzle overlay FILE`, then draw, "
        "in one process. Implies --classes. Spec: docs/plans/impl/atoms-and-overlay.md."
    ),
)
@output_options
def component_diagram(
    path: Path,
    include: tuple[str, ...],
    exclude: tuple[str, ...],
    lang: tuple[str, ...],
    tests: bool,
    split: tuple[str, ...],
    highlight: tuple[str, ...],
    around: tuple[str, ...],
    depth: int,
    group: bool,
    weights: bool,
    classes: bool,
    externals: bool,
    overlay_path: Path | None,
    direction: str | None,
    title: str | None,
    fmt: str | None,
    output: Path | None,
) -> None:
    """Generate a component diagram for the codebase at PATH.

    One box per build-level module (workspace package, app, service), one
    dashed arrow per dependency derived from imports. In the HTML view, open a
    component to see the classes inside it. Spec: docs/diagram-types/component.md.
    """
    resolved_fmt = _resolve_format(fmt, output)
    splits = _split_paths(path, split)
    lens = _lens_kwargs(highlight, around, depth)
    selection = _selection_kwargs(include, exclude, lang, tests)
    if resolved_fmt == "mermaid" and overlay_path is None:
        diagram = _core.component_diagram_from_dir(
            str(path),
            splits=splits,
            **selection,
            **lens,
            **_component_render_kwargs(group, weights, externals, direction, title),
        )
        _emit_mermaid(diagram, output)
        return

    graph_json = _core.component_json_from_dir(
        str(path),
        splits=splits,
        # An overlay names real classes, so they must be in the graph to check.
        classes=classes or overlay_path is not None,
        **selection,
        **lens,
    )
    if overlay_path is not None:
        graph_json = _merge_overlay(graph_json, _read_input(overlay_path, "overlay"))
    _draw(
        graph_json,
        resolved_fmt,
        output,
        title=title,
        default_title=f"{path.resolve().name} — component diagram",
        group=group,
        weights=weights,
        include_externals=externals,
        direction=direction,
    )


class _CouldNotRun(click.ClickException):
    """Exit 2: the command could not run (an unreadable file, input that is not
    a graph or an overlay). Kept apart from exit 1, which `overlay` reserves
    for a stale overlay, so a CI step can tell "the document is out of date"
    from "the check itself is broken". The same split as `vizzle doc --check`.
    """

    exit_code = 2


def _read_input(path: Path, what: str) -> str:
    """A file's text, or stdin's for `-`; unreadable is exit 2.

    Stripped: these are JSON documents, whose surrounding whitespace means
    nothing, and a pipe hands over `-f json`'s trailing newline. Left in, it
    would ride into the page and the piped atoms would not draw byte-for-byte
    what `component --overlay` draws.
    """
    try:
        if str(path) == "-":
            return click.get_text_stream("stdin").read().strip()
        return path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as err:
        raise _CouldNotRun(f"cannot read {what} {path}: {err}") from err


def _overlay_outcome(graph_json: str, overlay_text: str) -> tuple[str, list[str]]:
    """The core's merge, with its refusals as exit 2."""
    try:
        return _core.overlay_json(graph_json, overlay_text)
    except ValueError as err:
        raise _CouldNotRun(str(err)) from err


def _report_stale(stale: list[str]) -> None:
    for finding in stale:
        click.echo(f"stale: {finding}", err=True)
    raise click.ClickException(
        f"{len(stale)} stale entr{'y' if len(stale) == 1 else 'ies'} in the overlay: "
        "the code no longer has what it names; update the overlay"
    )


def _merge_overlay(graph_json: str, overlay_text: str) -> str:
    """Merged graph JSON, or exit 1 listing every stale entry: a planned part
    that names what the code lacks would draw a picture that lies."""
    merged, stale = _overlay_outcome(graph_json, overlay_text)
    if stale:
        _report_stale(stale)
    return merged


def _draw(
    graph_json: str,
    fmt: str,
    output: Path | None,
    *,
    title: str | None,
    default_title: str,
    group: bool,
    weights: bool,
    include_externals: bool,
    direction: str | None,
) -> None:
    """The draw atom: graph JSON to json, an HTML page, or mermaid. Shared by
    `vizzle draw` and `component --overlay`, so the chained atoms and the one-
    process sugar cannot draw different pictures."""
    if fmt == "json":
        _emit(graph_json, output, summarize_components(graph_json))
    elif fmt == "html":
        page = build_component_html(graph_json, title=title or default_title, include_externals=include_externals)
        _emit(page, output, summarize_components(graph_json))
    else:
        diagram = _core.component_diagram_from_json(
            graph_json,
            **_component_render_kwargs(group, weights, include_externals, direction, title),
        )
        _emit_mermaid(diagram, output)


@main.command("overlay")
@click.argument("graph", type=click.Path(dir_okay=False, allow_dash=True, path_type=Path))
@click.argument("overlay", type=click.Path(dir_okay=False, allow_dash=True, path_type=Path))
@click.option(
    "-o",
    "--output",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Write the merged graph to a file instead of stdout.",
)
@click.option(
    "--check",
    is_flag=True,
    help="Only check that the overlay still applies to the code; write nothing. Exit 1 if stale, 2 if unreadable.",
)
def overlay_command(graph: Path, overlay: Path, output: Path | None, check: bool) -> None:
    """Merge planned parts (OVERLAY) into a component graph (GRAPH), marking each as a diff would.

    GRAPH is `vizzle component -f json` output, or `-` for stdin. OVERLAY adds
    components, classes, edges and class relations, and modifies or removes
    real classes; the result is the same graph JSON, ready for `vizzle draw`.

    Exit 0 when the overlay applies cleanly; 1 when it is stale (it names a
    class, member, component or relation end the code lacks, or adds what the
    code already has); 2 when a file cannot be read or is not a graph or an
    overlay. Spec: docs/plans/impl/atoms-and-overlay.md.
    """
    if str(graph) == "-" and str(overlay) == "-":
        raise _CouldNotRun("only one of GRAPH and OVERLAY can be read from stdin")
    graph_json = _read_input(graph, "graph")
    overlay_text = _read_input(overlay, "overlay")
    merged, stale = _overlay_outcome(graph_json, overlay_text)
    if stale:
        _report_stale(stale)
    if check:
        click.echo(f"{overlay}: applies cleanly", err=True)
        return
    _emit(merged, output, summarize_components(merged))


@main.command("draw")
@click.argument("graph", type=click.Path(dir_okay=False, allow_dash=True, path_type=Path))
@click.option(
    "--group/--no-group",
    "group",
    default=True,
    show_default=True,
    help="Wrap sibling components in a block per parent directory (mermaid).",
)
@click.option("--weights", is_flag=True, help="Label edges with their weight (mermaid).")
@click.option("--externals", is_flag=True, help="Show one node per external package.")
@click.option(
    "--direction",
    type=click.Choice(["TB", "BT", "LR", "RL"]),
    default=None,
    help="Layout direction (mermaid only).",
)
@click.option("--title", default=None, help="Diagram title.")
@click.option(
    "-f",
    "--format",
    "fmt",
    type=click.Choice(["mermaid", "html"]),
    default=None,
    help="Output format. Defaults to html when the output file ends in .html, else mermaid.",
)
@click.option(
    "-o",
    "--output",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Write the diagram to a file instead of stdout.",
)
def draw_command(
    graph: Path,
    group: bool,
    weights: bool,
    externals: bool,
    direction: str | None,
    title: str | None,
    fmt: str | None,
    output: Path | None,
) -> None:
    """Draw a graph JSON (from `-f json` or `vizzle overlay`) as an HTML page or mermaid.

    GRAPH is a file or `-` for stdin. A component graph draws either way, with
    the same renderers `vizzle component` uses; a class graph (`vizzle class
    -f json`) draws as HTML only. Spec: docs/plans/impl/atoms-and-overlay.md.
    """
    resolved_fmt = _resolve_format(fmt, output)
    graph_json = _read_input(graph, "graph")
    try:
        is_component = "components" in json.loads(graph_json)
    except ValueError as err:
        raise _CouldNotRun(f"{graph}: not valid JSON: {err}") from err
    if not is_component:
        if resolved_fmt != "html":
            raise click.UsageError("a class graph draws as html only (-f html); for mermaid use `vizzle class`")
        page = build_html(graph_json, title=title or "class diagram", include_externals=externals)
        _emit(page, output, summarize(graph_json))
        return
    name = "graph" if str(graph) == "-" else graph.stem
    _draw(
        graph_json,
        resolved_fmt,
        output,
        title=title,
        default_title=f"{name} — component diagram",
        group=group,
        weights=weights,
        include_externals=externals,
        direction=direction,
    )


# ─── hybrid: architecture pictures laid out by a person, held to the code ─────
# Spec: docs/diagram-types/hybrid.md. The core builds the picture; this command
# finds the specs, runs each pass through `component`'s own option parser and
# the same core entry point, and writes, compares or screenshots the result.

HYBRID_DIR = Path("docs/diagrams/hybrid")
HYBRID_PASSES = "vizzle-passes.json"

# `component` options that change how a graph is drawn, not which modules it
# has. A pass gives the picture modules and edges only, so naming one of these
# would be silently ignored; it is refused instead. (`--group` is here too: the
# module ids are `<group>/<leaf>` whatever it says.)
_DRAW_ONLY = ("group", "weights", "classes", "externals", "overlay_path", "direction", "title", "fmt", "output")


def _hybrid_table(spec_dir: Path) -> tuple[str | None, dict[str, list[str]]]:
    """The pass table's text and passes, `(None, {})` when the directory has none.

    The core reads the table (`hybrid_pass_table`); this only finds the file and
    prints the notes the core returns.
    """
    path = spec_dir / HYBRID_PASSES
    if not path.exists():
        return None, {}
    text = _read_input(path, "pass table")
    try:
        passes, notes = _core.hybrid_pass_table(text)
    except ValueError as err:
        raise _CouldNotRun(f"{path}: {err}") from err
    for note in notes:
        click.echo(f"note: {path} {note}", err=True)
    return text, passes


def _run_hybrid_pass(root: Path, name: str, args: list[str]) -> str:
    """One pass, in-process: `component` with these arguments, as graph JSON."""
    try:
        ctx = component_diagram.make_context("component", [str(root), *args])
    except click.ClickException as err:
        raise _CouldNotRun(f'pass "{name}": {err.format_message()}') from err
    params = ctx.params
    for option in _DRAW_ONLY:
        if ctx.get_parameter_source(option) != click.core.ParameterSource.DEFAULT:
            raise _CouldNotRun(f'pass "{name}": {option} shapes how a graph is drawn, not its modules; drop it')
    try:
        return _core.component_json_from_dir(
            str(root),
            splits=_split_paths(root, params["split"]),
            classes=False,
            **_selection_kwargs(params["include"], params["exclude"], params["lang"], params["tests"]),
            **_lens_kwargs(params["highlight"], params["around"], params["depth"]),
        )
    except ValueError as err:
        raise _CouldNotRun(f'pass "{name}": {err}') from err


def _hybrid_specs(spec_dir: Path, names: tuple[str, ...]) -> list[str]:
    """Every spec stem in the directory except the pass table, sorted; or the named ones."""
    if not spec_dir.is_dir():
        raise _CouldNotRun(f"no spec directory {spec_dir}")
    found = sorted(p.stem for p in spec_dir.glob("*.json") if p.name != HYBRID_PASSES)
    for name in names:
        if name not in found:
            raise _CouldNotRun(f"no {spec_dir / name}.json")
    return [n for n in found if not names or n in names]


def _shown(path: Path, root: Path) -> str:
    """A path as the output and the GENERATED comment name it: root-relative when it can be."""
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _stop_on_findings(name: str, findings: list[str]) -> None:
    for finding in findings:
        click.echo(f"✗ [{name}] {finding}", err=True)
    click.echo(
        f"\n{len(findings)} problem(s). Stopped: this diagram and the ones after it were not written.",
        err=True,
    )
    sys.exit(1)


@main.command("hybrid")
@click.argument("names", nargs=-1, metavar="[NAME]...")
@click.option(
    "--dir",
    "spec_dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help=f"Where the specs live. [default: ROOT/{HYBRID_DIR.as_posix()}]",
)
@click.option(
    "--root",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    default=Path("."),
    show_default=True,
    help="The repository the passes run over and cited paths resolve against.",
)
@click.option("--check", is_flag=True, help="Fail if a committed SVG differs from a fresh build; write nothing.")
@click.option("--png", is_flag=True, help="Also write a 2x PNG of each SVG to ../rendered/ (needs Chrome).")
def hybrid_command(names: tuple[str, ...], spec_dir: Path | None, root: Path, check: bool, png: bool) -> None:
    """Build architecture pictures from hand-written specs, held to the code.

    Each NAME.json in --dir is a picture: a runtime layer and a coarse layout
    written by a person, reconciled on every build against the module layer
    the spec's vizzle passes report (DIR/vizzle-passes.json). Writes
    DIR/../NAME.svg. Exit 1 on drift, a layout lint failure or (with --check) a
    stale SVG; exit 2 when it could not run. Spec: docs/diagram-types/hybrid.md.
    """
    spec_dir = spec_dir if spec_dir is not None else root / HYBRID_DIR
    table_text, passes = _hybrid_table(spec_dir)
    diagrams = _hybrid_specs(spec_dir, names)
    png = png and not check
    chrome = render_mod.find_chrome() if png else None
    if png and not chrome:
        raise _CouldNotRun("--png needs Chrome or Chromium: set $CHROME, or install one. The SVGs need nothing.")
    graphs: dict[str, str] = {}
    exists = lambda p: (root / p).exists()  # noqa: E731
    stale = 0
    for name in diagrams:
        spec_path = spec_dir / f"{name}.json"
        text = _read_input(spec_path, "spec")
        try:
            wanted = _core.hybrid_spec_passes(text, table_text)
        except ValueError as err:
            raise _CouldNotRun(f"[{name}] {err}") from err
        for pass_name in wanted:
            if pass_name not in graphs:
                graphs[pass_name] = _run_hybrid_pass(root, pass_name, passes[pass_name])
        try:
            svg, findings, width, height = _core.hybrid_svg(
                text, {p: graphs[p] for p in wanted}, exists, _shown(spec_path, root)
            )
        except ValueError as err:
            raise _CouldNotRun(f"[{name}] {err}") from err
        if findings:
            _stop_on_findings(name, findings)
        out = spec_dir.parent / f"{name}.svg"
        if check:
            current = out.read_text(encoding="utf-8") if out.exists() else ""
            if current != svg:
                click.echo(f"✗ {name}: {_shown(out, root)} differs from a fresh build — run vizzle hybrid", err=True)
                stale += 1
            else:
                click.echo(f"✓ {name}: {_shown(out, root)} matches its spec + vizzle", err=True)
            continue
        out.write_text(svg, encoding="utf-8")
        click.echo(f"wrote {_shown(out, root)} ({width:g}x{height:g})", err=True)
        if chrome:
            target = spec_dir.parent / "rendered" / f"{name}.png"
            try:
                render_mod.svg_to_png(chrome, svg, width, height, target)
            except render_mod.RenderError as err:
                raise _CouldNotRun(str(err)) from err
            click.echo(f"wrote {_shown(target, root)}", err=True)
    if stale:
        sys.exit(1)


def _repo_root(path: Path) -> Path:
    """The repository `path` lives in, as a CLI error if there isn't one."""
    try:
        return git.repo_root(path)
    except git.GitError as err:
        raise click.ClickException(f"not a git repository: {err}") from err


def _collect_diff_files(path: Path, base: str, head: str | None) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """Base- and head-revision contents of every changed source file."""
    root = _repo_root(path)

    pathspec = None
    resolved = path.resolve()
    if resolved != root:
        pathspec = str(resolved.relative_to(root))

    try:
        changes = git.changed_files(root, base, head, pathspec)
    except git.GitError as err:
        raise click.ClickException(str(err)) from err

    base_files: list[tuple[str, str]] = []
    head_files: list[tuple[str, str]] = []
    for change in changes:
        base_path = change.old_path or change.path
        if change.status != "A":
            contents = git.file_at_ref(root, base, base_path)
            if contents is not None:
                base_files.append((base_path, contents))
        if change.status != "D":
            contents = git.file_at_ref(root, head, change.path) if head else git.file_in_worktree(root, change.path)
            if contents is not None:
                head_files.append((change.path, contents))
    return base_files, head_files


def _with_go_packages(
    path: Path, base: str, head: str | None, base_files: list, head_files: list, tests: bool
) -> tuple[list, list]:
    """The selected changed files, plus the rest of each changed Go package.

    Siblings are added after the test filter, so a change confined to test
    files still reads as no change, and filtered again, so a sibling test file
    stays out unless `--tests`.
    """
    base_files, head_files = _without_tests(base_files, tests), _without_tests(head_files, tests)
    _add_go_package_siblings(_repo_root(path), base, head, base_files, head_files)
    return _without_tests(base_files, tests), _without_tests(head_files, tests)


def _add_go_package_siblings(
    root: Path, base: str, head: str | None, base_files: list[tuple[str, str]], head_files: list[tuple[str, str]]
) -> None:
    """Give a changed Go file the rest of its package, on both revisions.

    A Go type's methods live in any file of its package, so a changed `get.go`
    parsed alone has methods for a type declared in an unchanged `store.go`, and
    nothing to attach them to (docs/languages/go.md §4.1). The unchanged
    siblings read the same on both sides, so they add context, not changes.
    """
    dirs = {path.rpartition("/")[0] for path, _ in [*base_files, *head_files] if path.endswith(".go")}
    if not dirs:
        return

    def siblings(paths: list[str], have: list[tuple[str, str]]) -> list[str]:
        known = {path for path, _ in have}
        return [p for p in paths if p.endswith(".go") and p.rpartition("/")[0] in dirs and p not in known]

    base_files.extend(git.files_at_ref(root, base, siblings(git.tree_paths(root, base), base_files)))
    head_paths = git.worktree_paths(root) if head is None else git.tree_paths(root, head)
    extra = siblings(head_paths, head_files)
    head_files.extend(git.files_in_worktree(root, extra) if head is None else git.files_at_ref(root, head, extra))


def _diff_manifests(
    path: Path, base: str, head: str | None, base_files: list, head_files: list
) -> dict[str, list[tuple[str, str]]]:
    """The package manifests at each revision, for a class diff that touches Rust.

    A Rust type is keyed `crate::module::Type` and the crate name lives in
    `Cargo.toml`; a Go type is keyed by its import path, which starts with
    `go.mod`'s module path. Without them a diff names nothing the way `vizzle
    class` does. Python and TypeScript need no manifest, so a diff without Rust
    or Go files skips the extra reads.
    """
    if not any(p.endswith((".rs", ".go")) for p, _ in [*base_files, *head_files]):
        return {}
    root = _repo_root(path)
    try:
        _, base_manifests = _collect_component_revision(root, base)
        _, head_manifests = _collect_component_revision(root, head)
    except git.GitError as err:
        raise click.ClickException(str(err)) from err
    return {"base_manifests": base_manifests, "head_manifests": head_manifests}


def _fork_point(path: Path, base: str, head: str | None) -> str:
    """Resolve `base` to where `head` (or the checked-out commit) forked from it.

    For a linear history this is `base` itself, so `--base HEAD~20` is
    unchanged. For a branch whose base has moved on, it is the merge base, so
    the diagram describes the branch and not the base's progress since.
    """
    root = _repo_root(path)
    return git.merge_base(root, base, head or "HEAD") or base


def _collect_component_revision(root: Path, ref: str | None) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """The complete `(sources, manifests)` file sets at `ref` (worktree if None).

    Unlike the class diff, the component diff needs full revisions on both
    sides: whether an edge exists depends on files a change never touched.
    """
    paths = git.worktree_paths(root) if ref is None else git.tree_paths(root, ref)
    sources = [p for p in paths if git.is_source(p)]
    manifests = [p for p in paths if git.is_manifest(p)]
    if ref is None:
        return git.files_in_worktree(root, sources), git.files_in_worktree(root, manifests)
    return git.files_at_ref(root, ref, sources), git.files_at_ref(root, ref, manifests)


def _collect_component_diff(path: Path, base: str, head: str | None) -> tuple[list, list, list, list]:
    root = _repo_root(path)
    try:
        base_files, base_manifests = _collect_component_revision(root, base)
        head_files, head_manifests = _collect_component_revision(root, head)
    except git.GitError as err:
        raise click.ClickException(str(err)) from err
    return base_files, base_manifests, head_files, head_manifests


@main.command("diff")
@click.argument("path", type=click.Path(exists=True, path_type=Path), default=".")
@click.option("--base", default="HEAD", show_default=True, help="Base git revision to compare against.")
@click.option("--head", default=None, help="Head git revision (defaults to the working tree).")
@click.option(
    "--type",
    "diagram_type",
    type=click.Choice(["class", "component"]),
    default="class",
    show_default=True,
    help="Diagram type. `component` diffs the module dependency graph (rewiring shows loudest).",
)
@click.option("--weights", is_flag=True, help="Label edges with their weight (component type, mermaid).")
@click.option(
    "--classes/--no-classes",
    default=None,
    help="Embed class detail (component type, HTML only). Default: --no-classes for component type.",
)
@split_option
@click.option(
    "--focus",
    is_flag=True,
    help=(
        "Component type only: draw the changed components, the added/removed "
        "edges, and the unchanged neighbours those touch; leave the rest out and "
        "say how many. Spec: component.md §6.3."
    ),
)
@click.option(
    "--zoom",
    "zoom_path",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help=(
        "Component type, mermaid only: also write a classDiagram of the changed "
        "classes inside the changed components to FILE, changed members only, one "
        "namespace per component. Spec: component.md §6.4."
    ),
)
@click.option(
    "--stats",
    "stats_path",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help=(
        "Also write a JSON verdict to FILE: whether anything changed, counts of "
        "added/removed/modified elements, and the rendered size. For tooling that "
        "must not read the diagram text."
    ),
)
@select_options
@render_options
def diff_diagram(
    path: Path,
    base: str,
    head: str | None,
    diagram_type: str,
    weights: bool,
    classes: bool | None,
    split: tuple[str, ...],
    focus: bool,
    zoom_path: Path | None,
    stats_path: Path | None,
    include: tuple[str, ...],
    exclude: tuple[str, ...],
    lang: tuple[str, ...],
    tests: bool,
    members: bool,
    modules: bool,
    group_by: str | None,
    group: bool,
    externals: bool,
    direction: str | None,
    title: str | None,
    fmt: str | None,
    output: Path | None,
) -> None:
    """Diagram of what changed between BASE and HEAD (or the working tree).

    Added elements are green, removed red, modified yellow; class member rows
    carry ✚ / ✖ / ✱ markers. Unchanged classes in touched files appear as
    context. With --type component, both revisions are parsed in full and the
    diagram highlights components whose files changed plus dependency edges
    that were added or removed. -I/-E/-l apply to BOTH revisions, so a
    filtered file never reads as added or removed. --stats FILE writes the
    verdict (changed, counts, size) as JSON beside the diagram.
    """
    # A diff renders two revisions held in memory, so there is no tree to
    # detect components in. Say so rather than silently emitting ungrouped output.
    grouping = _grouping(group_by, group)
    if grouping == "component":
        raise click.UsageError(
            "--group-by component is not available for a diff: component ownership "
            "comes from the package manifests on disk, and a diff renders two "
            "revisions held in memory. Use --group-by module."
        )
    selection = _selection_kwargs(include, exclude, lang, tests)
    if diagram_type != "component" and (split or focus or zoom_path):
        raise click.UsageError("--split, --focus and --zoom apply to --type component only")
    # Title keeps the reader's spelling of the base; the revisions compared
    # are the fork point and head.
    resolved_title = title or f"changes vs {base}"
    base = _fork_point(path, base, head)
    tests_stats = _test_file_stats(_repo_root(path), base, head)
    if diagram_type == "component":
        base_files, base_manifests, head_files, head_manifests = _collect_component_diff(path, base, head)
        scope_path = _component_scope_path(path)
        selection["splits"] = _split_paths(_repo_root(path), split, scope=scope_path)
        effective_classes = _effective_classes_for_diff(classes)
        resolved_format = _resolve_format(fmt, output)
        if resolved_format in ("html", "json"):
            graph_json = _core.component_json_diff(
                base_files,
                base_manifests,
                head_files,
                head_manifests,
                classes=effective_classes,
                scope=scope_path,
                focus=focus,
                **selection,
            )
            content = (
                graph_json
                if resolved_format == "json"
                else build_component_html(graph_json, title=resolved_title, include_externals=externals)
            )
            graph_stats = json.loads(graph_json)["stats"]
            _write_diff_stats(
                stats_path,
                diagram_type=diagram_type,
                fmt=resolved_format,
                content=content,
                changes=graph_stats["changes"],
                omitted=graph_stats["omitted"],
                tests=tests_stats,
            )
            _emit(content, output, summarize_components(graph_json))
            return
        diagram, verdict_json, zoom = _core.component_diagram_diff(
            base_files,
            base_manifests,
            head_files,
            head_manifests,
            scope=scope_path,
            focus=focus,
            zoom=zoom_path is not None,
            **selection,
            **_component_render_kwargs(True, weights, externals, direction, resolved_title),
        )
        verdict = json.loads(verdict_json)
        zoom_stats: dict[str, object] | None = None
        if zoom_path is not None and zoom is not None:
            zoom_path.write_text(zoom, encoding="utf-8")
            zoom_stats = {
                "classes": verdict["zoomClasses"],
                "chars": len(zoom),
                "oversized": len(zoom) > managed.MERMAID_LIMIT,
            }
            click.echo(f"wrote {zoom_path}  ({verdict['zoomClasses']} changed classes)", err=True)
        _write_diff_stats(
            stats_path,
            diagram_type=diagram_type,
            fmt=resolved_format,
            content=diagram,
            changes={k: verdict[k] for k in ("added", "removed", "modified")},
            edges=verdict["edges"],
            omitted=verdict["omitted"],
            zoom=zoom_stats,
            tests=tests_stats,
        )
        _emit_mermaid(diagram, output)
        return

    base_files, head_files = _collect_diff_files(path, base, head)
    if not base_files and not head_files:
        raise click.ClickException(
            f"no changed Python, TypeScript, Rust or Go files between {base} and {head or 'the working tree'}"
        )
    base_files, head_files = _with_go_packages(path, base, head, base_files, head_files, tests)
    manifests = _diff_manifests(path, base, head, base_files, head_files)

    grouping = _grouping(group_by, group)
    if grouping == "component":
        raise click.UsageError(
            "--group-by component is not available for a diff: component ownership "
            "comes from the package manifests on disk, and a diff renders two "
            "revisions held in memory. Use --group-by module."
        )
    resolved_format = _resolve_format(fmt, output)
    if resolved_format in ("html", "json"):
        graph_json = _core.graph_json_diff(base_files, head_files, **manifests, **selection)
        content = (
            graph_json
            if resolved_format == "json"
            else build_html(
                graph_json,
                title=resolved_title,
                show_members=members,
                show_modules=modules,
                include_externals=externals,
            )
        )
        _write_diff_stats(
            stats_path,
            diagram_type=diagram_type,
            fmt=resolved_format,
            content=content,
            changes=json.loads(graph_json)["stats"]["changes"],
            tests=tests_stats,
        )
        _emit(content, output, summarize(graph_json, show_modules=modules))
        return

    diagram, verdict_json, _ = _core.class_diagram_diff(
        base_files,
        head_files,
        **manifests,
        **selection,
        **_render_kwargs(members, modules, grouping, externals, direction, resolved_title),
    )
    verdict = json.loads(verdict_json)
    _write_diff_stats(
        stats_path,
        diagram_type=diagram_type,
        fmt=resolved_format,
        content=diagram,
        changes={k: verdict[k] for k in ("added", "removed", "modified")},
        tests=tests_stats,
    )
    _emit_mermaid(diagram, output)


@main.command("serve")
@click.argument("path", type=click.Path(exists=True, path_type=Path), default=".")
@click.option(
    "--type",
    "diagram_type",
    type=click.Choice(["class", "component"]),
    default="class",
    show_default=True,
    help="Diagram type to serve.",
)
@click.option("--diff", "diff_mode", is_flag=True, help="Serve a live diff of the working tree against --base.")
@click.option("--base", default="HEAD", show_default=True, help="Base git revision (diff mode).")
@click.option("--head", default=None, help="Head git revision (diff mode; defaults to the working tree).")
@select_options
@click.option("--members/--no-members", default=True, show_default=True, help="Render fields and methods.")
@click.option(
    "--modules",
    is_flag=True,
    help="Add one «module» box per module holding its public module-level functions.",
)
@click.option("--externals", is_flag=True, help="Show inheritance edges to types outside the parsed set.")
@click.option(
    "--classes/--no-classes",
    default=None,
    help="Embed class detail (component type, diff mode). Default: --no-classes for component type.",
)
@click.option("--title", default=None, help="Diagram title.")
@click.option("--host", default="127.0.0.1", show_default=True)
@click.option("--port", default=8499, show_default=True, help="Port to bind (0 picks a free port).")
@click.option("--open", "open_browser", is_flag=True, help="Open the page in your browser.")
def serve_command(
    path: Path,
    diagram_type: str,
    diff_mode: bool,
    base: str,
    head: str | None,
    include: tuple[str, ...],
    exclude: tuple[str, ...],
    lang: tuple[str, ...],
    tests: bool,
    members: bool,
    modules: bool,
    externals: bool,
    classes: bool | None,
    title: str | None,
    host: str,
    port: int,
    open_browser: bool,
) -> None:
    """Serve the diagram for PATH with live reload.

    The page regenerates on every load, and connected browsers reload
    automatically whenever a watched source file under PATH changes.
    With --diff, you watch the working tree's changes against --base
    reshape the diagram as you edit.
    """
    from . import server

    if head:
        diff_mode = True

    selection = _selection_kwargs(include, exclude, lang, tests)

    def build_page() -> str:
        if diagram_type == "component":
            if diff_mode:
                base_files, base_manifests, head_files, head_manifests = _collect_component_diff(
                    path, _fork_point(path, base, head), head
                )
                scope_path = _component_scope_path(path)
                effective_classes = _effective_classes_for_diff(classes)
                graph_json = _core.component_json_diff(
                    base_files,
                    base_manifests,
                    head_files,
                    head_manifests,
                    classes=effective_classes,
                    scope=scope_path,
                    **selection,
                )
                page_title = title or f"changes vs {base} (live)"
            else:
                effective_classes = classes if classes is not None else True
                graph_json = _core.component_json_from_dir(str(path), classes=effective_classes, **selection)
                page_title = title or f"{path.resolve().name} — component diagram (live)"
            return build_component_html(graph_json, title=page_title, include_externals=externals)
        if diff_mode:
            fork = _fork_point(path, base, head)
            base_files, head_files = _collect_diff_files(path, fork, head)
            base_files, head_files = _with_go_packages(path, fork, head, base_files, head_files, tests)
            manifests = _diff_manifests(path, fork, head, base_files, head_files)
            graph_json = _core.graph_json_diff(base_files, head_files, **manifests, **selection)
            page_title = title or f"changes vs {base} (live)"
        else:
            graph_json = _core.graph_json_from_dir(str(path), **selection)
            page_title = title or f"{path.resolve().name} — class diagram (live)"
        return build_html(
            graph_json,
            title=page_title,
            show_members=members,
            show_modules=modules,
            include_externals=externals,
        )

    build_page()  # fail fast (bad path, not a git repo, ...) before binding the port

    def on_ready(url: str) -> None:
        mode = f"{diagram_type} diff vs {base}" if diff_mode else f"{diagram_type} diagram"
        click.echo(f"serving {mode} of {path.resolve()} at {url}  (ctrl-c to stop)", err=True)
        if open_browser:
            import webbrowser

            webbrowser.open(url)

    def on_error(message: str) -> None:
        click.echo(f"warning: {message}", err=True)

    if not server.host_is_loopback(host):
        on_error(f"--host {host} serves the structure of {path.resolve()} to every network this machine is on")
    server.serve(build_page, path.resolve(), host, port, on_ready, on_error)


if __name__ == "__main__":
    sys.exit(main())
