# Fractal

How much of `shared/` is actually shared? Fractal reads your imports and suggests which files belong beside their only caller and which ones several callers need.

From your project root, try a read-only scan with [uv](https://docs.astral.sh/uv/):

```sh
uvx --from git+https://github.com/fmguerreiro/fractal@v0.1.0 fractal scan --format markdown
```

No policy file is needed. If a scanner needs an [extra parser or compiler](#install), the report tells you which one. Review the warnings: a missed import can make a shared file look private.

![Fractal moves the login form under Login, keeps the button shared and runs the example before and after](docs/demo.gif)

- [Check pull requests or staged changes](docs/integrations.md) without posting comments.
- [Use Fractal with Claude Code, Codex or OMP](docs/agents.md).
- See suggestions worth taking and rejecting in [Next.js and Excalidraw](docs/web-studies.md) and [Requests, Flask and Terraform AWS VPC](docs/python-terraform-studies.md).
- [Report a misplaced file or an installation problem](CONTRIBUTING.md).

## Install

With Python 3.10 or newer and [uv](https://docs.astral.sh/uv/) (or use `pipx install` instead):

```sh
uv tool install git+https://github.com/fmguerreiro/fractal@v0.1.0
```

Choose the optional parsers for the languages you want to scan. For example, to scan Ruby and Go:

```sh
uv tool install 'fractal-planner[ruby,go] @ git+https://github.com/fmguerreiro/fractal@v0.1.0'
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

By default, code scans suggest moves for eligible files. Use a [policy](docs/reference.md#preview-moves-with-a-policy) to narrow the selection or `{}` to keep every file in place. Terraform only suggests moves for modules you name with `--allow-move`. Nothing moves without `--apply`.

Automatic scans group languages that share a scanner and report missing scanner dependencies. Use `fractal scan [dir]` or `fractal scan auto [dir]` to preview, and `fractal detect [dir]` to see detection without running scanners. See [automatic detection](docs/reference.md#automatic-detection) for ambiguity, errors and rewrite limits.

In the demo, `Login.py` and `login/` have different import names. For lowercase `login.py`, Fractal suggests `_login/` to avoid a name collision.

Python and TypeScript require a separate [checked graph](docs/reference.md#supply-your-own-graph) to apply moves. A scan report cannot authorize writes.

For Ruby, install the Ruby parser and save `{"movable":["app/helper.rb"]}` as `layout.json` in your checkout root, replacing the path with your own. On a system with POSIX file locking, scan the **entire checkout** from its root:

```sh
fractal scan ruby . --policy layout.json --diff
fractal scan ruby . --policy layout.json --apply
```

Review the `diff` in the JSON output before running `--apply`. Only `--apply` writes project files. Run your tests afterwards. See [applying code moves](docs/reference.md#apply-code-moves) for other languages, policy limits and recovery.

For Terraform, use an explicit `terraform` scan with `--apply`; automatic scans cannot apply its moves, and `--diff` is not supported. The report contains `graph`, `preview` and `diagnostics`; applying also reports `rewritten`, the sorted changed source paths after relocation. See [Terraform](docs/reference.md#terraform) for the move and review limits.

## More

- [Reference](docs/reference.md): every mode, its options and its limits
- [Find Next.js files worth splitting](docs/reference.md#find-export-split-candidates) to reduce client JavaScript
- [Find Terraform to group or extract](docs/reference.md#terraform) with `--recommend`
- [Run the checks](docs/reference.md#run-the-checks) if you're changing Fractal

The layout comes from [Fractal: a React app structure for infinite scale](https://hackernoon.com/fractal-a-react-app-structure-for-infinite-scale-4dab943092af). [Destiny](https://github.com/benawad/destiny) applies a related idea to JavaScript and TypeScript imports.

Licensed under [MIT](LICENSE).
