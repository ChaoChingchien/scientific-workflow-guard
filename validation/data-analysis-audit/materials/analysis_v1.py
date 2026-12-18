#!/usr/bin/env python3
"""Intentionally faulty first attempt for the local rework test."""

import csv
import statistics
from pathlib import Path


source = Path(__file__).resolve().parent / "data.csv"
with source.open("r", encoding="utf-8", newline="") as handle:
    values = [row["value"] for row in csv.DictReader(handle)]
print(statistics.mean(values))
