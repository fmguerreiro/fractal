"""Read-only MCP access to the checkout in the server's working directory."""

from pathlib import Path
import sys

from fractal import detect as detection, scan as scanning


def main() -> None:
    if len(sys.argv) != 1:
        raise SystemExit("fractal-mcp takes no arguments; start it in the checkout root")

    try:
        from mcp.server.fastmcp import FastMCP
        from mcp.types import ToolAnnotations
    except ModuleNotFoundError as error:
        if error.name != "mcp":
            raise
        raise SystemExit("Install fractal-planner[mcp] to run fractal-mcp") from None

    root = Path.cwd().resolve()
    server = FastMCP("fractal")
    read_only = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)

    @server.tool(annotations=read_only)
    def detect() -> dict[str, object]:
        """Detect languages and missing scanner dependencies in this checkout."""
        return scanning._summary(detection.detect(root, root))

    @server.tool(annotations=read_only)
    def scan() -> dict[str, object]:
        """Preview placement for the whole checkout without changing files."""
        return scanning.report(root, scanning.parse_args([]), snapshot=True)

    server.run(transport="stdio")
