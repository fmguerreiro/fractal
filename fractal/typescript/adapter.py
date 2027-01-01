from os.path import commonpath
from pathlib import Path, PurePosixPath

from fractal.language import Discovery, FileRole, Language, ScanContext, is_owner
from fractal.typescript.apply import apply
from fractal.typescript.export_splits import suggest
from fractal.typescript.feature_inference import infer
from fractal.typescript.scan import discover as discover_typescript


def _project(context: ScanContext) -> Path:
    if context.args.automatic:
        common = context.root / commonpath(context.files)
        for parent in common.parents if len(context.files) == 1 else (common, *common.parents):
            if parent == context.directory:
                break
            if any((parent / name).exists() or (parent / name).is_symlink()
                   for name in ("tsconfig.json", "jsconfig.json")) or any(parent.glob("next.config.*")):
                return parent
    return context.directory


def discover(context: ScanContext) -> Discovery:
    bundle = context.args.bundle_analysis
    project = _project(context)
    scanned = discover_typescript(
        context.root, project, context.files,
        snapshot=context.snapshot, collect_symbols=bundle is not None,
        linked_files=context.linked_files, automatic=context.args.automatic,
    )
    directory = project.relative_to(context.root)
    roots = dict.fromkeys(context.files, directory.as_posix())
    result = Discovery(roots, scanned["edges"], scanned["diagnostics"])
    if bundle is not None:
        def export_splits():
            minimum = context.args.min_split_bytes
            files = set(context.files)
            files.update(context.linked_files)
            return {"exportSplits": suggest(directory, files, scanned["symbols"], bundle,
                                            minimum if minimum is not None else 1024)}

        result.extra_report = export_splits
    return result


def classify(path: PurePosixPath) -> FileRole:
    owns = is_owner(path)
    eligible = path.suffix in {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"} and not path.name.endswith(".d.ts")
    return FileRole(owns, owns and eligible)


LANGUAGE = Language(
    name="typescript",
    extensions=(".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"),
    discover=discover,
    classify=classify,
    infer=infer,
    apply=apply,
    apply_extensions=(".ts", ".tsx"),
)
