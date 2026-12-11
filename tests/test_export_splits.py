import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import test_scan


class ExportSplitTests(unittest.TestCase):
    setUp = test_scan.ScanTests.setUp
    write = test_scan.ScanTests.write
    cli = test_scan.ScanTests.cli

    def fixture(self, order):
        for path, source in {
            "site/tsconfig.json": '{"compilerOptions":{"paths":{"@/*":["./*"]}}}',
            "site/src/app/(main)/one/page.tsx": order,
            "site/src/app/(main)/layout.tsx": 'export { shared as generateMetadata } from "@/widgets";',
            "site/src/app/scripts/page.tsx": 'export { second as default } from "@/barrel";',
            "site/src/app/three/page.tsx": 'export default 0;',
            "site/src/app/_private/page.tsx": 'import * as widgets from "@/widgets"; export default widgets;',
            "site/barrel.ts": ('export { first as one, second, detail, rebound } from "./alias";'
                               'export * as unused from "./widgets";'),
            "site/alias.ts": ('export { default as first, second, detail } from "./widgets";'
                              'export { one as rebound } from "./barrel";'),
            "site/helper.ts": ('import { Props } from "./widgets"; export type LocalProps = Props;'
                               'export { detail, rebound } from "./barrel";'),
            "site/widgets.ts": 'export default 1; export const second = 2, shared = 3, detail = 4; export interface Props {}',
        }.items():
            self.write(path, source)
        records = [{"type": "meta", "schema_version": 1, "route_count": 3, "selected_routes": 3}]
        records.extend({"type": "route", "route": route} for route in ("/one", "/scripts", "/three"))
        for route, filename, size in [
            ("/one", "[client-fs]/first.js", 900),
            ("/one", "[client-fs]/second.js", 700),
            ("/scripts", "[client-fs]/first.js", 1300),
            ("/one", "[output]/server.js", 9000),
        ]:
            records.append({"type": "part", "route": route, "filename": filename,
                            "source_path": "[project]/site/widgets.ts", "size": size})
        self.write("graph.jsonl", "\n".join(map(json.dumps, records)))

    def test_ranks_distinct_page_users_from_runtime_imports_and_analyzer_bytes(self):
        imports = ['import { one } from "@/barrel";', 'import { detail, rebound } from "@/helper";']
        for order in (imports, imports[::-1]):
            with self.subTest(order=order):
                self.fixture("\n".join([*order, "export default [one, detail, rebound];"]))
                baseline = self.cli("scan", "typescript", "site", "--infer-features")
                report = self.cli("scan", "typescript", "site", "--infer-features", "--bundle-analysis", "graph.jsonl")
                self.assertEqual(report.pop("exportSplits"), [{
                    "file": "site/widgets.ts",
                    "clientBytesByRoute": {"/one": 1600, "/scripts": 1300},
                    "groups": [
                        {"exports": ["default", "detail", "shared"], "pages": ["/one"]},
                        {"exports": ["second"], "pages": ["/scripts"]},
                    ],
                }])
                self.assertEqual(report, baseline)
                self.assertEqual(self.cli("scan", "typescript", "site", "--bundle-analysis", "graph.jsonl",
                                          "--min-split-bytes", "1601")["exportSplits"], [])

    def test_opaque_uses_do_not_guess_export_ownership(self):
        self.fixture('export { one as default } from "@/barrel";')
        self.assertEqual([item["file"] for item in self.cli(
            "scan", "typescript", "site", "--bundle-analysis", "graph.jsonl")["exportSplits"]], ["site/widgets.ts"])
        for source in ['import * as widgets from "@/widgets"; export default widgets;',
                       'export * from "@/widgets";', 'export default import("@/widgets");',
                       'import { second } from "@/widgets"; export { second as default };',
                       'export { unused as default } from "@/barrel";']:
            with self.subTest(source=source):
                self.write("site/src/app/three/page.tsx", source)
                report = self.cli("scan", "typescript", "site", "--bundle-analysis", "graph.jsonl")
                self.assertEqual(report["exportSplits"], [])

    def test_limits_page_ownership_to_the_analyzed_app_router(self):
        self.fixture('export { one as default } from "@/barrel";')
        self.write("site/src/app/unbuilt/page.tsx", 'export * from "@/widgets";')
        args = ("scan", "typescript", "site", "--bundle-analysis", "graph.jsonl")
        self.assertEqual([item["file"] for item in self.cli(*args)["exportSplits"]], ["site/widgets.ts"])
        self.write("site/app/route.ts", "export function GET() {}")
        self.assertEqual(self.cli(*args)["exportSplits"], [])

    def test_does_not_count_undeclared_framework_exports(self):
        self.fixture('export { default } from "@/src/app/scripts/page";')
        self.write("site/src/app/scripts/page.tsx", "export default 1;")
        records = [
            {"type": "meta", "schema_version": 1, "route_count": 2, "selected_routes": 2},
            {"type": "route", "route": "/one"},
            {"type": "route", "route": "/scripts"},
            {"type": "part", "route": "/scripts", "filename": "[client-fs]/page.js",
             "source_path": "[project]/site/src/app/scripts/page.tsx", "size": 2048},
        ]
        self.write("graph.jsonl", "\n".join(map(json.dumps, records)))
        report = self.cli("scan", "typescript", "site", "--bundle-analysis", "graph.jsonl")
        self.assertEqual(report["exportSplits"], [])

    def test_reports_linked_sources_under_their_real_path(self):
        self.write("site/tsconfig.json", '{"compilerOptions":{"paths":{"@/*":["./*"]}}}')
        self.write("shared/widgets.ts", "export const one = 1, two = 2; export type Widget = number;")
        self.write("shared/barrel.ts", 'export { two, Widget } from "./widgets";')
        self.write("site/app/one/page.ts", (
            'export { one as default, Widget as generateMetadata } from "@/shared/widgets";'
            'export { two as generateViewport } from "@/dist/widgets";'
        ))
        self.write("site/app/two/page.ts", 'export { two as default } from "@/other/barrel";')
        (self.root / "site/shared").symlink_to("../shared", target_is_directory=True)
        (self.root / "site/other").symlink_to("../shared", target_is_directory=True)
        (self.root / "site/dist").symlink_to("../shared", target_is_directory=True)
        (self.root / "shared/loop").symlink_to(".", target_is_directory=True)
        records = [{"type": "meta", "schema_version": 1, "route_count": 2, "selected_routes": 2}]
        for route in ("/one", "/two"):
            records.extend([
                {"type": "route", "route": route},
                {"type": "part", "route": route, "filename": "[client-fs]/widgets.js",
                 "source_path": "[project]/shared/widgets.ts", "size": 2048},
            ])
        self.write("graph.jsonl", "\n".join(map(json.dumps, records)))
        args = ("scan", "typescript", "site")
        baseline = self.cli(*args)
        report = self.cli(*args, "--bundle-analysis", "graph.jsonl")
        self.assertEqual(report["exportSplits"], [{
            "file": "shared/widgets.ts", "clientBytesByRoute": {"/one": 2048, "/two": 2048},
            "groups": [{"exports": ["one"], "pages": ["/one"]}, {"exports": ["two"], "pages": ["/two"]}],
        }])
        self.assertEqual(report["graph"], baseline["graph"])
        self.assertEqual(report["preview"], baseline["preview"])

    def test_does_not_follow_links_outside_the_checkout(self):
        with TemporaryDirectory() as scratch:
            (Path(scratch) / "widgets.ts").write_text("export const one = 1, two = 2;")
            self.write("site/tsconfig.json", "{}")
            self.write("site/app/one/page.ts", 'export { one as default } from "../../shared/widgets";')
            self.write("site/app/two/page.ts", 'export { two as default } from "../../shared/widgets";')
            (self.root / "site/shared").symlink_to(scratch, target_is_directory=True)
            records = [{"type": "meta", "schema_version": 1, "route_count": 2, "selected_routes": 2}]
            for route in ("/one", "/two"):
                records.extend([
                    {"type": "route", "route": route},
                    {"type": "part", "route": route, "filename": "[client-fs]/widgets.js",
                     "source_path": "[project]/site/shared/widgets.ts", "size": 2048},
                ])
            self.write("graph.jsonl", "\n".join(map(json.dumps, records)))
            report = self.cli("scan", "typescript", "site", "--bundle-analysis", "graph.jsonl")
            self.assertEqual(report["exportSplits"], [])
            self.assertIn({"file": "site/shared", "line": 1, "reason": "symbolic path not scanned"},
                          report["diagnostics"])

    def test_refuses_incomplete_exports(self):
        self.write("tsconfig.json", "{}")
        self.write("app/page.ts", "export default 0;")
        for selected, expected in [(1, "without --route"), (2, "route records do not match")]:
            with self.subTest(selected=selected):
                self.write("graph.jsonl", json.dumps({
                    "type": "meta", "schema_version": 1, "route_count": 2, "selected_routes": selected,
                }))
                self.assertIn(expected, self.cli("scan", "typescript", "--bundle-analysis", "graph.jsonl", success=False))
