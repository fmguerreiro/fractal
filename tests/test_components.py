from argparse import Namespace

from fractal.components.adapter import VUE, rewrite
from fractal.language import Rewrite, ScanContext
from tests.rewrite_case import RewriteCase


class ComponentTests(RewriteCase):
    def context(self, sources):
        for name, source in sources.items():
            file = self.root / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(source.encode())
        return ScanContext(self.root, self.root, sorted(sources), True, [], Namespace())

    def test_rewrite_preserves_utf8_crlf_and_js_extension(self):
        source = '<script>\r\n// café\r\nimport { x } from "./dep.js";\r\nimport "./dep.js";\r\n</script>\r\n'
        scan = self.context({'Consumer.vue': source, 'dep.ts': 'export const x = 1;\n'})
        discovery = VUE.discover(scan)
        self.assertFalse(discovery.diagnostics)
        self.assertEqual(len(discovery.edges), 2)
        plan = Rewrite(scan, discovery, {'dep.ts': 'consumer/dep.ts'})
        rewrite(plan)
        self.assertEqual(plan.render('Consumer.vue', source.encode()),
                         source.replace('./dep.js', './consumer/dep.js').encode())

    def test_html_in_script_string_does_not_hide_import(self):
        source = '<script>const html = `<!-- <img src="logo.png"> -->`; import "./dep.js";</script>'
        result = VUE.discover(self.context({'View.vue': source, 'dep.js': 'export {}'}))
        self.assertFalse(result.diagnostics)
        self.assertEqual([edge['to'] for edge in result.edges], ['dep.js'])

    def test_js_import_with_competing_typed_or_declaration_files_is_ambiguous(self):
        for alternate in ('Widget.tsx', 'Widget.d.ts', 'Widget.jsx'):
            with self.subTest(alternate=alternate):
                scan = self.context({'View.vue': '<script lang="ts">import { Widget } from "./Widget.js"</script>',
                                     'Widget.js': 'export const Widget = 1;', alternate: 'export const Widget = 2;'})
                result = VUE.discover(scan)
                self.assertTrue(result.diagnostics)
                self.assertFalse(result.edges)

    def test_refuses_untracked_or_dynamic_references(self):
        for source in (
            '<script src="./external.js"></script>',
            '<style src="./external.css"></style>',
            '<style>.x { background: url(./image.png) }</style>',
            '<style>/* <!-- */ .x { background: url(./icon.png) } /* --> */</style>',
            '<template><div title="<!--" /></template><style>.x{background:url(./x.png)}</style><!-- end -->',
            '<style>.x { background-image: image-set("./icon.png" 1x) }</style>',
            '<style lang="scss">@use "./colors";</style>',
            '<style>@forward "./colors";</style>',
            '<style type="text/less">@plugin "./plugin";</style>',
            '<img src="./image.png">',
            '<script>import(path)</script>',
        ):
            with self.subTest(source=source):
                scan = self.context({'Component.vue': source})
                self.assertTrue(VUE.discover(scan).diagnostics)

    def test_canonical_root_allows_root_symlink_but_rejects_source_symlinks(self):
        self.context({'source.vue': '<style scoped>.x { color: red }</style>'})
        alias = self.root.parent / (self.root.name + '-alias')
        alias.symlink_to(self.root, target_is_directory=True)
        self.addCleanup(alias.unlink)
        scan = ScanContext(alias, alias, ['source.vue'], True, [], Namespace())
        self.assertFalse(VUE.discover(scan).diagnostics)

        (self.root / 'link.vue').symlink_to('source.vue')
        scan.files = ['link.vue']
        with self.assertRaisesRegex(ValueError, 'not a regular source file'):
            VUE.discover(scan)

        (self.root / 'real').mkdir()
        (self.root / 'real' / 'nested.vue').write_text('<style></style>')
        (self.root / 'linked').symlink_to('real', target_is_directory=True)
        scan.files = ['linked/nested.vue']
        with self.assertRaisesRegex(ValueError, 'not a regular source file'):
            VUE.discover(scan)

        for file in ('../outside.vue', str((self.root / 'source.vue').resolve())):
            scan.files = [file]
            with self.assertRaisesRegex(ValueError, 'not a regular source file'):
                VUE.discover(scan)
