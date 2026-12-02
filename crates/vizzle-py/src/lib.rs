//! Python bindings for vizzle-core.

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use ::vizzle_core as vc;
use vc::{ComponentRenderOptions, Grouping, RenderOptions, SelectOptions};

/// The languages vizzle parses, by selector name, for the CLI's `-l` choices:
/// the core owns the list, so a new language reaches every flag at once.
#[pyfunction]
fn languages() -> Vec<&'static str> {
    vc::model::Language::ALL.iter().map(|l| l.name()).collect()
}

/// The globs that define a test source file, for the CLI's `--stats`.
#[pyfunction]
fn default_test_globs() -> Vec<String> {
    vc::default_test_globs()
        .iter()
        .map(|g| (*g).to_owned())
        .collect()
}

// A `ValueError` subclass, so every existing `except ValueError` still holds
// and a caller that diagrams many scopes can tell this one apart.
pyo3::create_exception!(_core, EmptySelectionError, PyValueError);

fn to_py_err(err: anyhow::Error) -> PyErr {
    if err.downcast_ref::<vc::EmptySelection>().is_some() {
        return EmptySelectionError::new_err(format!("{err:#}"));
    }
    PyValueError::new_err(format!("{err:#}"))
}

fn selection(
    include: Vec<String>,
    exclude: Vec<String>,
    tests: bool,
    langs: Vec<String>,
    splits: Vec<String>,
) -> SelectOptions {
    SelectOptions {
        include,
        exclude,
        tests,
        langs,
        splits,
    }
}

#[allow(clippy::too_many_arguments)]
fn options(
    show_members: bool,
    show_modules: bool,
    grouping: &str,
    include_externals: bool,
    direction: Option<String>,
    title: Option<String>,
) -> PyResult<RenderOptions> {
    Ok(RenderOptions {
        show_members,
        show_modules,
        grouping: Grouping::parse(grouping).map_err(PyValueError::new_err)?,
        component_of: Default::default(),
        changed_members_only: false,
        show_files: false,
        params: vc::Params::Typed,
        highlight: None,
        include_externals,
        direction,
        title,
    })
}

/// Render a Mermaid class diagram for all supported sources under `root`.
#[pyfunction]
#[pyo3(signature = (
    root,
    *,
    include = vec![],
    exclude = vec![],
    tests = false,
    langs = vec![],
    splits = vec![],
    highlight = vec![],
    around = vec![],
    depth = 1,
    show_members = true,
    show_modules = false,
    grouping = "none",
    include_externals = false,
    direction = None,
    title = None,
))]
#[allow(clippy::too_many_arguments)]
fn class_diagram_from_dir(
    root: &str,
    include: Vec<String>,
    exclude: Vec<String>,
    tests: bool,
    langs: Vec<String>,
    splits: Vec<String>,
    highlight: Vec<String>,
    around: Vec<String>,
    depth: usize,
    show_members: bool,
    show_modules: bool,
    grouping: &str,
    include_externals: bool,
    direction: Option<String>,
    title: Option<String>,
) -> PyResult<String> {
    let select = SelectOptions {
        include,
        exclude,
        tests,
        langs,
        splits,
    };
    let render = options(
        show_members,
        show_modules,
        grouping,
        include_externals,
        direction,
        title,
    )?;
    vc::diagram_from_dir(
        std::path::Path::new(root),
        &select,
        &render,
        &lens(highlight, around, depth),
    )
    .map_err(to_py_err)
}

/// Render a Mermaid class diagram from `(relative_path, contents)` pairs.
#[pyfunction]
#[pyo3(signature = (
    files,
    *,
    show_members = true,
    show_modules = false,
    grouping = "none",
    include_externals = false,
    direction = None,
    title = None,
))]
fn class_diagram_from_files(
    files: Vec<(String, String)>,
    show_members: bool,
    show_modules: bool,
    grouping: &str,
    include_externals: bool,
    direction: Option<String>,
    title: Option<String>,
) -> PyResult<String> {
    let render = options(
        show_members,
        show_modules,
        grouping,
        include_externals,
        direction,
        title,
    )?;
    vc::diagram_from_files(&files, &render).map_err(to_py_err)
}

/// Render a change-highlighted diagram from base/head revisions of a file set.
#[pyfunction]
#[pyo3(signature = (
    base_files,
    head_files,
    *,
    base_manifests = vec![],
    head_manifests = vec![],
    include = vec![],
    exclude = vec![],
    tests = false,
    langs = vec![],
    show_members = true,
    show_modules = false,
    grouping = "none",
    include_externals = false,
    direction = None,
    title = None,
))]
#[allow(clippy::too_many_arguments)]
fn class_diagram_diff(
    base_files: Vec<(String, String)>,
    head_files: Vec<(String, String)>,
    base_manifests: Vec<(String, String)>,
    head_manifests: Vec<(String, String)>,
    include: Vec<String>,
    exclude: Vec<String>,
    tests: bool,
    langs: Vec<String>,
    show_members: bool,
    show_modules: bool,
    grouping: &str,
    include_externals: bool,
    direction: Option<String>,
    title: Option<String>,
) -> PyResult<(String, String, Option<String>)> {
    let render = options(
        show_members,
        show_modules,
        grouping,
        include_externals,
        direction,
        title,
    )?;
    let select = selection(include, exclude, tests, langs, vec![]);
    let diagram = vc::diff_diagram(
        vc::Revision {
            files: &base_files,
            manifests: &base_manifests,
        },
        vc::Revision {
            files: &head_files,
            manifests: &head_manifests,
        },
        &select,
        &render,
    )
    .map_err(to_py_err)?;
    Ok(diff_pair(diagram))
}

/// `(mermaid, verdict_json, zoom)`: the diagram, its verdict and the optional
/// class-level zoom, as the CLI wants them. The verdict is the change counts
/// plus `edges` (the edge counts alone), `omitted` (components a focus pass
/// left out) and `zoomClasses`.
fn diff_pair(diagram: vc::DiffDiagram) -> (String, String, Option<String>) {
    let mut verdict = vc::export::change_counts_json(&diagram.changes);
    verdict["edges"] = vc::export::change_counts_json(&diagram.edge_changes);
    verdict["omitted"] = diagram.omitted.into();
    verdict["zoomClasses"] = diagram.zoom_classes.into();
    (diagram.mermaid, verdict.to_string(), diagram.zoom)
}

fn diff_view(scope: Option<String>, focus: bool, zoom: bool) -> vc::DiffView {
    vc::DiffView {
        scope: scope.unwrap_or_default(),
        focus,
        zoom,
    }
}

fn component_options(
    group: bool,
    weights: bool,
    include_externals: bool,
    direction: Option<String>,
    title: Option<String>,
) -> ComponentRenderOptions {
    ComponentRenderOptions {
        group,
        weights,
        include_externals,
        direction,
        title,
        highlight: None,
    }
}

fn lens(highlight: Vec<String>, around: Vec<String>, depth: usize) -> vc::Lens {
    vc::Lens {
        highlight,
        around,
        depth,
    }
}

/// Render a Mermaid component diagram (modules + dependency edges) for `root`.
#[pyfunction]
#[pyo3(signature = (
    root,
    *,
    include = vec![],
    exclude = vec![],
    tests = false,
    langs = vec![],
    splits = vec![],
    highlight = vec![],
    around = vec![],
    depth = 1,
    group = true,
    weights = false,
    include_externals = false,
    direction = None,
    title = None,
))]
#[allow(clippy::too_many_arguments)]
fn component_diagram_from_dir(
    root: &str,
    include: Vec<String>,
    exclude: Vec<String>,
    tests: bool,
    langs: Vec<String>,
    splits: Vec<String>,
    highlight: Vec<String>,
    around: Vec<String>,
    depth: usize,
    group: bool,
    weights: bool,
    include_externals: bool,
    direction: Option<String>,
    title: Option<String>,
) -> PyResult<String> {
    let select = SelectOptions {
        include,
        exclude,
        tests,
        langs,
        splits,
    };
    let render = component_options(group, weights, include_externals, direction, title);
    vc::component_diagram_from_dir(
        std::path::Path::new(root),
        &select,
        &render,
        &lens(highlight, around, depth),
    )
    .map_err(to_py_err)
}

/// Export the component graph under `root` as JSON (for external renderers).
#[pyfunction]
#[pyo3(signature = (root, *, include = vec![], exclude = vec![], tests = false, langs = vec![], splits = vec![], classes = true, highlight = vec![], around = vec![], depth = 1))]
#[allow(clippy::too_many_arguments)]
fn component_json_from_dir(
    root: &str,
    include: Vec<String>,
    exclude: Vec<String>,
    tests: bool,
    langs: Vec<String>,
    splits: Vec<String>,
    classes: bool,
    highlight: Vec<String>,
    around: Vec<String>,
    depth: usize,
) -> PyResult<String> {
    let select = SelectOptions {
        include,
        exclude,
        tests,
        langs,
        splits,
    };
    vc::component_json_from_dir(
        std::path::Path::new(root),
        &select,
        classes,
        &lens(highlight, around, depth),
    )
    .map_err(to_py_err)
}

/// Render a change-highlighted component diagram from two full revisions.
/// Both sides take the complete source file set plus the manifest files.
#[pyfunction]
#[pyo3(signature = (
    base_files,
    base_manifests,
    head_files,
    head_manifests,
    *,
    include = vec![],
    exclude = vec![],
    tests = false,
    langs = vec![],
    splits = vec![],
    focus = false,
    zoom = false,
    group = true,
    weights = false,
    include_externals = false,
    direction = None,
    title = None,
    scope = None,
))]
#[allow(clippy::too_many_arguments)]
fn component_diagram_diff(
    base_files: Vec<(String, String)>,
    base_manifests: Vec<(String, String)>,
    head_files: Vec<(String, String)>,
    head_manifests: Vec<(String, String)>,
    include: Vec<String>,
    exclude: Vec<String>,
    tests: bool,
    langs: Vec<String>,
    splits: Vec<String>,
    focus: bool,
    zoom: bool,
    group: bool,
    weights: bool,
    include_externals: bool,
    direction: Option<String>,
    title: Option<String>,
    scope: Option<String>,
) -> PyResult<(String, String, Option<String>)> {
    let render = component_options(group, weights, include_externals, direction, title);
    let select = selection(include, exclude, tests, langs, splits);
    let view = diff_view(scope, focus, zoom);
    let diagram = vc::component_diff_diagram(
        &base_files,
        &base_manifests,
        &head_files,
        &head_manifests,
        &select,
        &view,
        &render,
    )
    .map_err(to_py_err)?;
    Ok(diff_pair(diagram))
}

/// Export a change-annotated component graph from two full revisions as JSON.
#[pyfunction]
#[pyo3(signature = (
    base_files,
    base_manifests,
    head_files,
    head_manifests,
    *,
    include = vec![],
    exclude = vec![],
    tests = false,
    langs = vec![],
    splits = vec![],
    focus = false,
    classes = true,
    scope = None,
))]
#[allow(clippy::too_many_arguments)]
fn component_json_diff(
    base_files: Vec<(String, String)>,
    base_manifests: Vec<(String, String)>,
    head_files: Vec<(String, String)>,
    head_manifests: Vec<(String, String)>,
    include: Vec<String>,
    exclude: Vec<String>,
    tests: bool,
    langs: Vec<String>,
    splits: Vec<String>,
    focus: bool,
    classes: bool,
    scope: Option<String>,
) -> PyResult<String> {
    let select = selection(include, exclude, tests, langs, splits);
    let view = diff_view(scope, focus, false);
    vc::component_json_diff(
        &base_files,
        &base_manifests,
        &head_files,
        &head_manifests,
        &select,
        &view,
        classes,
    )
    .map_err(to_py_err)
}

/// Render a curated diagram from a `gen:c4-code` manifest and the sources under `root`.
#[pyfunction]
#[pyo3(signature = (root, manifest, *, include = vec![], exclude = vec![], tests = false, langs = vec![]))]
fn curated_diagram_from_dir(
    root: &str,
    manifest: &str,
    include: Vec<String>,
    exclude: Vec<String>,
    tests: bool,
    langs: Vec<String>,
) -> PyResult<String> {
    let select = SelectOptions {
        include,
        exclude,
        tests,
        langs,
        splits: vec![],
    };
    vc::curated_from_dir(std::path::Path::new(root), &select, manifest).map_err(to_py_err)
}

/// The diff palette as CSS custom properties, for inlining into an HTML page.
/// Keeps the HTML views on the same colors as the Mermaid renderer.
#[pyfunction]
fn diff_palette_css() -> String {
    vc::palette::css_variables()
}

/// The sequence-diagram block tints as `(name, meaning, rgba)`.
#[pyfunction]
fn sequence_tints() -> Vec<(String, String, String)> {
    vc::palette::SEQUENCE_TINTS
        .iter()
        .map(|t| (t.name.to_owned(), t.meaning.to_owned(), t.rgba()))
        .collect()
}

/// The diff `classDef` block, for a hand-drawn flowchart that should match vizzle's.
#[pyfunction]
fn diff_classdefs() -> String {
    vc::palette::mermaid_classdefs()
}

/// The diff colours as `(class name, style properties)`, for a hand-drawn
/// class diagram's `style <id> <properties>` lines.
#[pyfunction]
fn diff_class_styles() -> Vec<(String, String)> {
    vc::palette::class_styles()
}

/// Export the class graph under `root` as JSON (for external renderers).
#[pyfunction]
#[pyo3(signature = (root, *, include = vec![], exclude = vec![], tests = false, langs = vec![], highlight = vec![], around = vec![], depth = 1))]
#[allow(clippy::too_many_arguments)]
fn graph_json_from_dir(
    root: &str,
    include: Vec<String>,
    exclude: Vec<String>,
    tests: bool,
    langs: Vec<String>,
    highlight: Vec<String>,
    around: Vec<String>,
    depth: usize,
) -> PyResult<String> {
    let select = SelectOptions {
        include,
        exclude,
        tests,
        langs,
        splits: vec![],
    };
    vc::json_from_dir(
        std::path::Path::new(root),
        &select,
        &lens(highlight, around, depth),
    )
    .map_err(to_py_err)
}

/// Export a change-annotated class graph from base/head revisions as JSON.
#[pyfunction]
#[pyo3(signature = (base_files, head_files, *, base_manifests = vec![], head_manifests = vec![], include = vec![], exclude = vec![], tests = false, langs = vec![]))]
#[allow(clippy::too_many_arguments)]
fn graph_json_diff(
    base_files: Vec<(String, String)>,
    head_files: Vec<(String, String)>,
    base_manifests: Vec<(String, String)>,
    head_manifests: Vec<(String, String)>,
    include: Vec<String>,
    exclude: Vec<String>,
    tests: bool,
    langs: Vec<String>,
) -> PyResult<String> {
    let select = selection(include, exclude, tests, langs, vec![]);
    vc::json_diff(
        vc::Revision {
            files: &base_files,
            manifests: &base_manifests,
        },
        vc::Revision {
            files: &head_files,
            manifests: &head_manifests,
        },
        &select,
    )
    .map_err(to_py_err)
}

/// Merge an overlay of planned parts into a component graph's JSON:
/// `(merged_json, stale_findings)`. Raises on an unreadable graph or overlay.
#[pyfunction]
fn overlay_json(graph: &str, overlay: &str) -> PyResult<(String, Vec<String>)> {
    let outcome = vc::overlay_json(graph, overlay).map_err(to_py_err)?;
    Ok((outcome.json, outcome.stale))
}

/// Render a component graph read back from JSON as a Mermaid diagram.
#[pyfunction]
#[pyo3(signature = (graph, *, group = true, weights = false, include_externals = false, direction = None, title = None))]
fn component_diagram_from_json(
    graph: &str,
    group: bool,
    weights: bool,
    include_externals: bool,
    direction: Option<String>,
    title: Option<String>,
) -> PyResult<String> {
    let render = component_options(group, weights, include_externals, direction, title);
    vc::component_diagram_from_json(graph, &render).map_err(to_py_err)
}

/// A pass table as Python sees it: `({name: args}, notes)`.
type PassTablePy = (std::collections::BTreeMap<String, Vec<String>>, Vec<String>);

/// Read a hybrid pass table's text: `({name: args}, notes)`. Raises on a
/// table that cannot be read.
#[pyfunction]
fn hybrid_pass_table(text: &str) -> PyResult<PassTablePy> {
    let table = vc::hybrid_pass_table(text).map_err(to_py_err)?;
    Ok((table.passes, table.notes))
}

/// The passes a hybrid spec needs, in its order, checked against the pass
/// table's text (`None` = no table). Raises on a spec or table that cannot be
/// read, or a pass the table does not define.
#[pyfunction]
#[pyo3(signature = (spec_text, table_text=None))]
fn hybrid_spec_passes(spec_text: &str, table_text: Option<&str>) -> PyResult<Vec<String>> {
    vc::hybrid_spec_passes(spec_text, table_text).map_err(to_py_err)
}

/// Build one hybrid picture: `(svg | None, findings, width, height)`.
/// `exists(path)` is called for every path the spec cites; a call that raises
/// counts as "not in the tree", so the path is reported, never skipped.
/// Raises on a spec that cannot be read.
#[pyfunction]
fn hybrid_svg(
    spec_json: &str,
    passes: std::collections::BTreeMap<String, String>,
    exists: Bound<'_, PyAny>,
    spec_path: &str,
) -> PyResult<(Option<String>, Vec<String>, f64, f64)> {
    let exists = |path: &str| -> bool {
        exists
            .call1((path,))
            .and_then(|v| v.is_truthy())
            .unwrap_or(false)
    };
    let built = vc::hybrid_svg(spec_json, &passes, &exists, spec_path).map_err(to_py_err)?;
    Ok((built.svg, built.findings, built.width, built.height))
}

#[pymodule]
#[pyo3(name = "_core")]
fn vizzle_core_module(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add(
        "EmptySelectionError",
        m.py().get_type::<EmptySelectionError>(),
    )?;
    m.add_function(wrap_pyfunction!(class_diagram_from_dir, m)?)?;
    m.add_function(wrap_pyfunction!(class_diagram_from_files, m)?)?;
    m.add_function(wrap_pyfunction!(class_diagram_diff, m)?)?;
    m.add_function(wrap_pyfunction!(component_diagram_from_dir, m)?)?;
    m.add_function(wrap_pyfunction!(component_json_from_dir, m)?)?;
    m.add_function(wrap_pyfunction!(component_diagram_diff, m)?)?;
    m.add_function(wrap_pyfunction!(component_json_diff, m)?)?;
    m.add_function(wrap_pyfunction!(curated_diagram_from_dir, m)?)?;
    m.add_function(wrap_pyfunction!(diff_palette_css, m)?)?;
    m.add_function(wrap_pyfunction!(sequence_tints, m)?)?;
    m.add_function(wrap_pyfunction!(default_test_globs, m)?)?;
    m.add_function(wrap_pyfunction!(languages, m)?)?;
    m.add_function(wrap_pyfunction!(diff_classdefs, m)?)?;
    m.add_function(wrap_pyfunction!(diff_class_styles, m)?)?;
    m.add_function(wrap_pyfunction!(graph_json_from_dir, m)?)?;
    m.add_function(wrap_pyfunction!(graph_json_diff, m)?)?;
    m.add_function(wrap_pyfunction!(overlay_json, m)?)?;
    m.add_function(wrap_pyfunction!(component_diagram_from_json, m)?)?;
    m.add_function(wrap_pyfunction!(hybrid_svg, m)?)?;
    m.add_function(wrap_pyfunction!(hybrid_pass_table, m)?)?;
    m.add_function(wrap_pyfunction!(hybrid_spec_passes, m)?)?;
    m.add("__version__", env!("CARGO_PKG_VERSION"))?;
    Ok(())
}
