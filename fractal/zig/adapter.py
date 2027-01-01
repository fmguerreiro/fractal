"""Local Zig file imports, distinct from named modules supplied by the build."""

from pathlib import PurePosixPath

from fractal.language import Discovery, FileRole, Language, ScanContext, is_owner
from fractal.literal_paths import inventory, issue, reference, rewrite
from fractal.treesitter import sources, walk


def discover(context: ScanContext) -> Discovery:
    found = inventory(context)
    for file, _, root in sources(context, 'zig', found.diagnostics, fixed=found.fixed):
        build = PurePosixPath(file).name == 'build.zig'
        for node in walk(root):
            if build and node.type == 'string' and node.text and node.text.endswith(b'.zig"'):
                parent = node.parent
                assert parent is not None
                function = parent.child_by_field_name('function')
                if function and function.text and function.text.endswith(b'.path'):
                    reference(found, file, node)
                elif parent.type != 'arguments' or not parent.parent or parent.parent.type != 'builtin_function':
                    issue(found, file, node, 'unsupported Zig build path')
                continue
            if node.type != 'builtin_function':
                continue
            name = node.named_children[0].text
            if name in (b'@src', b'@cImport'):
                found.fixed.add(file)
            if name not in (b'@import', b'@embedFile'):
                continue
            args = [arg for arg in node.named_children[-1].named_children if not arg.is_extra]
            value = args[0].text if len(args) == 1 and args[0].type == 'string' else None
            if not value or b'\\' in value:
                issue(found, file, node, 'expected a literal Zig import or resource path')
            elif value.endswith(b'.zig"'):
                reference(found, file, args[0])
            elif name == b'@embedFile':
                found.fixed.add(file)
    return found


def classify(path: PurePosixPath) -> FileRole:
    owns = is_owner(path) and not path.name.endswith('_test.zig')
    return FileRole(owns, owns and path.name not in {'build.zig', 'main.zig', 'root.zig'})


LANGUAGE = Language('zig', ('.zig',), discover, classify, rewrite=rewrite)
