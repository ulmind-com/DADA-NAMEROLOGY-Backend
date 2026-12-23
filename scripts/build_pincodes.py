"""Rebuild app/services/pincodes.txt.gz and pincode_points.txt.gz from GeoNames' India postal file (CC BY 4.0).

    uv run python scripts/build_pincodes.py IN.zip      # download.geonames.org/export/zip/IN.zip

The file's coordinates are often tens of kilometres out, and sometimes in another district. The
map is asked first when someone picks a place; these points are for when it does not answer, so
any that lie far from the rest of their district are moved to its middle.
"""

import gzip
import re
import sys
import zipfile
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

DATA = Path(__file__).parent.parent / "app/services"
OUT = DATA / "pincodes.txt.gz"
POINTS = DATA / "pincode_points.txt.gz"
FAR = 0.6  # degrees, about 65 km


def tidy(name: str) -> str:
    name = re.sub(r"\(.*?\)|\(.*$", " ", name)
    name = re.sub(r"\b[HSB]\.?\s?O\.?(?=\s|$)", " ", name)
    name = re.sub(r"\s+", " ", name).strip(" .,-")
    return name.title() if name.isupper() and len(name) > 3 else name


def middle(points: list[tuple[float, float]]) -> tuple[float, float]:
    return median(p[0] for p in points), median(p[1] for p in points)


def points(raw: list[str]) -> None:
    pins, areas = defaultdict(list), defaultdict(Counter)
    for line in raw:
        _, pin, _, state, _, district, *_, lat, lng, _ = line.split("\t")
        if lat and lng:
            pins[pin].append((float(lat), float(lng)))
            areas[pin][(district, state)] += 1
    spot = {pin: middle(p) for pin, p in pins.items()}
    home = {pin: a.most_common(1)[0][0] for pin, a in areas.items()}
    districts = defaultdict(list)
    for pin, area in home.items():
        districts[area].append(spot[pin])
    centre = {area: middle(p) for area, p in districts.items()}
    rows = []
    for pin in sorted(spot):
        (lat, lng), (clat, clng) = spot[pin], centre[home[pin]]
        if max(abs(lat - clat), abs(lng - clng)) > FAR:
            lat, lng = clat, clng
        rows.append(f"{pin}\t{lat:.2f}\t{lng:.2f}")
    POINTS.write_bytes(gzip.compress("\n".join(rows).encode(), 9, mtime=0))
    print(len(rows), "points,", POINTS.stat().st_size // 1024, "KB")


def main(src: str) -> None:
    raw = zipfile.ZipFile(src).read("IN.txt").decode().splitlines()
    points(raw)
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
