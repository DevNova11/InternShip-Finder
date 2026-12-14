"""Copy real, previously recorded responses from the disk cache into tests/fixtures/.

Usage:  python tools/record_fixtures.py [cache/<YYYY-MM-DD>] [exports/<session>]
Run a real search first; this only copies what TinyFish / the ATS feeds actually returned.
"""
from __future__ import annotations

import glob
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "tests" / "fixtures"


def load(path: str):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def main():
    cache = Path(sys.argv[1]) if len(sys.argv) > 1 else sorted((ROOT / "cache").iterdir())[-1]
    session = Path(sys.argv[2]) if len(sys.argv) > 2 else None
    OUT.mkdir(parents=True, exist_ok=True)

    pages = {"results": [], "errors": []}
    for f in glob.glob(str(cache / "fetch-*.json")):
        d = load(f)["data"]
        pages["results"] += d.get("results", [])
        pages["errors"] += d.get("errors", [])
    (OUT / "fetch_pages.json").write_text(json.dumps(pages, ensure_ascii=False, indent=1), encoding="utf-8")

    verify = {"requested": [], "results": [], "errors": []}
    for f in glob.glob(str(cache / "verify-*.json")):
        rec = load(f)
        verify["requested"] += rec["request"]["urls"]
        verify["results"] += rec["data"].get("results", [])
        verify["errors"] += rec["data"].get("errors", [])
    (OUT / "verify_fetch.json").write_text(json.dumps(verify, ensure_ascii=False, indent=1), encoding="utf-8")

    for f in glob.glob(str(cache / "http-*.json")):
        rec = load(f)
        if "boards-api.greenhouse.io" in rec["request"]["url"] and len(rec["data"].get("jobs", [])) >= 5:
            data = rec["data"]
            data["jobs"] = data["jobs"][:40]
            (OUT / "greenhouse_board.json").write_text(json.dumps({"request": rec["request"], "data": data},
                                                                  ensure_ascii=False, indent=1), encoding="utf-8")
            break

    if session and (session / "postings.json").exists():
        postings = load(str(session / "postings.json"))
        (OUT / "postings.json").write_text(json.dumps(postings, ensure_ascii=False, indent=1), encoding="utf-8")
    print("fixtures written to", OUT)


if __name__ == "__main__":
    main()
