from pathlib import PurePosixPath

from fractal.language import Discovery, FileRole, Language, ScanContext, default_private_directory, is_owner
from fractal.python.apply import apply
from fractal.python.scan import discover as discover_python


def discover(context: ScanContext) -> Discovery:
    roots, edges, diagnostics = discover_python(
        context.root, context.directory, context.files, context.args.source_root
    )
    return Discovery(roots, edges, diagnostics)


def classify(path: PurePosixPath) -> FileRole:
    owns = is_owner(path)
    return FileRole(owns, owns and path.suffix == ".py" and path.name not in {"__init__.py", "__main__.py"})


def private_directory(consumer: PurePosixPath) -> PurePosixPath:
    directory = default_private_directory(consumer)
    # login.py and login/ would share an import name.
    if (consumer.suffix == ".py" and directory != consumer.parent
            and directory.name == consumer.stem and consumer.stem.isidentifier()):
        return consumer.parent / f"_{consumer.stem}"
    return directory


LANGUAGE = Language(
    name="python",
    extensions=(".py", ".pyi"),
    discover=discover,
    classify=classify,
    private_directory=private_directory,
    apply=apply,
    apply_extensions=(".py",),
)
