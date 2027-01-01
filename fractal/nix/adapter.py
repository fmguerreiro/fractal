"""Read Nix path literals without evaluating expressions or consulting NIX_PATH."""

from pathlib import PurePosixPath

from fractal.language import Discovery, FileRole, Language, ScanContext, is_owner
from fractal.literal_paths import inventory, issue, reference, rewrite
from fractal.treesitter import sources, walk


def _import_name(node):
    if node is None:
        return None
    if node.type == 'select_expression':
        node = node.child_by_field_name('attrpath')
        if node is None:
            return None
    elif node.type != 'variable_expression':
        return None
    if node.text in (b'import', b'"import"'):
        return 'import'
    if node.text in (b'scopedImport', b'"scopedImport"'):
        return 'scopedImport'
    return None


def discover(context: ScanContext) -> Discovery:
    found = inventory(context)
    for file, _, root in sources(context, 'nix', found.diagnostics, fixed=found.fixed):
        for node in walk(root):
            if name := _import_name(node):
                call = node.parent
                if call is None or call.type != 'apply_expression' or call.child_by_field_name('function') != node:
                    issue(found, file, node, 'indirect Nix import')
                    continue
                arg = call.child_by_field_name('argument')
                while arg is not None and arg.type == 'parenthesized_expression':
                    arg = arg.child_by_field_name('expression')
                if arg is None or arg.type != 'path_expression' or name == 'scopedImport':
                    issue(found, file, node, 'expected a literal local import path')
            elif node.type == 'path_expression':
                parent = node.parent
                while parent is not None and parent.type == 'parenthesized_expression':
                    parent = parent.parent
                assert parent is not None and node.text is not None
                operator = parent.child_by_field_name('operator')
                if node.text.startswith(b'/') or any(c.type == 'interpolation' for c in node.named_children):
                    issue(found, file, node, 'absolute or interpolated Nix path')
                elif operator is not None and operator.text == b'+':
                    issue(found, file, node, 'computed Nix path')
                else:
                    function = parent.child_by_field_name('function')
                    imported = _import_name(function) == 'import'
                    reference(found, file, node, quoted=False, default_file='default.nix' if imported else None)
    return found


def classify(path: PurePosixPath) -> FileRole:
    owns = is_owner(path)
    return FileRole(owns, owns and path.name not in {'default.nix', 'flake.nix', 'shell.nix'})


LANGUAGE = Language('nix', ('.nix',), discover, classify, rewrite=rewrite)
