# Fractal

Fractal reads your imports and shows where each file should live: beside the code that uses it, or in a shared folder when several features need it.

- **Folders show ownership.** A helper used only by the login form sits under the login form, so you can see what a change might affect.
- **Preview before anything moves.** Scans are read-only unless you pass `--apply`. Each report lists the proposed moves and why other files stay put.
- **Imports move with the files.** Applying a checked plan rewrites supported references in code or Terraform module paths. Fractal refuses references it can't rewrite safely.
- **Catch misplaced files before you commit.** `check-commit` reviews your changes without touching them.

See the [language reference](docs/reference.md#language-adapters) for supported imports, component formats and Godot resources.

## Install

With Python 3.10 or newer and [uv](https://docs.astral.sh/uv/) (or use `pipx install` instead):

```sh
uv tool install git+https://github.com/fmguerreiro/fractal
```

Choose the optional parsers for the languages you want to scan. For example, to scan Ruby and Go:

```sh
uv tool install 'fractal-planner[ruby,go] @ git+https://github.com/fmguerreiro/fractal'
```

Use the scan name as the extra for `csharp` (C#), `dart`, `elixir`, `fortran`, `fsharp` (F#), `gdscript`, `go`, `haskell`, `java`, `julia`, `kotlin`, `lua`, `nix`, `ocaml`, `php`, `ruby`, `rust`, `scala`, `solidity`, `swift` and `zig`. Python, Gleam and Clojure need no extra.

- **TypeScript, JavaScript, Vue, Svelte and Astro** need Node.js and Fractal's own copy of the compiler: `npm install --prefix ~/.cache/fractal --ignore-scripts typescript@6.0.3`
- **C and C++** need `clang` and `clang++` on `PATH`.
- **Swift** also needs `swiftc` with its `libIndexStore` library.
- **Terraform scans** need Go 1.23 or newer, but not Terraform or cloud credentials.

## Example

```text
Before            After
src/              src/
├── Button.py     ├── Home.py
├── Form.py       ├── Login.py
├── Home.py       ├── login/
├── Login.py      │   ├── Form.py           used only by Login.py
└── Modal.py      │   └── form/
                  │       └── Modal.py      used only by Form.py
                  └── shared/
                      └── Button.py         used by Form.py and Home.py
```

To run this example, clone the repository. The demo works in a temporary directory, and `Login.py` prints `modal-button` both times:

```sh
python3 examples/demo.py before
python3 examples/demo.py after
```

## Use it on your project

Run Fractal from the root of your project's checkout, replacing `web`, `backend` or `infra` with your source directory:

```sh
# Detect supported languages and preview each scanner
fractal scan
fractal detect web

# Next.js App Router: infer features and preview moves
fractal scan typescript web --infer-features

# Python, or other TypeScript and JavaScript: choose what can move
fractal scan python backend --policy layout.json

# Ruby: preview moves using a policy
fractal scan ruby backend --policy layout.json

# Terraform: preview and apply a move for a module you know is private
fractal scan terraform infra --allow-move infra/modules/helper
fractal scan terraform infra --allow-move infra/modules/helper --apply

# Review staged changes before committing
fractal check-commit typescript web
```

An import doesn't prove who owns a file, so you decide what can move. Without `--infer-features`, `--policy` or `--allow-move`, a scan proposes no moves. A [policy](docs/reference.md#preview-moves-with-a-policy) is a short JSON file.

Automatic scans group languages that share a scanner and report missing scanner dependencies. Use `fractal scan [dir]` or `fractal scan auto [dir]` to preview, and `fractal detect [dir]` to see detection without running scanners. See [automatic detection](docs/reference.md#automatic-detection) for ambiguity, errors and rewrite limits.

In Python, files used only by `login.py` go in `_login/`, because a `login/` folder would share its import name.

To preview and apply supported code moves, scan the **entire checkout** from its root with a policy:

```sh
fractal scan ruby . --policy layout.json --diff
fractal scan ruby . --policy layout.json --apply
```

Both commands return JSON with a `diff` string; only `--apply` writes project files. These commands reject policies with `sharedHomes`. Review the diff and run your project's tests afterwards. See [applying code moves](docs/reference.md#apply-code-moves) for supported language subsets and recovery. Code scan graphs are previews and cannot authorize writes; alternatively, provide a separately [checked graph](docs/reference.md#supply-your-own-graph) for Python or TypeScript.

For Terraform, use an explicit `terraform` scan with `--apply`; automatic scans cannot apply its moves, and `--diff` is not supported. The report contains `graph`, `preview` and `diagnostics`; applying also reports `rewritten`, the sorted changed source paths after relocation. See [Terraform](docs/reference.md#terraform) for the move and review limits.

## More

- [Reference](docs/reference.md): every mode, its options and its limits
- [Find Next.js files worth splitting](docs/reference.md#find-export-split-candidates) to reduce client JavaScript
- [Find Terraform to group or extract](docs/reference.md#terraform) with `--recommend`
- [Run the checks](docs/reference.md#run-the-checks) if you're changing Fractal

The layout comes from [Fractal: a React app structure for infinite scale](https://hackernoon.com/fractal-a-react-app-structure-for-infinite-scale-4dab943092af). [Destiny](https://github.com/benawad/destiny) applies a related idea to JavaScript and TypeScript imports.

Licensed under [MIT](LICENSE).
