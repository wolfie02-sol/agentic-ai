"""python -m mtlre [listings.json ...]  ->  site/index.html"""
import sys
from pathlib import Path

from .site import ROOT, build

files = [Path(p) for p in sys.argv[1:]] or [ROOT / "listings" / "examples.json"]
print(build(files, ROOT / "site" / "index.html", ROOT / "data" / "market.sqlite", ROOT / "data" / "boroughs.json"))
