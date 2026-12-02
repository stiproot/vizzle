"""End-to-end CLI tests against a throwaway git repo."""

import json
import re
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner
from vizzle_cli.cli import main


def git(cwd: Path, *args: str) -> None:
    """Run git in a throwaway repo with a fixed identity and no user config."""
    subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        env={
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@t",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@t",
            "PATH": "/usr/bin:/bin",
        },
    )


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    def git_(*args: str) -> None:
        git(tmp_path, *args)

    git_("init")
    (tmp_path / "app.py").write_text("class Base:\n    def run(self) -> int: ...\n\nclass Old:\n    pass\n")
    git_("add", ".")
    git_("commit", "-m", "base")
    (tmp_path / "app.py").write_text(
        "class Base:\n    def run(self) -> int: ...\n\nclass Fresh(Base):\n    name: str\n"
    )
    return tmp_path


def test_an_option_shaped_revision_is_a_revision_not_an_option(repo: Path, tmp_path: Path) -> None:
    # Handed to git bare, `--output=FILE` would be obeyed and write the diff
    # to FILE. A revision is data wherever it comes from.
    pwned = tmp_path.parent / f"{tmp_path.name}-pwned.txt"
    for args in (
        ["diff", str(repo), "--base", f"--output={pwned}"],
        ["diff", str(repo), "--type", "component", "--base", f"--output={pwned}"],
    ):
        result = CliRunner().invoke(main, args)
        assert result.exit_code != 0, result.output
        assert not pwned.exists()
        assert "Traceback" not in result.output


def test_class_diagram(repo: Path) -> None:
    result = CliRunner().invoke(main, ["class", str(repo)])
    assert result.exit_code == 0, result.output
    assert "classDiagram" in result.output
    assert 'class app_Fresh["app.Fresh"]' in result.output
    assert "app_Fresh --|> app_Base" in result.output


def test_diff_diagram(repo: Path) -> None:
    result = CliRunner().invoke(main, ["diff", str(repo)])
    assert result.exit_code == 0, result.output
    assert "style app_Fresh fill:#dafbe1,stroke:#1a7f37" in result.output
    assert "style app_Old fill:#ffebe9,stroke:#cf222e" in result.output
    # No classDef/cssClass: Mermaid rejects classDef in a classDiagram before 11.4.1.
    assert "classDef" not in result.output and "cssClass" not in result.output
    # A style line names an id, so it comes after the class it styles.
    assert result.output.index("style app_Fresh") > result.output.index('class app_Fresh["')


def test_class_diagram_html(repo: Path, tmp_path: Path) -> None:
    out = tmp_path / "graph.html"
    result = CliRunner().invoke(main, ["class", str(repo), "-o", str(out)])
    assert result.exit_code == 0, result.output
    page = out.read_text()
    assert page.startswith("<!doctype html>")
    assert "d3js.org" in page  # vendored d3 is inlined
    assert '"qualified":"app.Fresh"' in page.replace(" ", "")
    assert "__GRAPH_JSON__" not in page and "__D3_JS__" not in page


def test_diff_html_marks_changes(repo: Path) -> None:
    result = CliRunner().invoke(main, ["diff", str(repo), "--format", "html"])
    assert result.exit_code == 0, result.output
    compact = result.output.replace(" ", "")
    assert '"change":"added"' in compact
    assert '"change":"removed"' in compact
    assert '"diff":true' in compact


def test_diff_outside_git_repo(tmp_path: Path) -> None:
    result = CliRunner().invoke(main, ["diff", str(tmp_path)])
    assert result.exit_code != 0


@pytest.fixture()
def workspace(tmp_path: Path) -> Path:
    """A committed mini-workspace: two packages, one app depending on core."""

    def write(rel: str, contents: str) -> None:
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents)

    git(tmp_path, "init")
    write("package.json", '{"name": "root", "workspaces": ["packages/*", "apps/*"]}')
    write("packages/core/package.json", '{"name": "@w/core"}')
    write("packages/core/src/index.ts", "export class Core {}\n")
    write("packages/util/package.json", '{"name": "@w/util"}')
    write("packages/util/src/index.ts", "export const u = 1;\n")
    write("apps/svc/package.json", '{"name": "svc"}')
    write(
        "apps/svc/src/main.ts",
        'import { Core } from "@w/core";\n'
        "export class Handler {}\n"
        "export class Svc {\n"
        "  private handler: Handler;\n"
        "  run(h: Handler): Core { return null; }\n"
        "}\n",
    )
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-m", "base")
    return tmp_path


def test_component_diagram(workspace: Path) -> None:
    result = CliRunner().invoke(main, ["component", str(workspace)])
    assert result.exit_code == 0, result.output
    assert result.output.startswith("flowchart LR")
    assert 'subgraph sg_apps["apps"]' in result.output
    assert "«component»<br/><b>svc</b>" in result.output
    assert "c_apps_svc -.-> c_packages_core" in result.output
    assert "c_packages_util" in result.output  # present even with no edges
    assert "%% vizzle: 3 components, 1 dependencies" in result.output


def test_component_html(workspace: Path, tmp_path: Path) -> None:
    out = tmp_path / "components.html"
    result = CliRunner().invoke(main, ["component", str(workspace), "-o", str(out)])
    assert result.exit_code == 0, result.output
    page = out.read_text()
    assert page.startswith("<!doctype html>")
    compact = page.replace(" ", "")
    assert '"path":"packages/core"' in compact
    assert '"name":"@w/core"' in compact
    # Class detail rides along so a component can be opened in the page.
    assert '"component":"packages/core"' in compact
    assert '"name":"Core"' in compact
    assert "__GRAPH_JSON__" not in page and "__D3_JS__" not in page


def test_component_payload_carries_a_class_diagram(workspace: Path, tmp_path: Path) -> None:
    """An exploded component needs relations and typed members, not just names."""
    out = tmp_path / "components.html"
    result = CliRunner().invoke(main, ["component", str(workspace), "-o", str(out)])
    assert result.exit_code == 0, result.output
    graph = json.loads(re.search(r'id="graph-data"[^>]*>(.*?)</script>', out.read_text(), re.S).group(1))

    relations = {(r["from"].rsplit(".", 1)[-1], r["to"].rsplit(".", 1)[-1]): r["kind"] for r in graph["classRelations"]}
    # A field's type is structural; a method signature's types are a dependency.
    assert relations[("Svc", "Handler")] == "association"
    assert relations[("Svc", "Core")] == "dependency"

    svc = next(c for c in graph["classes"] if c["name"] == "Svc")
    run = next(m for m in svc["members"] if m["name"] == "run")
    assert run["detail"] == "h: Handler", "parameter types reach the rendered signature"
    assert run["returns"] == "Core"


@pytest.mark.parametrize("command", [["class"], ["component"]])
def test_pages_inline_the_shared_core(workspace: Path, tmp_path: Path, command: list[str]) -> None:
    """Both views are built from viz-core.{css,js}; neither may ship a placeholder."""
    out = tmp_path / "page.html"
    result = CliRunner().invoke(main, [*command, str(workspace), "-o", str(out)])
    assert result.exit_code == 0, result.output
    page = out.read_text()
    assert "window.vizzle" in page  # shared JS
    assert "--context-fill" in page  # shared palette
    assert "attachViewport" in page and "focus" in page  # shared viewport API
    assert not re.search(r"__[A-Z0-9_]+__", page)


@pytest.mark.parametrize("command", [["class"], ["component"]])
def test_pages_have_no_external_references(workspace: Path, tmp_path: Path, command: list[str]) -> None:
    """An emitted page must not fetch anything; d3 and all assets are inlined."""
    out = tmp_path / "page.html"
    result = CliRunner().invoke(main, [*command, str(workspace), "-o", str(out)])
    assert result.exit_code == 0, result.output
    page = out.read_text()
    offenders = re.findall(
        r'(?:src|href)=["\']https?://[^\'"]+["\']|url\(https?://[^)]+\)',
        page,
    )
    assert not offenders, f"External references found in page: {offenders}"


def test_component_no_classes_makes_a_lean_page(workspace: Path, tmp_path: Path) -> None:
    out = tmp_path / "lean.html"
    result = CliRunner().invoke(main, ["component", str(workspace), "--no-classes", "-o", str(out)])
    assert result.exit_code == 0, result.output
    compact = out.read_text().replace(" ", "")
    assert '"classes":[]' in compact
    assert '"path":"packages/core"' in compact  # components still there


def test_component_diff_shows_rewiring(workspace: Path) -> None:
    # A new file wires svc to @w/util, which it never used before.
    extra = workspace / "apps/svc/src/extra.ts"
    extra.write_text('import { u } from "@w/util";\n')
    result = CliRunner().invoke(main, ["diff", str(workspace), "--type", "component"])
    assert result.exit_code == 0, result.output
    assert "«component»<br/><b>svc ✱</b>" in result.output
    assert 'c_apps_svc -. "✚" .-> c_packages_util' in result.output
    assert "linkStyle" in result.output and "#1a7f37" in result.output
    # The untouched dependency stays uncolored context.
    assert "c_apps_svc -.-> c_packages_core" in result.output


def test_component_diff_scoped_to_package_root_has_fewer_components(workspace: Path) -> None:
    """Scoping to a component root restricts the diagram to that component and its boundary neighbours.

    Workspace: core, util, svc (svc→core). Scoping to packages/core gives only
    core (in-scope) + svc (boundary, imports core) = 2 components, vs 3 unscoped.
    packages/util has no edge to core, so it is excluded.
    """
    # Touch a file in core so the diff has something to record.
    (workspace / "packages/core/src/extra.ts").write_text("export const v = 2;\n")

    unscoped = CliRunner().invoke(main, ["diff", str(workspace), "--type", "component"])
    assert unscoped.exit_code == 0, unscoped.output

    # Scope to packages/core: only core + svc (which imports core) should appear;
    # packages/util has no edge touching core.
    scoped = CliRunner().invoke(main, ["diff", str(workspace / "packages/core"), "--type", "component"])
    assert scoped.exit_code == 0, scoped.output

    import re

    def component_count(output: str) -> int:
        m = re.search(r"(\d+) components", output)
        assert m, f"no component count in: {output}"
        return int(m.group(1))

    unscoped_n = component_count(unscoped.output)
    scoped_n = component_count(scoped.output)
    assert scoped_n < unscoped_n, f"scoped ({scoped_n}) should have fewer components than unscoped ({unscoped_n})"
    # packages/core must appear; packages/util must NOT.
    assert "packages_core" in scoped.output, "core must appear in its own scope"
    assert "packages_util" not in scoped.output, "util has no edge to core and must be excluded"


FIXTURE_GLOB = "**/tests/fixtures/**"


def _add_fixture_component(workspace: Path) -> None:
    """A test fixture that is itself a package: a manifest plus one source file, committed."""
    fixture = workspace / "packages/core/tests/fixtures/repo"
    fixture.mkdir(parents=True)
    (fixture / "package.json").write_text('{"name": "fixture-repo"}')
    (fixture / "index.ts").write_text("export class Fixture {}\n")
    git(workspace, "add", ".")
    git(workspace, "commit", "-m", "fixture")


def _component_count(output: str) -> int:
    m = re.search(r"(\d+) components", output)
    assert m, f"no component count in: {output}"
    return int(m.group(1))


def test_component_diff_exclude_drops_a_component_on_both_revisions(workspace: Path) -> None:
    """-E removes the matching component from the diff without it reading as added or removed."""
    _add_fixture_component(workspace)
    (workspace / "packages/core/src/extra.ts").write_text("export const v = 2;\n")

    unfiltered = CliRunner().invoke(main, ["diff", str(workspace), "--type", "component", "--tests"])
    assert unfiltered.exit_code == 0, unfiltered.output
    assert "fixture-repo" in unfiltered.output
    assert _component_count(unfiltered.output) == 4

    filtered = CliRunner().invoke(main, ["diff", str(workspace), "--type", "component", "-E", FIXTURE_GLOB])
    assert filtered.exit_code == 0, filtered.output
    assert "fixture-repo" not in filtered.output
    assert _component_count(filtered.output) == 3
    # The fixture exists at both revisions; filtering it must not surface as a change.
    assert "✚" not in filtered.output and "✖" not in filtered.output, filtered.output
    assert "«component»<br/><b>@w/core ✱</b>" in filtered.output
    assert f"%% vizzle: selection: exclude {FIXTURE_GLOB}; tests excluded" in filtered.output


def test_component_diff_exclude_wins_over_boundary(workspace: Path) -> None:
    """An excluded component is dropped even when it would otherwise be kept as a «boundary» neighbour."""
    (workspace / "packages/core/src/extra.ts").write_text("export const v = 2;\n")
    scoped = CliRunner().invoke(main, ["diff", str(workspace / "packages/core"), "--type", "component"])
    assert scoped.exit_code == 0, scoped.output
    assert "«boundary»<br/><b>svc</b>" in scoped.output
    assert "c_apps_svc -.-> c_packages_core" in scoped.output

    result = CliRunner().invoke(
        main, ["diff", str(workspace / "packages/core"), "--type", "component", "-E", "apps/**"]
    )
    assert result.exit_code == 0, result.output
    assert "«boundary»" not in result.output
    assert "c_apps_svc" not in result.output, "the edge into the excluded component goes with it"
    assert _component_count(result.output) == 1


def test_component_diff_change_confined_to_excluded_paths_is_no_change(workspace: Path) -> None:
    """A change that touches only excluded files renders as no structural change (spec §6.2)."""
    _add_fixture_component(workspace)
    (workspace / "packages/core/tests/fixtures/repo/index.ts").write_text("export class Fixture { x = 1 }\n")

    unfiltered = CliRunner().invoke(main, ["diff", str(workspace), "--type", "component", "--tests"])
    assert unfiltered.exit_code == 0, unfiltered.output
    assert "diffModified" in unfiltered.output

    filtered = CliRunner().invoke(main, ["diff", str(workspace), "--type", "component", "-E", FIXTURE_GLOB])
    assert filtered.exit_code == 0, filtered.output
    assert not re.search(r"vizzle(Added|Removed|Modified)", filtered.output), filtered.output


def test_component_diff_html_legend_carries_the_selection(workspace: Path, tmp_path: Path) -> None:
    _add_fixture_component(workspace)
    (workspace / "packages/core/src/extra.ts").write_text("export const v = 2;\n")
    out = tmp_path / "diff.html"
    result = CliRunner().invoke(
        main, ["diff", str(workspace), "--type", "component", "-E", FIXTURE_GLOB, "-l", "typescript", "-o", str(out)]
    )
    assert result.exit_code == 0, result.output
    page = out.read_text()
    payload = json.loads(re.search(r'id="graph-data"[^>]*>(.*?)</script>', page, re.S).group(1))
    assert payload["stats"]["selection"] == [
        f"exclude {FIXTURE_GLOB}",
        "tests excluded",
        "lang typescript",
    ]
    assert "fixture-repo" not in page


def test_component_diff_tests_flag_suppresses_tests_excluded_trailer(workspace: Path) -> None:
    (workspace / "packages/core/src/extra.ts").write_text("export const v = 2;\n")

    # Control: the default run must show the phrase.
    default_run = CliRunner().invoke(main, ["diff", str(workspace), "--type", "component"])
    assert default_run.exit_code == 0, default_run.output
    assert "tests excluded" in default_run.output

    # --tests suppresses it: phrase absent, and no selection line without a caller -E.
    with_flag = CliRunner().invoke(main, ["diff", str(workspace), "--type", "component", "--tests"])
    assert with_flag.exit_code == 0, with_flag.output
    assert "tests excluded" not in with_flag.output
    assert "selection:" not in with_flag.output

    # With a caller glob, only that glob is disclosed.
    with_glob = CliRunner().invoke(main, ["diff", str(workspace), "--type", "component", "--tests", "-E", "apps/**"])
    assert with_glob.exit_code == 0, with_glob.output
    assert "%% vizzle: selection: exclude apps/**\n" in with_glob.output


def test_class_diff_selection_that_filters_everything_is_an_error(repo: Path) -> None:
    result = CliRunner().invoke(main, ["diff", str(repo), "-E", "app.py"])
    assert result.exit_code == 1, result.output
    assert "Error: no changed files match the include/exclude/lang selection" in result.output, result.output


def test_core_errors_are_reported_not_raised(workspace: Path) -> None:
    """An invalid glob is the user's input; it comes back as `Error:`, never a traceback."""
    result = CliRunner().invoke(main, ["component", str(workspace), "-E", "["])
    assert result.exit_code == 1, result.output
    assert result.output.startswith("Error: invalid glob `[`"), result.output


def test_component_diff_refuses_non_root_path(workspace: Path) -> None:
    """Passing a path inside a component root (not the root itself) is an error."""
    # packages/core/src is inside the packages/core component root.
    src_dir = workspace / "packages/core/src"
    src_dir.mkdir(parents=True, exist_ok=True)

    result = CliRunner().invoke(main, ["diff", str(src_dir), "--type", "component"])
    assert result.exit_code != 0, "should refuse a sub-root path"
    assert "no component is rooted at" in result.output, result.output
    # The error must name the enclosing component root.
    assert "packages/core" in result.output, result.output


DOC = """# A managed diagram

Prose above the fence.

<!-- gen:c4-code {
  "classes": [
    {"id": "Shape", "kind": "interface", "file": "src/shape.ts", "symbol": "Shape"},
    {"id": "redis", "kind": "external", "stereotype": "peer service", "note": "flat keyspace"}
  ],
  "relations": [["Shape", "redis", null, "caches in"]]
} -->

```mermaid
classDiagram
  stale content
```

Prose below the fence.
"""


def _managed_repo(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "shape.ts").write_text("export interface Shape { area(): number; }\n")
    doc = tmp_path / "diagram.md"
    doc.write_text(DOC)
    return doc


def test_doc_regenerates_only_the_fence(tmp_path):
    doc = _managed_repo(tmp_path)
    result = CliRunner().invoke(main, ["doc", str(doc), "--root", str(tmp_path)])
    assert result.exit_code == 0, result.output
    text = doc.read_text()

    assert "Prose above the fence." in text and "Prose below the fence." in text
    assert "stale content" not in text
    assert "<<interface>>" in text and "+area() number" in text
    # A fully curated entry contributes its note and needs no source.
    assert "<<peer service>>" in text and "flat keyspace" in text
    assert "Shape --> redis : caches in" in text


def test_doc_check_detects_drift_and_writes_nothing(tmp_path):
    doc = _managed_repo(tmp_path)
    before = doc.read_text()

    stale = CliRunner().invoke(main, ["doc", str(doc), "--root", str(tmp_path), "--check"])
    assert stale.exit_code != 0, "a stale fence must fail --check"
    assert doc.read_text() == before, "--check must not write"

    CliRunner().invoke(main, ["doc", str(doc), "--root", str(tmp_path)])
    current = CliRunner().invoke(main, ["doc", str(doc), "--root", str(tmp_path), "--check"])
    assert current.exit_code == 0, current.output


def test_doc_reports_an_entry_that_no_longer_resolves(tmp_path):
    doc = _managed_repo(tmp_path)
    (tmp_path / "src" / "shape.ts").write_text("export interface Renamed { area(): number; }\n")
    result = CliRunner().invoke(main, ["doc", str(doc), "--root", str(tmp_path)])
    assert result.exit_code != 0
    assert "Shape" in result.output and "not in the parsed graph" in result.output


MODULE_DOC = """<!-- gen:c4-code {
  "classes": [
    {"id": "Cmd", "kind": "module", "file": "app.py",
     "functions": ["run"], "consts": ["WELL_KNOWN"], "stereotype": "Typer app"}
  ]
} -->

```mermaid
classDiagram
```
"""


def test_doc_lists_consts_before_functions_and_omits_param_types(tmp_path):
    (tmp_path / "app.py").write_text(
        "WELL_KNOWN: dict[str, str] = {}\n"
        "_PRIVATE = 1\n"
        "def run(ctx: Context, slug: str | None, verbose: bool) -> None: ...\n"
    )
    doc = tmp_path / "d.md"
    doc.write_text(MODULE_DOC)

    result = CliRunner().invoke(main, ["doc", str(doc), "--root", str(tmp_path)])
    assert result.exit_code == 0, result.output
    body = doc.read_text()

    # An entry naming both must get both — consts first, as the managed docs read.
    assert body.index("WELL_KNOWN") < body.index("+run("), body
    # A curated diagram is read by people: parameter names, not their types.
    assert "+run(ctx, slug, verbose) None" in body, body
    assert "ctx: Context" not in body
    assert "_PRIVATE" not in body, "a private module-level name is not module surface"


def test_doc_consts_reaches_a_lowercase_name_the_manifest_lists(tmp_path):
    # A manifest moved over from code-comprehension's toolkit may name a lowercase
    # module-level value; listing it is the author choosing it.
    (tmp_path / "app.py").write_text("registry: dict[str, int] = {}\nother = 1\ndef run() -> None: ...\n")
    doc = tmp_path / "d.md"
    doc.write_text(MODULE_DOC.replace('"consts": ["WELL_KNOWN"]', '"consts": ["registry"]'))

    result = CliRunner().invoke(main, ["doc", str(doc), "--root", str(tmp_path)])
    assert result.exit_code == 0, result.output
    body = doc.read_text()
    assert "registry" in body, body
    assert "other" not in body, "only what the manifest lists"

    # The class diagram itself never draws a lowercase assignment.
    result = CliRunner().invoke(main, ["class", str(tmp_path), "--modules"])
    assert result.exit_code == 0, result.output
    assert "registry" not in result.output, result.output


def test_render_selects_diagram_sources_not_the_readme(tmp_path):
    from vizzle_cli import render as render_mod

    (tmp_path / "README.md").write_text("# index\n")
    (tmp_path / "b.md").write_text("```mermaid\nclassDiagram\n```\n")
    (tmp_path / "a.mmd").write_text("classDiagram\n")
    (tmp_path / "notes.txt").write_text("ignore me\n")

    names = [p.name for p in render_mod.sources(tmp_path)]
    assert names == ["a.mmd", "b.md"], "sorted, README and non-diagrams excluded"
    assert render_mod.sources(tmp_path / "b.md") == [tmp_path / "b.md"]


def test_render_reports_an_empty_directory(tmp_path):
    from vizzle_cli import render as render_mod

    (tmp_path / "README.md").write_text("# only an index\n")
    with pytest.raises(render_mod.RenderError, match="no diagram sources"):
        render_mod.sources(tmp_path)


def test_render_raises_the_mermaid_text_cap(tmp_path):
    from vizzle_cli import render as render_mod

    # A whole-repo diagram is past mermaid's default 50,000-character limit, and
    # mermaid draws a small error graphic rather than failing.
    assert render_mod.CONFIG["maxTextSize"] > 50_000


def test_palette_tints_are_the_diff_strokes_the_class_diagrams_use():
    out = CliRunner().invoke(main, ["palette", "-f", "json"])
    assert out.exit_code == 0, out.output
    palette = json.loads(out.output)
    tints = {t["name"]: t["rect"] for t in palette["sequence"]}
    assert set(tints) == {"before", "after", "now"}
    classdefs = "\n".join(palette["classDefs"])
    # before reads as removed and after as added, in the same colour the class diagram uses.
    for name, klass in (("before", "diffRemoved"), ("after", "diffAdded")):
        stroke = re.search(rf"classDef {klass} .*?stroke:#(\w{{6}})", classdefs).group(1)
        rgb = ", ".join(str(int(stroke[i : i + 2], 16)) for i in (0, 2, 4))
        assert tints[name] == f"rect rgba({rgb}, 0.15)", tints[name]
    # The class-diagram style properties are the classDef ones, without the classDef.
    for klass, style in palette["classStyles"].items():
        assert f"classDef {klass} {style}" in classdefs, klass
    assert set(palette["classStyles"]) == {"diffAdded", "diffRemoved", "diffModified"}
    # Translucent, never opaque: an opaque pale fill made dark-mode text unreadable.
    assert all(rect.startswith("rect rgba(") for rect in tints.values())


def _fake_mmdc(monkeypatch, fences: int = 1) -> list[list[str]]:
    """Stand in for mermaid-cli: record each command and write what mmdc would."""
    from vizzle_cli import render as render_mod

    calls: list[list[str]] = []

    def run(command, **_):
        calls.append(command)
        target = Path(command[command.index("-o") + 1])
        if fences == 1:
            target.write_bytes(b"png")
        else:
            for n in range(1, fences + 1):
                target.with_name(f"{target.stem}-{n}{target.suffix}").write_bytes(b"png")
        return subprocess.CompletedProcess(command, 0, b"", b"")

    monkeypatch.setattr(render_mod.subprocess, "run", run)
    monkeypatch.setattr(render_mod.shutil, "which", lambda name: "/usr/bin/npx" if name == "npx" else None)
    return calls


def test_render_both_themes_writes_a_dark_twin_with_the_dark_theme(tmp_path, monkeypatch):
    calls = _fake_mmdc(monkeypatch)
    (tmp_path / "flow.mmd").write_text("sequenceDiagram\n  A->>B: hi\n")
    out = CliRunner().invoke(main, ["render", str(tmp_path / "flow.mmd"), str(tmp_path / "out"), "--theme", "both"])
    assert out.exit_code == 0, out.output
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == ["flow.dark.png", "flow.png"]
    light, dark = calls
    assert light[light.index("--theme") + 1] == "default"
    assert light[light.index("--backgroundColor") + 1] == "white"
    assert dark[dark.index("--theme") + 1] == "dark"
    assert dark[dark.index("--backgroundColor") + 1] == "#0d1117", "GitHub's dark canvas"


def test_render_numbers_dark_fences_beside_their_light_twins(tmp_path, monkeypatch):
    _fake_mmdc(monkeypatch, fences=2)
    (tmp_path / "doc.md").write_text("two fences\n")
    out = CliRunner().invoke(main, ["render", str(tmp_path / "doc.md"), str(tmp_path / "out"), "--theme", "both"])
    assert out.exit_code == 0, out.output
    names = sorted(p.name for p in (tmp_path / "out").iterdir())
    assert names == ["doc-1.dark.png", "doc-1.png", "doc-2.dark.png", "doc-2.png"]


def test_render_fetches_the_pinned_mermaid_cli(tmp_path, monkeypatch):
    from vizzle_cli import render as render_mod

    calls = _fake_mmdc(monkeypatch)
    (tmp_path / "a.mmd").write_text("classDiagram\n")
    render_mod.render(tmp_path / "a.mmd", tmp_path / "out")
    # An unpinned fetch follows every major; 12.0.0 dropped a flag a consumer relied on.
    package = calls[0][calls[0].index("-p") + 1]
    assert package == render_mod.MERMAID_CLI
    assert re.fullmatch(r"@mermaid-js/mermaid-cli@\d+\.\d+\.\d+", package)


def test_render_points_puppeteer_at_the_newest_cached_browser(tmp_path, monkeypatch):
    from vizzle_cli import render as render_mod

    def install(kind: str, release: str, name: str) -> Path:
        exe = tmp_path / kind / release / f"{kind}-linux64" / name
        exe.parent.mkdir(parents=True)
        exe.write_text("")
        exe.chmod(0o755)
        return exe

    install("chrome", "linux-153.0.8010.36", "chrome")
    install("chrome-headless-shell", "linux-152.0.7977.75", "chrome-headless-shell")
    newest = install("chrome-headless-shell", "linux-153.0.8010.36", "chrome-headless-shell")
    (tmp_path / "chrome-headless-shell" / "linux-154.0.1.1").mkdir()  # an interrupted install: no binary
    monkeypatch.delenv("PUPPETEER_EXECUTABLE_PATH", raising=False)
    monkeypatch.setenv("PUPPETEER_CACHE_DIR", str(tmp_path))

    env = render_mod._browser_env()
    # Skipping the download alone left puppeteer hunting its own pinned build, which a
    # cache of any other build does not have: "Could not find chrome-headless-shell".
    assert env["PUPPETEER_EXECUTABLE_PATH"] == str(newest)
    assert env["PUPPETEER_SKIP_DOWNLOAD"] == "true"


# Scoped managed documents: a manifest that names a path instead of symbols.
# The point of the mode is that it catches an *addition*, which a curated
# symbol list cannot (docs/curated-diagrams.md §5.1).


def _scoped_repo(tmp_path: Path, group: str = "module", extra: str = "") -> Path:
    src = tmp_path / "src" / "pkg"
    src.mkdir(parents=True)
    (src / "alpha.py").write_text("class Alpha:\n    def run(self) -> int: ...\n")
    (src / "beta.py").write_text("class Beta:\n    pass\n")
    if extra:
        (src / "extra.py").write_text(extra)
    docs = tmp_path / "docs"
    docs.mkdir()
    doc = docs / "scoped.md"
    doc.write_text(
        "# Scoped\n\nProse above.\n\n"
        '<!-- gen:c4-code {"scope":{"path":"src/pkg","lang":"python",'
        f'"group":"{group}"}}}} -->\n\n'
        "```mermaid\nstale\n```\n\nProse below.\n"
    )
    return doc


def test_doc_scope_generates_from_a_path(tmp_path):
    doc = _scoped_repo(tmp_path)
    result = CliRunner().invoke(main, ["doc", str(doc), "--root", str(tmp_path)])
    assert result.exit_code == 0, result.output

    text = doc.read_text()
    assert "Prose above." in text and "Prose below." in text
    assert "stale" not in text
    assert "Alpha" in text and "Beta" in text
    assert "+run() int" in text, "scoped mode renders members like the class command"


def test_doc_scope_catches_an_added_class(tmp_path):
    """The reason this mode exists: a curated symbol list cannot do this."""
    doc = _scoped_repo(tmp_path)
    CliRunner().invoke(main, ["doc", str(doc), "--root", str(tmp_path)])
    assert CliRunner().invoke(main, ["doc", str(doc), "--root", str(tmp_path), "--check"]).exit_code == 0

    (tmp_path / "src" / "pkg" / "gamma.py").write_text("class Gamma:\n    pass\n")

    stale = CliRunner().invoke(main, ["doc", str(doc), "--root", str(tmp_path), "--check"])
    assert stale.exit_code != 0, "a new class in scope must fail --check"
    assert "out of date" in stale.output

    CliRunner().invoke(main, ["doc", str(doc), "--root", str(tmp_path)])
    assert "Gamma" in doc.read_text()


def test_doc_scope_groups_by_component(tmp_path):
    doc = _scoped_repo(tmp_path, group="component")
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "demo"\n')
    result = CliRunner().invoke(main, ["doc", str(doc), "--root", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert "namespace" in doc.read_text()


# A curated entry that names a Rust type. Rust keys a declaration by
# `crate::module::Type` (docs/languages/rust.md §5), which the file path alone
# cannot produce, so resolution reuses the parser's rule rather than the dotted
# module path Python and TypeScript use (docs/curated-diagrams.md §3).


def _rust_curated_doc(tmp_path: Path) -> Path:
    (tmp_path / "Cargo.toml").write_text('[package]\nname = "demo"\n')
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.rs").write_text("pub struct Config { pub a_only: bool }\n")
    (src / "b.rs").write_text("pub struct Config { pub b_only: bool }\n")
    docs = tmp_path / "docs"
    docs.mkdir()
    doc = docs / "rust.md"
    doc.write_text(
        "# Rust curated\n\n"
        '<!-- gen:c4-code {"classes": ['
        '{"id": "Config", "kind": "class", "file": "src/a.rs", "symbol": "Config"}]} -->\n\n'
        "```mermaid\nclassDiagram\n  stale\n```\n"
    )
    return doc


def test_doc_resolves_a_curated_rust_type_by_file(tmp_path):
    """Two modules each define `Config`; the entry names one, so its box wins."""
    doc = _rust_curated_doc(tmp_path)
    result = CliRunner().invoke(main, ["doc", str(doc), "--root", str(tmp_path)])
    assert result.exit_code == 0, result.output
    text = doc.read_text()
    assert "a_only" in text, text
    assert "b_only" not in text, "the other module's Config must not be drawn"


def test_doc_reports_a_rust_symbol_that_is_not_in_the_file(tmp_path):
    doc = _rust_curated_doc(tmp_path)
    doc.write_text(doc.read_text().replace('"symbol": "Config"', '"symbol": "Missing"'))
    result = CliRunner().invoke(main, ["doc", str(doc), "--root", str(tmp_path)])
    assert result.exit_code != 0
    assert "demo::a::Missing" in result.output, result.output
    assert "not in the parsed graph" in result.output


def test_doc_scope_may_be_a_single_file(tmp_path):
    """A file scope diagrams that file's classes, not nothing."""
    src = tmp_path / "src" / "pkg"
    src.mkdir(parents=True)
    (src / "alpha.py").write_text("class Alpha:\n    def run(self) -> int: ...\n")
    (src / "beta.py").write_text("class Beta:\n    pass\n")
    docs = tmp_path / "docs"
    docs.mkdir()
    doc = docs / "file.md"
    doc.write_text(
        "# File scope\n\n"
        '<!-- gen:c4-code {"scope":{"path":"src/pkg/alpha.py","lang":"python"}} -->\n\n'
        "```mermaid\nstale\n```\n"
    )
    result = CliRunner().invoke(main, ["doc", str(doc), "--root", str(tmp_path)])
    assert result.exit_code == 0, result.output
    text = doc.read_text()
    assert "Alpha" in text and "+run() int" in text, text
    assert "Beta" not in text, "a file scope must not reach its neighbour"


def test_doc_empty_scope_is_an_error_before_it_can_be_current(tmp_path):
    """A green check on an empty diagram is the failure the mode exists to prevent."""
    docs = tmp_path / "docs"
    docs.mkdir()
    # Markdown only: the scope matches no supported source file.
    (docs / "notes.md").write_text("# notes\n")
    doc = docs / "empty.md"
    doc.write_text(
        '# Empty\n\n<!-- gen:c4-code {"scope":{"path":"docs"}} -->\n\n```mermaid\nclassDiagram\n  stale\n```\n'
    )
    before = doc.read_text()

    result = CliRunner().invoke(main, ["doc", str(doc), "--root", str(tmp_path)])
    assert result.exit_code != 0, result.output
    assert str(doc) in result.output and "docs" in result.output
    assert doc.read_text() == before, "an empty diagram must not be written"

    check = CliRunner().invoke(main, ["doc", str(doc), "--root", str(tmp_path), "--check"])
    assert check.exit_code != 0, check.output


def test_doc_rejects_a_manifest_carrying_both_scope_and_classes(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    doc = docs / "both.md"
    doc.write_text('# X\n<!-- gen:c4-code {"scope":{"path":"src"},"classes":[]} -->\n\n```mermaid\nx\n```\n')
    result = CliRunner().invoke(main, ["doc", str(doc), "--root", str(tmp_path)])
    assert result.exit_code != 0
    assert "both `scope` and `classes`" in result.output


def test_doc_rejects_an_unknown_scope_key(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    doc = docs / "typo.md"
    doc.write_text('# X\n<!-- gen:c4-code {"scope":{"path":"src","grouping":"module"}} -->\n\n```mermaid\nx\n```\n')
    result = CliRunner().invoke(main, ["doc", str(doc), "--root", str(tmp_path)])
    assert result.exit_code != 0
    assert "unknown `scope` key(s): grouping" in result.output


def test_doc_fails_a_diagram_past_the_mermaid_limit(tmp_path, monkeypatch):
    """Past the ceiling mermaid draws an error graphic, so nobody reports it."""
    from vizzle_cli import managed

    monkeypatch.setattr(managed, "MERMAID_LIMIT", 200)
    monkeypatch.setattr(managed, "MERMAID_WARN", 100)
    doc = _scoped_repo(tmp_path)

    result = CliRunner().invoke(main, ["doc", str(doc), "--root", str(tmp_path), "--check"])
    assert result.exit_code != 0
    assert "too large" in result.output
    assert "error graphic" in result.output


def test_doc_warns_inside_the_mermaid_margin_but_passes(tmp_path, monkeypatch):
    from vizzle_cli import managed

    doc = _scoped_repo(tmp_path)
    CliRunner().invoke(main, ["doc", str(doc), "--root", str(tmp_path)])
    size = len(doc.read_text())
    # A band this document lands inside, without exceeding the limit.
    monkeypatch.setattr(managed, "MERMAID_LIMIT", size + 200)
    monkeypatch.setattr(managed, "MERMAID_WARN", 1)

    result = CliRunner().invoke(main, ["doc", str(doc), "--root", str(tmp_path), "--check"])
    assert result.exit_code == 0, result.output
    assert "short of mermaid's" in result.output


def test_doc_read_ignores_a_prose_only_marker_mention(tmp_path):
    """Documenting the format must not make the document itself 'managed'."""
    from vizzle_cli import managed

    doc = tmp_path / "prose.md"
    doc.write_text("# Format\n\nvizzle reads the `gen:c4-code` manifest as written.\n\n```text\ngen:c4-code\n```\n")
    assert managed.read(doc) is None


def test_doc_read_still_raises_on_a_malformed_manifest_comment(tmp_path):
    """The loud failure for a real manifest typo stays loud (the trap)."""
    from vizzle_cli import managed

    doc = tmp_path / "broken.md"
    doc.write_text("# X\n<!-- gen:c4-code {not json -->\n")
    with pytest.raises(managed.ManagedDocError):
        managed.read(doc)


def test_doc_check_ignores_a_prose_only_marker_in_a_directory(tmp_path):
    """`--dir` over a directory that documents the format checks nothing and says so."""
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "format.md").write_text("# Format\n\nvizzle reads the `gen:c4-code` manifest as written.\n")

    result = CliRunner().invoke(main, ["doc", "--dir", str(docs), "--check"])
    assert result.exit_code == 0, result.output
    assert "0 managed document(s) checked" in result.output


def test_class_group_by_component_needs_no_flag_change_for_module(tmp_path):
    """--group stays a working alias so existing invocations keep their output."""
    _scoped_repo(tmp_path)
    by_alias = CliRunner().invoke(main, ["class", str(tmp_path / "src"), "--group"])
    by_name = CliRunner().invoke(main, ["class", str(tmp_path / "src"), "--group-by", "module"])
    assert by_alias.exit_code == 0 and by_name.exit_code == 0
    assert by_alias.output == by_name.output


def test_diff_rejects_component_grouping(repo: Path) -> None:
    """A diff has no tree to detect components in; say so rather than degrade."""
    result = CliRunner().invoke(main, ["diff", str(repo), "--group-by", "component"])
    assert result.exit_code != 0
    assert "not available for a diff" in result.output


def test_the_same_exclude_glob_works_on_component_and_diff(workspace: Path) -> None:
    """The acceptance criterion: a user learns -E once.

    `component <path>` is a walk rooted at <path>, so its paths are relative to
    it. A component diff cannot be rooted there — an edge's existence depends on
    files the change never touched — so it collects the whole repository and its
    paths are repo-relative. Sharing one matcher is necessary but not sufficient
    to make one glob mean one thing; the scope-relative spelling has to match
    too, or -E filters on `component` and silently does nothing on `diff`.
    """
    _add_fixture_component(workspace)
    scope = workspace / "packages/core"
    glob = "tests/fixtures/**"

    component = CliRunner().invoke(main, ["component", str(scope), "-E", glob])
    assert component.exit_code == 0, component.output
    assert "fixture-repo" not in component.output

    diff = CliRunner().invoke(main, ["diff", str(scope), "--type", "component", "--base", "HEAD~1", "-E", glob])
    assert diff.exit_code == 0, diff.output
    assert "fixture-repo" not in diff.output, (
        "the glob filtered on `component` and not on `diff`, so -E means two "
        "different things depending on which command you reach for"
    )


def test_a_repo_relative_exclude_glob_also_works_on_a_scoped_diff(workspace: Path) -> None:
    """Adding the scope-relative spelling must not remove the original one."""
    _add_fixture_component(workspace)
    diff = CliRunner().invoke(
        main,
        [
            "diff",
            str(workspace / "packages/core"),
            "--type",
            "component",
            "--base",
            "HEAD~1",
            "-E",
            "packages/core/tests/fixtures/**",
        ],
    )
    assert diff.exit_code == 0, diff.output
    assert "fixture-repo" not in diff.output


def _stats(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_component_diff_stats_carry_the_verdict(workspace: Path, tmp_path: Path) -> None:
    """A consumer reads the verdict from --stats, never from the drawing."""
    (workspace / "apps/svc/src/extra.ts").write_text('import { u } from "@w/util";\n')
    out = tmp_path / "out"
    out.mkdir()
    result = CliRunner().invoke(
        main,
        ["diff", str(workspace), "--type", "component", "-o", str(out / "d.mmd"), "--stats", str(out / "s.json")],
    )
    assert result.exit_code == 0, result.output

    stats = _stats(out / "s.json")
    assert stats["type"] == "component"
    assert stats["format"] == "mermaid"
    assert stats["changed"] is True
    # svc gained a file (modified) and a dependency on util appeared (added edge).
    assert stats["changes"] == {"added": 1, "removed": 0, "modified": 1}
    assert stats["chars"] == len((out / "d.mmd").read_text(encoding="utf-8"))
    assert stats["mermaidLimit"] == 50_000
    assert stats["oversized"] is False


def test_component_diff_stats_report_no_change(workspace: Path, tmp_path: Path) -> None:
    """A change confined to excluded paths is no change, and the stats say so."""
    _add_fixture_component(workspace)
    (workspace / "packages/core/tests/fixtures/repo/index.ts").write_text("export class Fixture { x = 1 }\n")
    stats_path = tmp_path / "s.json"
    result = CliRunner().invoke(
        main,
        ["diff", str(workspace), "--type", "component", "-E", FIXTURE_GLOB, "--stats", str(stats_path)],
    )
    assert result.exit_code == 0, result.output

    stats = _stats(stats_path)
    assert stats["changed"] is False
    assert stats["changes"] == {"added": 0, "removed": 0, "modified": 0}


def test_class_diff_stats_for_html(repo: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    result = CliRunner().invoke(main, ["diff", str(repo), "-o", str(out / "d.html"), "--stats", str(out / "s.json")])
    assert result.exit_code == 0, result.output

    stats = _stats(out / "s.json")
    assert stats["type"] == "class"
    assert stats["format"] == "html"
    assert stats["changed"] is True
    # Fresh is new, Old is gone, Base is untouched.
    assert stats["changes"] == {"added": 1, "removed": 1, "modified": 0}
    assert stats["chars"] == len((out / "d.html").read_text(encoding="utf-8"))
    assert "mermaidLimit" not in stats and "oversized" not in stats


@pytest.fixture()
def monolith(tmp_path: Path) -> Path:
    """One pyproject, src layout, a package with two subpackages and a root module."""

    def write(rel: str, contents: str) -> None:
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents)

    git(tmp_path, "init")
    write("svc/pyproject.toml", '[project]\nname = "svc"\n')
    write("svc/src/svc/__init__.py", "")
    write("svc/src/svc/main.py", "from svc.api.routes import Router\nclass App: ...\n")
    write("svc/src/svc/api/__init__.py", "")
    write("svc/src/svc/api/routes.py", "from svc.store.db import Db\nclass Router: ...\n")
    write("svc/src/svc/store/__init__.py", "")
    write("svc/src/svc/store/db.py", "class Db: ...\n")
    write("svc/src/svc/audit/__init__.py", "")
    write("svc/src/svc/audit/log.py", "class Log: ...\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-m", "base")
    return tmp_path


def test_component_split_turns_one_manifest_into_subpackages(monolith: Path) -> None:
    whole = CliRunner().invoke(main, ["component", str(monolith)])
    assert whole.exit_code == 0, whole.output
    assert _component_count(whole.output) == 1

    split = CliRunner().invoke(main, ["component", str(monolith), "--split", "svc/src/svc"])
    assert split.exit_code == 0, split.output
    assert _component_count(split.output) == 4, split.output
    # Absolute self-imports resolve to the subpackage that owns them.
    assert "c_svc_src_svc_api -.-> c_svc_src_svc_store" in split.output
    assert "; split svc/src/svc" in split.output


def test_component_split_accepts_a_path_relative_to_the_walk_root(monolith: Path) -> None:
    result = CliRunner().invoke(main, ["component", str(monolith / "svc"), "--split", "src/svc"])
    assert result.exit_code == 0, result.output
    assert _component_count(result.output) == 4, result.output


def test_class_split_nests_classes_under_each_subsystem(monolith: Path) -> None:
    """One manifest, so without a split every class shares one namespace."""
    whole = CliRunner().invoke(main, ["class", str(monolith / "svc"), "--group-by", "component"])
    assert whole.exit_code == 0, whole.output
    assert whole.output.count("namespace ") == 1, whole.output

    split = CliRunner().invoke(main, ["class", str(monolith / "svc"), "--group-by", "component", "--split", "src/svc"])
    assert split.exit_code == 0, split.output
    for subsystem in ("api", "store", "audit"):
        assert f"namespace {subsystem} {{" in split.output, split.output


@pytest.mark.parametrize(
    "extra",
    [
        [],
        ["--group-by", "module"],
        ["--group-by", "component", "-f", "json"],
        ["--group-by", "component", "-f", "html"],
    ],
)
def test_class_split_is_refused_where_it_would_change_nothing(monolith: Path, extra: list[str]) -> None:
    result = CliRunner().invoke(main, ["class", str(monolith / "svc"), "--split", "src/svc", *extra])
    assert result.exit_code != 0
    assert "--group-by component" in result.output


@pytest.mark.parametrize("command", ["class", "component"])
def test_include_globs_that_keep_nothing_are_an_error_with_the_scoped_spelling(monolith: Path, command: str) -> None:
    """A glob spelled from the repository root used to draw an empty diagram."""
    result = CliRunner().invoke(main, [command, str(monolith / "svc"), "-I", "svc/src/svc/api/**"])
    assert result.exit_code != 0
    assert "relative to" in result.output
    assert "did you mean src/svc/api/**?" in result.output


def test_include_globs_that_match_only_tests_name_the_test_exclusion(monolith: Path) -> None:
    (monolith / "svc" / "tests").mkdir()
    (monolith / "svc" / "tests" / "test_app.py").write_text("class Case: ...\n")
    result = CliRunner().invoke(main, ["class", str(monolith / "svc"), "-I", "tests/**"])
    assert result.exit_code != 0
    assert "the default test exclusion" in result.output


def test_include_globs_emptied_by_the_callers_excludes_name_the_excludes(monolith: Path) -> None:
    """Not the test exclusion: the reader's own -E removed what -I matched."""
    result = CliRunner().invoke(main, ["class", str(monolith / "svc"), "-I", "src/svc/api/**", "-E", "src/svc/api/**"])
    assert result.exit_code != 0
    assert "the exclude globs" in result.output
    assert "test exclusion" not in result.output


@pytest.mark.parametrize("command", ["class", "component"])
def test_include_globs_emptied_by_the_language_restriction_name_it(monolith: Path, command: str) -> None:
    (monolith / "svc" / "web").mkdir()
    (monolith / "svc" / "web" / "app.ts").write_text("export class Page {}\n")
    result = CliRunner().invoke(main, [command, str(monolith / "svc"), "-l", "python", "-I", "web/**"])
    assert result.exit_code != 0
    assert "the language restriction (python)" in result.output
    assert "relative to" not in result.output


def test_an_absolute_include_glob_gets_the_relative_spelling(monolith: Path) -> None:
    root = (monolith / "svc").resolve()
    result = CliRunner().invoke(main, ["class", str(root), "-I", f"{root}/src/svc/api/**"])
    assert result.exit_code != 0
    assert "did you mean src/svc/api/**?" in result.output


def test_a_suggestion_that_would_select_nothing_is_not_offered(monolith: Path) -> None:
    result = CliRunner().invoke(main, ["class", str(monolith / "svc"), "-I", "svc/src/svc/nowhere/**"])
    assert result.exit_code != 0
    assert "relative to" in result.output
    assert "did you mean" not in result.output


@pytest.mark.parametrize("flags", [["-E", "**"], ["-l", "typescript"]])
def test_a_selection_emptied_without_include_globs_stays_an_empty_diagram(monolith: Path, flags: list[str]) -> None:
    """-E and -l did what they said; only -I can be spelled against the wrong base."""
    result = CliRunner().invoke(main, ["component", str(monolith / "svc"), *flags])
    assert result.exit_code == 0, result.output


def test_doc_check_reports_every_document_whose_include_keeps_nothing(tmp_path: Path) -> None:
    """One bad scope must not hide the next from a --check run."""
    src = tmp_path / "src" / "pkg"
    src.mkdir(parents=True)
    (src / "alpha.py").write_text("class Alpha: ...\n")
    docs = tmp_path / "docs"
    docs.mkdir()
    bad = []
    for name in ("one", "two"):
        doc = docs / f"{name}.md"
        doc.write_text(
            f"# {name}\n\n"
            '<!-- gen:c4-code {"scope":{"path":"src/pkg","include":["src/pkg/alpha.py"]}} -->\n\n'
            "```mermaid\nstale\n```\n"
        )
        bad.append(doc)

    result = CliRunner().invoke(main, ["doc", *map(str, bad), "--root", str(tmp_path), "--check"])
    assert result.exit_code != 0
    for doc in bad:
        assert f"empty: {doc}: " in result.output, result.output
    assert "did you mean alpha.py?" in result.output


def test_include_globs_on_a_tree_with_no_sources_stay_an_empty_diagram(tmp_path: Path) -> None:
    result = CliRunner().invoke(main, ["component", str(tmp_path), "-I", "src/**"])
    assert result.exit_code == 0, result.output


def test_component_split_rejects_a_missing_directory(monolith: Path) -> None:
    result = CliRunner().invoke(main, ["component", str(monolith), "--split", "svc/src/nowhere"])
    assert result.exit_code != 0
    assert "no such directory" in result.output


def test_component_diff_split_and_focus_draw_only_the_change_and_its_changed_edges(
    monolith: Path, tmp_path: Path
) -> None:
    (monolith / "svc/src/svc/store/db.py").write_text("class Db:\n    def ping(self): ...\n")
    stats_path = tmp_path / "s.json"
    result = CliRunner().invoke(
        main,
        ["diff", str(monolith), "--type", "component", "--split", "svc/src/svc", "--focus", "--stats", str(stats_path)],
    )
    assert result.exit_code == 0, result.output
    # store changed; api imports it over an unchanged edge, so it is context
    # the change did not touch and is not drawn, like the root module and audit.
    assert "<b>store ✱</b>" in result.output
    assert "<b>api</b>" not in result.output
    assert "<b>audit" not in result.output
    assert "%% vizzle: 3 component(s) not drawn" in result.output
    stats = _stats(stats_path)
    assert stats["changed"] is True
    assert stats["changes"] == {"added": 0, "removed": 0, "modified": 1}
    assert stats["omitted"] == 3


def test_diff_split_and_focus_need_the_component_type(monolith: Path) -> None:
    result = CliRunner().invoke(main, ["diff", str(monolith), "--focus"])
    assert result.exit_code != 0
    assert "--type component only" in result.output


def test_component_diff_measures_from_the_fork_point_not_the_base_tip(monolith: Path, tmp_path: Path) -> None:
    """A base branch that moved on must not have its own changes drawn as the branch's."""
    git(monolith, "branch", "-M", "main")
    git(monolith, "checkout", "-q", "-b", "feature")
    (monolith / "svc/src/svc/store/db.py").write_text("class Db:\n    def ping(self): ...\n")
    git(monolith, "commit", "-qam", "feature: store")
    git(monolith, "checkout", "-q", "main")
    (monolith / "svc/src/svc/audit/log.py").write_text("class Log:\n    def flush(self): ...\n")
    git(monolith, "commit", "-qam", "main moves on: audit")
    git(monolith, "checkout", "-q", "feature")

    stats_path = tmp_path / "s.json"
    result = CliRunner().invoke(
        main,
        [
            "diff",
            str(monolith),
            "--base",
            "main",
            "--head",
            "feature",
            "--type",
            "component",
            "--split",
            "svc/src/svc",
            "--stats",
            str(stats_path),
        ],
    )
    assert result.exit_code == 0, result.output
    assert "<b>store ✱</b>" in result.output
    assert "<b>audit</b>" in result.output, "main's own change must read as unchanged context"
    assert _stats(stats_path)["changes"] == {"added": 0, "removed": 0, "modified": 1}
    assert "changes vs main" in result.output, "the title keeps the reader's spelling"


def test_component_diff_zoom_draws_changed_classes_with_changed_members_only(monolith: Path, tmp_path: Path) -> None:
    (monolith / "svc/src/svc/store/db.py").write_text("class Db:\n    def ping(self): ...\n\nclass Untouched: ...\n")
    (monolith / "svc/src/svc/api/routes.py").write_text(
        "from svc.store.db import Db\nclass Router:\n    def a(self): ...\n    def b(self): ...\n    def c(self): ...\n"
    )
    git(monolith, "commit", "-qam", "seed unchanged members")
    (monolith / "svc/src/svc/api/routes.py").write_text(
        "from svc.store.db import Db\nclass Router:\n    def a(self): ...\n"
        "    def b(self): ...\n    def c(self): ...\n    def d(self): ...\n"
    )
    out = tmp_path / "out"
    out.mkdir()
    result = CliRunner().invoke(
        main,
        [
            "diff",
            str(monolith),
            "--type",
            "component",
            "--split",
            "svc/src/svc",
            "--focus",
            "-o",
            str(out / "d.mmd"),
            "--zoom",
            str(out / "z.mmd"),
            "--stats",
            str(out / "s.json"),
        ],
    )
    assert result.exit_code == 0, result.output

    zoom = (out / "z.mmd").read_text(encoding="utf-8")
    assert zoom.startswith("classDiagram") or "\nclassDiagram" in zoom, zoom
    assert "namespace api {" in zoom
    assert "+d() ✚" in zoom
    # Coloured with style lines, so it renders on Mermaid 10.7+ (classDef needs 11.4.1).
    assert "\n    style " in zoom and "classDef" not in zoom and "cssClass" not in zoom, zoom
    assert "… 3 unchanged members" in zoom
    # Db and Untouched did not change in this revision; store is not a changed component.
    assert "Untouched" not in zoom and "namespace store" not in zoom, zoom

    stats = _stats(out / "s.json")
    assert stats["zoom"]["classes"] == 1
    assert stats["zoom"]["chars"] == len(zoom)
    assert stats["zoom"]["oversized"] is False
    # Router gained a method; no import changed. A consumer deciding whether to
    # draw the component diagram at all reads this, not the component counts.
    assert stats["edges"] == {"added": 0, "removed": 0, "modified": 0}
    assert stats["changes"]["modified"] == 1
    # Every box says which file it came from, on the stereotype line.
    assert "<<routes.py>>" in zoom, zoom


def test_component_diff_zoom_of_no_change_has_no_classes(monolith: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    result = CliRunner().invoke(
        main,
        [
            "diff",
            str(monolith),
            "--type",
            "component",
            "--split",
            "svc/src/svc",
            "-o",
            str(out / "d.mmd"),
            "--zoom",
            str(out / "z.mmd"),
            "--stats",
            str(out / "s.json"),
        ],
    )
    assert result.exit_code == 0, result.output
    stats = _stats(out / "s.json")
    assert stats["changed"] is False
    assert stats["zoom"]["classes"] == 0


def test_component_diff_html_carries_changed_files_per_component(monolith: Path, tmp_path: Path) -> None:
    """The drill-down explains a changed component with no class change by its files."""
    (monolith / "svc/src/svc/store/db.py").write_text("class Db:\n    def ping(self): ...\n")
    (monolith / "svc/src/svc/api/util.py").write_text("VALUE = 1\n")  # no class: only a file
    out = tmp_path / "d.html"
    result = CliRunner().invoke(
        main, ["diff", str(monolith), "--type", "component", "--split", "svc/src/svc", "--classes", "-o", str(out)]
    )
    assert result.exit_code == 0, result.output
    html = out.read_text(encoding="utf-8")
    payload = json.loads(
        re.search(r'<script id="graph-data" type="application/json">(.*?)</script>', html, re.S).group(1)
    )
    by_path = {c["path"]: c for c in payload["components"]}
    assert by_path["svc/src/svc/store"]["changedFiles"] == ["db.py"]
    assert by_path["svc/src/svc/api"]["change"] == "modified"
    assert by_path["svc/src/svc/api"]["changedFiles"] == ["util.py"]
    assert by_path["svc/src/svc"]["changedFiles"] == []


@pytest.fixture()
def chain(tmp_path: Path) -> Path:
    """Base <- Mid <- Leaf, plus Alone with no relation, in one committed package."""
    git(tmp_path, "init")
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg/mod.py").write_text(
        "class Base:\n    def run(self) -> int: ...\n\n"
        "class Mid(Base): ...\n\nclass Leaf(Mid): ...\n\nclass Alone: ...\n"
    )
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-m", "base")
    return tmp_path


def test_class_highlight_lights_the_named_classes_and_dims_the_rest(chain: Path) -> None:
    result = CliRunner().invoke(main, ["class", str(chain), "--highlight", "Mid,Leaf"])
    assert result.exit_code == 0, result.output
    assert "style pkg_mod_Mid fill:#ddf4ff" in result.output
    assert "style pkg_mod_Leaf fill:#ddf4ff" in result.output
    assert "style pkg_mod_Alone fill:#f2f4f7" in result.output
    assert "style pkg_mod_Base fill:#f2f4f7" in result.output
    assert ":::" not in result.output and "classDef" not in result.output
    assert "%% vizzle: highlight: 2 of 4 classes" in result.output


def test_class_highlight_unknown_name_names_what_exists(chain: Path) -> None:
    result = CliRunner().invoke(main, ["class", str(chain), "--highlight", "Nope"])
    assert result.exit_code != 0
    assert "no class matches `Nope`" in result.output
    assert "Alone, Base, Leaf, Mid" in result.output


def test_class_around_keeps_the_neighbourhood_and_lights_the_centre(chain: Path) -> None:
    result = CliRunner().invoke(main, ["class", str(chain), "--around", "Mid", "--depth", "1"])
    assert result.exit_code == 0, result.output
    assert "pkg_mod_Alone" not in result.output, "Alone has no relation to Mid"
    assert "style pkg_mod_Mid fill:#ddf4ff" in result.output
    assert "style pkg_mod_Base fill:#f2f4f7" in result.output
    assert "%% vizzle: 3 classes" in result.output


def test_class_highlight_html_carries_the_lens(chain: Path, tmp_path: Path) -> None:
    out = tmp_path / "c.html"
    result = CliRunner().invoke(main, ["class", str(chain), "--highlight", "Mid", "-o", str(out)])
    assert result.exit_code == 0, result.output
    payload = json.loads(
        re.search(
            r'<script id="graph-data" type="application/json">(.*?)</script>', out.read_text(encoding="utf-8"), re.S
        ).group(1)
    )
    assert payload["stats"]["highlight"] == ["pkg.mod.Mid"]
    flags = {c["name"]: c["highlight"] for c in payload["classes"]}
    assert flags == {"Alone": False, "Base": False, "Leaf": False, "Mid": True}


def test_component_highlight_lights_a_component_by_name_or_path(workspace: Path) -> None:
    by_name = CliRunner().invoke(main, ["component", str(workspace), "--highlight", "@w/core"])
    assert by_name.exit_code == 0, by_name.output
    assert ":::highlight" in by_name.output.split("packages_core")[1].split("\n")[0]
    assert "c_apps_svc[" in by_name.output and by_name.output.count(":::context") == 2
    by_path = CliRunner().invoke(main, ["component", str(workspace), "--around", "apps/svc"])
    assert by_path.exit_code == 0, by_path.output
    assert "packages_util" not in by_path.output, "util is not a neighbour of svc"
    assert "%% vizzle: highlight: 1 of 2 components" in by_path.output


def _repo_with_tests(root: Path, *, prod: bool = True, extra: bool = False) -> Path:
    """A base commit with one production and one test class, then both modified."""

    def write(rel: str, text: str) -> None:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)

    root.mkdir()
    git(root, "init")
    write("prod.py", "class Prod:\n    pass\n")
    write("tests/test_prod.py", "class TestProd:\n    pass\n")
    write("extra/ignore.py", "class Ignored:\n    pass\n")
    git(root, "add", ".")
    git(root, "commit", "-m", "base")
    if prod:
        write("prod.py", "class Prod:\n    x: int\n")
    write("tests/test_prod.py", "class TestProd:\n    y: int\n")
    if extra:
        write("extra/ignore.py", "class Ignored:\n    z: int\n")
    return root


@pytest.mark.parametrize("fmt", ["mermaid", "html"])
def test_diff_excludes_test_sources_by_default(tmp_path: Path, fmt: str) -> None:
    repo = _repo_with_tests(tmp_path / "r")
    out = tmp_path / ("d.html" if fmt == "html" else "d.mmd")
    stats_path = tmp_path / "s.json"
    result = CliRunner().invoke(main, ["diff", str(repo), "--format", fmt, "-o", str(out), "--stats", str(stats_path)])
    assert result.exit_code == 0, result.output
    text = out.read_text(encoding="utf-8")
    assert "TestProd" not in text, "test class appeared in output without --tests"
    assert "prod.Prod" in text
    stats = _stats(stats_path)
    assert stats["tests"] == {"added": 0, "removed": 0, "modified": 1, "unit": "files"}
    assert stats["changed"] is True


@pytest.mark.parametrize("fmt", ["mermaid", "html"])
def test_diff_includes_test_sources_with_flag(tmp_path: Path, fmt: str) -> None:
    repo = _repo_with_tests(tmp_path / "r")
    out = tmp_path / ("d.html" if fmt == "html" else "d.mmd")
    stats_path = tmp_path / "s.json"
    result = CliRunner().invoke(
        main, ["diff", str(repo), "--tests", "--format", fmt, "-o", str(out), "--stats", str(stats_path)]
    )
    assert result.exit_code == 0, result.output
    text = out.read_text(encoding="utf-8")
    assert "TestProd" in text
    assert "prod.Prod" in text
    # The flag controls drawing only; counting is always on.
    assert _stats(stats_path)["tests"]["modified"] == 1


def test_diff_test_only_change_stats(tmp_path: Path) -> None:
    repo = _repo_with_tests(tmp_path / "r", prod=False)
    stats_path = tmp_path / "s.json"
    result = CliRunner().invoke(main, ["diff", str(repo), "--stats", str(stats_path)])
    assert result.exit_code == 0, result.output
    stats = _stats(stats_path)
    assert stats["changed"] is False
    assert stats["changes"] == {"added": 0, "removed": 0, "modified": 0}
    assert stats["tests"]["modified"] == 1


def test_dash_E_adds_to_default_excludes(tmp_path: Path) -> None:
    repo = _repo_with_tests(tmp_path / "r", extra=True)
    out = tmp_path / "d.mmd"
    result = CliRunner().invoke(main, ["diff", str(repo), "-E", "extra/**", "-o", str(out)])
    assert result.exit_code == 0, result.output
    text = out.read_text(encoding="utf-8")
    assert "TestProd" not in text
    assert "Ignored" not in text
    assert "prod.Prod" in text


def test_class_omits_test_sources_unless_asked(tmp_path: Path) -> None:
    repo = _repo_with_tests(tmp_path / "r")
    default = CliRunner().invoke(main, ["class", str(repo)])
    assert default.exit_code == 0, default.output
    assert "TestProd" not in default.output
    assert "prod.Prod" in default.output
    opted_in = CliRunner().invoke(main, ["class", str(repo), "--tests"])
    assert "TestProd" in opted_in.output


# ---------------------------------------------------------------- atoms
# extract (-f json) → overlay → draw. Spec: docs/plans/impl/atoms-and-overlay.md.

PROPOSAL = {
    "add": {
        "components": [{"path": "packages/ctl", "files": ["packages/ctl/src/contract.ts"]}],
        "classes": [
            {
                "qualified": "packages.ctl.src.contract.Controller",
                "component": "packages/ctl",
                "file": "packages/ctl/src/contract.ts",
                "annotation": "interface",
                "members": [{"name": "start", "detail": "job", "returns": "Result", "isMethod": True}],
            },
            {"qualified": "apps.svc.src.plan.Planner", "component": "apps/svc", "file": "apps/svc/src/plan.ts"},
        ],
        "edges": [{"from": "apps/svc", "to": "packages/ctl"}],
        "classRelations": [
            {"from": "apps.svc.src.plan.Planner", "to": "packages.ctl.src.contract.Controller", "kind": "realization"}
        ],
    },
    "modify": [{"class": "apps.svc.src.main.Svc", "members": ["run"]}],
}


def _invoke(args: list[str], stdin: str | None = None):
    return CliRunner().invoke(main, args, input=stdin)


def _write_json(path: Path, value: object) -> Path:
    path.write_text(json.dumps(value))
    return path


@pytest.mark.parametrize(
    "command",
    [["component"], ["class"]],
)
def test_extract_prints_the_graph_json(workspace: Path, command: list[str]) -> None:
    result = _invoke([*command, str(workspace), "-f", "json"])
    assert result.exit_code == 0, result.output
    graph = json.loads(result.output)
    assert graph["stats"]["classes"] > 0


def test_extract_picks_json_from_the_output_suffix(workspace: Path, tmp_path: Path) -> None:
    out = tmp_path / "graph.json"
    result = _invoke(["component", str(workspace), "-o", str(out)])
    assert result.exit_code == 0, result.output
    assert {c["path"] for c in json.loads(out.read_text())["components"]} >= {"apps/svc", "packages/core"}


def test_diff_extracts_json_for_both_types(workspace: Path) -> None:
    (workspace / "packages/core/src/index.ts").write_text("export class Core { x = 1 }\n")
    component = _invoke(["diff", str(workspace), "--type", "component", "-f", "json"])
    assert component.exit_code == 0, component.output
    assert json.loads(component.output)["stats"]["diff"] is True
    classes = _invoke(["diff", str(workspace), "-f", "json"])
    assert classes.exit_code == 0, classes.output
    assert json.loads(classes.output)["stats"]["changes"]["modified"] == 1


def test_overlay_merges_planned_parts_with_diff_marks(workspace: Path, tmp_path: Path) -> None:
    graph = _invoke(["component", str(workspace), "-f", "json"]).output
    overlay = _write_json(tmp_path / "proposal.json", PROPOSAL)
    result = _invoke(["overlay", "-", str(overlay)], stdin=graph)
    assert result.exit_code == 0, result.output
    merged = json.loads(result.output)
    change = {c["path"]: c["change"] for c in merged["components"]}
    assert change == {
        "apps/svc": "modified",
        "packages/core": "unchanged",
        "packages/ctl": "added",
        "packages/util": "unchanged",
    }
    classes = {c["qualified"]: c for c in merged["classes"]}
    assert classes["apps.svc.src.plan.Planner"]["change"] == "added"
    assert classes["apps.svc.src.main.Svc"]["change"] == "modified"
    assert {m["name"]: m["change"] for m in classes["apps.svc.src.main.Svc"]["members"]}["run"] == "modified"
    assert {"from": "apps.svc.src.plan.Planner", "to": "packages.ctl.src.contract.Controller"}.items() <= next(
        r for r in merged["classRelations"] if r["from"] == "apps.svc.src.plan.Planner"
    ).items()
    assert merged["stats"]["changes"] == {"added": 2, "removed": 0, "modified": 1}


def test_draw_renders_a_merged_graph_as_html_and_mermaid(workspace: Path, tmp_path: Path) -> None:
    graph = _invoke(["component", str(workspace), "-f", "json"]).output
    overlay = _write_json(tmp_path / "proposal.json", PROPOSAL)
    merged = tmp_path / "merged.json"
    assert _invoke(["overlay", "-", str(overlay), "-o", str(merged)], stdin=graph).exit_code == 0

    page = tmp_path / "p.html"
    result = _invoke(["draw", str(merged), "-o", str(page)])
    assert result.exit_code == 0, result.output
    assert page.read_text().startswith("<!doctype html>")
    assert '"change":"added"' in page.read_text().replace(" ", "")

    result = _invoke(["draw", str(merged), "-f", "mermaid"])
    assert result.exit_code == 0, result.output
    assert "class c_packages_ctl diffAdded" in result.output
    assert "class c_apps_svc diffModified" in result.output
    for line in _invoke(["palette"]).output.splitlines():
        if line.strip().startswith("classDef diff"):
            assert line in result.output


def test_component_overlay_is_the_three_atoms_chained(workspace: Path, tmp_path: Path) -> None:
    overlay = _write_json(tmp_path / "proposal.json", PROPOSAL)
    graph = _invoke(["component", str(workspace), "-f", "json"]).output
    merged = _invoke(["overlay", "-", str(overlay)], stdin=graph).output
    for fmt in ("html", "mermaid"):
        chained = _invoke(["draw", "-", "-f", fmt, "--title", "T"], stdin=merged)
        sugar = _invoke(["component", str(workspace), "--overlay", str(overlay), "-f", fmt, "--title", "T"])
        assert sugar.exit_code == 0, sugar.output
        assert sugar.output == chained.output


def test_overlay_check_goes_stale_when_the_code_renames_its_target(workspace: Path, tmp_path: Path) -> None:
    overlay = _write_json(tmp_path / "o.json", {"modify": [{"class": "packages.core.src.index.Core"}]})
    graph = tmp_path / "g.json"

    def check() -> int:
        assert _invoke(["component", str(workspace), "-o", str(graph)]).exit_code == 0
        return _invoke(["overlay", str(graph), str(overlay), "--check"]).exit_code

    assert check() == 0
    (workspace / "packages/core/src/index.ts").write_text("export class Kernel {}\n")
    assert check() == 1
    stale = _invoke(["overlay", str(graph), str(overlay), "--check"])
    assert "stale: modify: no class `packages.core.src.index.Core`" in stale.output
    _write_json(overlay, {"modify": [{"class": "packages.core.src.index.Kernel"}]})
    assert check() == 0


def test_a_stale_overlay_draws_nothing(workspace: Path, tmp_path: Path) -> None:
    overlay = _write_json(tmp_path / "o.json", {"add": {"edges": [{"from": "apps/svc", "to": "packages/core"}]}})
    result = _invoke(["component", str(workspace), "--overlay", str(overlay)])
    assert result.exit_code == 1
    assert "already exists" in result.output
    assert "flowchart" not in result.output


REAL_GRAPH = object()


@pytest.mark.parametrize(
    "graph_text, overlay_text",
    [
        (None, "{}"),  # unreadable graph file
        (REAL_GRAPH, '{"ad": {}}'),  # a misspelt section is not a valid overlay
        (REAL_GRAPH, '{"add": {"classRelations": [{"from": "a", "to": "b", "kind": "friendship"}]}}'),
        ('{"classes": [], "relations": []}', "{}"),  # a class graph, not a component graph
        ("not json", "{}"),
    ],
)
def test_overlay_check_exits_2_when_it_cannot_run(
    tmp_path: Path, workspace: Path, graph_text: object, overlay_text: str
) -> None:
    graph = tmp_path / "g.json"
    if graph_text is REAL_GRAPH:
        graph_text = _invoke(["component", str(workspace), "-f", "json"]).output
    if isinstance(graph_text, str):
        graph.write_text(graph_text)
    overlay = tmp_path / "o.json"
    overlay.write_text(overlay_text)
    result = _invoke(["overlay", str(graph), str(overlay), "--check"])
    assert result.exit_code == 2, result.output
    assert "Traceback" not in result.output


def test_overlay_check_exits_2_for_a_missing_overlay(workspace: Path, tmp_path: Path) -> None:
    graph = tmp_path / "g.json"
    assert _invoke(["component", str(workspace), "-o", str(graph)]).exit_code == 0
    result = _invoke(["overlay", str(graph), str(tmp_path / "missing.json"), "--check"])
    assert result.exit_code == 2
    assert "cannot read overlay" in result.output


def test_draw_takes_a_class_graph_as_html_only(workspace: Path, tmp_path: Path) -> None:
    graph = _invoke(["class", str(workspace), "-f", "json"]).output
    assert _invoke(["draw", "-", "-f", "html"], stdin=graph).output.startswith("<!doctype html>")
    refused = _invoke(["draw", "-", "-f", "mermaid"], stdin=graph)
    assert refused.exit_code != 0
    assert "html only" in refused.output


@pytest.fixture()
def rust_repo(tmp_path: Path) -> Path:
    git(tmp_path, "init")
    (tmp_path / "Cargo.toml").write_text('[package]\nname = "demo"\n')
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "lib.rs").write_text("pub struct Graph {\n    pub a: u32,\n}\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-m", "base")
    (tmp_path / "src" / "lib.rs").write_text("pub struct Graph {\n    pub a: u32,\n    pub b: u32,\n}\n")
    return tmp_path


@pytest.mark.parametrize("kind", ["class", "component"])
def test_diff_sees_a_rust_change(rust_repo: Path, tmp_path: Path, kind: str) -> None:
    # The CLI's list of source suffixes predated Rust support, so a Rust-only
    # change read as "no changed files" although `class` and `component` parse it.
    stats = tmp_path / f"{kind}-stats.json"
    out = tmp_path / f"{kind}.mmd"
    result = CliRunner().invoke(main, ["diff", str(rust_repo), "--type", kind, "--stats", str(stats), "-o", str(out)])
    assert result.exit_code == 0, result.output
    verdict = json.loads(stats.read_text())
    assert verdict["changed"] is True, verdict
    assert verdict["changes"]["modified"] == 1, verdict


def test_serve_reloads_on_a_rust_edit() -> None:
    from vizzle_cli.server import is_watched_source

    assert is_watched_source("src/lib.rs")
    assert not is_watched_source("src/lib.rs.bk")


def test_a_rust_class_diff_names_types_as_vizzle_class_does(rust_repo: Path, tmp_path: Path) -> None:
    # A Rust type is keyed by its crate, which only Cargo.toml knows. A diff
    # parsed without it keyed types by file path, so no name in a diff matched
    # one from `vizzle class` (and a --highlight or overlay name missed).
    out = tmp_path / "d.json"
    result = CliRunner().invoke(main, ["diff", str(rust_repo), "-f", "json", "-o", str(out)])
    assert result.exit_code == 0, result.output
    diffed = {c["qualified"] for c in json.loads(out.read_text())["classes"]}

    result = CliRunner().invoke(main, ["class", str(rust_repo), "-f", "json"])
    assert result.exit_code == 0, result.output
    drawn = {c["qualified"] for c in json.loads(result.output)["classes"]}
    assert diffed == drawn == {"demo::Graph"}, (diffed, drawn)


@pytest.fixture()
def go_repo(tmp_path: Path) -> Path:
    git(tmp_path, "init")
    (tmp_path / "go.mod").write_text("module example.com/demo\n\ngo 1.22\n")
    (tmp_path / "store").mkdir()
    (tmp_path / "store" / "store.go").write_text("package store\n\ntype Store struct {\n\tName string\n}\n")
    (tmp_path / "store" / "get.go").write_text("package store\n\nfunc (s *Store) Get() string { return s.Name }\n")
    (tmp_path / "store" / "store_test.go").write_text("package store\n\ntype fixture struct{}\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-m", "base")
    return tmp_path


def test_go_class_diagram_merges_a_package_and_skips_tests(go_repo: Path) -> None:
    result = CliRunner().invoke(main, ["class", str(go_repo), "-l", "go", "-f", "json"])
    assert result.exit_code == 0, result.output
    classes = {c["qualified"]: c for c in json.loads(result.output)["classes"]}
    store = classes["example.com/demo/store.Store"]
    assert [m["name"] for m in store["members"]] == ["Name", "Get"], "Get lives in another file"
    assert not any("fixture" in q for q in classes), "a _test.go file is a test"


def test_go_class_diff_names_types_by_import_path(go_repo: Path, tmp_path: Path) -> None:
    # A Go type is keyed by its import path, which starts with go.mod's module
    # line; the diff must read go.mod to name it as `vizzle class` does.
    (go_repo / "store" / "get.go").write_text('package store\n\nfunc (s *Store) Get() string { return "" }\n')
    out = tmp_path / "d.json"
    result = CliRunner().invoke(main, ["diff", str(go_repo), "-f", "json", "-o", str(out)])
    assert result.exit_code == 0, result.output
    changed = {c["qualified"]: c["change"] for c in json.loads(out.read_text())["classes"]}
    assert changed == {"example.com/demo/store.Store": "modified"}, changed


def test_a_go_test_only_change_is_no_change(go_repo: Path, tmp_path: Path) -> None:
    # Package siblings are added after the test filter: a change confined to a
    # _test.go file must not drag its whole unchanged package into the diff.
    (go_repo / "store" / "store_test.go").write_text("package store\n\ntype fixture struct{ n int }\n")
    stats = tmp_path / "s.json"
    result = CliRunner().invoke(main, ["diff", str(go_repo), "--stats", str(stats), "-o", str(tmp_path / "d.mmd")])
    assert result.exit_code == 0, result.output
    verdict = json.loads(stats.read_text())
    assert verdict["changed"] is False, verdict
    assert verdict["tests"]["modified"] == 1, verdict
    out = tmp_path / "d.json"
    result = CliRunner().invoke(main, ["diff", str(go_repo), "-f", "json", "-o", str(out)])
    assert result.exit_code == 0, result.output
    assert json.loads(out.read_text())["classes"] == [], "no unchanged package drawn as context"
