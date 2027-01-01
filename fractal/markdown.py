"""Shareable placement summaries for explicit and automatic scans."""


def _code(text: str) -> str:
    # Keep filenames and scanner output inside a single Markdown code span.
    escaped = repr(text)[1:-1].replace("`", r"\x60")
    return f"` {escaped} `"


def _diagnostics(issues: list[dict]) -> list[str]:
    return [f"- {_code(issue['file'])}:{issue['line']} — {_code(issue['reason'])}" for issue in issues]


def render(result: dict, language: str) -> str:
    lines = ["# Fractal placement preview"]
    labels = {}
    if language == "auto":
        reports = result["reports"]
        for name, info in result["languages"].items():
            labels.setdefault(info["scanner"], []).append(name)
        if not result["languages"]:
            lines.extend(("", "No supported source files found."))
        for name, error in result["errors"].items():
            lines.extend(("", f"**{', '.join(labels[name])} scan failed:** {_code(error)}"))
        if result["diagnostics"]:
            lines.extend(("", "## Detection warnings", "", *_diagnostics(result["diagnostics"])))
    else:
        reports = {language: result}
        labels[language] = [language]
    for name, report in reports.items():
        moves = report["preview"]["moves"]
        lines.extend(("", f"## {', '.join(labels[name])}", ""))
        if not moves:
            lines.append("No moves suggested.")
        for move in moves:
            lines.append(f"- {_code(move['from'])} → {_code(move['to'])} ({move['reason']})")
        if report["diagnostics"]:
            lines.extend(("", "### Scan warnings", "", *_diagnostics(report["diagnostics"])))
    return "\n".join(lines)
