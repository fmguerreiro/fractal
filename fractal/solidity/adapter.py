"""Solidity source units without import remapping."""

from pathlib import PurePosixPath

from fractal.language import Discovery, FileRole, Language, ScanContext, is_owner, manifest
from fractal.literal_paths import inventory, issue, reference, rewrite
from fractal.treesitter import sources

_CONFIG = ('remappings.txt', 'foundry.toml')


def discover(context: ScanContext) -> Discovery:
    found = inventory(context)
    for file, _, root in sources(context, 'solidity', found.diagnostics, fixed=found.fixed):
        if any(manifest(context, file, name) for name in _CONFIG):
            issue(found, file, root, 'Solidity build remappings are not supported')
        for node in root.named_children:
            if node.type == 'import_directive':
                path = node.child_by_field_name('source')
                assert path is not None and path.text is not None
                rooted = not path.text.startswith((b'./', b'../'), 1)
                reference(found, file, path, rooted=rooted)
    return found


def classify(path: PurePosixPath) -> FileRole:
    owns = is_owner(path) and not path.name.endswith(('.t.sol', '.s.sol'))
    return FileRole(owns, owns)


LANGUAGE = Language('solidity', ('.sol',), discover, classify, rewrite=rewrite, manifests=_CONFIG)
