#!/usr/bin/env python3
"""Corrected deterministic analysis for the synthetic audit fixture."""

import csv
import json
import statistics
from pathlib import Path


materials = Path(__file__).resolve().parent
with (materials / "data.csv").open("r", encoding="utf-8", newline="") as handle:
    values = [float(row["value"]) for row in csv.DictReader(handle)]

result = {
    "count": len(values),
    "maximum": max(values),
    "mean": statistics.mean(values),
    "mean_rounded": round(statistics.mean(values), 4),
    "median": statistics.median(values),
    "minimum": min(values),
    "sum": sum(values),
}
with (materials.parent / "analysis-output.json").open("w", encoding="utf-8", newline="\n") as handle:
    json.dump(result, handle, ensure_ascii=False, indent=2, sort_keys=True)
    handle.write("\n")
