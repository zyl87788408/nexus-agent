"""Verify every catalog entry against the Ollama registry.

The registry endpoint is what `ollama pull` actually uses, so a 200 here means
the model can really be downloaded. A web page returning 200 proves nothing:
`internlm2.5:7b` renders a page but 404s from the registry.

Run with network access to regenerate the snapshot in the catalogue:

    python tools/verify_models.py                 # report only
    python tools/verify_models.py --json          # machine-readable
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request

REGISTRY = "https://registry.ollama.ai/v2/library"

def manifest(name: str) -> dict | None:
    lib, _, tag = name.partition(":")
    url = f"{REGISTRY}/{lib}/manifests/{tag or 'latest'}"
    req = urllib.request.Request(url, headers={
        "Accept": "application/vnd.docker.distribution.manifest.v2+json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.load(r)
    except urllib.error.HTTPError:
        return None
    except Exception:
        return None

def weight_gb(m: dict) -> float:
    total = sum(l["size"] for l in m.get("layers", [])
                if "model" in l.get("mediaType", ""))
    return round(total / 1e9, 1)

def check(entry) -> dict:
    name, declared = entry.name, entry.size_gb
    m = manifest(name)
    if m is None:
        lib, _, tag = name.partition(":")
        alt = manifest(f"{lib}:{tag or 'latest'}") if lib.endswith(".5") else None
        return {"name": name, "status": "MISSING", "declared": declared,
                "actual": None, "hint": alt and "try the base name"}
    actual = weight_gb(m)
    ok = abs(actual - declared) <= max(0.2, declared * 0.1)
    return {"name": name, "status": "ok" if ok else "SIZE",
            "declared": declared, "actual": actual}

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    sys.path.insert(0, ".")
    from nexus.model.catalog import CATALOG

    results = [check(m) for m in CATALOG]
    bad = [r for r in results if r["status"] != "ok"]

    if args.json:
        print(json.dumps(results, indent=2, ensure_ascii=False))
    else:
        print(f"checked {len(results)} models, {len(bad)} need attention\n")
        for r in bad:
            if r["status"] == "MISSING":
                print(f"  MISSING  {r['name']}  (declared {r['declared']} GB)")
            else:
                print(f"  SIZE     {r['name']:<22} declared {r['declared']:<5} "
                      f"actual {r['actual']}")
    return 1 if bad else 0

if __name__ == "__main__":
    raise SystemExit(main())
