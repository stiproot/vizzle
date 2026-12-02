//! Gitignore-aware source file discovery.

use std::path::Path;

use anyhow::{Context, Result};
use globset::{Glob, GlobSet, GlobSetBuilder};
use ignore::WalkBuilder;

use crate::model::Language;

fn build_globset(patterns: &[String]) -> Result<Option<GlobSet>> {
    if patterns.is_empty() {
        return Ok(None);
    }
    let mut builder = GlobSetBuilder::new();
    for pattern in patterns {
        builder.add(Glob::new(pattern).with_context(|| format!("invalid glob `{pattern}`"))?);
    }
    Ok(Some(builder.build()?))
}

/// Collect `(relative_path, contents)` for package manifests under `root`,
/// respecting .gitignore (so vendored trees like node_modules stay out).
pub fn collect_manifests(root: &Path) -> Result<Vec<(String, String)>> {
    let mut manifests = Vec::new();
    for entry in WalkBuilder::new(root).hidden(true).build() {
        let entry = entry?;
        if !entry.file_type().is_some_and(|t| t.is_file()) {
            continue;
        }
        let Some(name) = entry.path().file_name().and_then(|n| n.to_str()) else {
            continue;
        };
        if !crate::component::MANIFEST_NAMES.contains(&name) {
            continue;
        }
        let rel = entry
            .path()
            .strip_prefix(root)
            .unwrap_or(entry.path())
            .to_string_lossy()
            .replace('\\', "/");
        match std::fs::read_to_string(entry.path()) {
            Ok(contents) => manifests.push((rel, contents)),
            Err(_) => continue,
        }
    }
    manifests.sort();
    Ok(manifests)
}

/// The file-selection rules shared by every entry point: language, then
/// include globs, then exclude globs. One matcher rather than one per entry
/// point, so a glob means the same thing on `component`, `class`, `doc` and
/// `diff` — the diff learns nothing about globs of its own.
///
/// Sharing the matcher is necessary but not sufficient for that promise: the
/// commands do not all hand it the same kind of path. See [`Self::scope`].
pub struct Selector {
    include: Option<GlobSet>,
    exclude: Option<GlobSet>,
    langs: Vec<Language>,
    /// A prefix under which a path is ALSO matched with the prefix removed.
    ///
    /// Matching the repo-relative path alone is not enough to make a glob mean
    /// one thing everywhere, because the commands do not all see repo-relative
    /// paths. A walk is rooted at the path the user names, so
    /// `component harness/kikimora` yields `tests/...`. A component diff cannot
    /// be rooted there — an edge's existence depends on files the change never
    /// touched, so it collects the whole repository and yields
    /// `harness/kikimora/tests/...`. Without this, `-E 'tests/**'` filters on
    /// `component` and silently does nothing on `diff`.
    scope: Option<String>,
}

impl Selector {
    pub fn new(include: &[String], exclude: &[String], langs: &[Language]) -> Result<Self> {
        Ok(Self {
            include: build_globset(include)?,
            exclude: build_globset(exclude)?,
            langs: langs.to_vec(),
            scope: None,
        })
    }

    /// Also match paths relative to `scope`, so a glob written for
    /// `component <scope>` means the same on `diff <scope>`.
    pub fn within_scope(mut self, scope: &str) -> Self {
        let trimmed = scope.trim_matches('/');
        self.scope = (!trimmed.is_empty()).then(|| format!("{trimmed}/"));
        self
    }

    /// Every spelling of `rel` a user's glob may reasonably be written against.
    fn spellings<'a>(&'a self, rel: &'a str) -> impl Iterator<Item = &'a str> {
        let scoped = self
            .scope
            .as_deref()
            .and_then(|prefix| rel.strip_prefix(prefix));
        std::iter::once(rel).chain(scoped)
    }

    /// True when `rel` is a supported source file the rules let through.
    pub fn accepts(&self, rel: &str) -> bool {
        let Some(lang) = Language::from_path(rel) else {
            return false;
        };
        if !self.langs.is_empty() && !self.langs.contains(&lang) {
            return false;
        }
        if lang == Language::Go && !go_builds(rel) {
            return false;
        }
        if let Some(include) = &self.include {
            if !self.spellings(rel).any(|p| include.is_match(p)) {
                return false;
            }
        }
        if let Some(exclude) = &self.exclude {
            // Excluded under any spelling means excluded: someone who asked not
            // to see a tree should not have to work out which base we matched.
            if self.spellings(rel).any(|p| exclude.is_match(p)) {
                return false;
            }
        }
        true
    }

    /// Keep the `(relative_path, contents)` pairs the rules let through.
    pub fn filter(&self, files: &[(String, String)]) -> Vec<(String, String)> {
        files
            .iter()
            .filter(|(rel, _)| self.accepts(rel))
            .cloned()
            .collect()
    }
}

/// Whether the Go tool would build a file at this path: never under `vendor/`
/// or a `testdata/` directory, nor a file or directory whose name starts with
/// `_` or `.` (docs/languages/go.md §1). These are the toolchain's rules, so they
/// apply even to checked-in files, as Rust's `target/` exclusion does.
fn go_builds(rel: &str) -> bool {
    !rel.split('/').any(|part| {
        part == "vendor" || part == "testdata" || part.starts_with('_') || part.starts_with('.')
    })
}

/// Collect `(relative_path, contents)` for supported source files under `root`,
/// respecting .gitignore. `include`/`exclude` are glob patterns matched against
/// the relative path; `langs` (empty = all) restricts languages. `root` may be
/// a single file as well as a directory — a scope that names one file diagrams
/// that file, and a walk does not descend into a file.
pub fn collect_files(
    root: &Path,
    include: &[String],
    exclude: &[String],
    langs: &[Language],
) -> Result<Vec<(String, String)>> {
    let selector = Selector::new(include, exclude, langs)?;

    // A file root yields the file itself, keyed by its own name as a walk from
    // its parent would key it, so language detection and every selection rule
    // behave exactly as they do for a walked file.
    if root.is_file() {
        let rel = root
            .file_name()
            .and_then(|n| n.to_str())
            .unwrap_or_default()
            .to_owned();
        if !selector.accepts(&rel) {
            return Ok(Vec::new());
        }
        return Ok(match std::fs::read_to_string(root) {
            Ok(contents) => vec![(rel, contents)],
            Err(_) => Vec::new(),
        });
    }

    let mut files = Vec::new();
    for entry in WalkBuilder::new(root).hidden(true).build() {
        let entry = entry?;
        if !entry.file_type().is_some_and(|t| t.is_file()) {
            continue;
        }
        let rel = entry
            .path()
            .strip_prefix(root)
            .unwrap_or(entry.path())
            .to_string_lossy()
            .replace('\\', "/");
        if !selector.accepts(&rel) {
            continue;
        }
        match std::fs::read_to_string(entry.path()) {
            Ok(contents) => files.push((rel, contents)),
            Err(_) => continue, // non-UTF8 or unreadable: skip
        }
    }
    files.sort();
    Ok(files)
}

/// Why include globs that kept nothing are an error, worded for the reader
/// who wrote them. `available` is how many sources the tree has without the
/// include globs; `selects` says whether a candidate glob would select any, so
/// only a suggestion that works is offered.
///
/// The usual cause is a glob spelled from the repository root (or as an
/// absolute path) while the walk starts at a subdirectory, so a glob that
/// spells the root's own path before the part that matters gets the stripped
/// spelling as a suggestion.
pub(crate) fn include_matched_nothing(
    root: &Path,
    include: &[String],
    available: usize,
    selects: impl Fn(&str) -> bool,
) -> String {
    let shown = root.display();
    let mut message = format!(
        "the include globs ({}) match none of the {available} source files under {shown}: \
         include globs are matched against paths relative to {shown}, not against absolute \
         paths or paths from the repository root",
        include.join(", ")
    );
    let suggestions: Vec<String> = include
        .iter()
        .filter_map(|glob| glob_relative_to_root(root, glob))
        .filter(|glob| selects(glob))
        .collect();
    if !suggestions.is_empty() {
        message.push_str(&format!("; did you mean {}?", suggestions.join(", ")));
    }
    message
}

/// `glob` respelled relative to `root`: an absolute glob under the root loses
/// the root's path (`/repo/apps/api/src/**` → `src/**`), and a relative one
/// loses the leading segments that repeat the end of the root's path
/// (`apps/api/src/**` under `…/apps/api` → `src/**`). None when neither
/// applies or nothing would be left.
fn glob_relative_to_root(root: &Path, glob: &str) -> Option<String> {
    let absolute = root.canonicalize().unwrap_or_else(|_| root.to_path_buf());
    let stripped = if glob.starts_with('/') {
        [absolute.as_path(), root]
            .iter()
            .find_map(|base| glob.strip_prefix(&format!("{}/", base.display())))
            .map(str::to_owned)
    } else {
        let tail: Vec<String> = absolute
            .components()
            .filter_map(|c| match c {
                std::path::Component::Normal(part) => Some(part.to_string_lossy().into_owned()),
                _ => None,
            })
            .collect();
        let segments: Vec<&str> = glob.trim_start_matches("./").split('/').collect();
        // The longest repeat first, so `a/b/x` under `…/a/b` strips both segments.
        (1..segments.len())
            .rev()
            .find(|&n| {
                n <= tail.len()
                    && segments[..n]
                        .iter()
                        .zip(&tail[tail.len() - n..])
                        .all(|(segment, part)| *segment == part)
            })
            .map(|n| segments[n..].join("/"))
    };
    stripped.filter(|rest| !rest.trim_matches('/').is_empty())
}

#[cfg(test)]
mod include_hint_tests {
    use super::*;

    // Paths that do not exist: the hint falls back to the root as spelled.
    const ROOT: &str = "/no/such/checkout/apps/api";

    fn message(glob: &str) -> String {
        include_matched_nothing(Path::new(ROOT), &[glob.to_owned()], 3, |_| true)
    }

    #[test]
    fn a_glob_spelled_from_the_repository_root_gets_the_stripped_spelling() {
        let message = message("apps/api/src/**");
        assert!(
            message.contains("relative to /no/such/checkout/apps/api"),
            "{message}"
        );
        assert!(message.ends_with("did you mean src/**?"), "{message}");
    }

    #[test]
    fn an_absolute_glob_under_the_root_gets_the_relative_spelling() {
        let message = message("/no/such/checkout/apps/api/src/**");
        assert!(message.ends_with("did you mean src/**?"), "{message}");
    }

    #[test]
    fn a_glob_that_repeats_nothing_gets_no_suggestion() {
        let message = message("lib/**");
        assert!(!message.contains("did you mean"), "{message}");
        assert!(message.contains("none of the 3 source files"), "{message}");
    }

    #[test]
    fn a_glob_that_is_only_the_root_gets_no_empty_suggestion() {
        // `apps/api/` would strip to "" and `api` has nothing after the root.
        for glob in ["apps/api/", "api", "/no/such/checkout/apps/api/"] {
            assert_eq!(glob_relative_to_root(Path::new(ROOT), glob), None, "{glob}");
            assert!(!message(glob).contains("did you mean"), "{glob}");
        }
    }

    #[test]
    fn a_suggestion_that_selects_nothing_is_not_offered() {
        let message = include_matched_nothing(
            Path::new(ROOT),
            &["apps/api/nowhere/**".to_owned()],
            3,
            |_| false,
        );
        assert!(!message.contains("did you mean"), "{message}");
    }
}

#[cfg(test)]
mod scope_tests {
    use super::*;

    fn excluding(pattern: &str) -> Selector {
        Selector::new(&[], &[pattern.to_owned()], &[]).unwrap()
    }

    #[test]
    fn a_scope_relative_glob_filters_a_repo_relative_path() {
        // The acceptance criterion: the glob a user writes for
        // `component harness/kikimora` must mean the same on
        // `diff harness/kikimora`, whose paths are repo-relative.
        let s = excluding("tests/fixtures/**").within_scope("harness/kikimora");
        assert!(!s.accepts("harness/kikimora/tests/fixtures/repo/a.py"));
        assert!(s.accepts("harness/kikimora/src/a.py"));
    }

    #[test]
    fn the_repo_relative_spelling_still_works() {
        let s = excluding("harness/kikimora/tests/**").within_scope("harness/kikimora");
        assert!(!s.accepts("harness/kikimora/tests/fixtures/repo/a.py"));
    }

    #[test]
    fn a_scope_relative_glob_does_not_reach_outside_the_scope() {
        // Stripping the prefix must not turn a scoped glob into a loose one.
        let s = excluding("tests/fixtures/**").within_scope("harness/kikimora");
        assert!(s.accepts("other/tests/fixtures/repo/a.py"));
    }

    #[test]
    fn without_a_scope_only_the_repo_relative_spelling_matches() {
        let s = excluding("tests/fixtures/**").within_scope("");
        assert!(s.accepts("harness/kikimora/tests/fixtures/repo/a.py"));
        assert!(!s.accepts("tests/fixtures/repo/a.py"));
    }

    #[test]
    fn an_include_glob_gets_the_same_two_spellings() {
        let s = Selector::new(&["src/**".to_owned()], &[], &[])
            .unwrap()
            .within_scope("harness/kikimora");
        assert!(s.accepts("harness/kikimora/src/a.py"));
        assert!(!s.accepts("harness/kikimora/tests/a.py"));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn pairs(items: &[&str]) -> Vec<(String, String)> {
        items
            .iter()
            .map(|p| ((*p).to_owned(), String::new()))
            .collect()
    }

    fn paths(files: &[(String, String)]) -> Vec<&str> {
        files.iter().map(|(p, _)| p.as_str()).collect()
    }

    #[test]
    fn selector_applies_lang_then_include_then_exclude() {
        let files = pairs(&[
            "apps/svc/main.ts",
            "packages/core/index.ts",
            "packages/core/tests/fixtures/repo/index.ts",
            "tools/script.py",
            "README.md",
        ]);
        let all = Selector::new(&[], &[], &[]).unwrap();
        assert_eq!(
            paths(&all.filter(&files)),
            [
                "apps/svc/main.ts",
                "packages/core/index.ts",
                "packages/core/tests/fixtures/repo/index.ts",
                "tools/script.py",
            ],
            "unsupported files drop even with no rules"
        );

        let excluded = Selector::new(&[], &["**/tests/fixtures/**".to_owned()], &[]).unwrap();
        assert_eq!(
            paths(&excluded.filter(&files)),
            [
                "apps/svc/main.ts",
                "packages/core/index.ts",
                "tools/script.py"
            ]
        );

        let included = Selector::new(&["packages/**".to_owned()], &[], &[]).unwrap();
        assert_eq!(
            paths(&included.filter(&files)),
            [
                "packages/core/index.ts",
                "packages/core/tests/fixtures/repo/index.ts"
            ]
        );

        let python = Selector::new(&[], &[], &[Language::Python]).unwrap();
        assert_eq!(paths(&python.filter(&files)), ["tools/script.py"]);
    }

    #[test]
    fn selector_rejects_an_invalid_glob() {
        assert!(Selector::new(&["[".to_owned()], &[], &[]).is_err());
    }
}
