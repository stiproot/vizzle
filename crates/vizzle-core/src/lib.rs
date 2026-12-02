//! vizzle-core: parse source code into a class graph and render Mermaid
//! class diagrams, with git-diff-aware change highlighting.
//!
//! The typical flow:
//! 1. [`walk::collect_files`] or the caller supplies `(path, contents)` pairs.
//! 2. [`parse::parse_files`] turns them into a [`model::CodeGraph`].
//! 3. Optionally [`diff::diff_graphs`] annotates a base/head pair with changes.
//! 4. [`mermaid::render`] emits the diagram text.

pub mod component;
pub mod curated;
pub mod diff;
pub mod export;
pub mod highlight;
pub mod hybrid;
pub mod import;
pub mod mermaid;
pub mod model;
pub mod overlay;
pub mod palette;
pub mod parse;
pub mod resolve;
pub mod walk;

use std::path::Path;

use anyhow::Result;

pub use component::ComponentRenderOptions;
pub use highlight::Lens;
pub use mermaid::{Grouping, Params, RenderOptions};
pub use model::ChangeCounts;

/// Which part of a component diff to show: the scope path (§6.1) and whether
/// to focus on the change (§6.3). A view choice, not a selection: it decides
/// what is drawn of a graph that has already been built in full.
#[derive(Debug, Clone, Default)]
pub struct DiffView {
    /// Repo-relative directory to scope to; empty for the whole repository.
    pub scope: String,
    /// Draw only the changed components, changed edges and their neighbours.
    pub focus: bool,
    /// Also render the class-level view inside the changed components
    /// (component.md §6.4); it comes back as [`DiffDiagram::zoom`].
    pub zoom: bool,
}

/// A rendered diff together with the verdict behind it, so a caller that must
/// not read the diagram text can still learn whether anything changed.
#[derive(Debug, Clone)]
pub struct DiffDiagram {
    pub mermaid: String,
    /// Elements that changed: classes for a class diff; components *and*
    /// edges for a component diff.
    pub changes: ChangeCounts,
    /// The edges alone, for a component diff: a consumer deciding whether
    /// the application was rewired needs this apart from the component
    /// counts, because a body-level change modifies a component without
    /// touching an edge. Zero for a class diff, which has no edges.
    pub edge_changes: ChangeCounts,
    /// Unchanged components a focus pass left out; 0 without `--focus`.
    pub omitted: usize,
    /// The class-level view inside the changed components, when asked for:
    /// a `classDiagram` of the changed classes, changed members only, one
    /// namespace per component. Empty of classes when nothing changed.
    pub zoom: Option<String>,
    /// How many classes the zoom draws; 0 lets a consumer skip an empty one.
    pub zoom_classes: usize,
}

/// A file set as the entry points take it: repo-relative `(path, contents)` pairs.
pub type Files = Vec<(String, String)>;

/// Include globs kept no source from a tree that has some. Its own type so a
/// caller that diagrams many scopes (`vizzle doc`) can report it per scope and
/// carry on, where any other error stops it.
#[derive(Debug)]
pub struct EmptySelection(pub String);

impl std::fmt::Display for EmptySelection {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.0)
    }
}

impl std::error::Error for EmptySelection {}

/// The one definition of "a test source file". Selection appends these to the
/// caller's excludes unless tests are opted in, and `--stats` counts changed
/// files against the same globs. The core owns the rule so that the trailer can
/// describe it in one phrase rather than echoing every glob.
const DEFAULT_TEST_GLOBS: [&str; 12] = [
    "**/test_*.py",
    "**/*_test.py",
    "**/tests/**",
    "**/conftest.py",
    "**/*.test.ts",
    "**/*.test.tsx",
    "**/*.test.mts",
    "**/*.spec.ts",
    "**/*.spec.tsx",
    "**/__tests__/**",
    "**/__snapshots__/**",
    "**/*_test.go",
];

/// [`DEFAULT_TEST_GLOBS`] for consumers outside the crate.
pub fn default_test_globs() -> &'static [&'static str] {
    &DEFAULT_TEST_GLOBS
}

/// File-selection options shared by the high-level entry points.
#[derive(Debug, Clone, Default)]
pub struct SelectOptions {
    pub include: Vec<String>,
    /// The caller's own excludes; the test globs are added by [`Self::exclusions`].
    pub exclude: Vec<String>,
    /// Whether test sources are in. False (the default) excludes them.
    pub tests: bool,
    /// Language names ("python", "typescript"); empty means all supported.
    pub langs: Vec<String>,
    /// Directories whose direct children are components of their own
    /// (`component.md` §3.4). Detection rather than selection, but it travels
    /// with the selection because both are the reader's statement of what
    /// counts as architecture, and both belong in the legend.
    pub splits: Vec<String>,
}

impl SelectOptions {
    /// What the walk actually excludes: the caller's globs plus the test set
    /// unless tests are opted in. The single place the two are merged.
    fn exclusions(&self) -> Vec<String> {
        let mut exclude = self.exclude.clone();
        if !self.tests {
            exclude.extend(DEFAULT_TEST_GLOBS.iter().map(|g| (*g).to_owned()));
        }
        exclude
    }

    fn selector(&self) -> Result<walk::Selector> {
        walk::Selector::new(&self.include, &self.exclusions(), &self.languages()?)
    }

    /// Walk `root` under this selection. Include globs that keep nothing from
    /// a tree that does have sources are an error, not an empty diagram: a
    /// blank diagram reads as "this code has no structure", when the cause is
    /// a glob spelled against the wrong base. An empty tree, or one emptied by
    /// excludes or languages alone, stays an empty diagram.
    fn collect(&self, root: &Path) -> Result<Files> {
        let langs = self.languages()?;
        let exclude = self.exclusions();
        let files = walk::collect_files(root, &self.include, &exclude, &langs)?;
        if !files.is_empty() || self.include.is_empty() {
            return Ok(files);
        }
        let without = walk::collect_files(root, &[], &exclude, &langs)?;
        if without.is_empty() {
            return Ok(files);
        }
        // The probes below run on this error path only. Each drops one rule to
        // find the one that emptied the selection: each mistake has its own
        // fix, and a message naming the wrong rule sends the reader to the
        // wrong flag.
        let globs = self.include.join(", ");
        let matches = |include: &[String], exclude: &[String], langs: &[model::Language]| {
            walk::collect_files(root, include, exclude, langs).map(|f| !f.is_empty())
        };
        if !matches(&self.include, &[], &[])? {
            let selects =
                |glob: &str| matches(&[glob.to_owned()], &exclude, &langs).unwrap_or(false);
            return Err(EmptySelection(walk::include_matched_nothing(
                root,
                &self.include,
                without.len(),
                selects,
            ))
            .into());
        }
        let cause = if !matches(&self.include, &[], &langs)? {
            format!("the language restriction ({})", self.langs.join(", "))
        } else if !matches(&self.include, &self.exclude, &langs)? {
            "the exclude globs".to_owned()
        } else {
            "the default test exclusion (tests are excluded unless asked for)".to_owned()
        };
        Err(EmptySelection(format!(
            "the include globs ({globs}) match only sources that {cause} removes"
        ))
        .into())
    }

    /// The selection as a reader sees it in a legend or trailer, one entry per
    /// rule; empty when nothing is filtered. Speaks in rule names, not CLI flag
    /// spellings — the core does not know how the CLI spells `-E`.
    pub fn describe(&self) -> Vec<String> {
        let mut out = Vec::new();
        out.extend(self.include.iter().map(|g| format!("include {g}")));
        out.extend(self.exclude.iter().map(|g| format!("exclude {g}")));
        if !self.tests {
            out.push("tests excluded".to_owned());
        }
        out.extend(self.langs.iter().map(|l| format!("lang {l}")));
        out.extend(self.splits.iter().map(|p| format!("split {p}")));
        out
    }

    fn languages(&self) -> Result<Vec<model::Language>> {
        self.langs
            .iter()
            .map(|l| match l.to_ascii_lowercase().as_str() {
                "python" | "py" => Ok(model::Language::Python),
                "typescript" | "ts" | "tsx" => Ok(model::Language::TypeScript),
                "rust" | "rs" => Ok(model::Language::Rust),
                "go" => Ok(model::Language::Go),
                other => anyhow::bail!("unsupported language: {other}"),
            })
            .collect()
    }
}

/// Render a class diagram for every supported source file under `root`.
///
/// Under [`Grouping::Component`] this also detects components, because
/// ownership comes from package manifests on disk rather than from the class
/// graph. That is why component grouping is available here and not from
/// [`diagram_from_files`], which has no tree to look at.
pub fn diagram_from_dir(
    root: &Path,
    select: &SelectOptions,
    render: &RenderOptions,
    lens: &Lens,
) -> Result<String> {
    let files = select.collect(root)?;
    let manifests = walk::collect_manifests(root)?;
    let graph = parse::parse_files_with_manifests(&files, &manifests)?;
    let (graph, lit) = apply_class_lens(graph, lens)?;
    let mut render = render.clone();
    render.highlight = lit;
    if render.grouping != Grouping::Component {
        return Ok(mermaid::render(&graph, &render));
    }
    let components = component::build(&files, &manifests, &select.splits)?;
    let names: std::collections::HashMap<&str, &str> = components
        .components
        .iter()
        .map(|c| (c.path.as_str(), c.name.as_str()))
        .collect();
    render.component_of = components
        .classes
        .iter()
        .map(|placed| {
            let name = names
                .get(placed.component.as_str())
                .copied()
                .unwrap_or(placed.component.as_str());
            (placed.class.qualified.clone(), name.to_owned())
        })
        .collect();
    Ok(mermaid::render(&graph, &render))
}

/// Apply the reader's lens to a class graph: prune to the `around`
/// neighbourhood, then work out which classes are lit (the explicit
/// highlights plus every `around` centre). `None` means no lens.
fn apply_class_lens(
    graph: model::CodeGraph,
    lens: &Lens,
) -> Result<(model::CodeGraph, Option<std::collections::BTreeSet<String>>)> {
    if lens.is_empty() {
        return Ok((graph, None));
    }
    let candidates = |g: &model::CodeGraph| {
        g.classes
            .iter()
            .map(|c| (c.name.clone(), c.qualified.clone()))
            .collect::<Vec<_>>()
    };
    let cands = candidates(&graph);
    let centres = highlight::select(
        "class",
        &lens.around,
        cands.iter().map(|(s, f)| (s.as_str(), f.as_str())),
    )?;
    let graph = if centres.is_empty() {
        graph
    } else {
        highlight::around_classes(&graph, &centres, lens.depth)
    };
    let cands = candidates(&graph);
    let mut lit = highlight::select(
        "class",
        &lens.highlight,
        cands.iter().map(|(s, f)| (s.as_str(), f.as_str())),
    )?;
    lit.extend(centres);
    Ok((graph, Some(lit)))
}

/// The component counterpart of [`apply_class_lens`]; names match a
/// component's display name or its path.
fn apply_component_lens(
    graph: component::ComponentGraph,
    lens: &Lens,
) -> Result<(
    component::ComponentGraph,
    Option<std::collections::BTreeSet<String>>,
)> {
    if lens.is_empty() {
        return Ok((graph, None));
    }
    let candidates = |g: &component::ComponentGraph| {
        g.components
            .iter()
            .map(|c| (c.name.clone(), c.path.clone()))
            .collect::<Vec<_>>()
    };
    let cands = candidates(&graph);
    let centres = highlight::select(
        "component",
        &lens.around,
        cands.iter().map(|(s, f)| (s.as_str(), f.as_str())),
    )?;
    let graph = if centres.is_empty() {
        graph
    } else {
        highlight::around_components(&graph, &centres, lens.depth)
    };
    let cands = candidates(&graph);
    let mut lit = highlight::select(
        "component",
        &lens.highlight,
        cands.iter().map(|(s, f)| (s.as_str(), f.as_str())),
    )?;
    lit.extend(centres);
    Ok((graph, Some(lit)))
}

/// Render a class diagram from in-memory `(relative_path, contents)` pairs.
pub fn diagram_from_files(files: &[(String, String)], render: &RenderOptions) -> Result<String> {
    let graph = parse::parse_files(files)?;
    Ok(mermaid::render(&graph, render))
}

/// One revision of a file set: its source files and the package manifests
/// beside them. A Rust type is keyed `crate::module::Type`, and the crate name
/// is in `Cargo.toml`; without the manifests a diff would key it by file path
/// and name nothing the way `vizzle class` does.
pub struct Revision<'a> {
    pub files: &'a [(String, String)],
    pub manifests: &'a [(String, String)],
}

/// Render a change-highlighted class diagram from two revisions of a file set.
/// `select` applies to both sides, so the same globs mean the same thing here
/// as on `diagram_from_dir`.
pub fn diff_diagram(
    base: Revision,
    head: Revision,
    select: &SelectOptions,
    render: &RenderOptions,
) -> Result<DiffDiagram> {
    let (base_files, head_files) = select_both(base.files, head.files, select)?;
    let base = parse::parse_files_with_manifests(&base_files, base.manifests)?;
    let head = parse::parse_files_with_manifests(&head_files, head.manifests)?;
    let merged = diff::diff_graphs(&base, &head);
    Ok(DiffDiagram {
        mermaid: mermaid::render(&merged, render),
        changes: merged.change_counts(),
        edge_changes: ChangeCounts::default(),
        omitted: 0,
        zoom: None,
        zoom_classes: 0,
    })
}

/// Apply one selection to both revisions of a changed-file set. Filtering to
/// nothing is an error rather than an empty diagram: the caller already
/// established there were changed files, so "nothing left" is the selection's
/// doing and the reader should hear that, not see a blank page.
fn select_both(
    base_files: &[(String, String)],
    head_files: &[(String, String)],
    select: &SelectOptions,
) -> Result<(Files, Files)> {
    let selector = select.selector()?;
    let base = selector.filter(base_files);
    let head = selector.filter(head_files);
    if base.is_empty() && head.is_empty() && !(base_files.is_empty() && head_files.is_empty()) {
        anyhow::bail!("no changed files match the include/exclude/lang selection");
    }
    Ok((base, head))
}

/// Render a curated diagram (docs/curated-diagrams.md) for the repo at `root`.
pub fn curated_from_dir(root: &Path, select: &SelectOptions, manifest: &str) -> Result<String> {
    let files = select.collect(root)?;
    let manifests = walk::collect_manifests(root)?;
    let graph = parse::parse_files_with_manifests(&files, &manifests)?;
    let manifest = curated::parse_manifest(manifest)?;
    curated::render(&manifest, &graph, &manifests)
}

/// Export the class graph for every supported source file under `root` as JSON.
pub fn json_from_dir(root: &Path, select: &SelectOptions, lens: &Lens) -> Result<String> {
    let files = select.collect(root)?;
    let manifests = walk::collect_manifests(root)?;
    let graph = parse::parse_files_with_manifests(&files, &manifests)?;
    let (graph, lit) = apply_class_lens(graph, lens)?;
    Ok(export::to_json_with_lens(&graph, lit.as_ref()))
}

/// Render a component diagram (modules + dependency edges) for the repo at `root`.
pub fn component_diagram_from_dir(
    root: &Path,
    select: &SelectOptions,
    render: &ComponentRenderOptions,
    lens: &Lens,
) -> Result<String> {
    let graph = component_graph_from_dir(root, select)?;
    let (graph, lit) = apply_component_lens(graph, lens)?;
    let mut render = render.clone();
    render.highlight = lit;
    Ok(component::render_mermaid(&graph, &render))
}

/// Export the component graph for the repo at `root` as JSON.
/// `include_classes` carries the per-component class detail for drill-down.
pub fn component_json_from_dir(
    root: &Path,
    select: &SelectOptions,
    include_classes: bool,
    lens: &Lens,
) -> Result<String> {
    let graph = component_graph_from_dir(root, select)?;
    let (graph, lit) = apply_component_lens(graph, lens)?;
    Ok(component::to_json_with_lens(
        &graph,
        include_classes,
        lit.as_ref(),
    ))
}

fn component_graph_from_dir(
    root: &Path,
    select: &SelectOptions,
) -> Result<component::ComponentGraph> {
    let files = select.collect(root)?;
    let manifests = walk::collect_manifests(root)?;
    let mut graph = component::build(&files, &manifests, &select.splits)?;
    graph.selection = select.describe();
    Ok(graph)
}

/// Render a change-highlighted component diagram from two full revisions of a
/// repo's sources and manifests. Unlike the class diff, both sides must be the
/// complete file set — an edge's existence depends on files a change didn't touch.
/// `select` applies to BOTH revisions before either graph is built, so a
/// filtered file can never read as added or removed.
pub fn component_diff_diagram(
    base_files: &[(String, String)],
    base_manifests: &[(String, String)],
    head_files: &[(String, String)],
    head_manifests: &[(String, String)],
    select: &SelectOptions,
    view: &DiffView,
    render: &ComponentRenderOptions,
) -> Result<DiffDiagram> {
    let merged = component_diff_graph(
        base_files,
        base_manifests,
        head_files,
        head_manifests,
        select,
        view,
    )?;
    let (zoom, zoom_classes) = if view.zoom {
        let (classes, component_of) = component::zoom(&merged);
        let count = classes.classes.len();
        let opts = RenderOptions {
            show_members: true,
            // Module boxes carry module-level functions; a changed migration
            // or script is exactly that and belongs in the zoom.
            show_modules: true,
            grouping: Grouping::Component,
            component_of,
            changed_members_only: true,
            // Several files share a component's namespace; without the file
            // a reader cannot tell which class came from which.
            show_files: true,
            // A reader, not a linter: `handle(issue, result)` says what a
            // twelve-parameter typed signature only buries.
            params: Params::NamesOnly,
            highlight: None,
            include_externals: false,
            // Left-to-right unless the caller chose. Most zoom relations point
            // at one or two changed types, and mermaid's default top-to-bottom
            // ranks every source into a single row: measured on kikimora PR
            // #17759, 8756 x 894 px against 2917 x 3217 for LR. A PR comment
            // scrolls down, not sideways.
            direction: render.direction.clone().or_else(|| Some("LR".to_owned())),
            title: render
                .title
                .as_ref()
                .map(|t| format!("{t} — inside the changed components")),
        };
        (Some(mermaid::render(&classes, &opts)), count)
    } else {
        (None, 0)
    };
    Ok(DiffDiagram {
        mermaid: component::render_mermaid(&merged, render),
        changes: merged.change_counts(),
        edge_changes: ChangeCounts::tally(merged.edges.iter().map(|e| e.change)),
        omitted: merged.omitted,
        zoom,
        zoom_classes,
    })
}

/// Export a change-annotated component graph from two full revisions as JSON.
pub fn component_json_diff(
    base_files: &[(String, String)],
    base_manifests: &[(String, String)],
    head_files: &[(String, String)],
    head_manifests: &[(String, String)],
    select: &SelectOptions,
    view: &DiffView,
    include_classes: bool,
) -> Result<String> {
    let merged = component_diff_graph(
        base_files,
        base_manifests,
        head_files,
        head_manifests,
        select,
        view,
    )?;
    Ok(component::to_json(&merged, include_classes))
}

/// Selection runs BEFORE build, scope runs AFTER diff, and focus runs last,
/// deliberately in that order. Selection is what the reader asked not to see, so a filtered
/// component must not survive as a `«boundary»` neighbour — it owns no files,
/// so `build` never creates it and no edge can reach it. Scope, by contrast,
/// needs the full graph on both sides to find the boundary at all
/// (`docs/diagram-types/component.md` §6.1–6.2).
fn component_diff_graph(
    base_files: &[(String, String)],
    base_manifests: &[(String, String)],
    head_files: &[(String, String)],
    head_manifests: &[(String, String)],
    select: &SelectOptions,
    view: &DiffView,
) -> Result<component::ComponentGraph> {
    let selector = select.selector()?.within_scope(&view.scope);
    let base = component::build(&selector.filter(base_files), base_manifests, &select.splits)?;
    let mut head = component::build(&selector.filter(head_files), head_manifests, &select.splits)?;
    head.selection = select.describe();
    let merged = component::diff(&base, &head);
    let scoped = component::scope(&merged, &view.scope);
    Ok(if view.focus {
        component::focus(&scoped)
    } else {
        scoped
    })
}

/// Read a hybrid pass table (`vizzle-passes.json`'s text): each pass's
/// `component` arguments and the notes to print.
pub fn hybrid_pass_table(json: &str) -> Result<hybrid::PassTable> {
    hybrid::pass_table(json)
}

/// The passes a hybrid spec needs, checked against the pass table's text
/// (`None` when the directory has no table: a concept spec still reads).
pub fn hybrid_spec_passes(spec_json: &str, table_json: Option<&str>) -> Result<Vec<String>> {
    let table = match table_json {
        Some(json) => hybrid::pass_table(json)?,
        None => hybrid::PassTable::default(),
    };
    hybrid::spec_passes(spec_json, &table)
}

/// Build one hybrid picture (`docs/diagram-types/hybrid.md`). `passes` maps
/// each pass name to its component graph JSON (`component_json_from_dir`
/// output); `exists` answers whether a repo-relative path is in the tree.
/// An error means the spec could not be read; drift and lint come back as
/// findings, with no SVG.
pub fn hybrid_svg(
    spec_json: &str,
    passes: &std::collections::BTreeMap<String, String>,
    exists: &dyn Fn(&str) -> bool,
    spec_path: &str,
) -> Result<hybrid::Built> {
    let graphs = passes
        .iter()
        .map(|(name, json)| {
            hybrid::module_graph(json)
                .map(|g| (name.clone(), g))
                .map_err(|e| e.context(format!("pass {name:?}")))
        })
        .collect::<Result<_>>()?;
    hybrid::build(spec_json, &graphs, exists, spec_path)
}

/// A merged graph and what the overlay named that the code does not have.
#[derive(Debug, Clone)]
pub struct OverlayOutcome {
    /// The merged graph, as the same JSON `component -f json` prints.
    pub json: String,
    /// Stale findings (atoms-and-overlay.md §4); empty when the overlay
    /// applies cleanly.
    pub stale: Vec<String>,
}

/// Merge an overlay of planned parts into a component graph's JSON
/// (`docs/plans/impl/atoms-and-overlay.md`). An unreadable graph or overlay is
/// an error; one that reads but names what the code lacks comes back as
/// [`OverlayOutcome::stale`], with everything else still merged.
pub fn overlay_json(graph_json: &str, overlay_json: &str) -> Result<OverlayOutcome> {
    let graph = import::component_graph(graph_json)?;
    let overlay = overlay::parse(overlay_json)?;
    let (merged, stale) = overlay::apply(graph, overlay)?;
    Ok(OverlayOutcome {
        json: merged.to_json(),
        stale,
    })
}

/// Draw a component graph read back from JSON as mermaid, with the same
/// renderer `component -f mermaid` uses. A lens the JSON carries
/// (`stats.highlight`) applies unless `render` brings its own.
pub fn component_diagram_from_json(
    graph_json: &str,
    render: &ComponentRenderOptions,
) -> Result<String> {
    let imported = import::component_graph(graph_json)?;
    let mut render = render.clone();
    if render.highlight.is_none() {
        render.highlight = imported.highlight;
    }
    Ok(component::render_mermaid(&imported.graph, &render))
}

/// Export a change-annotated class graph from two revisions of a file set as JSON.
pub fn json_diff(base: Revision, head: Revision, select: &SelectOptions) -> Result<String> {
    let (base_files, head_files) = select_both(base.files, head.files, select)?;
    let base = parse::parse_files_with_manifests(&base_files, base.manifests)?;
    let head = parse::parse_files_with_manifests(&head_files, head.manifests)?;
    let merged = diff::diff_graphs(&base, &head);
    Ok(export::to_json(&merged))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn pairs(items: &[(&str, &str)]) -> Files {
        items
            .iter()
            .map(|(p, c)| ((*p).to_owned(), (*c).to_owned()))
            .collect()
    }

    /// `pkgs/core` imported by `apps/svc`; the fixture under core's tests is a
    /// package of its own and exists at both revisions.
    fn revision(core_body: &str) -> (Files, Files) {
        let manifests = pairs(&[
            ("pkgs/core/package.json", r#"{"name": "@x/core"}"#),
            (
                "pkgs/core/tests/fixtures/repo/package.json",
                r#"{"name": "fixture"}"#,
            ),
            ("apps/svc/package.json", r#"{"name": "svc"}"#),
        ]);
        let files = pairs(&[
            ("pkgs/core/src/index.ts", core_body),
            (
                "pkgs/core/tests/fixtures/repo/index.ts",
                "export class Fixture {}\n",
            ),
            (
                "apps/svc/src/main.ts",
                "import { Core } from \"@x/core\";\nclass Svc {}\n",
            ),
        ]);
        (files, manifests)
    }

    fn select(exclude: &[&str]) -> SelectOptions {
        SelectOptions {
            exclude: exclude.iter().map(|g| (*g).to_owned()).collect(),
            ..SelectOptions::default()
        }
    }

    fn component_paths(json: &str) -> Vec<String> {
        let value: serde_json::Value = serde_json::from_str(json).unwrap();
        value["components"]
            .as_array()
            .unwrap()
            .iter()
            .map(|c| c["path"].as_str().unwrap().to_owned())
            .collect()
    }

    #[test]
    fn selection_drops_a_component_from_both_revisions() {
        let (base_files, base_manifests) = revision("export class Core {}\n");
        let (head_files, head_manifests) = revision("export class Core { x = 1 }\n");
        let json = component_json_diff(
            &base_files,
            &base_manifests,
            &head_files,
            &head_manifests,
            &select(&["**/tests/fixtures/**"]),
            &DiffView {
                scope: "".to_owned(),

                focus: false,
                zoom: false,
            },
            false,
        )
        .unwrap();
        assert_eq!(component_paths(&json), ["apps/svc", "pkgs/core"]);
        let value: serde_json::Value = serde_json::from_str(&json).unwrap();
        // Absent on both sides: nothing may read as added or removed.
        for c in value["components"].as_array().unwrap() {
            assert_ne!(c["change"], "added");
            assert_ne!(c["change"], "removed");
        }
        assert_eq!(
            value["stats"]["selection"],
            serde_json::json!(["exclude **/tests/fixtures/**", "tests excluded"])
        );
    }

    #[test]
    fn selection_describe_emits_tests_excluded_once() {
        let select = SelectOptions {
            tests: false,
            ..SelectOptions::default()
        };
        assert_eq!(select.describe(), vec!["tests excluded"]);

        let select_with_tests = SelectOptions {
            tests: true,
            ..SelectOptions::default()
        };
        assert!(select_with_tests.describe().is_empty());

        let select_with_exclude = SelectOptions {
            exclude: vec!["apps/**".to_owned()],
            tests: false,
            ..SelectOptions::default()
        };
        assert_eq!(
            select_with_exclude.describe(),
            vec!["exclude apps/**", "tests excluded"]
        );
    }

    #[test]
    fn selector_excludes_test_files_when_tests_is_false_and_includes_when_true() {
        let opts = SelectOptions {
            tests: false,
            ..SelectOptions::default()
        };
        let sel = opts.selector().unwrap();
        assert!(
            !sel.accepts("app/tests/unit/foo.ts"),
            "tests/** must be excluded when tests=false"
        );
        assert!(
            sel.accepts("app/src/main.ts"),
            "non-test source must be accepted when tests=false"
        );

        let opts_tests = SelectOptions {
            tests: true,
            ..SelectOptions::default()
        };
        let sel_tests = opts_tests.selector().unwrap();
        assert!(
            sel_tests.accepts("app/tests/unit/foo.ts"),
            "tests/** must be accepted when tests=true"
        );
    }

    #[test]
    fn selection_runs_before_scope_so_an_excluded_neighbour_is_not_a_boundary() {
        let (base_files, base_manifests) = revision("export class Core {}\n");
        let (head_files, head_manifests) = revision("export class Core { x = 1 }\n");
        let scoped_only = component_json_diff(
            &base_files,
            &base_manifests,
            &head_files,
            &head_manifests,
            &SelectOptions {
                tests: true,
                ..SelectOptions::default()
            },
            &DiffView {
                scope: "pkgs/core".to_owned(),

                focus: false,
                zoom: false,
            },
            false,
        )
        .unwrap();
        assert!(
            component_paths(&scoped_only).contains(&"apps/svc".to_owned()),
            "without a selection svc is kept as core's boundary neighbour"
        );

        let json = component_json_diff(
            &base_files,
            &base_manifests,
            &head_files,
            &head_manifests,
            &SelectOptions {
                tests: true,
                ..select(&["apps/**"])
            },
            &DiffView {
                scope: "pkgs/core".to_owned(),

                focus: false,
                zoom: false,
            },
            false,
        )
        .unwrap();
        let value: serde_json::Value = serde_json::from_str(&json).unwrap();
        assert_eq!(
            component_paths(&json),
            ["pkgs/core", "pkgs/core/tests/fixtures/repo"]
        );
        assert!(value["components"]
            .as_array()
            .unwrap()
            .iter()
            .all(|c| c["boundary"] == false));
        assert_eq!(
            value["edges"].as_array().unwrap().len(),
            0,
            "the edge goes with it"
        );
    }

    /// atoms-and-overlay.md §6: planned parts drawn over the base revision
    /// read exactly as the real diff once the code is written.
    #[test]
    fn an_overlay_draws_the_mermaid_the_real_change_would() {
        let base_manifests = pairs(&[
            ("pkgs/core/package.json", r#"{"name": "@x/core"}"#),
            ("apps/svc/package.json", r#"{"name": "svc"}"#),
        ]);
        let base_files = pairs(&[
            (
                "pkgs/core/src/index.ts",
                "export class Core {\n  run(): void {}\n}\n",
            ),
            (
                "apps/svc/src/main.ts",
                "import { Core } from \"@x/core\";\nexport class Svc {}\n",
            ),
        ]);
        let mut head_manifests = base_manifests.clone();
        head_manifests.push((
            "pkgs/ctl/package.json".into(),
            r#"{"name": "@x/ctl"}"#.into(),
        ));
        let head_files = pairs(&[
            (
                "pkgs/core/src/index.ts",
                "import { Controller } from \"@x/ctl\";\nexport class Core {\n  run(): void { return; }\n}\n",
            ),
            (
                "pkgs/ctl/src/contract.ts",
                "export interface Controller {\n  start(job: string): string;\n}\n",
            ),
            (
                "apps/svc/src/main.ts",
                "import { Core } from \"@x/core\";\nexport class Svc {}\n",
            ),
        ]);
        let base = component::build(&base_files, &base_manifests, &[]).unwrap();
        let head = component::build(&head_files, &head_manifests, &[]).unwrap();
        let opts = ComponentRenderOptions::default();
        let real = component::render_mermaid(&component::diff(&base, &head), &opts);

        let overlay = r#"{
          "add": {
            "components": [{"path": "pkgs/ctl", "name": "@x/ctl", "files": ["pkgs/ctl/src/contract.ts"]}],
            "classes": [{"qualified": "pkgs.ctl.src.contract.Controller", "component": "pkgs/ctl",
                         "file": "pkgs/ctl/src/contract.ts", "annotation": "interface"}],
            "edges": [{"from": "pkgs/core", "to": "pkgs/ctl"}]
          },
          "modify": [{"class": "pkgs.core.src.index.Core", "members": ["run"]}]
        }"#;
        let merged = overlay_json(&component::to_json(&base, true), overlay).unwrap();
        assert!(merged.stale.is_empty(), "{:?}", merged.stale);
        let planned = component_diagram_from_json(&merged.json, &opts).unwrap();
        assert!(planned.contains(&palette::mermaid_classdefs()));
        assert_eq!(planned, real);
    }

    #[test]
    fn class_diff_selection_that_filters_everything_is_an_error() {
        let base = pairs(&[("app.py", "class A: ...\n")]);
        let head = pairs(&[("app.py", "class B: ...\n")]);
        let err = json_diff(
            Revision {
                files: &base,
                manifests: &[],
            },
            Revision {
                files: &head,
                manifests: &[],
            },
            &select(&["app.py"]),
        )
        .unwrap_err();
        assert!(err.to_string().contains("selection"), "{err}");
        // Two genuinely empty sides are the caller's case to report, not ours.
        let none = Revision {
            files: &[],
            manifests: &[],
        };
        let also_none = Revision {
            files: &[],
            manifests: &[],
        };
        assert!(json_diff(none, also_none, &select(&["app.py"])).is_ok());
    }
}
