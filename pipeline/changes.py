#!/usr/bin/env python3
"""Dip Aisle: daily change + data-issue report, comparing yesterday's data (PREV_DIR) with today's (OUT_DIR).

Usage:  python3 changes.py PREV_DIR OUT_DIR [SCRAPE_LOG] [SALES_REPORT]
  SCRAPE_LOG = the scraper's stderr (python3 scraper.py ./out ./prev 2> scrape.log)
        python3 changes.py --sales SALES_REPORT        (the afternoon newsletter check: store sales only)
  SALES_REPORT = pipeline/sales.py's output: store sales running today, and the ones the owner has to check
Prints JSON with:
  price_changes, back_in_stock, out_of_stock, new_listings, removed_listings  (lists)
  issues   (list of data-quality problems found during the scrape)
  banner   (one short line for a phone notification)
  report   (the full plain-text report)
price_changes holds price drops only: increases are left out of the report, the emails and the push notification
(owner 2026-12-27). data/ and the tracker keep every price.
Samples are left out of all five lists, unless they cost no more per piece delivered than the bags and cases in their
category (owner 2027-01-02, see price_limits). data/ and the tracker keep them too.
Stale (carried-forward) rows are ignored for change detection, since they were not re-read today.
"""
import datetime, json, os, re, sys
from collections import Counter
from statistics import quantiles

NO_CAP_BRANDS = {"TENA", "Prevail", "Attends"}  # capacity usually not advertised; never flag it as missing


CAT_ORDER = {"diaper": 0, "pullup": 1, "booster": 2}
CAT_NAMES = {"diaper": "DIAPERS", "pullup": "PULL-UPS", "booster": "BOOSTERS"}


def load_rows(d):
    rows = {}
    for root, _, files in os.walk(d):
        for f in files:
            if f.endswith(".json") and "catalog" in os.path.join(root, f):
                for r in json.load(open(os.path.join(root, f))).get("rows", []):
                    rows[r["id"]] = r
    return rows


def load_meta(d):
    for p in (os.path.join(d, "meta", "status.json"), os.path.join(d, "meta.json")):
        if os.path.exists(p):
            return json.load(open(p))
    return {}


def label(r):
    name = " ".join(b for b in (r.get("brand") or "", r.get("line") or r.get("name") or "") if b).strip()
    pkg = (r.get("pkg") or "") + (f" of {r['qty']}" if r.get("qty") else "")
    extra = " ".join(x for x in (r.get("variant"), r.get("size"), pkg) if x)
    return f"{name} ({extra}) @ {r['store']}"


# Delivered price per piece, as the tracker shows it (owner 2026-11-03: price changes include it). Shipping rules come
# from shipping.json at the repo root, the file the tracker page loads, so the email and the tracker always agree;
# province = the page default.
SHIP_PROV = "ON"
SWING = 0.5   # price changes bigger than this get a "large price swing" tag
ONE = {"diaper": "diaper", "pullup": "pull-up", "booster": "booster"}


def _ship_rules():
    try:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "shipping.json")
        with open(path, encoding="utf-8") as f:
            return json.load(f)["stores"]
    except Exception:  # noqa
        return {}


SHIP = _ship_rules()


def delivered(r, price):
    """-> (delivered price per piece, shipping quoted at checkout?) or (None, False) when it can't be worked out"""
    rules = ((SHIP.get(r.get("store")) or {}).get("rules") or {}).get(SHIP_PROV)
    if not rules or not r.get("qty"):
        return None, False
    fee = None
    for frm, f in rules:
        if price >= frm:
            fee = f
    return round((price + (fee or 0)) / r["qty"], 3), fee is None


SAMPLE_MAX_QTY = 3   # up to this many pieces is a sample, whatever the store calls it (Healthwick sells a "Bag" of 2)


def is_sample(r):
    return r.get("pkg") == "Sample" or bool(r.get("qty") and r["qty"] <= SAMPLE_MAX_QTY)


def price_limits(rows):
    """-> {cat: top of the category's normal price range}: the delivered price per piece that 90% of its in-stock bags
    and cases stay under. Not the highest price, which is set by a few extreme listings. Listings with shipping quoted
    at checkout have no known delivered price and don't count."""
    by_cat = {}
    for r in rows:
        if r.get("stale") or not r.get("avail") or is_sample(r):
            continue
        d, quoted = delivered(r, r["price"])
        if d is not None and not quoted:
            by_cat.setdefault(r.get("cat"), []).append(d)
    return {cat: quantiles(ds, n=10, method="inclusive")[-1] for cat, ds in by_cat.items() if len(ds) > 1}


def reported(r, limits):
    """False for a sample that isn't known to be within its category's price range (owner 2027-01-02)"""
    if not is_sample(r):
        return True
    d, quoted = delivered(r, r["price"])
    limit = limits.get(r.get("cat"))
    return d is not None and not quoted and limit is not None and d <= limit


def unit(x):
    return f"${x:.{3 if x < 1 else 2}f}"


def delivered_note(c):
    if c.get("d_new") is None:
        return ""
    if c.get("ship_quoted"):
        return f" · {unit(c['d_new'])}/{c['one']} + shipping"
    return f" · delivered {unit(c['d_old'])} → {unit(c['d_new'])}/{c['one']} ({SHIP_PROV})" if c.get("d_old") is not None and c["d_old"] != c["d_new"] \
        else f" · delivered {unit(c['d_new'])}/{c['one']} ({SHIP_PROV})"


def best_note(x):
    if "best" not in x:
        return ""
    b = x["best"]
    if not b:
        return " · only listing of this product and size"
    return f" · cheapest elsewhere {unit(b['d'])}/{x['one']}{' + shipping' if b['ship_quoted'] else ''} @ {b['store']} ({b['pkg']})"


def money(x):
    return f"${x:.2f}"


def short_day(s):
    """'2026-12-27' -> 'Dec 27'; anything else -> ''"""
    try:
        d = datetime.date.fromisoformat(s)
    except (TypeError, ValueError):
        return ""
    return f"{d.strftime('%b')} {d.day}"


def sale_dates(s):
    a, b = short_day(s.get("from")), short_day(s["until"])
    return f"{a} to {b}" if a and a != b else f"{b} only" if a else f"to {b}"


def sale_line(s):
    code = f" with code {s['code']}" if s.get("code") else ""
    return f"- {s['store']}: {s['pct']:g}% off{code}, {sale_dates(s)}" + (f". {s['note'].rstrip('.')}" if s.get("note") else "")


def check_line(s):
    pct = f"{s['pct']:g}% off" if isinstance(s.get("pct"), (int, float)) else "a sale"
    bits = [f"code {s['code']}" if s.get("code") else "", s.get("terms") or "", f"to {short_day(s.get('until'))}" if short_day(s.get("until")) else ""]
    tail = " (still on the tracker)" if s.get("running") else " (not on the tracker)"
    return f"- {s.get('store') or 'Unknown store'}: {pct}" + "".join(f", {b}" for b in bits if b) + f": {s['why']}{tail}"


def main():
    sales_only = sys.argv[1] == "--sales"
    prev_dir, out_dir, log_path, sales_path = ([None] * 3 + sys.argv[2:3] if sales_only else sys.argv[1:5] + [None] * 4)[:4]
    log = open(log_path, errors="replace").read() if log_path and os.path.exists(log_path) else None
    sales = json.load(open(sales_path, encoding="utf-8")) if sales_path and os.path.exists(sales_path) else {}
    active_sales, new_sales, sales_to_check = sales.get("active", []), sales.get("new", []), sales.get("check", [])
    prev, out = ({}, {}) if sales_only else (load_rows(prev_dir), load_rows(out_dir))
    pmeta, ometa = ({}, {}) if sales_only else (load_meta(prev_dir), load_meta(out_dir))
    stale_stores = {r["store"] for r in out.values() if r.get("stale")}

    # a row whose pack quantity was corrected gets a new id (Store|handle|size|pkg|qty|variant): when exactly one
    # unmatched row of yesterday has the same store, handle, size and variant, it is the same listing
    def loose(k):
        x = k.split("|")
        return tuple(x[:3] + x[5:])
    spare = {}
    for k in prev:
        if k not in out:
            spare.setdefault(loose(k), []).append(k)
    renamed = {}
    for k in out:
        if k not in prev and len(spare.get(loose(k), [])) == 1:
            renamed[k] = spare[loose(k)][0]
    # a size found later or corrected ('One size' -> M, '2X' read as XXL): same listing, package and variant
    used = set(renamed.values())
    def by_pkg(k):
        x = k.split("|")
        return tuple(x[:2] + x[3:4] + x[5:])
    spare2, need2 = {}, {}
    for k in prev:
        if k not in out and k not in used:
            spare2.setdefault(by_pkg(k), []).append(k)
    for k in out:
        if k not in prev and k not in renamed:
            need2.setdefault(by_pkg(k), []).append(k)
    for key, new in need2.items():
        if len(new) == 1 and len(spare2.get(key, [])) == 1:
            renamed[new[0]] = spare2[key][0]
    if len(set(renamed.values())) != len(renamed):
        renamed = {k: v for k, v in renamed.items() if list(renamed.values()).count(v) == 1}

    # cheapest delivered price per piece for each product + size (ck) across all stores, for comparing new listings
    limits = price_limits(out.values())
    by_ck, left_out = {}, {}   # left_out: {ck: ids of samples not reported}
    for r in out.values():
        if r.get("stale") or not r.get("avail") or not r.get("ck"):
            continue
        if not reported(r, limits):
            left_out.setdefault(r["ck"], set()).add(r["id"])
            continue
        d, q = delivered(r, r["price"])
        if d is not None:
            by_ck.setdefault(r["ck"], []).append((d, q, r))

    def best_other(r):
        """the cheapest in-stock listing of the same product and size, other than r itself (owner 2026-11-19)"""
        c = [x for x in by_ck.get(r.get("ck"), []) if x[2]["id"] != r["id"]]
        if not c:
            return None
        d, q, x = min(c, key=lambda t: t[0])
        return {"d": d, "ship_quoted": q, "store": x["store"], "url": x.get("url"), "pkg": f'{x.get("pkg")} of {x.get("qty")}'}

    changes, back, oos, new, gone = [], [], [], [], []
    for k, r in out.items():
        p = prev.get(k) or prev.get(renamed.get(k))
        if r.get("stale") or not reported(r, limits):
            continue
        if not p:
            d_new, quoted = delivered(r, r["price"])
            new.append({"id": k, "cat": r.get("cat"), "item": label(r), "price": r["price"], "avail": r.get("avail"), "url": r.get("url"),
                        "d_new": d_new, "ship_quoted": quoted, "one": ONE.get(r.get("cat"), "piece")})
            best = best_other(r)
            if best or not left_out.get(r.get("ck")):   # no "best" when a left-out sample is the only other listing
                new[-1]["best"] = best
            continue
        if p.get("stale"):
            continue
        if r["price"] < p["price"]:   # drops only (owner 2026-12-27)
            d_old, _ = delivered(r, p["price"])
            d_new, quoted = delivered(r, r["price"])
            changes.append({"id": k, "cat": r.get("cat"), "item": label(r), "old": p["price"], "new": r["price"],
                            "pct": round((r["price"] - p["price"]) / p["price"] * 100, 1) if p["price"] else None,
                            "d_old": d_old, "d_new": d_new, "ship_quoted": quoted, "one": ONE.get(r.get("cat"), "piece"),
                            "url": r.get("url"),
                            # over 50%: often a parsing error, shown as a tag on the change, not a problem (owner 2026-11-19)
                            "swing": bool(p["price"] and abs(r["price"] - p["price"]) / p["price"] > SWING)})
        if bool(r.get("avail")) != bool(p.get("avail")):
            d_new, quoted = delivered(r, r["price"])
            x = {"id": k, "cat": r.get("cat"), "item": label(r), "price": r["price"], "url": r.get("url"),
                 "d_new": d_new, "ship_quoted": quoted, "one": ONE.get(r.get("cat"), "piece")}
            (back if r.get("avail") else oos).append(x)
    for k, p in prev.items():
        if k not in out and k not in renamed.values() and p["store"] not in stale_stores and reported(p, limits):
            gone.append({"id": k, "cat": p.get("cat"), "item": label(p), "price": p["price"], "url": p.get("url")})
    # diapers, pull-ups and boosters are reported separately (owner 2026-11-10)
    for lst in (changes, back, oos, new, gone):
        lst.sort(key=lambda x: CAT_ORDER.get(x.get("cat"), len(CAT_ORDER)))
    changes.sort(key=lambda c: (CAT_ORDER.get(c.get("cat"), len(CAT_ORDER)), c["pct"] or 0))

    # ----- data issues -----
    issues = []
    stores = (ometa.get("stores") or {})
    for s, st in stores.items():
        if not st.get("ok"):
            issues.append(f"{s} FAILED: {st.get('error')} (yesterday's {st.get('carried', 0)} rows carried forward as stale)")
    if not ometa and not sales_only:
        issues.append("no meta.json in today's output: the scraper may not have finished")
    for s, st in stores.items():
        old = ((pmeta.get("stores") or {}).get(s) or {}).get("rows")
        if st.get("ok") and old and st.get("rows") is not None and st["rows"] < old * 0.9:
            issues.append(f"{s} row count dropped {old} → {st['rows']} ({round((st['rows'] - old) / old * 100)}%)")
        oldp = ((pmeta.get("stores") or {}).get(s) or {}).get("products")
        if st.get("ok") and oldp and st.get("products") is not None and st["products"] < oldp * 0.9:
            issues.append(f"{s} product count dropped {oldp} → {st['products']}")
    live = [r for r in out.values() if not r.get("stale")]
    noqty = Counter(r["store"] for r in live if not r.get("qty"))
    prev_noqty = Counter(r["store"] for r in prev.values() if not r.get("qty") and not r.get("stale"))
    for s, n in noqty.items():
        if n > prev_noqty.get(s, 0) + 5:
            issues.append(f"{s}: {n} rows have no pack quantity (was {prev_noqty.get(s, 0)})")
    if log is not None:
        for kind, pat in (("Rearz option-price lookups failed", r"^rearz lookup fail"),
                          ("thumbnails failed to download", r"^thumb fail"),
                          ("ABUniverse case-option pages could not be read", r"^case options fail"),
                          ):
            n = len(re.findall(pat, log, re.M))
            if n:
                issues.append(f"{n} {kind}")
        # Failed product-page capacity reads only matter when a product LOST a capacity it had yesterday.
        # Many products never advertise one (owner 2026-10-30: most TENA, Prevail, Attends), so a failed
        # read for a product that had no capacity before, or that still has one from another store, is not an issue.
        failed = {u.rstrip("/").rsplit("/", 1)[-1].split("?")[0] for u in re.findall(r"^page capacity fail (\S+)", log, re.M)}
        lost = sorted({label(r).split(" (")[0] + " @ " + r["store"] for k, r in out.items()
                       if not r.get("stale") and not r.get("cap") and (r.get("brand") or "") not in NO_CAP_BRANDS
                       and k in prev and prev[k].get("cap") and r["t"].split("|", 1)[-1] in failed})
        if lost:
            issues.append(f"{len(lost)} product(s) lost their capacity because the product page could not be read: " + "; ".join(lost[:10]))
        tb = re.search(r"Traceback \(most recent call last\):.*", log, re.S)
        if tb:
            issues.append("scraper crashed: " + tb.group(0).strip().splitlines()[-1][:200])

    # ----- text -----
    # Banner: only what changed and what is broken (owner 2026-10-30). Nothing about things that worked.
    def by_store(items):
        c = Counter(x["id"].split("|", 1)[0] for x in items)
        if len(c) == 1:
            return f"all {next(iter(c))}"
        return ", ".join(f"{s} {n}" for s, n in c.most_common())
    head = []
    if new_sales:
        head.append(f"{len(new_sales)} new store sale{'s' if len(new_sales) != 1 else ''} ("
                    + ", ".join(f"{s['store']} {s['pct']:g}%" for s in new_sales) + ")")
    if changes:
        head.append(f"{len(changes)} price drop{'s' if len(changes) != 1 else ''} ({by_store(changes)})")
    if oos:
        head.append(f"{len(oos)} out of stock ({by_store(oos)})")
    if back:
        head.append(f"{len(back)} back in stock ({by_store(back)})")
    if new:
        head.append(f"{len(new)} new ({by_store(new)})")
    if gone:
        head.append(f"{len(gone)} removed ({by_store(gone)})")
    if sales_to_check:
        head.append(f"{len(sales_to_check)} sale{'s' if len(sales_to_check) != 1 else ''} to check")
    if issues:
        head.append(f"{len(issues)} problem{'s' if len(issues) != 1 else ''} to check")
    banner = "Dip Aisle: " + ("; ".join(head) if head else "no price drops or stock changes today") + "."

    lines = [banner]
    def by_cat(title, items, fmt):
        """one text section per category: 'PRICE DROPS · DIAPERS (n)'"""
        out = []
        for cat in list(CAT_NAMES) + [None]:
            grp = [x for x in items if (x.get("cat") if x.get("cat") in CAT_NAMES else None) == cat]
            if grp:
                out.append((f"{title} · {CAT_NAMES.get(cat, 'OTHER')}", [fmt(x) for x in grp]))
        return out
    sections = [("PROBLEMS", [f"- {i}" for i in issues]), ("SALES TO CHECK", [check_line(s) for s in sales_to_check]),
                ("STORE SALES", [sale_line(s) for s in active_sales])]
    sections += by_cat("PRICE DROPS", changes, lambda c: f"- {c['item']}: {money(c['old'])} → {money(c['new'])} ({c['pct']:+.1f}%)" + delivered_note(c)
                         + (" · ⚠ LARGE PRICE SWING" if c.get("swing") else ""))
    sections += by_cat("BACK IN STOCK", back, lambda x: f"- {x['item']}: {money(x['price'])}" + delivered_note(x))
    sections += by_cat("NEWLY OUT OF STOCK", oos, lambda x: f"- {x['item']}: {money(x['price'])}" + delivered_note(x))
    sections += by_cat("NEW LISTINGS", new, lambda x: f"- {x['item']}: {money(x['price'])}" + ("" if x["avail"] else " (out of stock)") + delivered_note(x) + best_note(x))
    sections += by_cat("REMOVED LISTINGS", gone, lambda x: f"- {x['item']}: was {money(x['price'])}")
    for title, items in sections:
        if items:
            lines += ["", f"{title} ({len(items)})"] + items
    print(json.dumps({"price_changes": changes, "back_in_stock": back, "out_of_stock": oos, "new_listings": new,
                      "removed_listings": gone,
                      "active_sales": active_sales, "new_sales": new_sales, "sales_to_check": sales_to_check, "issues": issues, "banner": banner, "report": "\n".join(lines)},
                     ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
