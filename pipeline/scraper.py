#!/usr/bin/env python3
"""Dip Aisle market tracker scraper.

Pulls the public Shopify product feed (/products.json) from each store,
keeps adult disposable diapers (tab briefs + pull-ups), and normalises each
product x size x package into one row.

Usage:  python3 scraper.py OUT_DIR [PREV_HISTORY_DIR]
Writes OUT_DIR/catalog-*.json (db docs, each <200 KB), OUT_DIR/history-*.json,
OUT_DIR/meta.json and OUT_DIR/rows.csv.
"""
import json, re, html, sys, os, time, csv, urllib.request, urllib.error, urllib.parse, datetime, io, base64

STORES = [
    ("Healthwick", "https://healthwick.ca"),
    ("ABUniverse", "https://ca.abuniverse.com"),
    ("MyDips", "https://mydips.ca"),
    ("AgeComfort", "https://agecomfort.com"),
    # Rearz Canada is a BigCommerce store (rearz.ca redirects to ca.rearz.ca, which serves CAD prices to any
    # location). It has no /products.json, so it is read from its sitemap, product pages and option-price lookups.
    ("Rearz", "https://ca.rearz.ca"),
    # Well.ca: only Huggies GoodNites (owner 2026-11-02), read from its search and product pages
    ("Well.ca", "https://well.ca"),
    # Walmart.ca blocks automated reading, so its prices are entered by hand from the owner's checks
    # (pipeline/manual_prices.json, owner 2026-11-02, about every 2 weeks)
    ("Walmart", "https://www.walmart.ca"),
    # Little Northwood (owner 2026-11-20): its own-brand diapers, an Ecwid (Lightspeed) store read through the
    # storefront API its own pages use (catalog listing + per-size price and stock)
    ("Little Northwood", "https://littlenorthwood.com"),
    # DayNiteCare (owner 2026-12-09): Quebec ABDL/incontinence shop (Rearz, ABU, Tykables, Little for Big, ...), Shopify
    ("DayNiteCare", "https://daynitecare.ca"),
]
VIA = {"Rearz": "bigcommerce", "Well.ca": "wellca", "Walmart": "manual", "Little Northwood": "ecwid",
       "DayNiteCare": "daynitecare"}
# Yesterday's rows (set by main from the prev folder): DayNiteCare names products without brand or pack counts, so
# they are matched to the same products at other stores
REF_ROWS = []
# DayNiteCare: not diapers (cloth training pants, plastic pants, accessories) and lines no other store names
DNC_SKIP = re.compile(r"training pant|waterproof pant|pvc|plastic pant|pacifier|\bbib\b|sticker|tote|gift card|clip", re.I)
DNC_BRAND_HINT = [(r"^abu\b", "ABUniverse"), (r"^(?:new\s+)?rearz\b", "Rearz"), (r"^bambino\b", "Bambino"),
                  (r"^tykables\b", "Tykables"), (r"^in ?control\b", "InControl"), (r"mermaid tales", "Rearz"),
                  (r"cloth back|potty pants|goth brat", "Little for Big")]
ECWID_STORE = {"Little Northwood": 131538540}
ECWID_API = "https://app.ecwid.com/storefront/api/v1"
ECWID_CATEGORIES = r"diaper|couche|booster|pull"   # categories read; the rest (plush, onesies, pins) are not diapers
MANUAL_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "manual_prices.json")
MANUAL_MAX_AGE = 21   # days: a hand-entered price older than this is dropped rather than shown as current
WELL_SEARCHES = ["goodnites"]   # words matched in Well.ca product addresses
# GoodNites are youth sizes; only XL and XXL fit adults (owner 2026-11-02), at every store
GOODNITES_SIZES = {"XL", "XXL"}
UA = {"User-Agent": "Mozilla/5.0 (DipAisleTracker; price research)"}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise RuntimeError(f"store redirects this server's location to {newurl.split('/products')[0]} (geo-redirect)")


_opener = urllib.request.build_opener(_NoRedirect)


def _get(url, timeout=60):
    """GET a store URL (no redirects followed) and return the body as text."""
    req = urllib.request.Request(url, headers=UA)
    try:
        with _opener.open(req, timeout=timeout) as r:
            return r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError:
        raise
    except (urllib.error.URLError, OSError) as e:
        host = url.split("/")[2]
        raise RuntimeError(f"cannot reach {host} ({getattr(e, 'reason', e)}); is it on the allowed-domains list?")


# ---------- BigCommerce (Rearz Canada) ----------
BC_KEEP = re.compile(r"diaper|brief|booster|underwear|bedry|tena|pull", re.I)
BC_SKIP = re.compile(r"cloth|wrap|cover|pocket|bib|pins|pail|change-?pad|bed-pad|swim|prefold|fitted|bamboo|mixed|"
                     r"stack|weekend|try-them|silence|latex|containment|seat|insert|liner|cream|powder|spray|wipe|"
                     r"sticker|frontals|deodori|laundry|pouch|clip|sleep-aid|training-pants", re.I)


BC_PURCHASE_OPT = re.compile(r"purchase\s*option|subscri|auto-?ship|deliver(?:y|ies)\s+(?:every|frequency)", re.I)
BC_ONE_TIME = re.compile(r"one[- ]?time", re.I)


def _bc_pkg(v):
    """'Bag (12)' -> 'Bag of 12', 'Sample (2)'/'Trial (3)' -> 'Sample pack of 2' (wording the row parser understands)."""
    m = re.match(r"\s*(sample|trial|bag|case|pack|box)\s*\((\d+)\)\s*$", v, re.I)
    if not m:
        return v
    k, n = m.group(1).lower(), m.group(2)
    return f"Sample pack of {n}" if k in ("sample", "trial") else f"{k.title()} of {n}"


def bc_product_urls(base):
    idx = _get(f"{base}/xmlsitemap.php")
    maps = [html.unescape(u) for u in re.findall(r"<loc>([^<]*type=products[^<]*)</loc>", idx)] or \
           [f"{base}/xmlsitemap.php?type=products&page=1"]
    urls = []
    for m in maps:
        urls += [u.strip() for u in re.findall(r"<loc>([^<]+)</loc>", _get(m))]
    keep = []
    for u in dict.fromkeys(urls):
        slug = u.rstrip("/").rsplit("/", 1)[-1]
        if BC_KEEP.search(slug) and not BC_SKIP.search(slug):
            keep.append(u)
    return keep


def bc_parse_page(raw, url):
    """Product page HTML -> (product id, title, crumbs, description, image, [(option id, name, [(value id, label)])], BCData)."""
    head = raw[:raw.find("</head>")] if "</head>" in raw else raw[:200000]
    prod_ld = {}
    crumbs = []
    for m in re.finditer(r'<script type="application/ld\+json">(.*?)</script>', raw, re.S):
        try:
            d = json.loads(m.group(1))
        except ValueError:
            continue
        if d.get("@type") == "Product":
            prod_ld = d
        elif d.get("@type") == "BreadcrumbList":
            crumbs = [(e.get("item") or {}).get("name") or e.get("name") for e in d.get("itemListElement", [])]
    title = prod_ld.get("name") or (re.search(r'<meta property="og:title" content="([^"]+)"', head) or [None, ""])[1]
    title = html.unescape(title).strip()
    pid = re.search(r"/products/(\d+)/", head) or re.search(r'data-product-id="(\d+)"', raw)
    if not pid or not title:
        raise RuntimeError(f"unrecognised product page {url}")
    img = prod_ld.get("image")
    if isinstance(img, list):
        img = img[0] if img else None
    if isinstance(img, dict):
        img = img.get("url")
    if not img:
        mi = re.search(r'<meta property="og:image" content="([^"]+)"', head)
        img = mi.group(1) if mi else None
    if img:
        img = re.sub(r"/stencil/[^/]+/", "/stencil/160w/", html.unescape(img))
    options = []
    fields = list(re.finditer(r'<div class="form-field\b[^"]*"[^>]*data-product-option-id="(\d+)"', raw))
    for i, fm in enumerate(fields):
        end = fields[i + 1].start() if i + 1 < len(fields) else fm.end() + 8000
        seg = raw[fm.end():min(end, fm.end() + 8000)]
        lab = re.search(r'<label class="form-label[^>]*>\s*([^<]+?)\s*<', seg)
        vals = re.findall(r'<input[^>]*value="(\d+)"[^>]*data-title="([^"]*)"', seg) or \
            re.findall(r'<option[^>]*value="(\d+)"[^>]*>\s*([^<]+?)\s*</option>', seg)
        vals = [(a, html.unescape(b).strip()) for a, b in vals if a]
        if vals:
            options.append((fm.group(1), lab.group(1).strip() if lab else "Option", vals))
    bc = {}
    i = raw.find("var BCData = ")
    if i >= 0:
        try:
            bc, _ = json.JSONDecoder().raw_decode(raw[i + len("var BCData = "):])
        except ValueError:
            bc = {}
    desc = html.unescape(prod_ld.get("description") or "")
    if not desc:   # Rearz page redesign (2026-12-15): no Product JSON-LD; the description sits in the 'About' panel
        md = re.search(r'<div class="productView-description[^"]*">(.*?)(?=<div class="rz-info__panel|</section>)', raw, re.S)
        if md:
            t = re.sub(r"<(script|style)\b.*?</\1>", " ", md.group(1), flags=re.S)
            t = re.sub(r"<br\s*/?>|</(?:p|li|div|h\d|tr)>", "\n", t, flags=re.I)
            t = html.unescape(re.sub(r"<[^>]+>", " ", t)).replace("\xa0", " ")
            desc = "\n".join(re.sub(r"[ \t]+", " ", l).strip() for l in t.splitlines() if l.strip())
    return pid.group(1), title, crumbs, desc, img, options, bc.get("product_attributes") or {}


def fetch_bigcommerce(base, delay=0.25):
    """Read every disposable product on a BigCommerce store into Shopify-shaped product dicts."""
    import itertools
    out = []
    for url in bc_product_urls(base):
        try:
            raw = _get(url)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                continue
            raise
        pid, title, crumbs, desc, img, options, pa = bc_parse_page(raw, url)
        slug = url.rstrip("/").rsplit("/", 1)[-1]
        # 'Purchase Options' (One-Time Purchase / Ships Every 2-8 Weeks, 10% off): price the one-time purchase only
        # (owner 2026-11-27: the subscription price was being taken). It is not a variant, so it is not kept as an option.
        fixed = [(oid, [v for v in vals if BC_ONE_TIME.search(v[1])] or vals[:1]) for oid, name, vals in options
                 if BC_PURCHASE_OPT.search(name) or any(BC_ONE_TIME.search(l) for _, l in vals)]
        options = [o for o in options if o[0] not in {f[0] for f in fixed}]
        fixed_q = "".join(f"&attribute[{oid}]={vals[0][0]}" for oid, vals in fixed)
        variants = []
        if not options and not fixed:
            pr = ((pa.get("price") or {}).get("without_tax") or {}).get("value")
            if pr:
                variants.append({"id": pid, "price": str(pr), "available": bool(pa.get("instock") and pa.get("purchasable", True))})
        for combo in itertools.product(*[vals for _, _, vals in options]):
            q = "&".join(f"attribute[{oid}]={vid}" for (oid, _, _), (vid, _) in zip(options, combo)) + fixed_q
            try:
                d = json.loads(_get(f"{base}/remote/v1/product-attributes/{pid}?{q}", timeout=30)).get("data") or {}
            except Exception as e:  # noqa
                print("rearz lookup fail", slug, q, e, file=sys.stderr)
                continue
            pr = ((d.get("price") or {}).get("without_tax") or {}).get("value")
            time.sleep(delay)
            if not pr:
                continue
            v = {"id": d.get("variantId") or "-".join(c[0] for c in combo), "price": str(pr),
                 "available": bool(d.get("instock") and d.get("purchasable", True))}
            for k, (oid, name, _), (vid, label) in zip((1, 2, 3), options, combo):
                v[f"option{k}"] = re.sub(r'\s*\([^)]*["”][^)]*\)\s*$', "", label) if SIZE_OPT.search(name) else _bc_pkg(label)
            variants.append(v)
        if options and not variants:
            raise RuntimeError(f"no option prices returned for {url}")
        out.append({
            "title": title, "handle": slug, "vendor": "Rearz", "tags": [],
            "product_type": crumbs[-2] if len(crumbs) >= 2 else "",
            # size options carry the fit range ('Medium (30" - 40")'); keep them for the waist reader
            "body_html": desc + " Size guide: " + " ".join(l for _, n, vals in options if SIZE_OPT.search(n) for _, l in vals),
            "images": [{"src": img}] if img else [],
            "options": [{"name": n, "values": [_bc_pkg(l) for _, l in vals]} for _, n, vals in options[:3]],
            "variants": variants, "_url": url,
        })
        time.sleep(delay)
    if not out:
        raise RuntimeError("no products found in the store sitemap")
    return out


def fetch_wellca(base, delay=0.5):
    """Well.ca GoodNites products as Shopify-shaped dicts, one per size option. Each product page lists every size
    option with its own price and stock: 'Size XL - 9QTY - 95-140+lbs', data-sale-price, data-status="In Stock"."""
    # product list from Well.ca's sitemap (its robots.txt asks crawlers not to use the search pages)
    idx = _get(f"{base}/sitemap_wellca_index.xml")
    urls = set()
    for sm in re.findall(r"<loc>([^<]+)</loc>", idx):
        if "product" in sm.lower() and "_fr" not in sm.lower():
            x = _get(sm, timeout=90)
            for q in WELL_SEARCHES:
                urls |= set(re.findall(r"<loc>(https://well\.ca/products/[^<]*" + re.escape(q) + r"[^<]*_\d+\.html)</loc>", x, re.I))
    out, seen = [], set()
    for u in sorted(urls):
        if not re.search(r"goodnites", u, re.I) or re.search(r"bed-?mat", u, re.I):
            continue
        raw = _get(u)
        time.sleep(delay)
        name = html.unescape((re.search(r'"name"\s*:\s*"([^"]+)"', raw) or re.search(r"<title>([^<|]+)", raw)).group(1)).strip()
        style = "Girls" if re.search(r"\bgirls?\b", name, re.I) else "Boys" if re.search(r"\bboys?\b", name, re.I) else None
        img = (re.search(r'<meta property="og:image" content="([^"]+)"', raw) or [None, None])[1]
        desc = html.unescape((re.search(r'<meta property="og:description" content="([^"]*)"', raw) or [None, ""])[1])
        for m in re.finditer(r"<option\b[^>]*\bdata-name=[^>]*>", raw):
            o = dict(re.findall(r'data-([\w-]+)="([^"]*)"', m.group(0)))
            oid = o.get("id")
            if not oid or oid in seen:
                continue
            seen.add(oid)
            lab = html.unescape(o.get("name", ""))   # 'Size XL - 9QTY - 95-140+lbs'
            sz = re.match(r"\s*(?:size\s+)?(.+?)\s+-\s+\d", lab, re.I)   # 'Size XL - 9QTY ...', 'S/M - 14QTY ...'
            sz = sz.group(1) if sz else ""
            if size_of(sz) not in GOODNITES_SIZES:
                continue
            q = re.search(r"(\d+)\s*(?:qty|count|ct)\b", lab, re.I)
            try:
                price = float(o["sale-price"] if o.get("on-sale") == "1" and o.get("sale-price") else o.get("price"))
            except (TypeError, ValueError):
                continue
            pkg = f"Bag ({q.group(1)})" if q else "Bag"
            opts = [{"name": "Size", "values": [sz]}, {"name": "Pack", "values": [pkg]}] + ([{"name": "Colour", "values": [style]}] if style else [])
            v = {"id": oid, "price": f"{price:.2f}", "available": o.get("status", "").lower().startswith("in stock"),
                 "option1": sz, "option2": pkg, "option3": style}
            out.append({"title": "Huggies GoodNites Nighttime Underwear", "handle": f"goodnites-{oid}", "vendor": "Huggies",
                        "product_type": "Bedwetting Underwear", "tags": [], "body_html": desc,
                        "images": [{"src": img}] if img else [], "options": opts, "variants": [v],
                        "_url": o.get("url") or u})
    if not out:
        raise RuntimeError("no GoodNites products found on Well.ca")
    return out


def _ecwid(store_id, path, body):
    req = urllib.request.Request(f"{ECWID_API}/{store_id}/{path}", data=json.dumps(body).encode(),
                                 headers=dict(UA, **{"Content-Type": "application/json"}), method="POST")
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def fetch_ecwid(base, store, delay=0.5):
    """An Ecwid store's diaper products as Shopify-shaped dicts: the diaper categories' listings, each product's
    description, and per size (option choice) its own price and stock from the storefront's 'overrides' lookup."""
    sid = ECWID_STORE[store]
    urlp = {"urlType": "CLEAN_URL", "baseUrl": "/products", "canonicalBaseUrl": f"{base}/products", "isCleanUrls": True,
            "isCanonicalUrlsEnabled": True, "isSlugsWithoutIds": True, "isTrailingSlash": False}

    def listing(cat):
        res, off = [], 0
        while off < 1000:
            d = _ecwid(sid, "catalog", {"categoryViewMode": "COLLAPSED", "lang": "en", "parentCategoryId": cat,
                                        "pagination": {"offset": off, "limit": 60}, "urlParams": urlp})
            groups = (d.get("expandedCategories") or []) + (d.get("collapsedCategories") or [])
            g = next((x for x in groups if (x.get("categoryInfo") or {}).get("id") == cat), groups[0] if groups else {})
            res.append(g)
            if not g.get("hasMoreProducts"):
                break
            off += 60
        return res

    root = listing(0)[0]
    cats = [(c["id"], c["name"]) for c in root.get("subcategories") or [] if re.search(ECWID_CATEGORIES, c["name"], re.I)]
    out = []
    for cid, cname in cats:
        for g in listing(cid):
            for p in g.get("products") or []:
                pid = p["identifier"]["productId"]
                slug = (p.get("slugs") or {}).get("forRouteWithoutId") or str(pid)
                full = _ecwid(sid, "catalog/product", {"lang": "en", "productIdentifier": {"type": "PUBLISHED", "productId": pid},
                                                        "urlParams": urlp})
                time.sleep(delay)
                ov = p["defaultOptionsOverrides"]
                img = ((ov.get("variationOverrides") or {}).get("mediaItems") or [{}])[0].get("image400pxUrl")
                vendor = next((a["value"] for a in (ov.get("variationOverrides") or {}).get("attributes") or []
                               if a.get("type") == "BRAND"), store)
                opts = (ov.get("pricesOverrides") or {}).get("optionsChoicesWithModifiersAndTaxes") or []
                size_opt = next((o for o in opts if re.search(r"size|taille", o["optionId"], re.I)), None)
                choices = [c["choiceId"] for c in (size_opt or {}).get("choices", [])] or [None]
                variants = []
                for ch in choices:
                    body = {"productIdentifier": {"type": "PUBLISHED", "productId": pid}, "lang": "en"}
                    if ch is not None:
                        body["selectedOptions"] = {size_opt["optionId"]: {"type": "DROPDOWN", "choice": ch}}
                    o = _ecwid(sid, "catalog/product/overrides", body)
                    time.sleep(delay)
                    vo, po = o.get("variationOverrides") or {}, o.get("pricesOverrides") or {}
                    price = po.get("basePriceWithModifiersDiscount") or po.get("basePrice")
                    if price is None:
                        continue
                    variants.append({"id": vo.get("sku") or f"{pid}-{ch}", "price": f"{float(price):.2f}",
                                     "available": not vo.get("isSoldOut"), "option1": ch or "One size"})
                if not variants:
                    continue
                out.append({"title": p["name"], "handle": slug, "vendor": vendor, "product_type": cname, "tags": [],
                            "body_html": full.get("description") or "", "images": [{"src": img}] if img else [],
                            "options": [{"name": "Size", "values": [v["option1"] for v in variants]}],
                            "variants": variants, "_url": f"{base}/products/{slug}"})
    if not out:
        raise RuntimeError(f"no diaper products found on {store}")
    return out


def _dnc_words(t):
    t = re.sub(r"\*?\s*sample\b|\bv\d\b|™|:.*$", " ", t.lower())
    words = {x[:-1] if len(x) > 3 and x.endswith("s") and not x.endswith("ss") else x for x in re.findall(r"[a-z0-9]+", t)}
    return words - {"adult", "diapers", "diaper", "briefs", "brief", "rearz", "abu", "new", "the",
                                                  "tape", "ultra", "absorbent", "cloth", "back", "overnight", "all", "night", "diaper", "brief",
                                                  "abuniverse", "bambino", "tykables", "4", "printed", "release", "mega"}


DNC_BAG_DEFAULT = {"ABUniverse": 10}   # every ABU bag holds 10
# bags in a plain 'CASE' when no store states the case size: Little for Big, 10 a bag, 4 bags a case (owner 2026-12-09,
# the usual case for 10-count bags; unconfirmed)
DNC_CASE_BAGS = {"Little for Big": 4}


def dnc_reference(title):
    """(brand, line, bag count, case count, sample count) of the same product at another store, or None.
    A line matches when all its words appear in the title; the longest matching line wins."""
    w = _dnc_words(title)
    named = next((b for pat, b in DNC_BRAND_HINT if re.search(pat, title, re.I)), None)
    cands = {}
    for r in REF_ROWS:
        if r.get("store") in ("DayNiteCare",) or r.get("cat") not in ("diaper", "pullup", "booster"):
            continue
        if named and r.get("brand") != named:
            continue   # the title names another brand ('Rearz Dinosaur Elite' is not Trest Elite)
        lw = _dnc_words(r.get("line") or "")
        if lw and lw <= w:
            c = cands.setdefault(r["pid"], {"n": len(lw), "rows": [], "brand": r["brand"], "line": r["line"]})
            c["rows"].append(r)
    if not cands:
        return None
    def counted(c):   # rows with a pack count, at stores other than Amazon first
        return sum(1 for r in c["rows"] if r.get("qty") and r["store"] != "Amazon")
    best = max(cands.values(), key=lambda c: (c["n"], counted(c), len(c["rows"])))
    def common(pkg):
        for amazon_ok in (False, True):
            c = {}
            for r in best["rows"]:
                if r.get("pkg") == pkg and r.get("qty") and (amazon_ok or r["store"] != "Amazon"):
                    c[r["qty"]] = c.get(r["qty"], 0) + 1
            if c:
                return max(c, key=c.get)
        return None
    return best["brand"], best["line"], common("Bag"), common("Case"), common("Sample"), best["rows"][0]["pid"]


def dnc_desc_counts(body):
    """counts a DayNiteCare description states: ({size: (per bag, per case)}, bags per case).
    'M: 14 per bag / 42 per case L: 12 per bag / 36 per case', '8 diapers per bag / 6 Bags per case'"""
    t = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", body or "")))
    by = {}
    for m in re.finditer(r"\b(X{0,3}L|M|S|Small|Medium|Large|X-?Large|XX-?Large)\s*:\s*(\d+)\s*per bag"
                         r"(?:\s*/\s*(\d+)\s*per case)?", t, re.I):
        sz = size_of(m.group(1)) or m.group(1).upper()
        by[sz] = (int(m.group(2)), int(m.group(3)) if m.group(3) else None)
    b = re.search(r"(\d+)\s*bags?\s*per\s*case", t, re.I)
    return by, int(b.group(1)) if b else None


def fetch_daynitecare(base):
    """DayNiteCare (Shopify) diapers. Its titles rarely name the brand and its formats give no counts ('BAG', '4 BAGS',
    'CASE 3 bags'), so each product is matched to the same product at another store for brand, name and bag size
    (owner rule 2026-11-01: other stores' figures first). Unmatched products keep the brand their title names."""
    out = []
    for p in _fetch_store(base):
        t = p["title"]
        opts = [o["name"] for o in p.get("options") or []]
        if opts in (["Title"], []) or DNC_SKIP.search(t):
            continue   # single items (cleaning supplies, toys) and non-diapers
        ref = dnc_reference(t)
        brand = ref[0] if ref else next((b for pat, b in DNC_BRAND_HINT if re.search(pat, t, re.I)), None)
        if not brand:
            continue
        line = ref[1] if ref else re.sub(r"^(?:new\s+)?(?:abu|rearz|bambino|tykables)\s+", "", re.sub(r"\*?\s*sample\b", "", t, flags=re.I), flags=re.I).strip()
        bag, case, sample = (ref[2], ref[3], ref[4]) if ref else (None, None, None)
        bag = bag or DNC_BAG_DEFAULT.get(brand)
        is_sample = bool(re.search(r"sample", t, re.I))
        fi = next((i for i, n in enumerate(opts) if re.search(r"format|pack|qty|quantity", n, re.I)), None)
        si = next((i for i, n in enumerate(opts) if re.search(r"size|taille", n, re.I)), None)
        desc_by, desc_bags = dnc_desc_counts(p.get("body_html"))   # the description's own counts, after other stores'
        bag0, case0 = bag, case
        new_vals = {}
        for v in p["variants"]:
            lab = v.get(f"option{fi + 1}") if fi is not None else None
            per = desc_by.get(size_of(v.get(f"option{si + 1}") or "") if si is not None else None, (None, None))
            bag = bag0 or per[0]
            case = case0 or per[1] or (desc_bags * bag if desc_bags and bag else None)
            if is_sample:
                fmt = f"Sample pack of {sample or 2}"
            elif lab is None or re.fullmatch(r"\s*bags?\s*", lab, re.I):
                fmt = f"Bag of {bag}" if bag else "Bag"
            else:
                n = re.search(r"(\d+)\s*bag", lab, re.I)
                if n and bag:
                    fmt = f"Case of {int(n.group(1)) * bag}"
                elif re.search(r"case", lab, re.I) and case:
                    fmt = f"Case of {case}"
                elif re.search(r"case", lab, re.I) and bag and brand in DNC_CASE_BAGS:
                    fmt = f"Case of {DNC_CASE_BAGS[brand] * bag}"
                else:
                    fmt = "Case"
            if fi is not None:
                v[f"option{fi + 1}"] = fmt
                new_vals.setdefault(fi, []).append(fmt)
            else:
                v[f"option{len(opts) + 1}"] = fmt   # a new Pack option after the store's own ones
        for i, vals in new_vals.items():
            p["options"][i]["values"] = list(dict.fromkeys(vals))
        if fi is None:
            p["options"].append({"name": "Pack", "values": list(dict.fromkeys(v.get(f"option{len(opts) + 1}") for v in p["variants"]))})
        p["title"] = f"{'Sample ' if is_sample else ''}{brand} {line}"
        if ref:
            p["_ref"] = {"pid": ref[5], "line": line}   # keep the matched product's name and compare key
        p["vendor"] = brand
        p["product_type"] = "Booster Pads" if re.search(r"booster", t, re.I) else "Adult Diapers"
        out.append(p)
    if not out:
        raise RuntimeError("no diaper products found on DayNiteCare")
    return out


def dnc_apply_refs(rows, products):
    """DayNiteCare rows take the matched product's pid, name and compare key (the generic title parser can trim words,
    e.g. 'Pink' in Rearz 'Princess Pink' as if it were a colour)."""
    refs = {f"DayNiteCare|{p['handle']}": p["_ref"] for p in products if p.get("_ref")}
    for r in rows:
        ref = refs.get(r.get("t"))
        if ref and r.get("cat") != "booster":
            r["pid"], r["line"] = ref["pid"], ref["line"]
            r["name"] = f'{r["brand"]} {ref["line"]}'
            # capacity: the maker's own store first, then the other stores (owner 2026-12-09: DayNiteCare still quotes
            # Lil Squirts Splash's old 4100 mL; Rearz states 6000 mL)
            same = [x for x in REF_ROWS if x.get("pid") == ref["pid"] and x.get("cap") and x.get("store") != "DayNiteCare"]
            sized = [x for x in same if x.get("size") == r.get("size")] or same
            own = [x for x in sized if x.get("store") == r.get("brand")] or sized
            if own:
                r["cap"] = best_cap(own)
                r["cap_src"] = "store"
    return rows


def fetch_manual(store):
    """Hand-entered listings for a store that cannot be read automatically, as Shopify-shaped dicts.
    manual_prices.json: {"Walmart": {"items": [{"id", "url", "title", "size", "count", "price", "in_stock", "checked",
    "variant" (optional), "image" (optional)}]}}"""
    today = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=-4))).date()
    items = (json.load(open(MANUAL_FILE)).get(store) or {}).get("items", []) if os.path.exists(MANUAL_FILE) else []
    out = []
    for it in items:
        if (today - datetime.date.fromisoformat(it["checked"])).days > MANUAL_MAX_AGE:
            continue
        pkg = f"Bag ({it['count']})" if it.get("count") else "Bag"
        opts = [{"name": "Size", "values": [it["size"]]}, {"name": "Pack", "values": [pkg]}]
        v = {"id": it["id"], "price": f"{float(it['price']):.2f}", "available": bool(it.get("in_stock", True)),
             "option1": it["size"], "option2": pkg}
        if it.get("variant"):
            opts.append({"name": "Colour", "values": [it["variant"]]})
            v["option3"] = it["variant"]
        out.append({"title": it["title"], "handle": str(it["id"]), "vendor": it.get("brand", ""), "tags": [],
                    "product_type": it.get("type", ""), "body_html": it.get("description", ""),
                    "images": [{"src": it["image"]}] if it.get("image") else [], "options": opts, "variants": [v],
                    "_url": it["url"], "_checked": it["checked"]})
    return out


# Misspellings in store titles that hide a product from the diaper filters (owner 2026-11-27: AgeComfort
# 'FORSITE AM PM STARS MAX BREIFS' was skipped, only its samples showed)
TITLE_TYPOS = [(r"\bbreifs?\b", lambda m: m.group(0).replace("EI", "IE").replace("ei", "ie").replace("Ei", "Ie")),
               (r"\bdiaprs?\b|\bdiapres?\b", lambda m: "Diapers" if m.group(0)[:1].isupper() else "diapers")]


def fix_titles(products):
    for p in products:
        for pat, rep in TITLE_TYPOS:
            p["title"] = re.sub(pat, rep, p.get("title") or "", flags=re.I)
    return products


def fetch_store(base, via=None, store=None):
    return fix_titles(_fetch_store(base, via, store))


def _fetch_store(base, via=None, store=None):
    if via == "manual":
        return fetch_manual(store)
    if via == "wellca":
        return fetch_wellca(base)
    if via == "ecwid":
        return fetch_ecwid(base, store)
    if via == "daynitecare":
        return fetch_daynitecare(base)
    if via == "bigcommerce":
        return fetch_bigcommerce(base)
    out, page = [], 1
    while page < 40:
        req = urllib.request.Request(f"{base}/products.json?limit=250&page={page}", headers=UA)
        with _opener.open(req, timeout=60) as r:
            d = json.load(r)["products"]
        if not d:
            break
        out += d
        page += 1
        time.sleep(1)
    return out


def text(h):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", h or ""))).strip()


# ---------- classification ----------
EXCLUDE = re.compile(r"\b(pad|pads|underpad|booster|liner|washable|reusable|bodysuit|onesie|jogging|"
                     r"training pants?|cover|covers|pail|refill|cream|bag of bags|diaper bags|bottle|pacifier|"
                     r"bib|socks?|bath|mat|strips|panty|carole martin|beanie|gift card|swim|t-?shirt|sticker|exercise|pulley|stuffer|insert|mattress|"
                     r"threaded armou?r|all[- ]in[- ]one cloth|diaper fasteners?|snappi)\b", re.I)
DIAPER_WORD = re.compile(r"diaper|brief|pull[- ]?(up|on)s?|protective underwear|absorbent underwear|bedwetting underwear|nighttime underwear|"
                         r"disposable underwear|couche|tena slip|slip (?:brief|active|maxi|super|plus|junior)|breezers", re.I)


BOOSTER = re.compile(r"booster|doubler|power ?ups", re.I)


# promos and mixed bags that are not one product (e.g. MyDips 'Free samples Unlocked!' = lucky-dip sample bag)
PROMO = re.compile(r"free samples?|unlocked|lucky[- ]dip|mystery|grab bag", re.I)


def category(store, p):
    """'booster', 'pullup', 'diaper' (tab-style brief) or None."""
    t, pt = p["title"], (p.get("product_type") or "")
    if PROMO.search(t) or PROMO.search(p.get("handle") or ""):
        return None
    # cloth training pants sold under 'Brief' titles (MyDips 'Kiddo Brief Dino', 'Jungle circus') carry this tag
    if any(re.fullmatch(r"\s*training[- ]pants?\s*", str(g), re.I) for g in (p.get("tags") or [])):
        return None
    if BOOSTER.search(t) or pt in ("Booster Pads", "Boosters"):
        if re.search(r"choose for me|holder|pant\b|washable|reusable", t, re.I):
            return None
        return "booster"
    if not is_diaper(store, p):
        return None
    return "pullup" if style_of(p) == "Pull-up" else "diaper"


def is_diaper(store, p):
    t, pt = p["title"], (p.get("product_type") or "")
    if EXCLUDE.search(t):
        return False
    if store == "Healthwick":
        return pt in ("Adult Diapers", "ABDL", "Absorbent Underwear")
    if store == "ABUniverse":
        return pt == "Diapers"
    if store == "AgeComfort" and re.search(r"\bcloth\b", t, re.I):
        return False
    if store == "DayNiteCare":
        return pt == "Adult Diapers"   # fetch_daynitecare keeps only diapers
    if store == "Rearz" and re.search(r"\bunderwear\b", t, re.I):
        # Rearz product_type is the page's breadcrumb, which can read 'Subscribe & Save' instead of the category
        return True
    return bool(DIAPER_WORD.search(t) or re.search(r"diaper|couche", pt, re.I))


def style_of(p):
    s = p["title"] + " " + (p.get("product_type") or "")
    return "Pull-up" if re.search(r"pull|underwear|pants?\b", s, re.I) else "Brief"


# ---------- size ----------
SIZE_PATTERNS = [
    (r"\b(xx-?small|xxs)\b", "XXS"), (r"\b(x-?small|xs)\b", "XS"),
    (r"\b(s\s*/\s*m|small\s*/\s*medium)\b", "S/M"), (r"\b(m\s*/\s*l|medium\s*/\s*large)\b", "M/L"),
    (r"\b(l\s*/\s*xl)\b", "L/XL"),
    (r"\b(5xl|5x-?large|5x)\b", "5XL"), (r"\b(4xl|xxxx-?large|4x-?large|4x)\b", "4XL"), (r"\b(3xl|xxxl|xxx-?large|3x-?large|3x)\b", "3XL"),
    (r"\b(2xl|xxl|2x\b|xx-?large|2x-?large|x-?large\s*\+|xlarge\+|xl\+|bariatric)", "XXL"),
    (r"\b(xl|x-?large|extra\s*large)\b", "XL"),
    (r"\b(regular|r)\b", "Regular"), (r"\b(small|s)\b", "S"), (r"\b(medium|m)\b", "M"), (r"\b(large|l)\b", "L"),
    (r"\b(youth|junior)\b", "Youth/Junior"),   # only when nothing else names a size (owner 2026-11-02)
]
SIZE_ORDER = ["Youth/Junior", "XXS", "XS", "S", "S/M", "M", "M/L", "L", "L/XL", "Regular", "XL", "XXL", "3XL", "4XL", "5XL", "One size"]


def size_of(s):
    for pat, lab in SIZE_PATTERNS:
        if re.search(pat, s, re.I):
            return lab
    return None


# ---------- package / quantity ----------
def pkg_of(s, title):
    s2 = (s + " " + title).lower()
    if "sample" in s2 or "trial" in s2:
        return "Sample"
    # 'Bag (10)' is one bag; only plural 'Bags (40)' / '3 Bags (36)' mean a multi-bag case
    if re.search(r"\bcase\b|\bbox\b|\bbags\s*\(\d+\)|4 bags|\d+\s*(?:bags|sacs)", s.lower()) and not re.search(r"\b1 bag", s.lower()):
        return "Case"
    return "Bag"


QTY_PATTERNS = [
    r"(?:bag|case|pack|box|package|pkg)\s*(?:of|-)?\s*(\d+)",
    r"(\d+)\s*(?:diapers|briefs|boosters|pads|units?|ct|count|pcs|pieces|per\s*(?:bag|pack|case))",
    r"\((\d+)\)",
    r"(\d+)\s*-?\s*pack",
]


def qty_from_variant(s):
    for pat in QTY_PATTERNS:
        m = re.search(pat, s, re.I)
        if m and 0 < int(m.group(1)) <= 400:
            return int(m.group(1))
    return None


SIZE_TOKEN = re.compile(r"(?<![\w/])(XL/2XL|XXS|XS|S/M|M/L|L/XL|L/2XL|XXXL|XXL|2XL|2X|3XL|3X|XL|Small|Medium|Large|X-Large|Extra Large|Regular|R|S|M|L)(?![\w/])")
PER_PKG = re.compile(r"(\d+)\s*(?:units?|ct|briefs|diapers|boosters|pads|pcs|pieces)?\s*(?:/|per)\s*(?:pkg|package|bag|pack)\b", re.I)


def qty_table(desc):
    """Map size -> (per_package, per_case) from description text."""
    table = {}
    for m in PER_PKG.finditer(desc):
        per = int(m.group(1))
        back = desc[max(0, m.start() - 140):m.start()]
        toks = [t for t in SIZE_TOKEN.findall(back)]
        lab = None
        if toks:
            t = toks[-1]
            lab = size_of("XXL" if t == "2X" else t) or t
        fwd = desc[m.end():m.end() + 70]
        case = None
        mc = re.match(r"\s*[-–,]?\s*(\d+)\s*(?:pkgs?|bags?|packs?|packages?)\s*(?:/|per)\s*case", fwd, re.I)
        if mc:
            case = per * int(mc.group(1))
        mt = re.match(r"[^()]{0,40}\((\d+)(?:\s*total)?\)", fwd)
        if mt and (case is None or int(mt.group(1)) == case):
            case = int(mt.group(1))
        mc2 = re.match(r"\s*[-–,]?\s*(\d+)\s*/\s*case", fwd, re.I)
        if mc2:
            case = int(mc2.group(1))
        key = lab or "*"
        if key not in table:
            table[key] = (per, case)
    # spec tables like 'Medium (30" - 40") 12 in a bag 36 in a case' (AgeComfort)
    for m in re.finditer(r"(\d+)\s*(?:in a|per)\s*(?:bag|pack|package)\b[\s,;-]*(?:(\d+)\s*(?:in a|per)\s*case\b)?", desc, re.I):
        toks = SIZE_TOKEN.findall(desc[max(0, m.start() - 60):m.start()])
        key = (size_of("XXL" if toks[-1] == "2X" else toks[-1]) or toks[-1]) if toks else "*"
        if key not in table:
            table[key] = (int(m.group(1)), int(m.group(2)) if m.group(2) else None)
    if "*" not in table and table:
        vals = set(table.values())
        if len(vals) == 1:
            table["*"] = vals.pop()
    m = re.search(r"units? per (?:pack|bag|package)\s*:?\s*(\d+)", desc, re.I) or \
        re.search(r"(?:pack|bag|package) of (\d+)", desc, re.I)
    if "*" not in table and m:
        mcase = re.search(r"case is composed of (\d+) (?:packs|bags)", desc, re.I)
        table["*"] = (int(m.group(1)), int(m.group(1)) * int(mcase.group(1)) if mcase else None)
    # prose: 'Each package contains 21 briefs, with three packages per case'
    m = re.search(r"(?:each|per|one) (?:package|pack|bag) (?:contains|holds|has|of) (\d+)", desc, re.I)
    if "*" not in table and m:
        words = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "eight": 8}
        mc = re.search(r"(\d+|two|three|four|five|six|eight) (?:packages|packs|bags) (?:per|in a|to a) case", desc, re.I)
        n = (int(mc.group(1)) if mc.group(1).isdigit() else words[mc.group(1).lower()]) if mc else None
        table["*"] = (int(m.group(1)), int(m.group(1)) * n if n else None)
    # 'S/M: ... (38 total) - Value Pack: (80 total)' (Healthwick Depend)
    for m in re.finditer(r"value pack\s*:?\s*\((\d+)\s*total\)", desc, re.I):
        toks = SIZE_TOKEN.findall(desc[max(0, m.start() - 140):m.start()])
        if toks:
            table.setdefault("value|" + (size_of("XXL" if toks[-1] == "2X" else toks[-1]) or toks[-1]), (int(m.group(1)), int(m.group(1))))
    # one 'N bags per case' for the whole product with per-size pack counts (Rearz: '24 per pack ... 3 bags per case')
    words = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "eight": 8}
    mc = re.search(r"\b(\d+|two|three|four|five|six|eight)\s+(?:bags|packs|packages)\s+(?:per|in a|to a)\s+case", desc, re.I)
    if mc:
        n = int(mc.group(1)) if mc.group(1).isdigit() else words[mc.group(1).lower()]
        for k, (per, case) in list(table.items()):
            if case is None and not k.startswith(("value|", "sample")):
                table[k] = (per, per * n)
    m = re.search(r"sample (?:pack|bag)? ?(?:contains|consists of) (\d+)", desc, re.I)
    if m:
        table["sample"] = (int(m.group(1)), None)
    return table


# ---------- absorbency ----------
# Lowest capacity read from text for diapers and pull-ups (owner 2026-11-02: Tranquility briefs are 300-800 mL)
CAP_MIN = 250


def capacity_ml(desc, lo=CAP_MIN, hi=20000):
    vals = []
    # '11,500 ml', '11 500 ml', '1.200ml'
    for raw in re.findall(r"(\d{1,2}[,\. ]\d{3}|\d{3,5})\s*(?:ml|mL|ML|millilit)", desc):
        vals.append(int(re.sub(r"[,\. ]", "", raw)))
    # spec tables with the unit in the label: 'Absorption (ml) 11500', 'Capacity (mL): 4,400'
    for raw in re.findall(r"(?:absor\w*|capacity)\s*\(\s*ml\s*\)\s*:?\s*(\d{1,2}[,\. ]?\d{3}|\d{3,5})\b", desc, re.I):
        vals.append(int(re.sub(r"[,\. ]", "", raw)))
    vals = [v for v in vals if lo <= v <= hi]
    if vals:  # an explicit mL figure wins; litre mentions are often marketing ('13.5 litre experience' with a booster)
        return max(vals)
    # litres: '11 ½ liters', '4.4 litres', '4,4L', '12L' (a spaced 'L' only before 'capacity'/'absorb…', so sizes like '2 L' are ignored)
    for whole, frac, half in re.findall(r"(\d{1,2})(?:[.,](\d{1,3}))?\s*(½)?\s*(?:lit(?:re|er)s?\b)", desc, re.I) + \
            re.findall(r"(\d{1,2})[.,](\d{1,3})()\s*L\b", desc) + \
            re.findall(r"(\d{1,2})()()(?:L(?![\w/])|\s+L(?=\s+(?:capacity|absorb)))", desc):  # '12L capacity'
        vals.append(int(round((int(whole) + (float("0." + frac) if frac else 0) + (0.5 if half else 0)) * 1000)))
    vals = [v for v in vals if lo <= v <= hi]
    if vals:
        return max(vals)
    return oz_ml(desc, lo, hi)


# ---------- brand websites (not stores: used only for facts the stores leave out) ----------
# Little for Big publishes capacities for every print on littleforbig.com ('over 181 oz capacity', 'up to 7000 mL')
# (owner 2026-11-02). WooCommerce store API, read once per run; a failed read just means no brand-site figures.
BRAND_SITES = {"Little for Big": "https://www.littleforbig.com/wp-json/wc/store/products?per_page=100&page={}"}
_BRAND_CAPS = {}


def brand_site_caps(brand):
    """-> {pid: capacity mL} from the brand's own website, for products the stores give no capacity for."""
    if brand not in BRAND_SITES:
        return {}
    if brand in _BRAND_CAPS:
        return _BRAND_CAPS[brand]
    out, exact, loose = {}, {}, {}
    try:
        for page in range(1, 15):
            items = json.loads(_get(BRAND_SITES[brand].format(page), timeout=60))
            if not items:
                break
            for it in items:
                name = html.unescape(it.get("name") or "")
                if not re.search(r"\bdiapers?\b|booster", name, re.I) or re.search(r"cover|training pants|sticker|\bbag\b|wrap|pants cover", name, re.I):
                    continue
                cat = "booster" if re.search(r"booster", name, re.I) else "diaper"
                desc = text((it.get("description") or "") + " " + (it.get("short_description") or ""))
                lo, hi = (100, 5000) if cat == "booster" else (CAP_MIN, 20000)
                cap = capacity_ml(desc, lo, hi) or oz_ml(desc, lo, hi)
                if not cap:   # 'over 181 oz capacity'
                    v = [int(round(float(x) * 29.5735)) for x in re.findall(r"(\d{2,3}(?:\.\d)?)\s*(?:fl\.?\s*)?(?:oz|ounces)\.?\s+(?:of\s+)?(?:capacity|absorb)", desc, re.I)]
                    v = [x for x in v if lo <= x <= hi]
                    cap = max(v) if v else None
                if not cap:
                    continue
                # 'Baby Usagi Adult Diapers 10 Pieces Pack(M)/(L)/(XL)' -> 'Baby Usagi'
                prn = re.split(r"\s+(?:cloth back\s+)?(?:adult\s+)?(?:printed\s+)?(?:diapers?|booster)\b", name, flags=re.I)[0]
                exact.setdefault(product_key(brand, prn.strip(), cat), cap)
                loose.setdefault(product_key(brand, re.sub(r"\s*ultra absorbent\b", "", prn, flags=re.I).strip(), cat), cap)
        out = {**loose, **exact}   # a name as the brand writes it beats one with 'Ultra Absorbent' taken out
    except Exception as e:  # noqa
        print("brand site fail", brand, e, file=sys.stderr)
    _BRAND_CAPS[brand] = out
    return out


def oz_ml(desc, lo=CAP_MIN, hi=20000):
    """'Absorbs up to 115 fl oz' -> 3400 mL. Only an oz figure after 'absorb...'/'capacity'/'holds' (oz is also a weight)."""
    vals = [int(round(float(x) * 29.5735 / 10.0)) * 10
            for x in re.findall(r"(?:absor\w*|capacity|holds?)[^.;]{0,40}?(\d{1,3}(?:\.\d)?)\s*(?:fl\.?\s*)?oz\b", desc, re.I)]
    vals = [v for v in vals if lo <= v <= hi]
    return max(vals) if vals else None


# per-size capacities: 'S: Max absorbency up to 3600mL ... L/XL: Max absorbency up to 4000mL' (Healthwick) or a
# table 'Medium 28"-44" 3600ml ... Large 39"-59" 4000ml' (AgeComfort). Labels: size words, or abbreviations
# followed by ':' (a bare 'L' is too common to trust).
_SZ_WORD = r"(?:xx-?large|x-?large|extra[\s-]*large|x-?small|extra[\s-]*small|small|medium|large)"
_SZ_ABBR = r"(?:XXS|XS|S/M|M/L|L/XL|XXL|XL|S|M|L)(?=\s*:)"
_SZ_LABEL = re.compile(r"\b(" + _SZ_WORD + r"(?:\s*/\s*" + _SZ_WORD + r")?|" + _SZ_ABBR + r")", re.I)
_ML = re.compile(r"(\d{1,2}[,\. ]\d{3}|\d{3,5})\s*(?:ml|millilit)", re.I)
_SPLIT = {"S/M": ("S", "M"), "M/L": ("M", "L"), "L/XL": ("L", "XL")}


def caps_by_size(desc, lo=CAP_MIN, hi=20000):
    """{size: mL} when the description gives a capacity per size (at least two sizes), else {}."""
    out, last, loose = {}, 0, []
    for m in _ML.finditer(desc):
        ml = int(re.sub(r"[,\. ]", "", m.group(1)))
        before = desc[max(last, m.start() - 60):m.start()]   # only text after the previous figure
        last = m.end()
        if not lo <= ml <= hi:
            continue
        labels = list(_SZ_LABEL.finditer(before))
        if not labels:
            loose.append(ml)
            continue
        lab = labels[-1].group(1)
        sz = size_of(re.sub(r"extra[\s-]*small", "XS", re.sub(r"\s*/\s*", "/", lab), flags=re.I)) \
            if not re.fullmatch(_SZ_ABBR.split("(?=")[0], lab) else lab.upper()
        if not sz or sz in out:
            continue
        out[sz] = ml
        for part in _SPLIT.get(sz, ()):
            out.setdefault(part, ml)
    # NorthShore: 'ISO max absorbency up to 6500ml. XS: 880 mL, S: 1060 mL ...' - the per-size figures are a
    # different, smaller measure than the ISO figure every other product uses, so don't use them
    if out and loose and max(loose) > 1.5 * max(out.values()):
        return {}
    return out if len({k for k in out if k not in _SPLIT}) >= 2 or len(out) >= 3 else {}


ABS_RANK = {"Light": 1, "Moderate": 2, "Heavy": 3, "Maximum": 4}


def absorbency_cat(p, desc):
    found = []
    for t in p.get("tags", []):
        m = re.match(r"Absorbency_(\w+)", t)
        if m and m.group(1).capitalize() in ABS_RANK:
            found.append(m.group(1).capitalize())
    if not found:
        m = re.search(r"absorbency\s*[:\-]?\s*(light|moderate|heavy|maximum|ultimate|super|extra)", desc, re.I) or \
            re.search(r"\b(maximum|ultimate|heavy|moderate|light)\s+absorb", desc + " " + p["title"], re.I)
        if m:
            w = m.group(1).capitalize()
            found.append({"Ultimate": "Maximum", "Super": "Heavy", "Extra": "Heavy"}.get(w, w))
    return max(found, key=ABS_RANK.get) if found else None


BRANDS = [  # canonical name, regex matched at the start of the title (after an optional "SAMPLE")
    ("GoodNites", r"(?:huggies\s+)?good\s?nites\b"),
    ("ABUniverse", r"abu(?:niverse)?\b"), ("Abena", r"abena\b|abri[- ]?(?:form|flex|let|san)"),
    ("AMG", r"amg\b"), ("Attends", r"attends\b"), ("Because", r"because(?: market)?\b"),
    ("BetterDry", r"better ?dry\b"), ("Comfees", r"comfees\b"), ("Comfykinz", r"comfykinz\b"),
    ("Covidien", r"covidien\b"), ("Crinklz", r"crinklz\b"), ("Depend", r"depend\b"),
    ("FitRight", r"fit ?right\b"), ("Forsite Health", r"forsite(?: health)?\b"),
    ("InControl", r"in ?control\b"), ("Kiddo", r"kiddo\b"), ("Lille", r"lille\b"),
    ("Little for Big", r"lfb\b|little for big\b"), ("LNGU", r"lngu\b"), ("MoliCare", r"molicare\b"),
    ("Nateen", r"nateen\b"), ("NorthShore", r"northshore\b"), ("Prevail", r"prevail\b"),
    ("Rearz", r"rearz\b"), ("TENA", r"tena\b"), ("Threaded Armor", r"threaded armou?r\b"),
    ("Tranquility", r"tranquility\b"), ("Trest", r"trest\b"), ("Tykables", r"tykables\b"),
    ("Cuddlz", r"cuddlz\b"), ("Seni", r"seni\b"), ("Dry 24/7", r"dry ?24/?7"),
]
BRAND_STRIP = {"Abena": r"abena\b"}  # brand words to strip from the product name when narrower than detection
VENDOR_ALIAS = {re.sub(r"\W", "", c.lower()): c for c, _ in BRANDS}
VENDOR_ALIAS.update({"forsite": "Forsite Health", "forsitehealth": "Forsite Health", "fitright": "FitRight",
                     "incontrolbedry": "InControl", "becausemarket": "Because", "threadedarmour": "Threaded Armor",
                     "betterdry": "BetterDry", "lfb": "Little for Big"})
RETAILERS = {"", "none", "healthwickcanada", "healthwick", "mydips", "abuniversecanada", "agecomfort",
             # DayNiteCare lists its own company as the vendor: the brand comes from the title
             "94814886quebecincpjndaynitecare", "pjninc", "pjndaynitecare", "daynitecare"}


def brand_of(store, p):
    t = re.sub(r"^\s*sample\s+", "", p["title"], flags=re.I)
    for canon, pat in BRANDS:
        if re.match(pat, t, re.I):
            return canon
    v = re.sub(r"\W", "", (p.get("vendor") or "").lower())
    if v in VENDOR_ALIAS:
        return VENDOR_ALIAS[v]
    if v in RETAILERS:
        if store == "ABUniverse":
            return "ABUniverse"
        return "Kiddo" if store == "MyDips" and "kiddo" in t.lower() else (p.get("vendor") or "").strip() or store
    vv = (p.get("vendor") or "").strip()
    return vv.title() if vv.isupper() else vv


COLOURS = r"(white|pink|blue|black|purple|green|yellow|beige|grey|gray|red|orange|tie[- ]dye|clear|natural)"
GENERIC_TAIL = r"(\s*[-–]?\s*(adult|incontinence|disposable|tab[- ]style|tabbed|premium)?\s*(diapers?|briefs?|couches?))+\s*$"
JUNK = [r"\b(?:by|per) (?:case|bag|pack)\b", r"\b[A-Z]{1,4}\d{3,}[A-Z0-9]*\b", r"\b(?:X{0,3}[SML]|XL|XXL|X{1,3}S)\d\b", r"\bEXTE\b",
        r"\b(?:x-?small|small|medium|large|x-?large|xx-?large|2xl|3xl|xl|xs)\b(?=[^a-z]*$)",
        r"\b(\d+(?:\.\d+)?\s*[\"”]?\s*x\s*\d+(?:\.\d+)?\s*[\"”]?)", r"\b\d{2,4}\s*ml\b",
        r"\s*-\s*(absorbency booster pads)$"]
CASE_MAP = {}  # lowercased word -> preferred casing, learned from mixed-case titles


def learn_casing(products_by_store):
    from collections import Counter
    seen = {}
    for prods in products_by_store.values():
        for p in prods:
            t = p["title"]
            if t.isupper():
                continue
            for w in re.findall(r"[A-Za-z][A-Za-z'’:\-]+", t):
                seen.setdefault(w.lower(), Counter())[w] += 1
    for k, c in seen.items():
        CASE_MAP[k] = c.most_common(1)[0][0]
    CASE_MAP.update({"am": "AM", "pm": "PM", "megamax": "MegaMax", "xl": "XL", "usa": "USA", "abu": "ABU"})


FORCE_CASE = {"megamax": "MegaMax", "airlock": "AirLock", "abdry": "ABDry"}


def smart_case(s):
    s = re.sub(r"[A-Za-z]+", lambda m: FORCE_CASE.get(m.group(0).lower(), m.group(0)), s)
    if not s.isupper() and not s.islower():
        return s
    def fix(m):
        w = m.group(0)
        return CASE_MAP.get(w.lower(), w.capitalize())
    return re.sub(r"[A-Za-z][A-Za-z'’\-]*", fix, s)


def split_title(store, p, brand):
    """-> (line name without brand, colour variant found in the title or None)"""
    t = re.sub(r"[™®©]", "", p["title"]).strip()
    t = re.sub(r"^\s*sample\s+", "", t, flags=re.I)
    t = re.sub(r"\s+sample\s*(pack)?\s*$", "", t, flags=re.I)
    t = re.sub(r"\bmedline\s+", "", t, flags=re.I)
    for canon, pat in BRANDS:
        if canon == brand:
            pat = BRAND_STRIP.get(canon, pat)
            t = re.sub(r"^(" + pat + r")\s*[-–:]?\s*", "", t, flags=re.I)
    if brand == "Forsite Health":
        t = re.sub(r"^health\s+", "", t, flags=re.I)
    t = re.sub(r"^(" + BRAND_STRIP.get(brand, dict(BRANDS).get(brand, "$^")) + r")\s+", "", t, flags=re.I)  # brand repeated mid-title
    colour = None
    ms = re.search(r"\s*[-–(]\s*((?:un)?scented)\)?\s*$", t, re.I)
    if ms:
        colour = ms.group(1).title()
        t = t[:ms.start()]
    m = re.search(r"\s+" + COLOURS + r"\s*$", t, re.I)
    if m and len(t[:m.start()].split()) >= 1:
        colour = norm_variant(m.group(1).title())
        t = t[:m.start()]
    for j in JUNK:
        t = re.sub(j, " ", t, flags=re.I)
    t = re.sub(GENERIC_TAIL, "", t, flags=re.I)
    t2 = re.sub(r"\b(adult\s+)?(diapers?|briefs?)\b", " ", t, flags=re.I)
    if re.search(r"[A-Za-z]{3}", t2):
        t = t2
    t = re.sub(r"^\s*[-–:]\s*|\s*[-–:]\s*$", "", re.sub(r"\s+", " ", t)).strip()
    t = smart_case(t) if t else ""
    if not re.sub(r"\b(adult|incontinence|disposable|protective|diapers?|briefs?|underwear|pull[- ]?(?:ups?|ons?)|pants?)\b|\W", "", t, flags=re.I):
        # nothing but generic words left (e.g. 'BetterDry Adult Diapers'): show the store's own title rather than 'Briefs'
        full = re.sub(r"\s+sample\s*(pack)?\s*$|^\s*sample\s+", "", re.sub(r"[™®©]", "", p["title"]), flags=re.I).strip()
        if colour:
            full = re.sub(r"\s*[-–(]?\s*" + re.escape(colour) + r"\)?\s*$", "", full, flags=re.I).strip()
        for j in JUNK:
            full = re.sub(j, " ", full, flags=re.I)
        t = smart_case(re.sub(r"\s+", " ", full).strip())
    return t, colour


STOP = {"boosterpads", "medline", "adult", "diaper", "diapers", "brief", "briefs", "incontinence", "the", "tab", "style", "tabbed",
        "disposable", "proskin", "pads", "pad", "booster", "boosters", "booster-pads", "protective", "a", "for",
        "with", "of", "new", "sizing", "version", "edition", "absorbent", "absorbency"}
NORM = {"maximum": "max", "maxi": "max", "pullups": "pull", "pull-ups": "pull", "pull-up": "pull", "pull": "pull",
        "ups": "", "underwear": "underwear", "overnights": "overnight", "nights": "night", "lil'": "lil", "li'l": "lil",
        "toplinera": "topliner", "top": "top", "liner": "liner", "abriflex": "abri-flex", "abri": "abri"}


def product_key(brand, line, cat):
    low = line.lower()
    if low.startswith(brand.lower() + " "):  # fallback names keep the brand ('BetterDry Adult Diapers'); key without it
        low = low[len(brand) + 1:]
    toks = re.findall(r"[a-z0-9']+", low.replace("’", "'").replace("abriflex", "abri flex"))
    if cat == "pullup":
        toks = [w for w in toks if w not in ("pull", "pulls", "ups", "up", "underwear", "pants", "pant", "on")]
    out = set()
    for w in toks:
        w = NORM.get(w, w)
        if w and w not in STOP:
            out.add(w)
    # 'top liner' == 'topliner'
    if {"top", "liner"} <= out:
        out -= {"top", "liner"}; out.add("topliner")
    key = f"{cat}|{brand.lower()}|{' '.join(sorted(out))}"
    return KEY_ALIAS.get(key, key)


# Hand-checked merges for listings that name the same product differently at different stores.
KEY_ALIAS = {
    "diaper|forsite health|hereos lil": "diaper|forsite health|heroes lil",
    "diaper|forsite health|jane mary max": "diaper|forsite health|jane mary",
    "diaper|forsite health|jane mary printed": "diaper|forsite health|jane mary",
    "diaper|forsite health|max sea under": "diaper|forsite health|sea under",
    "diaper|forsite health|am pm stripes": "diaper|forsite health|am max pm stripes",
    "diaper|rearz|alpaca": "diaper|rearz|alpaca overnight",
    "diaper|rearz|dinosaur": "diaper|rearz|dinosaur elite",
    "diaper|rearz|dinosaur mega": "diaper|rearz|dinosaur elite",   # Rearz 'Mega Dinosaur' = 'Dinosaur (Elite)', owner 2026-10-28
    "diaper|tena|bariatric": "diaper|tena|bariatric stretch super",
    "pullup|abena|abri flex": "pullup|abena|abri flex premium",
    "booster|rearz|overnight scented": "booster|rearz|overnight",
    "booster|tranquility|boosterpads plus super topliner": "booster|tranquility|plus super topliner",
    "booster|tranquility|contour plus super topliner": "booster|tranquility|plus super topliner",
    # Abena Abri-Form Comfort M4/L4/XL4 (owner 2026-10-31): AgeComfort still sells it as 'Abri Form Original
    # X Plus' (M 14 / L 12, the M4/L4 pack counts) and 'Abri-Form Premium XL4' (the old names)
    "diaper|abena|abri form original plus x": "diaper|abena|abri comfort form",
    "diaper|abena|abri form premium": "diaper|abena|abri comfort form",
    "diaper|abena|abri form": "diaper|abena|abri comfort form",   # Amazon 'Abri-Form Premium XL4'
    "diaper|abena|abri comfort foil form white": "diaper|abena|abri comfort form",
    "diaper|abena|4 abri backed comfort form level plastic": "diaper|abena|abri comfort form",
    # Little for Big 'Little Beauty': Healthwick 'Little Beauty Cloth Back', Amazon '... Cloth Back Diaper - Little Beauty'
    # (owner 2026-11-01; 181 fl oz = 5353 mL, as at Healthwick)
    "diaper|little for big|beauty little": "diaper|little for big|back beauty cloth little",
    "diaper|tena|european max slip": "diaper|tena|max slip",
    "diaper|rearz|alpaca nighttime": "diaper|rearz|alpaca overnight",   # Amazon 'Rearz Alpaca Nighttime Diapers' (owner 2026-11-02)   # Rearz 'Tena Slip Maxi (European)' = TENA Slip Maxi (owner 2026-11-01)
    "diaper|little for big|abdry": "diaper|little for big|abdry white",   # Amazon '- ABDry White Diapers' (White read as the colour)   # Amazon 'Abri-Form Comfort Plastic-Backed'; all Abri-Form Comfort is plastic-backed   # Healthwick 'White Foil Comfort', same product (owner 2026-10-31)
}

# Owner-supplied pack counts the store does not state anywhere: (store, handle) -> (package, count)
QTY_MANUAL = {
    # AgeComfort 'ABRI-FORM PREMIUM ADULT BRIEFS XL4 EXTE' $135.99: owner's estimate (2026-11-01) of a case of 36 or 48;
    # 36 = 3 bags of 12, like the L4 cases at AgeComfort and Healthwick ($3.78 each; 48 would make XL cheaper than L)
    ("AgeComfort", "abri-form-premium-adult-briefs-xl4-exte"): ("Case", 36),
    # Little Northwood Little Quest: the site states no count yet; owner's assumption (2026-11-20) of 10 per pack,
    # the usual bag size. A count the store publishes later (description or option) replaces this automatically.
    ("Little Northwood", "little-quest-cloth-backed"): ("Bag", 10),
    ("Little Northwood", "little-quest-plastic-backed"): ("Bag", 10),
}

# Display names for merged products whose store names differ (old vs current maker name). Keyed by pid.
LINE_NAME = {
    "diaper|little northwood|backed cloth little quest": "Little Quest Cloth-Backed",
    "diaper|little northwood|backed little plastic quest": "Little Quest Plastic-Backed",
    "diaper|abena|abri comfort form": "Abri-Form Comfort",
    "pullup|abena|3 abri flex premium": "Abri-Flex Premium Underwear",   # AgeComfort 'ABENA ABRIFLEX PULL UPS' (all-caps title)
    "diaper|little for big|back beauty cloth little": "Little Beauty",   # owner 2026-11-01
    "diaper|attends|advanced bariatric dermadry technology": "Bariatric DermaDry",   # owner 2026-11-02
    "diaper|tena|max slip": "Slip Maxi",   # Rearz 'Slip Maxi (European)' merged with TENA ProSkin Slip Maxi (owner 2026-11-01)
}


# ---------- Abena size + level codes ----------
# Abena names its products by size letter + absorbency level: 'Slip Premium M4', 'Pants L3', 'Flexi-Fit M-L3'
# (owner 2026-10-31). Stores write 'Slip Premium Briefs - Level 4' with the size as an option, or the old
# names ('X Plus' = level 4). The pid stays the same; only the display name ('line') gets the code.
ABENA_CODE = re.compile(r"\b(XXS|XS|S|M|L|XL|XXL|S-M|M-L|L-XL)([0-4])\b", re.I)
ABENA_CODE_SIZE = {"S-M": "S/M", "M-L": "M/L", "L-XL": "L/XL"}
ABENA_LEVEL4_ONLY = {"diaper|abena|abri comfort form"}   # merged Abri-Form Comfort: every listing is level 4
# levels shown only in the product photo (owner-checked), keyed by 'Store|handle'
ABENA_LEVEL_MANUAL = {
    "AgeComfort|abena-abriflex-pull-ups-m-by-bag": "3",   # Abri-Flex, photo says level 3 (owner 2026-10-31)
}


def is_abena(r):
    return (r.get("brand") or "").lower() == "abena"


def abena_level(r):
    if r.get("t") in ABENA_LEVEL_MANUAL:
        return ABENA_LEVEL_MANUAL[r["t"]]
    for text in (r.get("line") or "", r.get("name") or ""):
        m = re.search(r"\blevel\s*(\d)\b", text, re.I)
        if m:
            return m.group(1)
    m = ABENA_CODE.search(r.get("name") or "")
    if m:
        return m.group(2)
    if r.get("pid") in ABENA_LEVEL4_ONLY:
        return "4"   # every store listing of this merged product is level 4 ('X Plus' = old name; owner 2026-10-31)
    return None


def abena_fix_size(r):
    """'Abri-Flex ... XS1' / 'Abri-Form Premium XL4' with no size option: take the size from the code (rebuilds
    the id). Also puts the level in the pid when the name has one, so Abri-Flex M1 and M2 are not compared."""
    if not is_abena(r):
        return r
    lvl = abena_level(r)
    cat, brand, toks = r["pid"].split("|", 2)
    if lvl and r["pid"] not in ABENA_LEVEL4_ONLY and not re.search(r"\d", toks):
        r["pid"] = f"{cat}|{brand}|{' '.join(sorted(set(toks.split()) | {lvl}))}"
    if r["size"] != "One size":
        return r
    m = ABENA_CODE.search(r.get("name") or "")
    if m:
        code = m.group(1).upper()
        r["size"] = ABENA_CODE_SIZE.get(code, code)
        parts = r["id"].split("|")
        parts[2] = r["size"]
        r["id"] = "|".join(parts)
    return r


def abena_names(rows):
    for r in rows:
        if not is_abena(r) or not r.get("line"):
            continue
        lvl = abena_level(r)
        base = r["line"]
        while base.lower().startswith("abena "):
            base = base[6:]
        base = re.sub(r"\s*-\s*level\s*\d\b", "", base, flags=re.I)
        base = ABENA_CODE.sub("", base)
        base = re.sub(r"\s{2,}", " ", base).strip(" -")
        code = r["size"].replace("/", "-") if r["size"] not in ("One size", "Regular", "Youth/Junior") else None
        if lvl and code:
            r["line"] = f"{base} {code}{lvl}"
        elif lvl:
            r["line"] = f"{base} - Level {lvl}"
        else:
            r["line"] = base
    return rows


# Hand-checked capacities (mL) for products whose pages state it only in an image. Used only when no
# store's text gives a figure. Keyed by pid.
CAP_MANUAL = {
    "diaper|rearz|mega safari": 11000,   # Rearz product image, confirmed by the owner 2026-10-28
    "diaper|rearz|bella daytime lil": 6000,   # Lil Bella Daytime, Rearz product image, owner 2026-10-28
    "diaper|little for big|pants potty": 5500,   # Little for Big Potty Pants (owner 2026-11-02)
}


def thumb(src):
    if not src:
        return None
    return src + ("&" if "?" in src else "?") + "width=160"


SIZE_OPT = re.compile(r"size|taille|grandeur", re.I)
PKG_OPT = re.compile(r"option|type|case|quantit|pack|format|qty|count|amount", re.I)
VAR_OPT = re.compile(r"colou?r|couleur|scent|parfum|print|design|pattern|style|tape|strip|edition|theme", re.I)


def option_roles(p):
    roles = []
    for o in p.get("options", []):
        n, vals = o.get("name", ""), o.get("values", [])
        if re.search(r"size\s*(and|&)\s*quantit", n, re.I):
            roles.append("sizepkg")
        elif VAR_OPT.search(n):
            roles.append("variant")
        elif SIZE_OPT.search(n):
            roles.append("size")
        elif PKG_OPT.search(n) and n.lower() != "title":
            roles.append("pkg")
        else:  # decide from the values
            if vals and sum(1 for v in vals if size_of(v) and len(v) <= 14) >= len(vals) * 0.6:
                roles.append("size")
            elif any(re.search(r"pack|bag|case|sample|each|package|\d", v, re.I) for v in vals):
                roles.append("pkg")
            elif vals == ["Default Title"]:
                roles.append("none")
            else:
                roles.append("variant")
    return roles


def norm_variant(v):
    v = v.strip()
    if re.fullmatch(r"(no|not|non|un)[- ]?scent(ed)?|no scent strips?|unscented", v, re.I):
        return "Unscented"
    if re.fullmatch(r"scent(ed)?|with scent( strips?)?", v, re.I):
        return "Scented"
    v = re.sub(r"(?i)tie[- ]?dye", "Tie-Dye", v)
    return v.title() if v.isupper() or v.islower() else v


_PAGE_CACHE = {}
_RAW_CACHE = {}


def _page_raw(base, handle, why):
    """Product page HTML (cached; '' when it cannot be read, after logging '<why> fail <url> <error>')."""
    # AgeComfort sends cloud servers from agecomfort.com to www.agecomfort.com; its product pages live there
    url = f"{base.replace('//agecomfort.com', '//www.agecomfort.com')}/products/{urllib.parse.quote(handle)}"
    if url not in _RAW_CACHE:
        try:
            _RAW_CACHE[url] = _get(url, timeout=30)
            time.sleep(0.3)
        except Exception as e:  # noqa
            print(why, "fail", url, e, file=sys.stderr)
            _RAW_CACHE[url] = ""
    return _RAW_CACHE[url]


# Stores whose product pages add multi-pack 'case' choices in the browser (not in /products.json).
# ABUniverse (2026-10-30): a diaper_add_case.js widget offers '4 Packs - 40 Diapers' and '8 Packs - 80 Diapers'
# for the 'Pack - 10 Diapers' variant, priced pack price x 4 / x 8 less the page's discount table
# ('Per group of 4 packs' = 25% off), exactly as the page shows it.
CASE_WIDGET_STORES = {"ABUniverse"}


def case_widget(base, handle):
    """-> (type option name, pack value, [multipliers], [(start, end, price multiplier)]) or None."""
    raw = _page_raw(base, handle, "case options")
    m = re.search(r'<script[^>]*diaper_add_case\.js[^>]*>', raw, re.S)
    if not m:
        return None
    tag = m.group(0)
    def attr(n):
        a = re.search(n + r'="([^"]*)"', tag)
        return urllib.parse.unquote(html.unescape(a.group(1))) if a else ""
    mults = sorted({int(x) for x in re.findall(r'data-quantity-multiplier="(\d+)"', raw)})
    if not mults:
        return None
    discounts = []
    try:
        for d in json.loads(attr("data-discounts-table") or "[]"):
            q = [int(x) for x in re.findall(r"\d+", d.get("quantity", ""))]
            pc = re.match(r"(\d+(?:[.,]\d+)?)%", d.get("amount", ""))
            if q and pc:
                discounts.append((q[0], q[1] if len(q) > 1 else 10 ** 9, 1 - float(pc.group(1).replace(",", ".")) / 100))
    except ValueError:
        pass
    return attr("data-type-option-name") or "Type", attr("data-pack-variant"), mults, discounts


def add_case_variants(base, p):
    """Add the page-only case choices to a product as extra variants ('Case of 40 (4 packs)')."""
    w = case_widget(base, p["handle"])
    if not w:
        return
    tname, pack, mults, discounts = w
    idx = next((i for i, o in enumerate(p.get("options", [])) if o.get("name") == tname), None)
    if idx is None or not pack:
        return
    extra = []
    for v in p["variants"]:
        if v.get(f"option{idx + 1}") != pack:
            continue
        # the case label goes on the option that holds 'Pack - 10 Diapers' (on some pages, e.g. PreSchool, the
        # store's widget is attached to another option such as 'Scent Strips', but it still multiplies the pack)
        pidx = next((i for i in range(3) if re.match(r"\s*pack\b.*?\d", v.get(f"option{i + 1}") or "", re.I)), idx)
        per = qty_from_variant(v.get(f"option{pidx + 1}") or "")
        unit_prices = []
        for n in mults:
            app = [d for s0, e0, d in discounts if s0 <= n <= e0]
            mult = min(app) if app else 1
            price = round(float(v["price"]) * n * mult, 2)
            # a bigger case at the same $/diaper as a smaller one adds nothing (owner 2026-10-30): skip it
            unit = round(price / n, 2)
            if unit in unit_prices:
                continue
            unit_prices.append(unit)
            nv = dict(v, price=f"{price:.2f}")
            nv[f"option{pidx + 1}"] = f"Case of {per * n} ({n} packs)" if per else f"Case ({n} packs)"
            extra.append((pidx, nv))
    p["variants"] = p["variants"] + [nv for _, nv in extra]
    for pidx, v in extra:
        val = v[f"option{pidx + 1}"]
        if pidx < len(p["options"]) and val not in p["options"][pidx]["values"]:
            p["options"][pidx]["values"].append(val)


# ---------- booster pad dimensions ----------
_NUM = r"(\d{1,2}(?:\.\d{1,2})?)"
_IN = r"(?:\"|”|''|in\b\.?|inch(?:es)?\b)"


def _fmt_in(v):
    return f"{round(v, 2):g}\""


def dims_of(t, labelled=False):
    """'4.25" x 13.5"', '4.25 x 15 inches', 'Dimensions: L 16.5", W 6"', 'L 42cm, W 15cm' -> '4.25" x 13.5"' (inches,
    as written; cm converted). labelled=True accepts only figures after 'Dimension(s)'/'Size'/'Measures', for pages
    whose other text (related products) may name other pads."""
    lab = r"(?:dimensions?|measures?|size)\s*:?\s*" if labelled else ""
    for pat, unit in ((lab + _NUM + r"\s*" + _IN + r"?\s*(?:x|×|by)\s*" + _NUM + r"\s*" + _IN, 1.0),
                      (lab + _NUM + r"\s*cm\s*(?:x|×|by)\s*" + _NUM + r"\s*cm\b", 1 / 2.54),
                      (r"(?:dimensions?\s*:?\s*)?\bL(?:ength)?\s*:?\s*" + _NUM + r"\s*" + _IN + r"\s*,?\s*W(?:idth)?\s*:?\s*" + _NUM + r"\s*" + _IN, 1.0),
                      (r"(?:dimensions?\s*:?\s*)?\bL(?:ength)?\s*:?\s*" + _NUM + r"\s*cm\s*,?\s*W(?:idth)?\s*:?\s*" + _NUM + r"\s*cm\b", 1 / 2.54)):
        m = re.search(pat, t, re.I)
        if m:
            a, b = float(m.group(1)) * unit, float(m.group(2)) * unit
            if 1 <= min(a, b) and max(a, b) <= 40:
                return f"{_fmt_in(a)} x {_fmt_in(b)}"
    return None


def dims_by_size(t):
    """'S: Fits size 4.25" x 13.5" ... M: Fits size 5.25" x 16"' -> {'S': '4.25" x 13.5"', 'M': '5.25" x 16"'}"""
    out = {}
    for m in re.finditer(r"(?<![\w/])(XXS|XS|S|M|L|XL|XXL|2XL|2X|3XL|S/M|M/L|L/XL)(?:\s*\([^)]{0,20}\))?\s*:\s*", t):
        d = dims_of(t[m.end():m.end() + 30])
        if d:
            lab = m.group(1).upper()
            out.setdefault({"2X": "XXL", "2XL": "XXL"}.get(lab, lab), d)
    return out if len(out) >= 2 else {}


def page_text(base, handle):
    url = f"{base}/products/{urllib.parse.quote(handle)}"
    if url not in _PAGE_CACHE:
        raw = _page_raw(base, handle, "page capacity")
        _PAGE_CACHE[url] = text(re.sub(r"<script.*?</script>|<style.*?</style>", " ", raw, flags=re.S)) if raw else ""
    return _PAGE_CACHE[url]


def page_description(base, handle):
    """The product's own description on its page (not menus or related products), for facts the feed leaves out.
    AgeComfort: 'Details ... Read Less'; other Shopify themes: the product description block."""
    raw = _page_raw(base, handle, "page description")
    if not raw:
        return ""
    t = text(re.sub(r"<script.*?</script>|<style.*?</style>", " ", raw, flags=re.S))
    m = re.search(r"\bDetails\b((?:(?!\bDetails\b).){20,4000}?)\b(?:Read Less|Show less)\b", t, re.S | re.I)
    if m:
        return m.group(1)
    m = re.search(r'class="[^"]*(?:product__description|product-description|product-single__description)[^"]*"[^>]*>(.{20,6000}?)</div>', raw, re.S)
    return text(m.group(1)) if m else ""


# ---------- waist / hip fit range per size (owner 2026-11-04), always in inches ----------
_WNUM = r"(\d{2,3}(?:\.\d{1,2})?)"
_WIN = r"(?:\"|”|″|''|’’|in\b\.?|inch(?:es)?\b)"
_WRANGE = re.compile(_WNUM + r"\s*(" + _WIN + r"|cm\b)?\s*(?:-|–|—|~|to)\s*" + _WNUM + r"\s*\+?\s*(" + _WIN + r"|cm\b)", re.I)
_WLABEL = re.compile(r"(?<![\w/])(XXS|XS|S/M|M/L|L/XL|XL/2XL|XL/XXL|L/2XL|XXL|2XL|2X|3XL|3X|XXXL|4XL|XL|X-?Small|Extra[\s-]*Small|"
                     r"Small|Medium|Regular|X-?Large|Extra[\s-]*Large|XX-?Large|Large|S|M|L)(?![\w/])", re.I)
_WTABLE = re.compile(r"\bSize\s+((?:(?:XXS|XS|S|M|L|XL|XXL|2XL|3XL|4XL)\s+){2,})(?:Waist|Hips?|Fits?)[^0-9]{0,25}"
                     r"((?:\d{2,3}\s*(?:-|–|to)\s*\d{2,3}\s*(?:cm|\"|in)?\s*){2,})", re.I)


def _w(lo, hi, cm):
    lo, hi = float(lo), float(hi)
    if cm:
        lo, hi = lo / 2.54, hi / 2.54
    return (round(lo), round(hi)) if 12 <= lo < hi <= 110 and hi - lo >= 3 else None


def waist_ranges(text):
    """-> [(start, end, (lo, hi))] waist/hip ranges in inches; weights, volumes and dimensions are skipped"""
    out = []
    for m in _WRANGE.finditer(text or ""):
        a, u1, b, u2 = m.groups()
        if re.match(r"\s*(?:lb|kg|ml|oz|x\b)", text[m.end():m.end() + 6], re.I):
            continue
        w = _w(a, b, re.match(r"cm", u2 or u1 or "", re.I))
        if w:
            out.append((m.start(), m.end(), w))
    return out


def waist_by_size(text):
    """{size: (lo, hi)} in inches. Lists ('S: Fits 24"-34" ... M: ...', 'Medium 70-100 cm (27.6-39.4 in)'): the first
    range after a size label. Tables ('Size M L XL Waist 70 - 100 100 - 130 130 - 150', units from '(in cm)')."""
    text = text or ""
    res = {}
    for m in _WTABLE.finditer(text):
        labs = m.group(1).split()
        cm = bool(re.search(r"\bcm\b", text[max(0, m.start() - 40):m.end()], re.I))
        rs = re.findall(r"(\d{2,3})\s*(?:-|–|to)\s*(\d{2,3})", m.group(2))
        if len(rs) == len(labs):
            for lab, (a, b) in zip(labs, rs):
                sz, w = size_of(lab), _w(a, b, cm)
                if sz and w:
                    res.setdefault(sz, w)
    prev = 0
    for s0, e0, w in waist_ranges(text):
        back = text[max(prev, s0 - 45):s0]
        prev = e0
        labs = list(_WLABEL.finditer(back))
        if labs:
            sz = size_of(re.sub(r"extra[\s-]*large", "XL", labs[-1].group(1), flags=re.I))
            if sz:
                res.setdefault(sz, w)
    return res


def waist_for(by, size):
    """the range for a size, joining the parts of 'S/M' or 'L/XL' when only the parts are listed"""
    if size in by:
        return by[size]
    parts = [by.get(x) for x in _SPLIT.get(size, ())]
    if parts and all(parts):
        return (min(p[0] for p in parts), max(p[1] for p in parts))
    return None


def page_sizing(base, handle):
    """the sizing part of a product page (ABUniverse: 'Sizing Choose your size ... M 31 - 36 in, L 37 - 42 in')"""
    t = page_text(base, handle)
    m = re.search(r"\b(?:sizing|size guide|size chart|choose your size)\b", t, re.I)
    return t[m.start():m.start() + 700] if m else ""


def page_capacity(base, handle, lo, hi):
    """Some stores (e.g. ABUniverse) keep capacity in a spec table on the product page rather than in the
    description: 'Absorbency *Capacity varies by size 6050ml'. Read the page and accept only an mL figure
    that sits right after 'capacity' or 'absorb…', so related-product blurbs elsewhere on the page are ignored."""
    url = f"{base}/products/{urllib.parse.quote(handle)}"
    if url not in _PAGE_CACHE:
        raw = _page_raw(base, handle, "page capacity")
        _PAGE_CACHE[url] = text(re.sub(r"<script.*?</script>|<style.*?</style>", " ", raw, flags=re.S)) if raw else ""
    vals = []
    for raw in re.findall(r"(?:capacity|absorb\w*)[^.!?]{0,40}?(\d{1,2}[,\. ]\d{3}|\d{3,5})\s*ml\b", _PAGE_CACHE[url], re.I):
        v = int(re.sub(r"[,\. ]", "", raw))
        if lo <= v <= hi:
            vals.append(v)
    return max(vals) if vals else None


def parse_store(store, base, products):
    rows = {}
    for p in products:
        cat = category(store, p)
        if not cat:
            continue
        if store in CASE_WIDGET_STORES:
            p = dict(p, options=[dict(o, values=list(o.get("values", []))) for o in p.get("options", [])])
            add_case_variants(base, p)
        desc = text(p.get("body_html"))
        # waist/hip fit per size: description, then the product page's sizing section (not for boosters)
        w_by, w_one = {}, None
        if cat != "booster":
            w_by = waist_by_size(desc)
            wr = {w for _, _, w in waist_ranges(desc)}
            if not w_by and not wr and VIA.get(store) is None:
                ps = page_sizing(base, p["handle"])
                w_by = waist_by_size(ps)
                wr = {w for _, _, w in waist_ranges(ps)}
            w_one = next(iter(wr)) if len(wr) == 1 else None
            if len({size_of(str(v.get(f"option{i}") or "")) for v in p["variants"] for i in (1, 2, 3)} - {None}) > 1:
                w_one = None   # one range for a product sold in several sizes: which size it is for is unknown
        lo_hi = (100, 5000) if cat == "booster" else (CAP_MIN, 20000)
        cap = capacity_ml(desc, *lo_hi)
        if cap is None and VIA.get(store) is None:
            cap = page_capacity(base, p["handle"], *lo_hi)
        size_caps = caps_by_size(desc, *lo_hi)
        dims, size_dims = (dims_of(desc), dims_by_size(desc)) if cat == "booster" else (None, {})
        if cat == "booster" and not dims and not size_dims and VIA.get(store) is None:
            # missing from the feed: read the product page (owner 2026-11-01: the page is the default next source)
            pt = page_text(base, p["handle"])
            size_dims = dims_by_size(pt)
            dims = None if size_dims else dims_of(pt, labelled=True)
        qt = qty_table(desc)
        img = thumb(p["images"][0]["src"]) if p.get("images") else None
        prod_size = size_of(p["title"])  # e.g. 'TENA ProSkin Plus Small Brief'
        if not prod_size:   # 'These briefs are size small: 52-86 cm' (AgeComfort TENA Slip Maxi)
            md = re.search(r"\b(?:these|this)\s+\w+\s+(?:are|is)\s+(?:a\s+)?size\s+([\w/-]+(?:\s+large)?)", desc, re.I)
            prod_size = size_of(md.group(1)) if md else None
        brand = brand_of(store, p)
        line, title_var = split_title(store, p, brand)
        roles = option_roles(p)
        for v in p["variants"]:
            price = float(v["price"] or 0)
            if price <= 0:
                continue
            opts = [v.get(f"option{i}") for i in (1, 2, 3)]
            size_s, pkg_s, var_s = [], [], []
            for role, val in zip(roles, opts):
                if not val or val == "Default Title":
                    continue
                if role in ("size", "variant") and re.search(r"\b(bag|case|pack|box|sample|each)\b|\d+\s*-?\s*(pack|bags?|sacs?)", val, re.I):
                    role = "sizepkg" if size_of(val) and role == "size" else "pkg"
                if role == "size":
                    size_s.append(val)
                elif role == "pkg":
                    pkg_s.append(val)
                elif role == "sizepkg":
                    size_s.append(val); pkg_s.append(val)
                elif role == "variant":
                    var_s.append(norm_variant(val))
            vt = " / ".join(x for x in opts if x and x != "Default Title")
            if title_var:
                var_s.insert(0, title_var)
            variant = " · ".join(dict.fromkeys(var_s)) or None
            size = size_of(" ".join(size_s)) or size_of(" ".join(pkg_s)) or prod_size or "One size"
            pkg = pkg_of(" ".join(pkg_s) or vt, p["title"])
            qty = qty_from_variant(" ".join(pkg_s) or vt)
            # AgeComfort lists sizes by item number: 'AC1207 AC1207C Small, 25"-35" 16/bag 64/case (4 bags)'
            sk = (v.get("sku") or "").strip()
            ms = re.search(r"\b" + re.escape(sk) + r"\b(?:\s+\w+C\b)?\s*([^/]{0,40}?)\s(\d+)\s*/\s*bag\s+(\d+)\s*/\s*case", desc, re.I) if len(sk) >= 4 else None
            if ms:
                if size == "One size" and size_of(ms.group(1)):
                    size = size_of(ms.group(1))
                if qty is None:
                    qty = int(ms.group(3)) if (sk.upper().endswith("C") or pkg == "Case") else int(ms.group(2))
                    if sk.upper().endswith("C"):
                        pkg = "Case"
            # 'Value Pack' = a case: its own total per size ('Value Pack: (80 total)', Healthwick Depend)
            value_pack = bool(re.search(r"value\s*pack", " ".join(pkg_s) or vt, re.I))
            if value_pack:
                pkg, qty = "Case", (qt.get("value|" + size) or (None,))[0]
            nb = re.search(r"(\d+)\s*(?:bags?|sacs?)\b", vt, re.I)
            if nb and not re.search(r"\(\d+\)", vt):
                per0 = (qt.get(size) or qt.get("*") or (None,))[0]
                qty = per0 * int(nb.group(1)) if per0 else None
            if qty is None and not value_pack:
                # a table row for 'S' answers an 'S/M' option when it is the only match ('S (Size 1): 20 briefs/bag')
                part = [qt[k] for k in (size.split("/") if "/" in size else []) if k in qt]
                per, tot = qt.get(size) or (part[0] if len(part) == 1 else None) or qt.get("*") or (None, None)
                if pkg == "Sample":
                    qty = (qt.get("sample") or (None,))[0] or qty_from_variant(p["title"]) or None
                elif pkg == "Case":
                    qty = tot
                else:
                    qty = per
                if qty is None and pkg != "Sample":
                    qty = qty_from_variant(p["title"])
                if qty is None and VIA.get(store) is None:
                    # missing from the feed: the product page's own description (owner 2026-11-01)
                    pq = qty_table(page_description(base, p["handle"]))
                    pper, ptot = pq.get(size) or pq.get("*") or (None, None)
                    qty = (pq.get("sample") or (None,))[0] if pkg == "Sample" else (ptot if pkg == "Case" else pper)
                if qty is None and pkg == "Sample" and re.match(r"\s*sample\b", p["title"], re.I) \
                        and not re.search(r"pack|bag|kit", p["title"], re.I):
                    qty = 1  # single-unit samples (e.g. AgeComfort "SAMPLE ..." listings)
            if qty is None and (store, p["handle"]) in QTY_MANUAL:
                pkg, qty = QTY_MANUAL[(store, p["handle"])]
            key = f"{store}|{p['handle']}|{size}|{pkg}|{qty}|{variant or '-'}"
            avail = bool(v.get("available"))
            row = rows.get(key)
            if row and not ((avail and not row["avail"]) or (avail == row["avail"] and price < row["price"])):
                continue
            rows[key] = {
                "id": key, "store": store, "name": p["title"].strip(), "brand": brand, "line": line,
                "pid": product_key(brand, line, cat), "variant": variant,
                "cat": cat, "dims": size_dims.get(size) or (dims if (cat == "booster" and size == "One size") else None),
                "style": style_of(p), "size": size, "pkg": pkg, "qty": qty, "price": price,
                "cap": size_caps.get(size, cap), "cap_size": size in size_caps,
                "waist": list(waist_for(w_by, size) or w_one or ()) or None,
                "avail": avail, "img": img, "t": f"{store}|{p['handle']}",
                "url": p.get("_url") or f"{base}/products/{p['handle']}?variant={v['id']}",
            }
    return list(rows.values())


def best_cap(rs):
    from collections import Counter
    caps = Counter(r["cap"] for r in rs if r["cap"])
    sized = {r["cap"] for r in rs if r["cap"] and r.get("cap_size")}
    ranked = sorted(caps.items(), key=lambda kv: (kv[0] not in sized, -kv[1], -kv[0]))
    return ranked[0][0] if ranked else None


def harmonise(rows):
    """Make product facts consistent across stores and drop same-store duplicate listings."""
    from collections import Counter, defaultdict
    by = defaultdict(list)
    for r in rows:
        by[r["pid"]].append(r)
    for pid, rs in by.items():
        # display name: prefer names from mixed-case store titles, then most common, then longest
        names = Counter(r["line"] for r in rs if not r["name"].isupper()) or Counter(r["line"] for r in rs)
        line = sorted(names.items(), key=lambda kv: (-kv[1], -len(kv[0])))[0][0]
        line = LINE_NAME.get(pid, line)
        # capacity per size: a figure a store gives for that size wins over a whole-product figure,
        # then the most common, then the highest; sizes no store states fall back to the product figure
        cap = best_cap(rs)
        size_cap = {sz: best_cap([r for r in rs if r["size"] == sz]) for sz in {r["size"] for r in rs}}
        manual = CAP_MANUAL.get(pid) if not cap else None  # only when no store states it in text
        if not cap and not manual:   # then the brand's own website
            manual = brand_site_caps(rs[0]["brand"]).get(pid)
        dims = Counter(r["dims"] for r in rs if r["dims"])
        waist = {}
        for sz in {r["size"] for r in rs}:   # most common range a store gives for this product + size
            cnt = Counter(tuple(r["waist"]) for r in rs if r["size"] == sz and r.get("waist"))
            if cnt:
                waist[sz] = list(cnt.most_common(1)[0][0])
        for r in rs:
            if not r.get("waist") and waist.get(r["size"]):
                r["waist"] = waist[r["size"]]
            c = size_cap.get(r["size"]) or (max(r2["cap"] for r2 in rs if r2["cap"]) if cap else None)
            r["line"] = line
            r["cap_src"] = "store" if r["cap"] == c and r["cap"] else ("other store" if c else ("manual" if manual else None))
            r["cap"] = c or manual
            r.pop("cap_size", None)
            if r["size"] == "One size" and r["cat"] == "booster" and not r["dims"] and len(dims) == 1:
                r["dims"] = next(iter(dims))
    # same store, same product facts, same price -> keep one listing
    seen, out = {}, []
    for r in rows:
        k = (r["store"], r["pid"], r["size"], r["pkg"], r["qty"], r["variant"], r["dims"], r["price"])
        if k in seen:
            if r["avail"] and not seen[k]["avail"]:
                out[out.index(seen[k])] = r
                seen[k] = r
            continue
        seen[k] = r
        out.append(r)
    abena_names(out)
    for r in out:
        r["ppd"] = round(r["price"] / r["qty"], 3) if r["qty"] else None
        r["ppl"] = round(r["ppd"] / (r["cap"] / 1000), 3) if (r["ppd"] and r["cap"]) else None
        r["ck"] = f"{r['pid']}|{r['size']}|{r['dims'] or ''}"   # compare key: same product + size across stores
    return out


def main():
    out = sys.argv[1]
    prev = sys.argv[2] if len(sys.argv) > 2 else None
    os.makedirs(out, exist_ok=True)
    today = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=-4))).strftime("%Y-%m-%d")
    all_rows, status = [], {}
    fetched = {}
    global REF_ROWS
    if prev and os.path.isdir(prev):
        for f in sorted(os.listdir(prev)):
            if f.startswith("catalog-") and f.endswith(".json"):
                REF_ROWS += json.load(open(os.path.join(prev, f))).get("rows", [])
    for store, base in STORES:
        try:
            fetched[store] = fetch_store(base, VIA.get(store), store)
        except Exception as e:  # noqa
            status[store] = {"ok": False, "error": str(e)[:200]}
    learn_casing(fetched)
    for store, base in STORES:
        if store not in fetched:
            continue
        try:
            rows = parse_store(store, base, fetched[store])
            rows = dnc_apply_refs(rows, fetched[store]) if VIA.get(store) == "daynitecare" else rows
            if VIA.get(store) == "manual":   # hand-entered: show when the price was checked
                chk = {f"{store}|{p['handle']}": p["_checked"] for p in fetched[store]}
                for r in rows:
                    r["checked"] = chk.get(r["t"])
            all_rows += rows
            status[store] = {"ok": True, "products": len(fetched[store]), "rows": len(rows)}
        except Exception as e:  # noqa
            status[store] = {"ok": False, "error": f"parse error: {e}"[:200]}
        print(store, status[store], file=sys.stderr)

    # carry forward rows for stores that failed today, so the table never empties
    prev_rows = {}
    if prev and os.path.isdir(prev):
        for f in sorted(os.listdir(prev)):
            if f.startswith("catalog-") or f.startswith("catalog/"):
                pass
        for root, _, files in os.walk(prev):
            for f in files:
                if f.endswith(".json") and "catalog" in os.path.join(root, f):
                    d = json.load(open(os.path.join(root, f)))
                    for r in d.get("rows", []):
                        prev_rows[r["id"]] = r
    all_rows = [abena_fix_size(r) for r in all_rows]
    all_rows = harmonise([r for r in all_rows if not r.get("stale")]) + [r for r in all_rows if r.get("stale")]
    for store, st in status.items():
        if not st["ok"]:
            carried = [dict(r, stale=True) for r in prev_rows.values() if r["store"] == store]
            all_rows += carried
            st["carried"] = len(carried)

    # ----- history: {id: [[date, price, avail], ...]} only on change -----
    hist = {}
    if prev and os.path.isdir(prev):
        for root, _, files in os.walk(prev):
            for f in files:
                if f.endswith(".json") and "history" in root + f:
                    hist.update(json.load(open(os.path.join(root, f))).get("h", {}))
    live_ids = {r["id"] for r in all_rows}
    cutoff = (datetime.date.fromisoformat(today) - datetime.timedelta(days=60)).isoformat()
    # a parsing fix gives a row a new id (Store|handle|size|pkg|qty|variant): carry its history over when exactly one
    # old row of the same listing matches, first on size + variant (count or package fixed), then on package + variant
    # (size fixed, e.g. '2X' read as XXL instead of One size)
    for tier in (lambda x: (x[0], x[1], x[2], x[5]), lambda x: (x[0], x[1], x[3], x[5])):
        spare, need = {}, {}
        for k in hist:
            if k not in live_ids and k.count("|") >= 5:
                spare.setdefault(tier(k.split("|", 5)), []).append(k)
        for r in all_rows:
            if r["id"] not in hist and r["id"].count("|") >= 5:
                need.setdefault(tier(r["id"].split("|", 5)), []).append(r["id"])
        for key, new in need.items():
            if len(new) == 1 and len(spare.get(key, [])) == 1:
                hist[new[0]] = hist.pop(spare[key][0])
    hist = {k: v for k, v in hist.items() if k in live_ids or (v and v[-1][0] >= cutoff)}
    for r in all_rows:
        if r.get("stale"):
            continue
        h = hist.setdefault(r["id"], [])
        point = [today, r["price"], 1 if r["avail"] else 0]
        if not h or h[-1][1:] != point[1:]:
            if h and h[-1][0] == today:
                h[-1] = point
            else:
                h.append(point)
        r["first"] = h[0][0]
        prices = [x[1] for x in h]
        r["prev"] = h[-2][1] if len(h) > 1 else None

    # ----- thumbnails: 72px WebP data URIs, carried forward when unchanged -----
    thumbs = {}
    if prev and os.path.isdir(prev):
        for root, _, files in os.walk(prev):
            for f in files:
                if f.endswith(".json") and "thumbs" in root + f:
                    thumbs.update(json.load(open(os.path.join(root, f))).get("t", {}))
    want = {}
    for r in all_rows:
        if r.get("img"):
            want.setdefault(r["t"], r["img"])
    try:
        from PIL import Image
    except ImportError as e:
        Image = None
        print("thumb fail: Pillow is not installed, no new thumbnails made:", e, file=sys.stderr)
    keep = {}
    for k, src in want.items():
        old = thumbs.get(k)
        if old and old.get("src") == src:
            keep[k] = old
            continue
        if Image is None:
            continue
        try:
            base = dict(STORES)[k.split("|")[0]]
            local = re.sub(r"^https://cdn\.shopify\.com/s/files/[\d/]+/", base + "/cdn/shop/", src).replace("width=160", "width=200")
            blob = None
            for u in ((local, src) if VIA.get(k.split("|")[0]) is None else (src,)):
                try:
                    blob = urllib.request.urlopen(urllib.request.Request(u, headers=UA), timeout=30).read()
                    break
                except Exception:  # noqa
                    continue
            if blob is None:
                raise RuntimeError("image not reachable")
            im = Image.open(io.BytesIO(blob)).convert("RGBA")
            bg = Image.new("RGB", im.size, (255, 255, 255))
            bg.paste(im, mask=im.split()[3])
            bg.thumbnail((88, 88))
            buf = io.BytesIO()
            bg.save(buf, "WEBP", quality=55)
            keep[k] = {"src": src, "d": "data:image/webp;base64," + base64.b64encode(buf.getvalue()).decode()}
        except Exception as e:  # noqa
            print("thumb fail", k, e, file=sys.stderr)
    for r in all_rows:
        r.pop("img", None)

    # ----- write chunked docs -----
    def chunks(items, maxbytes=140_000):
        cur, size = [], 0
        for it in items:
            b = len(json.dumps(it))
            if cur and size + b > maxbytes:
                yield cur
                cur, size = [], 0
            cur.append(it)
            size += b
        if cur:
            yield cur

    for f in os.listdir(out):
        if f.endswith(".json"):
            os.remove(os.path.join(out, f))
    all_rows.sort(key=lambda r: (r["store"], r["name"], SIZE_ORDER.index(r["size"]) if r["size"] in SIZE_ORDER else 99, r["pkg"]))
    n_cat = 0
    for i, c in enumerate(chunks(all_rows)):
        json.dump({"rows": c, "date": today}, open(f"{out}/catalog-{i}.json", "w"), separators=(",", ":"))
        n_cat += 1
    hitems = list(hist.items())
    n_hist = 0
    for i, c in enumerate(chunks(hitems)):
        json.dump({"h": dict(c)}, open(f"{out}/history-{i}.json", "w"), separators=(",", ":"))
        n_hist += 1
    n_th = 0
    for i, c in enumerate(chunks(list(keep.items()))):
        json.dump({"t": dict(c)}, open(f"{out}/thumbs-{i}.json", "w"), separators=(",", ":"))
        n_th += 1
    meta = {"lastRun": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
            "date": today, "stores": status, "rows": len(all_rows),
            "catalogDocs": n_cat, "historyDocs": n_hist, "thumbDocs": n_th}
    json.dump(meta, open(f"{out}/meta.json", "w"), indent=1)
    with open(f"{out}/rows.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(all_rows[0].keys()) if all_rows else ["id"], extrasaction="ignore")
        w.writeheader()
        w.writerows(all_rows)
    print(json.dumps(meta))


if __name__ == "__main__":
    main()
