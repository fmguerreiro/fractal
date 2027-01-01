"""Find TypeScript and JavaScript references with Fractal's own TypeScript compiler."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from fractal.inventory import EXCLUDED_DIRS


def discover(root: Path, directory: Path, files: list[str], *,
             snapshot: bool, collect_symbols: bool, linked_files: list[str], automatic: bool) -> dict:
    configs = (directory / "tsconfig.json", directory / "jsconfig.json")
    config = next((path for path in configs if path.exists() or path.is_symlink()), None)
    if config is None:
        if not automatic and not any(path.is_file() and not path.is_symlink() for path in directory.glob("next.config.*")):
            raise ValueError(f"expected tsconfig.json, jsconfig.json, or next.config.* in {directory.relative_to(root)}")
    elif not config.is_file() or config.is_symlink():
        raise ValueError(f"expected a regular configuration file: {config.relative_to(root)}")
    request = {"root": str(root), "directory": str(directory), "config": str(config) if config else None,
               "files": files, "snapshot": snapshot, "collectSymbols": collect_symbols, "linkedFiles": linked_files}
    if collect_symbols:
        request["excludedDirs"] = sorted(EXCLUDED_DIRS)
    helper = Path(__file__).with_name("scan.js")
    try:
        result = subprocess.run(["node", helper], input=json.dumps(request), capture_output=True,
                                text=True, check=False)
    except FileNotFoundError as error:
        raise ValueError("TypeScript scan requires Node.js") from error
    if result.returncode:
        raise ValueError(f"TypeScript scan failed: {result.stderr.strip()}")
    return json.loads(result.stdout)
