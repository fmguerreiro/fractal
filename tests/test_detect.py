from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from fractal.detect import SUFFIXES, detect, missing


class DetectionTests(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()

    def create(self, name, contents=""):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents)
        return path

    def test_signals_and_shared_scanners(self):
        for name in ("src/a.js", "src/b.ts", "src/c.vue", "src/d.svelte", "src/e.astro",
                     "src/app.c", "src/lib.cpp", "src/dep.h", "main.tf.json", "tests/a.tftest.hcl"):
            self.create(name)
        found = detect(self.root, self.root)
        self.assertEqual(found.languages["typescript"], ["src/a.js", "src/b.ts"])
        self.assertEqual(found.languages["c"], ["src/app.c", "src/dep.h"])
        self.assertEqual(found.languages["cpp"], ["src/dep.h", "src/lib.cpp"])
        self.assertEqual(found.languages["terraform"], ["main.tf.json", "tests/a.tftest.hcl"])
        self.assertEqual(found.scanners()["astro"], ["astro", "svelte", "vue"])
        self.assertEqual(found.scanners()["c"], ["c", "cpp"])
        self.assertEqual(found.scanners()["typescript"], ["typescript"])
        self.assertEqual(found.scanners()["terraform"], ["terraform"])
        self.assertEqual(found.files, sorted(found.files))
        self.assertIn(".tf.json", SUFFIXES)

    def test_headers_use_nearest_source_then_manifest_then_c_fallback(self):
        self.create("CMakeLists.txt", 'project(description DESCRIPTION "C library (v2) #1" LANGUAGES CXX)\n')
        self.create("include/project.h")
        self.create("other/only.h")
        self.create("other/near.c")
        self.create("other/nested/local.h")
        self.create("other/nested/sibling.cpp")
        found = detect(self.root, self.root)
        self.assertEqual(found.languages["c"], ["other/near.c", "other/only.h"])
        self.assertEqual(found.languages["cpp"], ["include/project.h", "other/nested/local.h", "other/nested/sibling.cpp"])
        self.create("CMakeLists.txt", "project(example)\n")
        found = detect(self.root, self.root)
        self.assertIn("include/project.h", found.languages["c"])
        self.assertNotIn("CMakeLists.txt", found.files)

    def test_auxiliary_only_is_not_a_language_but_keeps_inputs(self):
        names = ["a.inc", "a.uid", "a.res", "a.scn", "a.tscn", "a.tres", "project.godot",
                 "a.fsproj", "a.cabal", "types.d.ts", "test.tfmock.json"]
        for name in names:
            self.create(name)
        found = detect(self.root, self.root)
        self.assertEqual(found.languages, {})
        self.assertEqual(found.files, sorted(names))

    def test_exclusions_symlinks_and_scoped_directory(self):
        self.create("project/a.py")
        self.create("project/node_modules/package/a.js")
        self.create("project/.venv/ignored.py")
        self.create("outside.go")
        (self.root / "project" / "link.py").symlink_to(self.root / "outside.go")
        (self.root / "project" / "linked").symlink_to(self.root)
        found = detect(self.root, self.root / "project")
        self.assertEqual(found.languages, {"python": ["project/a.py"]})
        self.assertEqual(found.files, ["project/a.py"])
        self.assertEqual([d["file"] for d in found.diagnostics], ["project/linked", "project/link.py"])

    def test_missing_dependencies_are_probed_without_importing_or_executing(self):
        with mock.patch("fractal.detect.find_spec", return_value=None) as spec, \
             mock.patch("fractal.detect.shutil.which", return_value=None), \
             mock.patch("fractal.detect.Path.home", return_value=self.root):
            self.assertEqual(missing("csharp"), ["tree_sitter", "tree_sitter_c_sharp"])
            self.assertEqual(spec.call_count, 2)
            self.assertEqual(missing("terraform"), ["go"])
            self.assertEqual(missing("swift"), ["tree_sitter", "tree_sitter_swift", "swiftc"])
            self.assertEqual(missing("python"), [])

    def test_swift_compiler_without_index_library(self):
        compiler = self.create("swiftc", '#!/bin/sh\necho \'{"paths":{"runtimeResourcePath":"'
                               + str(self.root) + '/lib/swift"}}\'\n')
        compiler.chmod(0o755)
        with mock.patch.dict("os.environ", PATH=str(self.root)):
            self.assertIn("libIndexStore", missing("swift"))
            self.create("lib/libIndexStore.so")
            self.assertNotIn("libIndexStore", missing("swift"))

    def test_typescript_compiler_matches_actual_install_locations(self):
        with mock.patch("fractal.detect.shutil.which", return_value="/bin/node"), \
             mock.patch("fractal.detect.Path.home", return_value=self.root), \
             mock.patch("fractal.detect.Path.is_file", return_value=False):
            self.assertEqual(missing("vue"), ["typescript"])
        self.create(".cache/fractal/node_modules/typescript/lib/typescript.js")
        with mock.patch("fractal.detect.shutil.which", return_value="/bin/node"), \
             mock.patch("fractal.detect.Path.home", return_value=self.root):
            self.assertEqual(missing("typescript"), [])
