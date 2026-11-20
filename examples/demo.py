"""Run the Python example in an isolated directory without changing this checkout."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


PROJECT = Path(__file__).resolve().parents[1]
GRAPH = PROJECT / "tests/fixtures/login-before.json"
SOURCES = {
    "Login.py": "from Form import render\n\nprint(render())\n",
    "Home.py": "from Button import button\n",
    "Form.py": (
        "from Modal import label\nfrom Button import button\n\n"
        "def render():\n    return label() + '-' + button()\n"
    ),
    "Modal.py": "def label():\n    return 'modal'\n",
    "Button.py": "def button():\n    return 'button'\n",
}


def main() -> None:
    parser = argparse.ArgumentParser(description="Show the same example before or after applying Fractal")
    parser.add_argument("state", choices=("before", "after"))
    state = parser.parse_args().state
    with tempfile.TemporaryDirectory(prefix="fractal-demo-") as directory:
        root = Path(directory)
        source = root / "src"
        source.mkdir()
        for name, contents in SOURCES.items():
            (source / name).write_text(contents, encoding="utf-8")
        graph = root / "graph.json"
        graph.write_text(GRAPH.read_text(encoding="utf-8"), encoding="utf-8")
        command = [sys.executable, "-B", str(PROJECT / "fractal_planner.py"), "graph.json"]
        if state == "after":
            command.append("--apply")
        result = json.loads(subprocess.check_output(command, cwd=root, text=True))
        print(f"{state.capitalize()}:")
        for path in sorted(source.rglob("*.py")):
            print(path.relative_to(root))
        if state == "before":
            print("\nRecommended moves:")
            for move in result["moves"]:
                print(f"{move['from']} -> {move['to']}")
        output = subprocess.check_output(
            [sys.executable, "-B", str(source / "Login.py")],
            cwd=root,
            env={**os.environ, "PYTHONPATH": str(source), "PYTHONDONTWRITEBYTECODE": "1"},
            text=True,
        )
        print(f"\nLogin.py output: {output.strip()}")


if __name__ == "__main__":
    main()
