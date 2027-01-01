# Use Fractal with coding agents

Run Fractal from the root of the trusted checkout you want to review. The Model Context Protocol (MCP) server captures its working directory at startup; restart it in another checkout to review that checkout. It exposes only read-only `detect` and `scan` tools, with no path or flag arguments. Scans use snapshot mode and return the normal automatic report, including per-language errors and diagnostics. A successful tool call can contain scanner errors: inspect `errors` before drawing conclusions. Scanner prerequisites still apply; see the [language reference](reference.md#language-adapters).

Install the MCP extra from the tagged source, adding language extras as needed:

```sh
uv tool install 'fractal-planner[mcp] @ git+https://github.com/fmguerreiro/fractal@v0.1.0'
```

The following configurations use an absolute checkout path. Replace `/absolute/path/to/checkout` and make sure `fractal-mcp` is on the client's `PATH`. Start the server only for a checkout you trust.

## Claude Code

```sh
claude mcp add --transport stdio fractal -- sh -c 'cd /absolute/path/to/checkout && exec fractal-mcp'
```

## Codex

Add to the Codex MCP configuration:

```toml
[mcp_servers.fractal]
command = "sh"
args = ["-c", "cd /absolute/path/to/checkout && exec fractal-mcp"]
```

## OMP

```sh
o2ctl mcp mount fractal --cwd /absolute/path/to/checkout -- fractal-mcp
```

## Reusable instruction

> Before proposing file moves, use Fractal to scan this checkout. Inspect errors and diagnostics and say which files or languages the scan missed. Explain each proposed move using the imports and project conventions. Wait for explicit approval before moving files or rewriting references. Run the relevant project checks after any approved changes.

## CLI fallback

If MCP is unavailable, run `fractal detect` and `fractal scan --format markdown` from the checkout root. For staged changes, run `fractal check-commit`; exit status 1 means the check failed, while suggestions remain advisory. See the [reference](reference.md) for language-specific scans and policies.
