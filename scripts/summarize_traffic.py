"""Shrink Microsoft's week of real AI traffic (1.1 GB) to one row per hour.
Source: Azure LLM inference trace 2024, conversation file, CC-BY.
Usage: python scripts/summarize_traffic.py <downloaded.csv>"""
import csv
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from transfer_review import config

hours = defaultdict(lambda: [0, 0, 0])
with open(sys.argv[1], encoding="utf-8") as f:
    next(f)
    for line in f:
        stamp, a, b = line.rstrip().split(",")
        h = hours[stamp[:13]]
        h[0] += 1
        h[1] += int(a)
        h[2] += int(b)
with open(config.TRAFFIC_CSV, "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["hour_utc", "requests", "tokens_in", "tokens_out"])
    for k in sorted(hours):
        w.writerow([k.replace(" ", "T") + ":00Z", *hours[k]])
print(len(hours), "hours written")
