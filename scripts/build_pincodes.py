"""Rebuild app/services/pincodes.txt.gz from GeoNames' India postal file (CC BY 4.0).

    uv run python scripts/build_pincodes.py IN.zip      # download.geonames.org/export/zip/IN.zip

Only names and pincodes are kept. The file's coordinates are often a district's centre, tens of
kilometres out, so positions come from the map when someone picks a place.
"""

import gzip
import re
import sys
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

OUT = Path(__file__).parent.parent / "app/services/pincodes.txt.gz"


def tidy(name: str) -> str:
    name = re.sub(r"\(.*?\)|\(.*$", " ", name)
    name = re.sub(r"\b[HSB]\.?\s?O\.?(?=\s|$)", " ", name)
    name = re.sub(r"\s+", " ", name).strip(" .,-")
    return name.title() if name.isupper() and len(name) > 3 else name


def main(src: str) -> None:
    raw = zipfile.ZipFile(src).read("IN.txt").decode().splitlines()
    best: dict[tuple, tuple] = {}
    blocks = defaultdict(Counter)
    for line in raw:
        _, pin, office, state, _, district, _, block, *_ = line.split("\t")
        head = bool(re.search(r"\bH\.?\s?O\b", office))
        name = tidy(office)
        if len(name) > 1:
            key = (name.lower(), district, state)
            town = head or name.lower() == district.lower()
            if key not in best or (town and not best[key][1]):
                best[key] = (name, town, pin)
        block = re.sub(r"\s*-?\s*\b(I{1,3}|IV|V|\d+)$", "", tidy(block)).strip(" -")
        if len(block) > 2 and block.lower() not in ("na", "n.a"):
            blocks[(block, district, state)][pin] += 1 + 20 * head
    # A block is named after its main town, which the post office list may only have as "X Bazar".
    for (block, district, state), pins in blocks.items():
        if pins.total() >= 5:
            key = (block.lower(), district, state)
            name, _, pin = best.get(key, (block, True, pins.most_common(1)[0][0]))
            best[key] = (name, True, pin)
    rows = sorted(
        f"{name}\t{pin}\t{int(town)}\t{district}\t{state}"
        for (_, district, state), (name, town, pin) in best.items()
    )
    OUT.write_bytes(gzip.compress("\n".join(rows).encode(), 9, mtime=0))
    print(len(rows), "places,", OUT.stat().st_size // 1024, "KB")


if __name__ == "__main__":
    main(sys.argv[1])
