# Fractal reference

## Plan your own project

Run from the project checkout root. No graph file or placement policy is needed to see dependencies.

```sh
fractal scan
fractal scan auto web
fractal scan web
fractal detect web
fractal scan typescript web
fractal scan python backend
fractal scan ruby backend
fractal scan terraform infra
```

An explicit language report contains `graph`, `preview` (moves and reasons files stay put), and `diagnostics`.

Use `fractal scan --format markdown > placement.md` to share a read-only summary. Check diagnostics and remove any private paths before sharing. Omit `--format` for the full JSON report, including pinned files and detailed analysis.

TypeScript and JavaScript scans need the [compiler install](../README.md#install). Fractal uses `tsconfig.json` or, if absent, `jsconfig.json`. A directory with `next.config.*` can also be scanned with default import settings.

Python reads source syntax without importing it. It recognizes a flat checkout or a conventional `src/` layout; repeat `--source-root` for nonstandard layouts. Scan paths, including source roots and policy entries, are relative to the project checkout.

Code scans index references in tests as well as production files, but tests are observers: their references do not decide where a dependency belongs. The graph contains resolved references between scanned files. Diagnostics flag unsupported or unresolved references; the scan does not verify third-party packages or detect every framework convention. Code scan graphs are previews and cannot authorize writes; use a full-checkout policy scan or a separately checked graph to apply supported moves.

### Automatic detection

`fractal detect [dir]` lists supported languages, file counts and missing scanner dependencies without running the scanners. `fractal scan [dir]` runs them. Use `fractal scan auto python` to scan a directory named `python` rather than select the Python scanner.

Automatic previews return `languages`, `diagnostics`, `reports` and `errors`. Use each language's `scanner` key to find its report or error. If a scanner fails, Fractal still prints the other reports and exits 2. An empty directory produces an empty preview.

JavaScript uses the TypeScript scanner. Automatic scans look for one configuration shared by all TypeScript and JavaScript files within the selected directory, falling back to default import settings. Scan projects separately if they use different import aliases.

C and C++ share one report, as do Vue, Svelte and Astro. Nearby source files and CMake or Meson declarations determine whether `.h` files count as C, C++ or both. Without clues, they count as C.

`--source-root` applies to Python, `--infer-features` to TypeScript, and `--allow-move` and `--recommend` to Terraform. `--bundle-analysis` requires an explicit `typescript` scan. Each code scanner must recognize the feature roots in a shared `--policy`.

Automatic `--diff` and `--apply` require a full checkout, a policy and scan-rewrite support from every detected scanner. Fractal validates all moves before writing any of them. Use the checked-graph workflow for Python and TypeScript.

### Language adapters

Check the [parser and compiler requirements](../README.md#install) before scanning. The adapters below support policies, staged commit reviews and [checked moves](#apply-code-moves).

| Adapter | Resolved references and limits |
| --- | --- |
| Ruby | Literal `require_relative` calls, including `Kernel.require_relative`, resolve within the scan directory; interpolation and escapes are unsupported. When `config/application.rb` declares a subclass of `Rails::Application`, constant references resolve to conventional `app/` paths, including `concerns`. Custom autoload paths and inflections are not modeled; general `require` calls are not resolved. |
| PHP | Class imports resolve through Composer PSR-4 `autoload` and `autoload-dev` mappings. Literal includes and requires resolve relative to the checkout or the source file's directory; `__DIR__` concatenations resolve relative to the source file. Ambiguous, dynamic or unresolved includes are reported. |
| Go | Imports resolve to scanned directories within the same `go.mod` module. Scan one module at a time; external modules are not resolved. |
| Java | Imports resolve against declared packages and types in scanned files, not build configuration or external dependencies. |
| Kotlin | Imports resolve against declared packages and top-level declarations in scanned files, not build configuration or external dependencies. |
| C# (`csharp`) | `using` directives resolve against declared namespaces and types in scanned files. Only names written in a file are considered; global using directives are not propagated to other files. |
| Rust | Explicit module declarations and local `use` paths resolve within conventional crate entry points; dynamic or unsupported module paths are not inferred. |
| Dart | Literal relative and same-package `package:` imports and exports resolve to scanned files. Part relationships constrain moves; conditional and external package URIs are not resolved as ordinary imports. |
| Lua | Literal `require` names resolve under the scan directory to a `.lua` file or `init.lua`. Dynamic, shadowed, ambiguous and unresolved calls are reported. |
| `zig` | Local `.zig` files in literal `@import`, `@embedFile` and `build.zig` `.path` calls. Named modules come from the build, not the file inventory. |
| `gleam` | Local module paths, including aliased and unqualified imports. |
| `elixir` | Module declarations, aliases, local module references and literal `Code` file loads relative to `__DIR__`. |
| `scala` | Imports and local symbols under one unbraced package declaration per file. |
| `vue`, `svelte`, `astro` | Each scans all three component types together with JavaScript and TypeScript. Relative module paths resolve in scripts and Astro frontmatter. |
| `swift` | The compiler indexes one standalone module of functions and structs. Swift packages and Xcode projects are unsupported. |
| `c`, `cpp` | Both scan C and C++ together. Clang checks quoted includes relative to the including file, without project build flags. |
| `haskell` | Explicit module declarations matching their paths, imports and qualified uses. |
| `clojure` | Path-based namespaces, static `:require` forms and qualified names in `.clj`, `.cljs` and `.cljc` files. |
| `fsharp` | Local modules, script `#load` paths and ordered `.fsproj` compile entries. |
| `ocaml` | Compilation units and literal `#use` paths relative to the checkout. |
| `gdscript` | Scan a directory containing `project.godot`. Fractal tracks literal script loads, inheritance, `get_tree().change_scene_to_file("res://…")`, text resource paths, the main scene and autoloads. |
| `solidity` | Relative and source-root imports without remapping. |
| `julia` | Unconditional literal `include` calls and local modules imported after inclusion. |
| `fortran` | Module declarations, `USE` dependencies and literal `INCLUDE` paths. |
| `nix` | Local `.nix` paths and direct directory imports via `default.nix`. Fractal does not evaluate expressions or infer what a directory stored in a variable refers to. |

Go, Java, Kotlin and C# use `unit:package` graphs. A package ID is its directory path, and `members` lists its scanned files; nested package directories are separate groups. A package can move only when all members are eligible and the policy opts in the package: `movable` must cover every member, while a feature or `sharedHomes` can select the package directory. There is no partial package selection. Go tests co-located with production files can move with their package, but their references do not own dependencies.

### Infer feature boundaries

```sh
fractal scan typescript web --infer-features
```

For Next.js App Router projects, Fractal starts from `page`, `layout`, and `not-found` files in `app/` or `src/app/`, excluding folders prefixed with `_`. It skips a candidate component if ordinary files in more than one directory outside the component's own folder import it. Next.js routing files such as `loading` and `error` don't count toward reuse, but ordinary files colocated with routes do. Fractal ranks the remaining candidates by how many dependencies they reach without leaving their folders. Candidates normally need at least one dependency beside the component or directly in its private folder, such as `snapshot/request.ts` for `Snapshot.tsx`. Ties are skipped.

Fractal also looks one import past selected screens that meet this dependency rule. It suggests a separate folder if that import is the folder's only entry from other production code and the imported component meets the same rule. A `not-found` route can identify a screen without such dependencies if it imports just one component outside the router and only `not-found` routes enter that folder through that screen. The fallback never overrides an overlapping feature.

The `inference` report lists suggested folders and their route imports. For a folder found one import deeper, `via` names the screen that imported it. Fractal leaves router files, their direct imports, the deeper folder's entry component, and existing subfolders whose files import one another in place. It reports references from outside a feature rather than guessing a shared destination. Use an explicit policy to choose boundaries or shared homes yourself.

### Find export split candidates

With Next.js 16.4 or newer, capture and export a Turbopack snapshot from the app directory:

```sh
npx next analyze --output --snapshot fractal
npx next analyze export --snapshot fractal > bundle-graph.jsonl
```

From the Turbopack project root, scan the app's source tree from the same revision. Replace `web` with the app directory, or use `.` if the app is at the root.

```sh
fractal scan typescript web --bundle-analysis web/bundle-graph.jsonl
```

The bundle report includes source symlinked into the app from elsewhere in the checkout and reports the target's real project-relative path. Links outside the checkout are skipped. Placement scans still skip symlinks.

`exportSplits` groups a file's exports by the App Router pages that import them, including imports from parent layouts and named re-exports. It ranks files by the most uncompressed client JavaScript bytes attributed to the file on any of those pages. `--min-split-bytes` sets the cutoff (default: 1,024 bytes).

Treat the report as a shortlist. Fractal follows source imports; a value import mentioned only in a type can still show up in a group. The analyzer reports bytes for the file, not for individual exports, first load, or predicted savings. Fractal skips ambiguous uses such as namespaces, wildcard re-exports, and dynamic imports. It does not scan parallel or intercepted routes, prove that exports can be separated safely, or change files.

### Preview moves with a policy

By default, code scans consider all eligible files in scope (`{"movable":["."]}`). A narrow scan can miss consumers outside the directory. Pass `--policy path/to/policy.json` to replace that default. An empty policy `{}` keeps every file in place. For example, to select two features:

```json
{
  "features": {"web": ["web/components/login", "web/components/home"]},
  "fixed": ["web/components/login/login-screen.tsx"],
  "sharedHomes": {"web/components/login/button.tsx": "web/components"}
}
```

`features` maps a scanned source root to its feature directories. Those directories are eligible for moves; `fixed` excludes entry points, public files, or any paths you want to keep. `sharedHomes` opts individual files into moving to a named directory when several features use them. To opt files or directories in without declaring features, add a `movable` array. Tests, declarations, and Python package initializers remain fixed, except that co-located Go tests can move with their package. Policies containing `sharedHomes` cannot be used with `--diff` or `--apply`.

### Apply code moves

From the checkout root, scan the whole checkout with a policy. For example, choose a helper used by one Ruby file:

```json
{"movable": ["app/helper.rb"]}
```

Save this as `layout.json`, then run:

```sh
fractal scan ruby . --policy layout.json --diff
fractal scan ruby . --policy layout.json --apply
```

Replace `ruby` with one of the adapters below and the policy path with your own. Python and TypeScript use the checked-graph workflow instead. Both commands return a JSON report whose `diff` field contains rename lines and unified source diffs. `--diff` does not change project files; `--apply` validates again and writes the moves and reference edits. The directory must be the checkout root, the policy must be inside it, and `sharedHomes` is not supported in this workflow. The diff is not an authorization token: review it and keep the checkout unchanged before applying.

The supported subset depends on the language:

| Adapter | Supported rewrite subset and important limits |
| --- | --- |
| Ruby | Literal `require_relative` references; conventional Rails autoloaded constants and declarations when Rails is detected. Custom loaders, ambiguous constants, dynamic references and unsupported namespace moves are refused. |
| PHP | Composer PSR-4 class paths and supported literal includes. Ambiguous mappings, dynamic class references and unsupported namespace or include forms are refused. |
| Go | Whole packages in a single module, with local import paths rewritten. Workspaces, vendoring, cgo and affected embed directives are unsupported; internal package visibility must remain valid. |
| Java | Whole packages with directory-backed package names and supported imports and qualified references. |
| Kotlin | Whole packages with directory-backed package names and supported imports and qualified references. |
| C# | Whole packages with directory-backed namespaces and supported using directives and qualified references. Global usings are not propagated between files. |
| Rust | Explicit sibling modules moved into an existing module, with supported module declarations and `use` paths. Moves that change restricted visibility, involve unsupported attributes or macros, or require rewriting other paths are refused. |
| Dart | Literal relative and same-package imports and exports. Rewriting part relationships, conditional imports, or imports across package boundaries is unsupported. |
| Lua | Literal, unshadowed `require` calls resolved within the scan directory. Dynamic, ambiguous or unresolved names and moves outside the search root are refused. |
| Zig, Solidity, Nix | Rewrites local paths. Computed imports, Foundry or remapping configuration and interpolated Nix paths prevent moves. |
| Gleam, Haskell, Clojure | Updates module or namespace paths and supported references. Haskell moves with Cabal manifests and dynamic Clojure namespace operations are unsupported. |
| Elixir, Scala | Preserves module and package names. Updates supported Elixir file loads. Scala moves must stay in the same source root. |
| Vue, Svelte, Astro | Updates relative script imports, including references from plain scripts. Dynamic paths, unsupported script attributes and template or style assets can prevent moves. |
| Swift | Keeps names unchanged and compares compiler symbol identities before and after relocation. Macros, attributes and file-private declarations are unsupported. |
| C, C++ | Moves headers only. Updates both incoming and outgoing includes. Macro includes and conditional preprocessing other than supported header guards are refused. |
| F#, OCaml | Updates F# script loads and explicit project entries without reordering them. Updates OCaml `#use` paths, but refuses directory changes for Dune projects or referenced compilation units. |
| GDScript | Moves `.gd`, `.tscn` and `.tres` files. Runtime loads require `res://` paths. `preload` and `extends` also accept script-relative paths. Dynamic loads, binary resources and resource UID sidecars prevent moves. |
| Julia, Fortran | Updates literal includes while preserving module names. Dynamic Julia includes and ambiguous local module references prevent moves. |

For example, if `app/hero.gd` is the only production file that loads `res://shared/stats.tres`, put `{"movable":["shared/stats.tres"]}` in `layout.json` beside `project.godot`. Run `fractal scan gdscript . --policy layout.json --diff` to preview the move to `app/hero/stats.tres` and the new resource paths. Replace `--diff` with `--apply` to write them.

Package moves require every member to be eligible and reject untracked package resources or occupied destinations. Fractal checks the rewritten tree for diagnostics, matching discovered references and a stable placement, but this is not a build or a proof of behavior. Review framework conventions, dynamic references, resources and external consumers, then run your project's tests and other validation.

The rewrite workflow uses a nonblocking POSIX checkout lock during validation and publication; other processes that do not use the lock can still modify files. Fractal checks for changes before publication and attempts to roll back on failure. If a process is interrupted, the next `--apply` attempts recovery before proceeding; `--diff` refuses while recovery is pending. Recovery refuses to overwrite files that no longer match the recorded states, so preserve conflicting edits and resolve the reported problem before retrying.

### Review a proposed commit

Run from the root of the project being committed. Use the source directory
that includes the relevant imports or Terraform modules.

```sh
fractal check-commit typescript web
fractal check-commit python backend --policy layout.json
fractal check-commit ruby backend --policy layout.json
fractal check-commit terraform infra
fractal check-commit terraform infra --base HEAD
```

By default Fractal checks what is staged. `--base HEAD` checks every
uncommitted change instead, including untracked files that Git does not
ignore. `--base origin/main` also covers the commits already on the branch.

`fractal check-commit`, `fractal check-commit [dir]`, and `fractal check-commit auto [dir]` detect affected scanner groups in the staged changes by default. They also consider deleted files from the previous snapshot. In auto mode `--source-root` applies to Python.

Fractal reports moves for changed source files, or for a package when any member changed. TypeScript and JavaScript use Next.js feature
inference unless you supply `--policy`. Other code scanners use the same placement rules as `scan`.
Terraform reports groups involving changed files and possible shared-module
extraction involving changed modules. It does not run Terraform or touch state.

For a selective commit, pass `--patch` and pipe the exact draft from
`draft.diff(silent=True)` into standard input. Fractal applies it to `HEAD`
in a temporary index and object store. If the draft omits changes such as
binary replacements, Fractal refuses it rather than reviewing a partial commit.

Results go to standard error, and a completed check always prints one.
Suggestions and scan warnings exit 0; a check that could not run exits 1 and
says why. Fractal never changes project files or staging. Git may refresh
timestamps on objects or split-index metadata it already has. "No suggestions"
does not mean that a proposed move is safe. Symbolic links and submodules are
not followed.

### Supply your own graph

Supply a JSON graph with `schemaVersion: 1`, `caseSensitive`, `roots`, `files`, and `edges`; see the [before graph](../tests/fixtures/login-before.json). Give each file an ID, path, source root, and placement policy: `fixed` for an entry point or public file, `private` for a sole owner's file, or `shareable` for a file with multiple owners. An edge names its consumer (`from`), dependency (`to`), kind, and whether the reference is resolved and rewriteable. Set `ownership: false` when a reference, such as a test import, must be updated but does not own its dependency.

```sh
fractal path/to/graph.json
```

Graph mode prints moves and reasons for pinned files without scanning the checkout. Include runtime, build, and resource references when they constrain a move; unresolved or unrewriteable references pin affected files.

### Keep moves within features

Add a `features` array to a source root to opt in. For example, the `web` root can declare `"features": ["web/components/login", "web/components/home"]`. Use nonoverlapping, checkout-relative directories inside that root. Mark routes and feature entry files `fixed`.

When a file and all its owners are in the same feature, it nests beside its sole consumer or goes in the nearest directory common to several consumers. When owners span features, only a `shareable` file with a `sharedHome` can move. Set `"sharedHome": "web/components"` for shared UI, for example. The home must be inside the source root but outside all its features. Fractal leaves files in place when a consumer is outside all declared features or no shared home is declared.

Without `features`, placement is file-based: a `private` file needs one consumer, and a `shareable` file goes under `shared/` in the consumers' nearest common directory. In both modes, references marked `ownership: false` still constrain rewrites.

To apply checked moves, run from the project root with a graph file inside that root:

```sh
fractal path/to/graph.json --apply
```

Checked-graph application supports projects whose graph indexes **every Python file** under its source roots, or **every TypeScript/TSX file** under one source root with `tsconfig.json`. The TypeScript source root cannot contain JavaScript files. Python and TypeScript files cannot be mixed in one apply run. The apply step checks that indexed imports match the source, rewrites supported references, moves files, and updates the graph; it rejects unsupported references before writing. For the other code adapters, use [a full-checkout policy scan](#apply-code-moves). Review the plan and run your project's tests after applying: dynamic imports and implicit framework conventions need explicit scrutiny.

New Python folders have no `__init__.py`. If you build with setuptools' `find_packages`, switch to `find_namespace_packages` or add the file yourself; otherwise the built package leaves out the moved files.

## Terraform

Run from the Terraform project's checkout root. This mode requires Go 1.23 or newer to run the HashiCorp Configuration Language parser; it does not need Terraform or cloud credentials to scan or edit source.

```sh
fractal scan terraform infra
fractal scan terraform infra --allow-move infra/modules/helper
fractal scan terraform infra --allow-move infra/modules/helper --apply
fractal scan terraform infra --recommend
```

The scan lists modules and local calls, including test calls. `--allow-move` marks a module as private and confirms that no external caller uses its current path. Without it, the scan proposes no moves. A private module with one production caller can move as a directory into that caller's `modules/`. Fractal rewrites local `source` strings throughout the checkout, including calls from tests, without changing module labels or resource addresses.

Terraform moves require an explicit `terraform` scan with `--apply`; automatic scans cannot apply them. Unlike code rewrites, Terraform scans do not support `--diff`. The JSON report contains `graph`, `preview.moves`, `preview.pinned` and `diagnostics`; an apply report also has `rewritten`, a sorted list of changed source paths after relocation, or `[]` when nothing moves.

Deployment roots, shared modules, and paths found in documentation or scripts stay put. Fractal refuses moves when it cannot verify paths, including dynamic file reads or indirect asset references that could change. It never runs Terraform, accesses a backend, or migrates state. Review the source diff, rerun `terraform init` for affected roots, then validate and inspect a Terraform plan before deploying.

`--recommend` adds read-only resource grouping evidence and reviews connected components across sibling environment roots; it cannot be combined with `--apply`. Extraction suggestions require human review: candidate inputs, outputs, provider wiring, state addresses, instance keys, and lifecycle behavior are not verified. Incomplete or unsupported roots are reported instead of being recommended. The report contains names and locations, not configuration values; no Terraform commands run.

## Add a file language

Define `LANGUAGE` in `fractal/<language>/adapter.py` and register it in `fractal/registry.py`. The [Ruby adapter](../fractal/ruby/adapter.py) shows how to return source roots, references and diagnostics from the scan inventory. Keep optional parsers lazy so other languages work without them.

Only files marked eligible by `classify` can move. A `rewriteable` edge permits a preview, not a write. The policy-scan workflow requires a `rewrite` implementation; checked-graph application uses `apply` and `apply_extensions` and must validate the graph against the source before writing.

Add a fixture to [the shared contract tests](../tests/test_languages.py). Test unresolved and unsupported references, scan directory limits and staged commit advice for the new language.

## Run the checks

Install Python 3.12, Node.js 22 (at least 22.12), Go 1.26, and Terraform 1.12.1, matching the GitHub checks.

```sh
make setup
make check
```

`make check` runs the regression suite and checks coverage for the planner and each adapter, including the Node.js and Go subprocesses. Each component has its own minimum in [`tests/check_coverage.py`](../tests/check_coverage.py).

It also generates small projects to check that previews and refusals leave files alone, successful moves preserve behavior, and a second run proposes no moves. Terraform fixtures use only the built-in provider in disposable directories; the tests plan but never apply. The scheduled run tries up to 100 examples per property. To run that profile locally, use `make fuzz FUZZ_PROFILE=nightly`.
