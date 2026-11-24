import json
import os
import subprocess
import sys
from pathlib import Path
from string import ascii_lowercase

from hypothesis import settings, strategies as st


ROOT = Path(__file__).resolve().parents[2]
settings.register_profile("ci", max_examples=12, deadline=None, derandomize=True, print_blob=True)
settings.register_profile("nightly", max_examples=100, deadline=None, database=None, print_blob=True)
settings.load_profile(os.environ.get("FUZZ_PROFILE", "ci"))

names = st.text(alphabet=ascii_lowercase, min_size=1, max_size=6)
values = st.integers(-100, 100)


def graph(files, edges, *, case_sensitive=True):
    return {
        "schemaVersion": 1,
        "caseSensitive": case_sensitive,
        "roots": [{"id": "app", "path": "src"}],
        "files": [{"id": id_, "path": path, "root": "app", "placement": placement}
                  for id_, path, placement in files],
        "edges": [{"from": consumer, "to": dependency, "kind": "import",
                   "resolved": True, "rewriteable": True}
                  for consumer, dependency in edges],
    }


def write_project(root, entry, entry_source, helper, helper_source):
    (root / "src").mkdir()
    (root / "src" / entry).write_text(entry_source)
    (root / "src" / helper).write_text(helper_source)
    graph_path = root / "graph.json"
    data = graph([("entry", f"src/{entry}", "fixed"), ("helper", f"src/{helper}", "private")],
                 [("entry", "helper")])
    graph_path.write_text(json.dumps(data))
    return data, graph_path


def command(*args, cwd, env=None):
    result = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, timeout=30)
    if result.returncode:
        raise AssertionError(f"{args!r} exited {result.returncode}:\n{result.stdout}{result.stderr}")
    return result.stdout


def preview_moves(root, graph_path):
    result = command(sys.executable, "-B", ROOT / "fractal_planner.py", graph_path, cwd=root)
    return json.loads(result)["moves"]


def snapshot(directory: Path) -> dict[str, bytes | str | None]:
    entries = {}
    for entry in directory.rglob("*"):
        name = entry.relative_to(directory).as_posix()
        if entry.is_symlink():
            entries[name] = os.readlink(entry)
        elif entry.is_dir():
            entries[name] = None
        elif entry.is_file():
            entries[name] = entry.read_bytes()
    return entries
