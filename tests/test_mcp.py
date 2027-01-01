import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


class MCPTests(unittest.IsolatedAsyncioTestCase):
    async def test_tools_scan_the_server_checkout_without_writing(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "example.py"
            source.write_text("from helper import value\n")
            (root / "helper.py").write_text("value = 1\n")
            before = {path.name: path.read_bytes() for path in root.iterdir()}
            parameters = StdioServerParameters(
                command=sys.executable,
                args=["-c", "from fractal.mcp import main; main()"],
                cwd=directory,
                env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1])},
            )
            async with stdio_client(parameters) as (reader, writer):
                async with ClientSession(reader, writer) as session:
                    await session.initialize()
                    tools = {tool.name: tool for tool in (await session.list_tools()).tools}
                    self.assertEqual(set(tools), {"detect", "scan"})
                    for tool in tools.values():
                        self.assertTrue(tool.annotations.readOnlyHint)
                        self.assertFalse(tool.inputSchema.get("properties"))
                    detected = await session.call_tool("detect", {})
                    self.assertFalse(detected.isError)
                    self.assertEqual(detected.structuredContent["languages"]["python"]["files"], len(before))
                    scanned = await session.call_tool("scan", {})
                    self.assertFalse(scanned.isError)
                    self.assertEqual(scanned.structuredContent["errors"], {})
                    moves = scanned.structuredContent["reports"]["python"]["preview"]["moves"]
                    self.assertIn(("helper.py", "_example/helper.py"), [(m["from"], m["to"]) for m in moves])
                    self.assertEqual({path.name: path.read_bytes() for path in root.iterdir()}, before)
                    source.write_text("def broken(:\n")
                    invalid = await session.call_tool("scan", {})
                    diagnostics = invalid.structuredContent["reports"]["python"]["diagnostics"]
                    self.assertTrue(any(item["file"] == "example.py" for item in diagnostics))
            self.assertEqual(source.read_text(), "def broken(:\n")
