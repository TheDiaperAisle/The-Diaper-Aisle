#!/usr/bin/env python3
"""Compact copy of the tracker's products for the owner's My Supply page (owner 2026-12-09).

My Supply reads forwarded order emails. When an ordered product is not in the owner's inventory yet, the page
checks it against the tracker: brand, product name, size, capacity, pack counts and tier. The page cannot load the
tracker site (artifact pages can't fetch other sites), so the daily run copies this list into the page's database
(collection "tracker"), see CLAUDE.md step 7c.

Usage: python3 tools/supply_sync.py <repo root> <out dir>
Writes <out dir>/catalog-0.json .. catalog-N.json (each one database document, under ~200 KB) and index.json, and
prints {"docs": N, "products": n, "date": ...}.

One entry per product + size (the tracker's compare key), all stores and packs merged:
  b brand, n product name, s size, c capacity mL (or null), k category (diaper / pullup / booster),
  t My Supply tier (light / medium / heavy / ultra / booster-small / booster-large, or null without a capacity),
  w waist [lo, hi] inches, p packs [[package, pieces], ...], st stores, tr tracker listing ("Store · title", the same
  form as a My Supply product's "tracker" field, which its "Find on tracker" link searches for).
"""
import glob
import json
import os
import sys

MAX_DOC = 200_000   # bytes per database document (the limit is 256 KiB)


def tier_of(cat, cap):
    if not cap:
        return None
    if cat == "booster":
        return "booster-small" if cap < 1000 else "booster-large"
    if cap < 4000:
        return "light"
    if cap < 6000:
        return "medium"
    if cap < 9000:
        return "heavy"
    return "ultra"


def title_case(s):
    return s if any(c.islower() for c in s) else s.title()


def build(root):
    rows, date = [], None
    for f in sorted(glob.glob(os.path.join(root, "data", "catalog-*.json"))):
        d = json.load(open(f, encoding="utf-8"))
        rows += d.get("rows", [])
        date = d.get("date") or date
    by = {}
    for r in rows:
        cat = r.get("cat") or ("pullup" if r.get("style") == "Pull-up" else "diaper")
        key = r.get("ck") or r.get("id")
        e = by.get(key)
        name = r.get("line") or title_case(r.get("name") or "")
        if e is None:
            e = by[key] = {"b": r.get("brand") or "", "n": name, "s": r.get("size") or "", "c": None, "k": cat,
                           "w": r.get("waist"), "p": [], "st": [], "tr": "", "_avail": False}
        if r.get("cap") and not e["c"]:
            e["c"] = r["cap"]
        if r.get("waist") and not e["w"]:
            e["w"] = r["waist"]
        pk = [r.get("pkg") or "", r.get("qty")]
        if pk not in e["p"] and pk[1]:
            e["p"].append(pk)
        if r.get("store") and r["store"] not in e["st"]:
            e["st"].append(r["store"])
        # tracker listing: prefer an in-stock, non-Amazon listing's own title (searches find it best)
        better = not e["tr"] or (r.get("avail") and not e["_avail"]) or (e["tr"].startswith("Amazon") and r.get("store") != "Amazon")
        if better:
            e["tr"] = f'{r.get("store")} · {r.get("name") or name}'
            e["_avail"] = bool(r.get("avail"))
    out = []
    for e in by.values():
        e.pop("_avail")
        e["t"] = tier_of(e["k"], e["c"])
        e["p"].sort(key=lambda x: (x[1] or 0))
        if not e["w"]:
            e.pop("w")
        out.append(e)
    out.sort(key=lambda e: (e["b"].lower(), e["n"].lower(), e["s"]))
    return out, date


def main(argv):
    if len(argv) != 3:
        sys.exit("usage: supply_sync.py <repo root> <out dir>")
    root, out_dir = argv[1], argv[2]
    items, date = build(root)
    os.makedirs(out_dir, exist_ok=True)
    for f in glob.glob(os.path.join(out_dir, "catalog-*.json")):
        os.remove(f)
    docs, cur, size = [], [], 0
    for it in items:
        n = len(json.dumps(it, ensure_ascii=False, separators=(",", ":"))) + 1
        if cur and size + n > MAX_DOC:
            docs.append(cur); cur, size = [], 0
        cur.append(it); size += n
    if cur:
        docs.append(cur)
    for i, d in enumerate(docs):
        with open(os.path.join(out_dir, f"catalog-{i}.json"), "w", encoding="utf-8") as f:
            json.dump({"items": d}, f, ensure_ascii=False, separators=(",", ":"))
    with open(os.path.join(out_dir, "index.json"), "w", encoding="utf-8") as f:
        json.dump({"date": date, "docs": len(docs), "products": len(items)}, f)
    print(json.dumps({"docs": len(docs), "products": len(items), "date": date}))


if __name__ == "__main__":
    main(sys.argv)
