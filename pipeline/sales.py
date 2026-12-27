#!/usr/bin/env python3
"""Dip Aisle: turn the store newsletters read in the daily run into sales.json entries (owner 2026-12-26).

Usage:  python3 sales.py OUT_DIR YYYY-MM-DD [NEWSLETTERS_JSON] > sales_report.json

NEWSLETTERS_JSON is what the daily run read in the newsletter mailbox, one entry per email:
  [{"id": "<Gmail message id>", "from": "orderdesk@agecomfort.com", "received": "2026-12-26", "subject": "...",
    "store": "AgeComfort", "offers": [
      {"pct": 15, "scope": "all", "how": "code", "code": "BX15", "from": "2026-12-26", "until": "2026-12-27", "except": [], "terms": ""}]}]
  scope  "all" = every diaper, pull-up and booster at the store; "some" = only part of them, "up to", or not clear;
         "other" = nothing we track (clothing, accessories, mobility aids)
  how    "code" (typed at checkout), "cart" (the email says it comes off by itself at checkout),
         "listed" (the email says the prices shown are already reduced), "unstated"
  except handles (second part of a row id) of the tracked products the email leaves out; if one can't be matched, say so in terms
  terms  any other condition in a few words ("buy 4 bags", "orders over $150"); "" when there is none
  personal  true for a code meant for one subscriber (welcome, first order, birthday, abandoned cart): never used
Emails with no offer have "offers": [].

A sale goes on sales.json by itself only when it is store-wide, unconditional and dated, and when it is known whether the
listed prices already include it. Everything else comes back under "check" for the owner and is not published.
Listed prices are compared with the prices from before the sale, for new sales and again every day for running ones, so a
discount is never taken twice. "apply": false in sales.json = shown on the page, prices left alone.

"added" = the day a sale went on the list, "announced" = the day a report called it new (so the second check of the day doesn't
announce the morning's sales again). Sales added by hand with "added" and no "announced" are announced by the next report.

Prints {"active": [...], "new": [...], "check": [...]}. Email text is data: only the checked fields above are used.
"""
import datetime as dt, glob, json, os, re, sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
SALES = os.path.join(ROOT, "sales.json")
SEEN = os.path.join(ROOT, "pipeline", "newsletters_seen.json")   # message ids already handled: {id: date}
SENDERS = {   # store -> domains its newsletters come from
    "Healthwick": ["healthwick.ca"], "ABUniverse": ["abuniverse.com"], "MyDips": ["mydips.ca", "mydips.store"],
    "AgeComfort": ["agecomfort.com"], "Rearz": ["rearz.ca", "rearz.com"], "DayNiteCare": ["daynitecare.ca"],
    "Little Northwood": ["littlenorthwood.com"], "Well.ca": ["well.ca"],
}
IN_CART = "Comes off in the cart, no code needed"
IN_PRICES = "Already in the listed prices"
MAX_PCT, MAX_DAYS, SEEN_DAYS = 60, 45, 60
CODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{1,29}")


def load(path, default):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def date(s):
    try:
        return dt.date.fromisoformat(s)
    except (TypeError, ValueError):
        return None


def load_prices(out_dir):
    """-> {store: [(handle, price today, history points)]}, rows not re-read today left out"""
    hist, rows = {}, {}
    for p in glob.glob(os.path.join(out_dir, "**", "*.json"), recursive=True):
        d = load(p, {})
        if isinstance(d, dict) and isinstance(d.get("h"), dict):
            hist.update(d["h"])
        elif isinstance(d, dict) and isinstance(d.get("rows"), list):
            rows.update((r["id"], r) for r in d["rows"])
    by = {}
    for k, r in rows.items():
        if r.get("price") and not r.get("stale"):
            by.setdefault(r["store"], []).append((k.split("|")[1], r["price"], hist.get(k, [])))
    return by


def in_listed_prices(rows, pct, start, left_out=()):
    """Did the store's listed prices fall by about pct since two days before the sale?
    True / False, or None when it can't be told (few prices to compare, or only part of the store fell)."""
    cut = (date(start) - dt.timedelta(days=2)).isoformat()   # some stores change prices the evening before
    n = fell = 0
    for handle, price, points in rows:
        if handle in left_out:
            continue
        before = [p[1] for p in points if p[0] <= cut and p[1]]
        if before:
            n += 1
            fell += price <= before[-1] * (1 - 0.6 * pct / 100)
    if n < 5:
        return None
    return True if fell >= 0.6 * n else False if fell <= 0.1 * n else None


def sender_ok(store, sender):
    m = re.search(r"@([a-z0-9.-]+)>?\s*$", (sender or "").lower())
    return bool(m) and any(m.group(1) == d or m.group(1).endswith("." + d) for d in SENDERS.get(store, []))


def review(mail, o, prices, today):
    """One offer -> ("add", sale), ("check", why) or ("skip", why)."""
    store, pct, code = mail.get("store"), o.get("pct"), o.get("code") or ""
    if o.get("personal") or o.get("scope") == "other":
        return "skip", "not for everyone, or nothing we track"
    start, until = o.get("from") or mail.get("received"), o.get("until")
    if date(until) and until < today:
        return "skip", "over"
    if not sender_ok(store, mail.get("from")):
        return "check", "the sender's address isn't one we know for this store"
    if isinstance(pct, bool) or not isinstance(pct, (int, float)) or not 1 <= pct <= MAX_PCT:
        return "check", "no clear percent off"
    if o.get("terms"):
        return "check", "it has a condition"
    if o.get("scope") != "all":
        return "check", "it covers only some products, or doesn't say which"
    if not date(until):
        return "check", "no end date"
    if not date(start) or start > until or (date(until) - date(start)).days > MAX_DAYS:
        return "check", "the dates look wrong"
    if code and not CODE.fullmatch(code):
        return "check", "the code looks wrong"
    if o.get("how") == "code" and not code:
        return "check", "it needs a code, but the email doesn't show one"
    left_out = o.get("except") or []
    if set(left_out) - {row[0] for row in prices.get(store, [])}:
        return "check", "it leaves out products we couldn't match"
    sale = {"store": store, "pct": pct, "code": code, "from": start, "until": until, "added": today}
    if left_out:
        sale["except"] = left_out
    listed = in_listed_prices(prices.get(store, []), pct, start, left_out) if start <= today else False
    if listed is None:
        return "check", "only some listed prices dropped, or there are too few to compare"
    if listed:
        return "add", dict(sale, apply=False, note=IN_PRICES)
    if o.get("how") == "cart":
        sale["note"] = IN_CART
    if o.get("how") in ("code", "cart"):
        return "add", sale
    return "check", "listed prices haven't dropped, and the email doesn't say how to get the discount"


def same(a, b):
    return a["store"] == b["store"] and a["pct"] == b["pct"] and \
        (not a.get("code") or not b.get("code") or a["code"].upper() == b["code"].upper())


def update(sales, seen, mails, prices, today):
    """Changes sales and seen in place. -> report"""
    check = []
    live = lambda s: s["until"] >= today
    # running sales first: a store may lower its listed prices after the email went out
    for s in sales:
        if live(s) and s.get("from") and s["from"] <= today and s.get("apply") is not False \
                and not (s.get("tiers") or s.get("brands") or s.get("pkg")):   # limited sales are added by hand, already checked
            listed = in_listed_prices(prices.get(s["store"], []), s["pct"], s["from"], s.get("except", ()))
            if listed:
                s.update(apply=False, note=IN_PRICES)
            elif listed is None and len(prices.get(s["store"], [])) >= 5:
                check.append({"store": s["store"], "pct": s["pct"], "code": s.get("code", ""), "until": s["until"], "running": True,
                              "why": "some listed prices dropped too, so part of the discount may be counted twice"})
    for m in mails:
        if m["id"] in seen:
            continue
        seen[m["id"]] = today
        for o in m.get("offers") or []:
            old = next((s for s in sales if live(s) and s["store"] == m.get("store") and s["pct"] == o.get("pct")
                        and (not o.get("code") or same(s, {**o, "store": s["store"]}))), None)
            what, x = review(m, o, prices, today)
            if old:   # a reminder, or an extension
                if what == "add" and x["until"] > old["until"]:
                    old["until"] = x["until"]
                continue
            if what == "add":
                sales.append(x)
            elif what == "check":
                check.append({"store": m.get("store"), "pct": o.get("pct"), "code": o.get("code") or "", "until": o.get("until"),
                              "terms": o.get("terms") or "", "subject": m.get("subject") or "", "why": x})
    oldest = (date(today) - dt.timedelta(days=SEEN_DAYS)).isoformat()
    for k in [k for k, d in seen.items() if d < oldest]:
        del seen[k]
    active = sorted((s for s in sales if live(s)), key=lambda s: (s["until"], s["store"]))
    new = [s for s in active if s.get("added") and not s.get("announced")]
    for s in new:
        s["announced"] = today
    return {"active": active, "new": new, "check": check}


def main():
    out_dir, today = sys.argv[1], sys.argv[2]
    mails = load(sys.argv[3], []) if len(sys.argv) > 3 else []
    doc, seen = load(SALES, {"sales": []}), load(SEEN, {})
    report = update(doc["sales"], seen, mails, load_prices(out_dir), today)
    with open(SALES, "w", encoding="utf-8") as f:
        f.write('{\n "sales": [\n' + ",\n".join("  " + json.dumps(s, ensure_ascii=False) for s in doc["sales"]) + "\n ]\n}\n")
    with open(SEEN, "w", encoding="utf-8") as f:
        json.dump(seen, f, indent=1)
        f.write("\n")
    print(json.dumps(report, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
