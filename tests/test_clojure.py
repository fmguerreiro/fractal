import argparse

from fractal.clojure.adapter import discover, rewrite
from fractal.language import Rewrite, ScanContext
from tests.rewrite_case import RewriteCase


class ClojureTests(RewriteCase):
    def context(self):
        files = sorted(path.relative_to(self.root).as_posix() for path in self.root.rglob("*.clj"))
        return ScanContext(self.root, self.root, files, True, [], argparse.Namespace())

    def test_rewrites_namespaces_and_explicit_references_but_not_aliases(self):
        self.put("src/app/util.clj", "(ns app.util)\n(def value :app.util/key)\n")
        self.put("src/app/service.clj", '(ns app.service (:require [app.util :as u]))\n; note\r'
                 '(def value [u/value app.util/value :app.util/key :u/key "app.util/value"])\n')
        context = self.context()
        found = discover(context)
        self.assertEqual(found.diagnostics, [])
        plan = Rewrite(context, found, {"src/app/util.clj": "src/app/service/util.clj"})
        rewrite(plan)
        service = plan.render("src/app/service.clj", (self.root / "src/app/service.clj").read_bytes()).decode()
        self.assertIn("[app.service.util :as u]", service)
        self.assertIn('u/value app.service.util/value :app.util/key :u/key "app.util/value"', service)
        moved = plan.render("src/app/util.clj", (self.root / "src/app/util.clj").read_bytes()).decode()
        self.assertIn("(ns app.service.util)", moved)
        self.assertIn(":app.util/key", moved)

    def test_generated_classes_and_auto_resolved_keys_are_refused(self):
        for source in (
            "(defrecord Foo [id])\n(def x (app.util.Foo. 1))",
            "(clojure.core/deftype Foo [id])",
            "(definterface Foo (run []))",
            "(defprotocol Foo (run [this]))",
            "(gen-class)",
            "(gen-interface)",
            "(def x ::key)",
            "(def x ::u/key)",
            "(def x #::u{:key 1})",
            "(defn read-id [{:keys [app.util/id]}] id)",
            "(defn read-id [{:syms [app.util/id]}] id)",
        ):
            with self.subTest(source=source):
                self.put("src/app/util.clj", "(ns app.util)\n" + source + "\n")
                context = self.context()
                found = discover(context)
                self.assertTrue(found.diagnostics)
                with self.assertRaises(ValueError):
                    rewrite(Rewrite(context, found, {"src/app/util.clj": "src/app/service/util.clj"}))

    def test_unsupported_reader_dynamic_and_mismatched_names_are_diagnosed(self):
        for file, source in {
            "src/app/quoted.clj": "(ns app.quoted)\n(def x 'app.util/value)\n",
            "src/app/dynamic.clj": '(ns app.dynamic)\n(require (symbol "app.util"))\n',
            "src/app/keyword.clj": "(ns app.keyword)\n(def x ::key)\n",
            "src/app/wrong.clj": "(ns app.other)\n",
        }.items():
            self.put(file, source)
        context = self.context()
        self.assertEqual({item["file"] for item in discover(context).diagnostics}, set(context.files))

    def test_duplicate_namespace_is_diagnosed(self):
        self.put("src/app/util.clj", "(ns app.util)\n")
        self.put("test/app/util.clj", "(ns app.util)\n")
        self.assertTrue(discover(self.context()).diagnostics)
