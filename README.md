# Fractal

Fractal plans file placement from a dependency graph. Put a file used by one owner beside that owner; put a file shared by several owners under their nearest common directory. The layout rule is language-neutral, while moving files safely still depends on the language.

This takes the ownership idea from [Fractal: a React app structure for infinite scale](https://hackernoon.com/fractal-a-react-app-structure-for-infinite-scale-4dab943092af) without tying the planner to React. [Destiny](https://github.com/benawad/destiny) applies a related idea to JavaScript and TypeScript imports. Here, the graph and placement policy are explicit: an import shows a dependency, but it does not prove who owns a file.

## See it work

Requires Python 3.10 or newer. Clone this repository and run:

```sh
python3 examples/demo.py before
python3 examples/demo.py after
```

The demo creates an isolated Python project, runs the planner, applies its proposed moves, and runs `Login.py` before or after. Both runs print `modal-button`; neither changes the checkout.

### Before

![Before: five Python modules in one directory; planner proposes three moves](assets/before.png)

### After

![After: Form and Modal sit under Login; Button sits in shared; Login still prints modal-button](assets/after.png)

`Form.py` is used only by `Login.py`, so it moves under `login/`. `Modal.py` follows `Form.py` under `login/form/`. `Button.py` is used by `Form.py` and `Home.py`, so it moves to `shared/` instead of either owner's directory.

To inspect the exact plan as JSON without moving anything:

```sh
python3 fractal_planner.py tests/fixtures/login-before.json
```

The resulting layout and graph are also in [`src/`](src/) and [`examples/login.json`](examples/login.json).

## Plan your own project

Supply a JSON graph with `schemaVersion: 1`, `caseSensitive`, `roots`, `files`, and `edges`; see the [before graph](tests/fixtures/login-before.json). Give each file an ID, path, source root, and placement policy: `fixed` for an entry point or public file, `private` for a sole owner's file, or `shareable` for a file with multiple owners. An edge names its consumer (`from`), dependency (`to`), kind, and whether the reference is resolved and rewriteable. Set `ownership: false` when a reference, such as a test import, must be updated but does not own its dependency.

```sh
python3 fractal_planner.py path/to/graph.json
```

Planning reads the graph and prints moves and reasons for pinned files. It does not scan your repository or infer ownership. Include runtime, build, and resource references when they constrain a move; unresolved or unrewriteable references pin affected files.

To apply checked moves, run from the project root with a graph file inside that root:

```sh
python3 /path/to/fractal/fractal_planner.py path/to/graph.json --apply
```

Application currently supports projects whose graph indexes **every Python file** under its source roots, or **every TypeScript/TSX file** under one source root with `tsconfig.json`, Node.js, and a local `node_modules/typescript`. The TypeScript source root cannot contain JavaScript files. Python and TypeScript files cannot be mixed in one apply run. The apply step checks that indexed imports match the source, rewrites supported references, moves files, and updates the graph; it rejects unsupported references before writing. Review the plan and run your project's tests after applying: dynamic imports and implicit framework conventions need explicit scrutiny.

Other languages can use the planner, but need their own reference checker and rewriter before files can be moved. A graph of imports alone is not a safe migration plan.

Licensed under [MIT](LICENSE).
