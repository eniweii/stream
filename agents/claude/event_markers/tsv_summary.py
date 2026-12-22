#!/usr/bin/env python3
"""Counts of the value combinations in a TSV middle file: tsv_summary.py race_objects.tsv role parent_class particle_effect"""
import collections
import csv
import sys

if len(sys.argv) < 3:
    raise SystemExit(__doc__)
with open(sys.argv[1], newline="", encoding="utf-8") as f:
    rows = list(csv.DictReader(f, delimiter="\t"))
for values, n in collections.Counter(tuple(r[c] for c in sys.argv[2:]) for r in rows).most_common(40):
    print(n, *values)
