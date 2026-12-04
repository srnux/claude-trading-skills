"""Report writer for the data-source evals: JSON plus a beginner-friendly Markdown file."""

from __future__ import annotations

import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path

VENDOR_DIR = Path(__file__).resolve().parents[2] / "skills" / "swing-candidate-metrics" / "scripts"


def usd(amount: float, fx) -> str:
    """'$182.40 (€168.30)', or '$182.40' when fx is None (state it in the header)."""
    if str(VENDOR_DIR) not in sys.path:
        sys.path.insert(0, str(VENDOR_DIR))
    import _fx

    return _fx.usd_eur(amount, fx)


def _flatten(metrics: dict, prefix: str = "") -> dict:
    """Nested metric dicts become dotted names, so each leaf gets its own table row."""
    flat: dict = {}
    for key, value in metrics.items():
        name = f"{prefix}{key}"
        if isinstance(value, dict):
            flat.update(_flatten(value, f"{name}."))
        else:
            flat[name] = value
    return flat


def write_report(
    eval_id: str,
    result: dict,
    explanations: dict[str, str],
    out_dir: str = "reports",
    today: str | None = None,
) -> tuple[str, str]:
    day = today or date.today().isoformat()
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    stem = f"data_source_eval_{eval_id}_{day}"
    json_path = out / f"{stem}.json"
    md_path = out / f"{stem}.md"
    json_path.write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")

    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = [f"# Data source eval {eval_id.upper()} ({day})", "", f"Run time: {now}", ""]
    if result.get("sources_used") is not None:
        lines.append(f"Sources used: {', '.join(result['sources_used']) or 'none'}")
    if result.get("not_configured"):
        lines.append(f"Not configured (skipped, not failed): {', '.join(result['not_configured'])}")
    if result.get("fx_note"):
        lines.append(result["fx_note"])
    if result.get("budget") is not None:
        lines.append(f"Budget used: {result['budget']}")
    lines += ["", "## Metrics", "", "| Metric | Value | What it means |", "|---|---|---|"]
    for name, value in _flatten(result.get("metrics") or {}).items():
        meaning = explanations.get(name, "")
        lines.append(f"| {name} | {value} | {meaning} |")
    lines += ["", "## Verdict", ""]
    for v in result.get("verdicts") or []:
        if v.get("pass") is None:
            mark = "NOT CHECKED"
            extra = f" ({v['reason']})" if v.get("reason") else ""
        else:
            mark = "PASS" if v["pass"] else "FAIL"
            extra = ""
        lines.append(f"- **{v.get('name')}: {mark}{extra}.** Decides: {v.get('decides', '')}")
    if result.get("not_checked"):
        lines += ["", "## Not checked", "", "Not checked is not a pass:"]
        lines += [f"- {item}" for item in result["not_checked"]]
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(json_path), str(md_path)
