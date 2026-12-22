"""Read-only Terraform resource layout evidence; never evaluates configuration."""

from collections import Counter, defaultdict
from pathlib import Path

from fractal.terraform.scan import MOCK_SUFFIXES, TEST_SUFFIXES

_ENVIRONMENTS = {"dev", "development", "stage", "staging", "stg", "prod", "production"}
_POLICY = ("@block.", "lifecycle", "provider", "count", "for_each", "depends_on", "dynamic.",
           "policy", "condition", "attribute_condition", "attribute_mapping", "allowed_audiences",
           "permission", "role", "member", "disable_on_destroy")


def _address(block):
    labels = block.get("labels") or []
    if block["type"] == "resource" and len(labels) == 2:
        return ".".join(labels)
    if labels:
        return ".".join([block["type"], *labels])
    return block["type"]


def _reference_kind(block_type, name):
    if block_type in {"resource", "data"}:
        if name == "provider":
            return "provider binding"
        if name.startswith("lifecycle."):
            return "lifecycle"
    if ((name == "depends_on" and block_type in {"resource", "data", "module", "output"})
            or (name == "data.depends_on" and block_type == "check")):
        return "ordering"
    return "value"


def _edges_through_locals(resources, refs):
    local_targets = defaultdict(list)
    for ref in refs:
        if ref["from"].startswith("local."):
            local_targets[ref["from"]].append(ref["to"])
    edges = []
    for ref in refs:
        if (ref["from"].startswith("local.") or not ref["to"].startswith("local.")
                or ref["kind"] == "provider binding"):
            continue
        pending, seen = [ref["to"]], set()
        while pending:
            target = pending.pop()
            if target in seen:
                continue
            seen.add(target)
            if target in resources:
                edges.append({**ref, "to": target, "via": ref["to"]})
            pending.extend(local_targets.get(target, ()))
    return edges


def _root_evidence(root, docs, links, unindexed):
    blocks, problems = [], []
    for doc in docs:
        path = Path(doc["path"])
        if doc["test"]:
            if path.parent == root or (path.parent.name == "tests" and path.parent.parent == root):
                problems.append({"file": str(path), "line": 1, "reason": "Terraform test references are not indexed"})
            continue
        if path.parent != root:
            continue
        name = path.name
        if name.endswith(".json"):
            problems.append({"file": str(path), "line": 1, "reason": "Terraform JSON resource evidence is unsupported"})
        if name == "override.tf" or name.endswith("_override.tf"):
            problems.append({"file": str(path), "line": 1, "reason": "Terraform override files are unsupported"})
        for block in doc.get("blocks", []):
            blocks.append({**block, "file": str(path), "address": _address(block)})
    for path in sorted(set(links) | set(unindexed)):
        test_file = (path.parent == root / "tests" and
                     path.name.endswith((*TEST_SUFFIXES, *MOCK_SUFFIXES)))
        if path.parent == root or root.is_relative_to(path) or test_file:
            problems.append({"file": str(path), "line": 1, "reason": "symbolic link or unsupported file is not indexed"})
    resources = {b["address"]: b for b in blocks if b["type"] == "resource"}
    for address, count in Counter(b["address"] for b in blocks if b["type"] == "resource").items():
        if count > 1:
            problems.append({"file": str(root), "line": 1, "reason": "duplicate resource address", "address": address})
    declared = {b["address"] for b in blocks}
    locals_ = {a["name"].split(".")[0] for b in blocks if b["type"] == "locals" for a in b.get("attrs", [])}
    aliases = set()
    for block in blocks:
        if block["type"] != "provider" or len(block.get("labels") or []) != 1:
            continue
        for attr in block.get("attrs", []):
            if attr["name"] == "alias":
                if "static" not in attr:
                    problems.append({"file": block["file"], "line": block["line"],
                                     "reason": "unsupported provider alias"})
                else:
                    aliases.add((block["labels"][0], attr["static"]))
    refs = []
    for block in blocks:
        for attr in block.get("attrs", []):
            name = attr["name"]
            kind = _reference_kind(block["type"], name)
            if kind == "provider binding" and attr.get("unsupported"):
                problems.append({"file": block["file"], "line": block["line"],
                                 "reason": "unsupported provider binding"})
            for ref in attr.get("refs", []):
                parts = ref["parts"]
                if len(parts) < 2 and kind != "provider binding":
                    continue
                if len(parts) == 1:
                    parts = [parts[0], ""]
                first, second = parts[:2]
                target = ".".join(parts[:3]) if first == "data" and len(parts) >= 3 else ".".join(parts[:2])
                if kind == "provider binding":
                    known = not second or (first, second) in aliases
                elif first == "local":
                    known = second in locals_
                elif first in {"path", "terraform", "count", "each", "self"}:
                    known = True
                elif first == "var":
                    known = "variable." + second in declared
                elif first == "module" or first == "data":
                    known = target in declared
                else:
                    known = target in resources
                if not known:
                    problems.append({"file": block["file"], "line": ref["line"],
                                     "reason": "unresolved or unsupported reference", "address": target})
                source = "local." + attr["name"].split(".")[0] if block["type"] == "locals" else block["address"]
                refs.append({"from": source, "to": target.rstrip("."), "attribute": attr["name"],
                             "kind": kind, "file": block["file"], "line": ref["line"]})
    refs.extend(_edges_through_locals(resources, refs))
    return blocks, resources, refs, problems


def _components(resources, refs):
    neighbors = {address: set() for address in resources}
    consumers = {address: set() for address in resources}
    for ref in refs:
        a, b = ref["from"], ref["to"]
        if ref["kind"] == "value" and a in neighbors and b in neighbors and a != b:
            neighbors[a].add(b)
            neighbors[b].add(a)
            consumers[b].add(a)
    # A shared prerequisite does not join all of its consumers into one feature.
    hubs = {address for address, users in consumers.items()
            if len(users) >= 4 or address.split(".")[0].endswith("_provider_registration")}
    components, seen = [], set(hubs)
    for start in sorted(neighbors):
        if start in seen:
            continue
        pending, group = [start], set()
        while pending:
            node = pending.pop()
            if node in seen:
                continue
            seen.add(node)
            group.add(node)
            pending.extend(neighbors[node] - seen)
        if len(group) >= 2:
            components.append(group)
    return components, hubs


def _component(root, group, resources, refs, hubs):
    blocks = [resources[address] for address in sorted(group)]
    files = Counter(block["file"] for block in blocks)
    ranked = files.most_common()
    if len(files) == 1:
        kind, destination = "already_grouped", ranked[0][0]
    elif ranked[0][1] * 2 > len(blocks):
        kind, destination = "group", ranked[0][0]
    else:
        kind, destination = "abstain", None
    return {"root": str(root), "kind": kind, "destination": destination,
            "blocks": [{"address": b["address"], "file": b["file"], "line": b["line"]} for b in blocks],
            "references": [r for r in refs if r["from"] in group or r["to"] in group],
            "stays_out": sorted(set(resources) - group),
            "shared_hubs": sorted(hubs),
            **({"reason": "no clear existing destination file"} if destination is None else {})}


def _shape(group, resources, refs):
    addresses = frozenset(group)
    edges = frozenset((r["from"], r["to"], r["attribute"]) for r in refs
                      if r["from"] in group and r["to"] in group)
    attrs = {}
    for address in group:
        by_name = defaultdict(list)
        for attr in resources[address].get("attrs", []):
            by_name[attr["name"]].append(attr["hash"])
        attrs[address] = {name: hashes if name.startswith("@block.") else sorted(hashes)
                          for name, hashes in by_name.items()}
    return addresses, edges, attrs


def _compare(left, right):
    lroot, lgroup, lresources, lrefs = left
    rroot, rgroup, rresources, rrefs = right
    la, le, lattrs = _shape(lgroup, lresources, lrefs)
    ra, re, rattrs = _shape(rgroup, rresources, rrefs)
    if len(la & ra) < 2 or len(la & ra) * 2 < max(len(la), len(ra)):
        return None
    differences, inputs = [], []
    if la != ra:
        differences.append("resource addresses differ")
    if le != re:
        differences.append("resource reference edges differ")
    for address in sorted(la & ra):
        for name in sorted(set(lattrs[address]) | set(rattrs[address])):
            if lattrs[address].get(name) != rattrs[address].get(name):
                item = {"address": address, "attribute": name}
                internal = any(r["from"] == address and r["attribute"] == name and r["to"] in group
                               for refs, group in ((lrefs, lgroup), (rrefs, rgroup)) for r in refs)
                if name.startswith(_POLICY) or internal:
                    differences.append(item)
                else:
                    inputs.append(item)
    result = {"callers": [str(lroot), str(rroot)], "differences": differences,
              "candidate_inputs": inputs}
    if differences:
        result.update(kind="abstain", reason="resource, reference, or policy structure differs; review separately")
        return result
    # Locals stay in the root, so the module boundary crosses at the local itself.
    incoming = [r for refs, group in ((lrefs, lgroup), (rrefs, rgroup)) for r in refs
                if r["from"] not in group and r["to"] in group and "via" not in r]
    external = [r for refs, group in ((lrefs, lgroup), (rrefs, rgroup)) for r in refs
                if r["from"] in group and r["to"] not in group and "via" not in r]
    triggers = [r for r in incoming + external if r["attribute"] == "lifecycle.replace_triggered_by"]
    if triggers:
        result.update(kind="abstain", reason="replacement trigger crosses the module boundary",
                      differences=triggers)
        return result
    prerequisites = [r for r in incoming + external if r["kind"] == "ordering"]
    outputs = [r for r in incoming if r["kind"] != "ordering"]
    wiring = [r for r in external if r["kind"] == "provider binding"]
    inputs = [r for r in external if r["kind"] in {"value", "lifecycle"}
              and r["to"].split(".")[0] not in {"each", "count", "self", "path", "terraform"}]
    result.update(kind="review_extraction", blocks=sorted(la), external_inputs=inputs,
                  provider_wiring=wiring, prerequisites=prerequisites, candidate_outputs=outputs,
                  address_patterns=[{"old": address, "new": "module.<chosen_name>." + address} for address in sorted(la)],
                  note="Review only; root outputs stay put. Instance keys, provider wiring, state moves and runtime equivalence are not inferred.")
    return result


def _family(root):
    name = root.name.lower()
    if name in _ENVIRONMENTS:
        return root.parent, ""
    for environment in _ENVIRONMENTS:
        for separator in ("-", "_"):
            suffix = separator + environment
            if name.endswith(suffix) and len(name) > len(suffix):
                return root.parent, name[:-len(suffix)]
    return None


def recommend_layout(docs, scoped, links, unindexed, scan_diagnostics):
    group_reports, comparisons, diagnostics = [], [], []
    candidates = defaultdict(list)
    for root in sorted(scoped):
        blocks, resources, refs, problems = _root_evidence(root, docs, links, unindexed)
        problems.extend(issue for issue in scan_diagnostics if Path(issue["file"]).parent == root)
        if problems:
            diagnostics.extend({"root": str(root), **problem} for problem in problems)
            continue
        components, hubs = _components(resources, refs)
        for group in components:
            group_reports.append(_component(root, group, resources, refs, hubs))
            family = _family(root)
            if family is not None:
                candidates[family].append((root, group, resources, refs))
    for family_candidates in candidates.values():
        pairs = {}
        for i, left in enumerate(family_candidates):
            for j in range(i + 1, len(family_candidates)):
                right = family_candidates[j]
                if left[0] != right[0]:
                    comparison = _compare(left, right)
                    if comparison:
                        pairs[i, j] = comparison
        compatible = {pair for pair, result in pairs.items() if result["kind"] == "review_extraction"}
        groups = set()
        for pair in sorted(compatible):
            group = set(pair)
            for index in range(len(family_candidates)):
                if index not in group and all(tuple(sorted((index, other))) in compatible for other in group):
                    group.add(index)
            groups.add(frozenset(group))
        groups = sorted((group for group in groups if not any(group < other for other in groups)),
                        key=lambda group: sorted(group))
        for pair, result in pairs.items():
            if result["kind"] == "abstain":
                comparisons.append(result)
        for group in groups:
            members = sorted(group)
            result = dict(pairs[members[0], members[1]])
            result["callers"] = [str(family_candidates[index][0]) for index in members]
            for field in ("candidate_inputs", "external_inputs", "provider_wiring", "prerequisites", "candidate_outputs"):
                result[field] = []
                for i, left in enumerate(members):
                    for right in members[i + 1:]:
                        for item in pairs[left, right][field]:
                            if item not in result[field]:
                                result[field].append(item)
            comparisons.append(result)
    return {"groups": group_reports, "extractions": comparisons, "diagnostics": diagnostics}
