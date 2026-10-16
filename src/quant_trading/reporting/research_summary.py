"""One-page overview of every evaluated configuration, built from the experiment ledger."""

from __future__ import annotations

import json
from pathlib import Path

from quant_trading.evaluation.ledger import Ledger

HEADER = """# Research summary (generated from the experiment ledger)

> Historical simulation only. A `PAPER_CANDIDATE` label means "continue with paper trading",
> never "profitable", "safe" or "ready for live trading". Labels use provisional gates.
"""


def build_research_summary(ledger: Ledger) -> str:
    final: dict[tuple[str, str, str], dict] = {}
    for stage in ("VALIDATION", "FINAL_HOLDOUT"):
        for e in ledger.evaluations(stage):
            key = (e["strategy"], e["timeframe"], e["symbols"])
            final.setdefault(key, {})[stage] = e
    lines = [
        HEADER,
        f"Configurations evaluated: {len(final)}. Experiments in ledger: "
        f"{len(ledger.experiments())}.",
        "",
        "| Strategy | TF | Symbols | Validation | Final holdout | Current label | Report |",
        "|---|---|---|---|---|---|---|",
    ]
    for (strategy, tf, syms), stages in sorted(final.items()):
        v = stages.get("VALIDATION")
        h = stages.get("FINAL_HOLDOUT")
        current = (h or v)["label"]
        report = (h or v)["report_path"]
        lines.append(
            f"| {strategy} | {tf} | {syms} | {v['label'] if v else '—'} | "
            f"{h['label'] if h else 'not run (not a candidate)'} | **{current}** | "
            f"`{Path(report).name}` |"
        )
    lines += ["", "## Reasons", ""]
    for (strategy, tf, syms), stages in sorted(final.items()):
        e = stages.get("FINAL_HOLDOUT") or stages["VALIDATION"]
        g = json.loads(e["gate_json"])
        reasons = (g.get("failed") or []) + (g.get("insufficient") or [])
        lines.append(
            f"- **{strategy} {tf} {syms}** ({e['stage']}): "
            + ("; ".join(reasons) if reasons else "all provisional gates passed")
        )
    lines += ["", "## Holdout status", ""]
    for strategy, tf, syms in sorted(final):
        status = ledger.holdout_status(strategy, tf, syms.split(","))
        lines.append(f"- {strategy} {tf} {syms}: {status}")
    variants = ledger.evaluations("VARIANT_HOLDOUT")
    if variants:
        lines += ["", "## Predeclared variants (single holdout each)", ""]
        for e in variants:
            g = json.loads(e["gate_json"])
            reasons = (g.get("failed") or []) + (g.get("insufficient") or [])
            lines.append(
                f"- **{g.get('variant')}** ({e['strategy']} {e['timeframe']} {e['symbols']}): "
                f"**{e['label']}**" + (f" — {'; '.join(reasons)}" if reasons else "")
            )
    bench = ledger.evaluations("BENCHMARK_TESTS")
    if bench:
        lines += ["", "## Random-entry benchmark (measurement, not a gate)", ""]
        for e in bench:
            lines.append(f"- {e['strategy']} {e['timeframe']} {e['symbols']}: {e['label']}")
    return "\n".join(lines) + "\n"


def write_research_summary(ledger: Ledger, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(build_research_summary(ledger))
    return path
