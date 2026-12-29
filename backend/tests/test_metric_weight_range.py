import csv
from pathlib import Path

from app.matching.normalize import normalize_quantity


def test_every_whole_gram_from_10_g_to_100_kg():
    with Path(__file__).with_name("metric_weight_table.csv").open(newline="") as table:
        for grams, row in zip(range(10, 100_001), csv.DictReader(table), strict=True):
            assert row["grams"] == str(grams)
            expected = (grams, "g", f"{grams} g")
            assert normalize_quantity(f"{grams} g") == expected
            assert normalize_quantity(f"{row['kilograms']} kg") == expected, row
