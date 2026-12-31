# Fractal reference

## Plan your own project

Run from the project checkout root. No graph file or placement policy is needed to see dependencies.

```sh
fractal scan typescript web
fractal scan python backend
fractal scan ruby backend
fractal scan terraform infra
```

The report contains `graph`, `preview` (moves and reasons files stay put), and `diagnostics`.

TypeScript and JavaScript scans need the [compiler install](../README.md#install). Fractal uses `tsconfig.json` or, if absent, `jsconfig.json`. A directory with `next.config.*` can also be scanned with default import settings.

Python reads source syntax without importing it. It recognizes a flat checkout or a conventional `src/` layout; repeat `--source-root` for nonstandard layouts. Scan paths, including source roots and policy entries, are relative to the project checkout.

Ruby scans require the [optional Ruby parser](../README.md#install). They resolve `require_relative "helper"` and `Kernel.require_relative('../helper.rb')` inside the scan directory. Parentheses and the `.rb` extension are optional. Paths must be single- or double-quoted, without interpolation or escapes. Fractal does not resolve general `require` calls or Rails autoloading.

Code scans index references in tests as well as production files, but tests do not decide where a dependency belongs. The graph contains resolved references between scanned files. Diagnostics flag imports that look local but do not resolve to a scanned file, and dynamic imports the scanner cannot resolve. The scan does not verify third-party packages or detect every framework convention. Scan output is for preview; applying Python or TypeScript moves requires a separately checked graph. Ruby moves cannot be applied.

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

Python, TypeScript and Ruby scans propose no moves by default. Pass `--policy path/to/policy.json` to make selected files eligible. For example:

```json
{
  "features": {"web": ["web/components/login", "web/components/home"]},
  "fixed": ["web/components/login/login-screen.tsx"],
  "sharedHomes": {"web/components/login/button.tsx": "web/components"}
}
```

`features` maps a scanned source root to its feature directories. Those directories are eligible for moves; `fixed` excludes entry points, public files, or any paths you want to keep. `sharedHomes` opts individual files into moving to a named directory when several features use them. To opt files or directories in without declaring features, add a `movable` array. Tests, declarations, and Python package initializers remain fixed.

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

Fractal reports moves for changed source files. TypeScript and JavaScript use Next.js feature
inference unless you supply `--policy`. Python and Ruby require a policy;
Python also accepts `--source-root`.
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

Application currently supports projects whose graph indexes **every Python file** under its source roots, or **every TypeScript/TSX file** under one source root with `tsconfig.json`. The TypeScript source root cannot contain JavaScript files. Python and TypeScript files cannot be mixed in one apply run. Ruby is preview-only, even when a reference is rewriteable. The apply step checks that indexed imports match the source, rewrites supported references, moves files, and updates the graph; it rejects unsupported references before writing. Review the plan and run your project's tests after applying: dynamic imports and implicit framework conventions need explicit scrutiny.

New Python folders have no `__init__.py`. If you build with setuptools' `find_packages`, switch to `find_namespace_packages` or add the file yourself; otherwise the built package leaves out the moved files.

## Terraform

Run from the Terraform project's checkout root. This mode requires Go 1.23 or newer to run the HashiCorp Configuration Language parser; it does not need Terraform or cloud credentials to scan or edit source.

```sh
fractal scan terraform infra
fractal scan terraform infra --allow-move infra/modules/helper
fractal infra --terraform --allow-move infra/modules/helper --apply
fractal scan terraform infra --recommend
```

The scan lists modules and local calls, including test calls. `--allow-move` marks a module as private and confirms that no external caller uses its current path. A private module with one production caller can move as a directory into that caller's `modules/`. Fractal rewrites local `source` strings throughout the checkout, including calls from tests, without changing module labels or resource addresses.

Deployment roots, shared modules, and paths found in documentation or scripts stay put. Fractal refuses moves when it cannot verify paths, including dynamic file reads or indirect asset references that could change. It never runs Terraform, accesses a backend, or migrates state. Review the source diff, rerun `terraform init` for affected roots, then validate and inspect a Terraform plan before deploying.

`--recommend` adds read-only resource grouping evidence and reviews connected components across sibling environment roots. Extraction suggestions require human review: candidate inputs, outputs, provider wiring, state addresses, instance keys, and lifecycle behavior are not verified. Incomplete or unsupported roots are reported instead of being recommended. The report contains names and locations, not configuration values; no Terraform commands run.

## Add a file language

Define `LANGUAGE` in `fractal/<language>/adapter.py` and register it in `fractal/registry.py`. The [Ruby adapter](../fractal/ruby/adapter.py) shows how to return source roots, references and diagnostics from the scan inventory. Keep optional parsers lazy so other languages work without them.

Files stay fixed until `classify` marks them eligible and a policy selects them. A `rewriteable` edge permits a preview, not a write. Only declare `apply` and `apply_extensions` if the rewriter validates the checked graph against the source before writing.

Add a fixture to [the shared contract tests](../tests/test_languages.py). Test unresolved and unsupported references, scan directory limits and staged commit advice for the new language.

## Run the checks

Install Python 3.12, Node.js 22 (at least 22.12), Go 1.26, and Terraform 1.12.1, matching the GitHub checks.

```sh
make setup
make check
```

`make check` runs the regression suite and checks coverage for the planner and each adapter, including the Node.js and Go subprocesses. Each component has its own minimum in [`tests/check_coverage.py`](../tests/check_coverage.py).

It also generates small projects to check that previews and refusals leave files alone, successful moves preserve behavior, and a second run proposes no moves. Terraform fixtures use only the built-in provider in disposable directories; the tests plan but never apply. The scheduled run tries up to 100 examples per property. To run that profile locally, use `make fuzz FUZZ_PROFILE=nightly`.
