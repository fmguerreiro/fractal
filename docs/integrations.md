# Integrations

## Pull requests on GitHub

This workflow checks the pull request's head against its merge base and writes advice to the job summary. It installs Fractal from the action's own checkout, not the project being checked. The `v0.1.0` examples require that tag to have been published; for stronger supply-chain protection, pin actions to reviewed full commit SHAs.

```yaml
name: Fractal
on:
  pull_request:

permissions:
  contents: read

jobs:
  advice:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          ref: ${{ github.event.pull_request.head.sha }}
          fetch-depth: 0
          persist-credentials: false
      - uses: actions/setup-python@v5
        with:
          python-version: '3.12'
      - uses: fmguerreiro/fractal@v0.1.0
```

The action requires Python 3.10 or newer and a clean checkout at the pull request head. Full history makes the base commit and merge base available; a shallow checkout may make the check fail. It accepts only `pull_request` events, not `pull_request_target`. Run it with read-only permissions and no secrets: pull request files and their contents are untrusted. It does not post comments, intentionally execute project scripts, or install the project's dependencies. Use an isolated runner without project-controlled Git filters or other configuration that executes commands while Git reads the checkout.

The action installs no optional language parsers by default. Add `with: { extras: 'ruby,go' }` to the Fractal step for those parsers. TypeScript, JavaScript, Vue, Svelte and Astro also need Node.js and Fractal's separate compiler; install it before the Fractal step without running package scripts:

```yaml
      - uses: actions/setup-node@v4
        with:
          node-version: '22'
      - run: npm install --prefix ~/.cache/fractal --ignore-scripts typescript@6.0.3
```

Other scanners have their own requirements, including Clang for C and C++, Go for Terraform, and Swift for Swift. See [installation requirements](../README.md#install) for the complete list. Do not install the target project's dependencies to run Fractal.

## Staged changes with pre-commit

Install [pre-commit](https://pre-commit.com/), then add this to `.pre-commit-config.yaml` and run `pre-commit install`:

```yaml
repos:
  - repo: https://github.com/fmguerreiro/fractal
    rev: v0.1.0
    hooks:
      - id: fractal
```

The hook installs Fractal in its own Python environment, checks staged changes and prints its advice even when it succeeds. For optional parsers, add the corresponding pinned dependencies under the hook's `additional_dependencies`; for example, Ruby needs `tree-sitter==0.25.2` and `tree-sitter-ruby==0.23.1`. Compiler and tool requirements are the same as for the action and must be available on your machine. The hook does not install the target project's dependencies or intentionally run its scripts.

## Results and failures

Suggestions and scan warnings are advisory and exit 0. A check that cannot run exits 1 and reports why, such as a missing parser or an unavailable base commit. A successful result is not proof that a suggested move is safe. Both integrations leave project files and staging unchanged; review suggestions and test any moves separately. See [commit review](reference.md#review-a-proposed-commit) for scope and limitations.
