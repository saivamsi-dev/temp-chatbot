"""Convert GeoNames' India postal codes (IN.txt from https://download.geonames.org/export/zip/IN.zip, CC BY 4.0)
into app/data/pincodes.csv. Usage: python scripts/import_geonames.py path/to/IN.txt

GeoNames columns (tab-separated): country, postal code, place name, admin1 (state), admin1 code,
admin2 (district), admin2 code, admin3, admin3 code, latitude, longitude, accuracy.
"""
import csv
import sys
from pathlib import Path

OUT = Path(__file__).parent.parent / "app" / "data" / "pincodes.csv"


def main(src: str) -> None:
    rows = 0
    with open(src, encoding="utf-8") as f, open(OUT, "w", encoding="utf-8", newline="") as out:
        w = csv.writer(out)
        w.writerow(["pincode", "city", "state", "area"])
        for line in f:
            c = line.rstrip("\n").split("\t")
            if len(c) >= 6 and c[0] == "IN" and c[1].isdigit() and len(c[1]) == 6:
                w.writerow([c[1], c[5], c[3], c[2]])
                rows += 1
    print(f"wrote {rows} rows to {OUT}")


if __name__ == "__main__":
    main(sys.argv[1])
