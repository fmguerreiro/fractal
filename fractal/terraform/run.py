"""Plan and apply Terraform directory moves without running Terraform."""

from __future__ import annotations

from pathlib import Path

from fractal.terraform import apply as application
from fractal.terraform.placement import pin_reasons, plan_moves, relocated
from fractal.terraform.recommend import recommend_layout
from fractal.terraform.scan import norm, parse, resolve_calls, take_inventory


def run(root: Path, directory: Path, allow_move: list[str], apply: bool, recommend: bool = False) -> dict:
    root = root.resolve()
    scope = (root / directory).resolve()
    if not scope.is_relative_to(root) or not scope.is_dir() or norm(root / directory) != scope:
        raise ValueError("Terraform scan directory must be a real directory inside the checkout")
    scope = scope.relative_to(root)
    approved = set()
    for name in allow_move:
        module = Path(name)
        if module.is_absolute() or not module.is_relative_to(scope) or ".." in module.parts:
            raise ValueError(f"--allow-move must name a checkout-relative module inside {scope}: {name}")
        approved.add(module)

    inventory = take_inventory(root, include_texts=bool(approved))
    scoped = {module for module in inventory.modules if module.is_relative_to(scope)}
    if not scoped:
        raise ValueError(f"no Terraform modules under {scope}")
    if missing := approved - scoped:
        raise ValueError("--allow-move is not a module: " + ", ".join(map(str, sorted(missing))))
    docs = parse(root, inventory.configurations, recommend)
    calls = resolve_calls(root, inventory, docs, show_sources=not recommend)
    pins = pin_reasons(root, scoped, approved, inventory, calls)
    moves = plan_moves(root, calls.owners, approved, pins, calls.assets)
    result = {
        "modules": [module.as_posix() for module in sorted(scoped)],
        "calls": [ref.report() for ref in calls.references if ref.owner in scoped or ref.target in scoped],
        "moves": [{"id": src.as_posix(), "from": src.as_posix(), "to": dest.as_posix(),
                   "reason": "sole production caller"} for src, dest in moves.items()],
        "pinned": [{"id": module.as_posix(), "reason": reason} for module, reason in sorted(pins.items())],
        "diagnostics": calls.diagnostics,
    }
    if recommend:
        result["recommendations"] = recommend_layout(docs, scoped, inventory.links, inventory.unindexed, calls.diagnostics)
    if apply:
        result["rewritten"] = []
        if moves:
            originals, revised = application.revise_sources(root, docs, calls.references, moves)
            application.apply(root, originals, revised, moves)
            result["rewritten"] = sorted(relocated(file, moves).as_posix() for file in revised)
    return result
