# Python and Terraform scan studies

These read-only previews show what Fractal finds in three public projects and where its recommendations need human judgment. The Python policy selects all eligible paths, as a default scan does. No project code was installed or executed, and no move was applied.

## Reproduce

Use a checkout of Fractal with its dependencies set up, Python 3.12, Git, and Go 1.23 or newer. Set `FRACTAL` to the absolute path of that Fractal checkout and `PYTHON` to its Python interpreter. The commands below clone source into a temporary directory, check out the exact revisions, and save the raw reports there. They run Fractal, not the cloned projects. If `GOROOT` or `GOBIN` points to a different Go installation than `go` on `PATH`, unset them for the Terraform scan.

```sh
export FRACTAL=/absolute/path/to/fractal
export PYTHON="$FRACTAL/.venv/bin/python"
WORK=$(mktemp -d)
printf '%s\n' '{"movable":["."]}' > "$WORK/policy.json"

git clone https://github.com/psf/requests.git "$WORK/requests"
git -C "$WORK/requests" checkout c184a0aa7339f34552864ca8adcd1b9b5191e9ea
git clone https://github.com/pallets/flask.git "$WORK/flask"
git -C "$WORK/flask" checkout 49943b5a94413a530761350f04e896f76e8d620e
git clone https://github.com/terraform-aws-modules/terraform-aws-vpc.git "$WORK/terraform-aws-vpc"
git -C "$WORK/terraform-aws-vpc" checkout de96717ffa9ef9315ea14687055c0d53f85db5c6

(cd "$WORK/requests" && PYTHONPATH="$FRACTAL" "$PYTHON" "$FRACTAL/fractal_planner.py" scan python . --policy "$WORK/policy.json") > "$WORK/requests.json"
(cd "$WORK/flask" && PYTHONPATH="$FRACTAL" "$PYTHON" "$FRACTAL/fractal_planner.py" scan python . --policy "$WORK/policy.json") > "$WORK/flask.json"
(cd "$WORK/terraform-aws-vpc" && env -u GOROOT -u GOBIN PYTHONPATH="$FRACTAL" "$PYTHON" "$FRACTAL/fractal_planner.py" scan terraform . --recommend) > "$WORK/vpc.json"
printf 'Reports and sources: %s\n' "$WORK"
```

Each scan covers the whole cloned checkout. Counts below are entries in the reports, not estimates of code quality. The examples show only relevant paths; proposed trees are not applied changes.

## Requests: public import paths look movable

[Requests at `c184a0a`](https://github.com/psf/requests/tree/c184a0aa7339f34552864ca8adcd1b9b5191e9ea) produced 37 graph files, 116 edges, two moves, 35 pinned files and five diagnostics.

```text
Before                          Proposed
src/requests/                   src/requests/
  status_codes.py                 shared/
  structures.py                     status_codes.py
                                    structures.py
```

The report calls both moves `shared consumers`: for example, `models.py` and `sessions.py` import both modules. But this is a bad recommendation for a public library without an API compatibility plan. Requests' [API documentation names `requests.status_codes`](https://github.com/psf/requests/blob/c184a0aa7339f34552864ca8adcd1b9b5191e9ea/docs/api.rst#L113), and its own [tests import `requests.structures`](https://github.com/psf/requests/blob/c184a0aa7339f34552864ca8adcd1b9b5191e9ea/tests/test_structures.py#L3). Moving these modules and rewriting only the checkout's imports would not preserve those external paths. The diagnostics also include dynamic imports in `compat.py` and `packages.py`, two skipped symbolic paths, and an unresolved test import.

## Flask: a shared signal module may be part of the interface

[Flask at `49943b5`](https://github.com/pallets/flask/tree/49943b5a94413a530761350f04e896f76e8d620e) produced 83 graph files, 197 edges, one move, 82 pinned files and two dynamic-import diagnostics.

```text
Before                          Proposed
src/flask/                      src/flask/
  signals.py                      shared/
                                    signals.py
```

The report identifies shared consumers including `app.py`, `ctx.py` and `templating.py`. Flask's [package initializer re-exports these signals](https://github.com/pallets/flask/blob/49943b5a94413a530761350f04e896f76e8d620e/src/flask/__init__.py#L25), and its [documentation tells users to import them from `flask`](https://github.com/pallets/flask/blob/49943b5a94413a530761350f04e896f76e8d620e/docs/signals.rst#L45). A rewrite would need to preserve those exports; the scan alone also cannot establish whether external callers import `flask.signals` directly. Treat the move as a compatibility question, not an automatic cleanup. The diagnostics flag dynamic imports in `cli.py` and `helpers.py`.

## Terraform AWS VPC: grouped is not the same as extractable

[Terraform AWS VPC at `de96717`](https://github.com/terraform-aws-modules/terraform-aws-vpc/tree/de96717ffa9ef9315ea14687055c0d53f85db5c6) produced 19 modules, 43 local calls, no moves, 19 pinned modules, 13 scan diagnostics, 13 groups and no extraction suggestions. All 13 groups are marked `already_grouped`; this is not a proposal to rearrange files. For example, five connected flow-log, CloudWatch and IAM resources are already in [`vpc-flow-logs.tf`](https://github.com/terraform-aws-modules/terraform-aws-vpc/blob/de96717ffa9ef9315ea14687055c0d53f85db5c6/vpc-flow-logs.tf#L34):

```text
Before                          Recommendation
terraform-aws-vpc/              terraform-aws-vpc/
  vpc-flow-logs.tf                 vpc-flow-logs.tf  (already grouped)
  outputs.tf                      outputs.tf
```

The grouping includes `aws_flow_log.this` and its CloudWatch log group and IAM resources; outputs in `outputs.tf` reference the flow log. The recommendation is useful evidence of a connected group, not proof that extracting a module preserves provider wiring, resource addresses, instance keys or state. Another group combines 22 blocks in `main.tf`, including private and intra subnets, network ACLs, and VPN resources: being in one file does not establish that this broad set is one coherent module. The 13 diagnostics flag `path.cwd` in examples, such as [`examples/simple/main.tf`](https://github.com/terraform-aws-modules/terraform-aws-vpc/blob/de96717ffa9ef9315ea14687055c0d53f85db5c6/examples/simple/main.tf#L8); those roots are not verified for recommendations. No Terraform commands, state access, or cloud operations are involved in this preview.
