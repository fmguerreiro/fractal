import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PYTHON_BRANCH_FLOORS = {
    ("fractal/cli.py", "fractal/graph.py", "fractal/placement.py"): 79,
    ("fractal/source_moves.py",): 60,
    ("fractal/python/apply.py",): 77,
    ("fractal/typescript/apply.py",): 74,
    ("fractal/terraform/apply.py", "fractal/terraform/placement.py",
     "fractal/terraform/run.py", "fractal/terraform/scan.py"): 72,
}
NODE_APPLY = "fractal/typescript/apply.js"
NODE_BRANCH_FLOOR = 74
GO_STATEMENT_FLOOR = 74


def run(*args, **kwargs):
    return subprocess.run(args, cwd=ROOT, check=True, **kwargs)


def percentage(covered, total):
    return 100 * covered / total if total else 0


def measure(directory):
    node_data = directory / "node"
    go_data = directory / "go"
    node_data.mkdir()
    go_data.mkdir()
    env = {
        **os.environ,
        "COVERAGE_FILE": str(directory / ".coverage"),
        "COVERAGE_RCFILE": str(ROOT / ".coveragerc"),
        "NODE_V8_COVERAGE": str(node_data),
        "GOFLAGS": "-cover",
        "GOCOVERDIR": str(go_data),
    }
    coverage = (sys.executable, "-B", "-m", "coverage")
    run(*coverage, "run", "-m", "unittest", "discover", "-s", "tests", env=env)
    run(*coverage, "combine", "--quiet", env=env)
    report = directory / "python.json"
    sources = ",".join(str(ROOT / name) for name in sorted(set().union(*PYTHON_BRANCH_FLOORS)))
    run(*coverage, "json", "--quiet", "--include", sources, "-o", report, env=env)
    python = json.loads(report.read_text())["files"]
    for names, floor in PYTHON_BRANCH_FLOORS.items():
        if missing := set(names) - python.keys():
            raise SystemExit(f"Missing Python coverage: {', '.join(sorted(missing))}")
        counts = [python[name]["summary"] for name in names]
        actual = percentage(sum(count["covered_branches"] for count in counts),
                            sum(count["num_branches"] for count in counts))
        yield " + ".join(names), "branches", actual, floor

    if not any(node_data.glob("coverage-*.json")):
        raise SystemExit("Missing Node subprocess coverage")
    run("node", ROOT / "node_modules/c8/bin/c8.js", "report", "--reporter=json-summary",
        "--reports-dir", directory, "--temp-directory", node_data, "--all", f"--include={NODE_APPLY}")
    node = json.loads((directory / "coverage-summary.json").read_text())
    if str(ROOT / NODE_APPLY) not in node:
        raise SystemExit(f"Missing Node coverage: {NODE_APPLY}")
    counts = node[str(ROOT / NODE_APPLY)]["branches"]
    yield NODE_APPLY, "branches", percentage(counts["covered"], counts["total"]), NODE_BRANCH_FLOOR

    go = run("go", "tool", "covdata", "percent", f"-i={go_data}", capture_output=True, text=True)
    match = re.search(r"^\s*fractal/terraform/syntax\s+coverage: ([\d.]+)% of statements$", go.stdout, re.M)
    if not match:
        raise SystemExit("Missing Go coverage: fractal/terraform/syntax")
    yield "fractal/terraform/syntax/main.go", "statements", float(match[1]), GO_STATEMENT_FLOOR


def main():
    for tool in ("node", "go"):
        if not shutil.which(tool):
            raise SystemExit(f"Required runtime not found: {tool}")
    if not (ROOT / "node_modules/c8/bin/c8.js").is_file() or not (ROOT / "node_modules/typescript/lib/typescript.js").is_file():
        raise SystemExit("Missing Node test dependencies; run make setup")
    failed = False
    with tempfile.TemporaryDirectory() as scratch:
        for name, metric, actual, floor in measure(Path(scratch)):
            passed = actual >= floor
            print(f"{'PASS' if passed else 'FAIL'} {name}: {actual:.1f}% {metric} (minimum {floor}%)")
            failed |= not passed
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
