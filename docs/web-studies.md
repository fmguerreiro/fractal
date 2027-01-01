# Web codebase studies

These read-only studies show what Fractal suggests for two real TypeScript codebases, not changes their maintainers have accepted. The scans cover one package in each repository; imports outside that package and non-code dependencies can change the answer. Review a proposal before moving anything.

## Reproduce the scans

Use Fractal at commit [`bbd1dae340c889bbcbc80949b807c1d9c1834cef`](https://github.com/fmguerreiro/fractal/tree/bbd1dae340c889bbcbc80949b807c1d9c1834cef), Python 3.12, Node.js, Git, and the [TypeScript compiler required by Fractal](../README.md#install). Run `make setup PYTHON_BOOTSTRAP=python3.12` in the Fractal checkout and set `FRACTAL` to its absolute path. The commands invoke Fractal's source directly; they do not install or execute either scanned project. The policy makes all eligible files movable for the preview, but does not override fixed tests or declarations.

```sh
export FRACTAL=/absolute/path/to/fractal
mkdir -p web-studies && cd web-studies

git clone https://github.com/vercel/next.js.git next
git -C next checkout --detach 438814e9e6fc43888bf20ba20a47a53f15de578f
git clone https://github.com/excalidraw/excalidraw.git excalidraw
git -C excalidraw checkout --detach 65d0ecd9010eb5aaba3e504ca7c5bf851e36489e

printf '%s\n' '{"movable":["."]}' > next/policy.json
cp next/policy.json excalidraw/policy.json
(cd next && "$FRACTAL/.venv/bin/python" "$FRACTAL/fractal_planner.py" scan typescript packages/next --policy policy.json) > next.json
(cd excalidraw && "$FRACTAL/.venv/bin/python" "$FRACTAL/fractal_planner.py" scan typescript packages/excalidraw --policy policy.json) > excalidraw.json
```

The results below came from these commands on macOS with TypeScript 6.0.3. Counts are graph files, resolved file-to-file edges, proposed moves, pinned files, and diagnostic entries respectively. A file can have several diagnostics; these are not counts of broken files. Files without a move or pin are not necessarily missing from the graph.

| Scope | Files | Edges | Moves | Pinned | Diagnostics |
| --- | ---: | ---: | ---: | ---: | ---: |
| Next.js `packages/next` | 2,380 | 5,902 | 918 | 1,456 | 726 |
| Excalidraw `packages/excalidraw` | 574 | 2,355 | 143 | 431 | 324 |

How many files are shared? Under this policy, Fractal labels **850 of 2,380** Next.js graph files and **187 of 574** Excalidraw graph files `shareable`: eligible files with more than one distinct ownership-bearing importer in the scanned graph. Fixed files, including tests, are in the denominator but cannot receive that label. This is not a measurement of all shared code in either repository, nor of independent features: tests do not own dependencies and outside imports are excluded. Of proposed moves, 500 of 918 and 73 of 143 respectively have the reason `shared consumers`.

## Next.js: review a CLI move, reject a path-sensitive move

[Next.js source at the scanned revision](https://github.com/vercel/next.js/tree/438814e9e6fc43888bf20ba20a47a53f15de578f/packages/next) is the framework package, not a sample application. One proposal follows the dynamic import in [`src/bin/next.ts`](https://github.com/vercel/next.js/blob/438814e9e6fc43888bf20ba20a47a53f15de578f/packages/next/src/bin/next.ts#L869):

```text
Before                              Proposed
src/                                src/
  bin/next.ts                         bin/next.ts
  cli/internal/                       bin/next/
    agent-feedback-instructions.ts      agent-feedback-instructions.ts
```

The graph also records an import from the adjacent test, but tests do not decide ownership. The proposed new folder is named after the consuming file, so this is a candidate for human review, not a claim that Next.js should reorganize its CLI this way.

A concrete unsafe suggestion is moving `next-runtime.webpack-config.js` into `taskfile/`. [`taskfile.js`](https://github.com/vercel/next.js/blob/438814e9e6fc43888bf20ba20a47a53f15de578f/packages/next/taskfile.js#L3078) imports it, but the config also constructs paths relative to [`__dirname`](https://github.com/vercel/next.js/blob/438814e9e6fc43888bf20ba20a47a53f15de578f/packages/next/next-runtime.webpack-config.js#L118). Moving it changes those paths even if the import is rewritten. Keep it in place unless those runtime paths are reviewed separately. The scan also reports 305 references resolving outside scanned source files, 208 indirect requires, and 82 nonliteral module references; these are diagnostic entries, not proof that every affected file is unsafe.

## Excalidraw: follow the chart imports

[Excalidraw source at the scanned revision](https://github.com/excalidraw/excalidraw/tree/65d0ecd9010eb5aaba3e504ca7c5bf851e36489e/packages/excalidraw) provides a larger React application package. Its [`charts/index.ts`](https://github.com/excalidraw/excalidraw/blob/65d0ecd9010eb5aaba3e504ca7c5bf851e36489e/packages/excalidraw/charts/index.ts#L5) imports `charts.bar.ts`; the report proposes placing the latter below the importer. It also proposes a shared folder for `charts.constants.ts`, which the graph records as imported by the bar, line, radar, and helper files.

```text
Before                          Proposed (selected files)
charts/                         charts/
  index.ts                        index.ts
  charts.bar.ts                   index/
  charts.constants.ts               charts.bar.ts
  charts.helpers.ts                 charts.line.ts
  charts.line.ts                    charts.radar.ts
  charts.radar.ts                 shared/
                                    charts.constants.ts
                                    charts.helpers.ts
```

These paths show the planner's grouping, not an argument that `index/` is a desirable domain name. The scan reports 315 unresolved local-reference diagnostics, including the existing [`ToolIcon.scss` import](https://github.com/excalidraw/excalidraw/blob/65d0ecd9010eb5aaba3e504ca7c5bf851e36489e/packages/excalidraw/actions/actionExport.tsx#L30): a stylesheet is outside this TypeScript file graph, so that diagnostic is not evidence the import is broken. The graph also excludes the external app's imports, including the reference from `packages/excalidraw/tests/test-utils.ts` to `excalidraw-app/app_constants`; do not infer repository-wide ownership from this package-only scan.
