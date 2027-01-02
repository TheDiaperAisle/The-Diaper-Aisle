"""python3 -m unittest discover pipeline/tests"""
import json, os, subprocess, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import changes


def row(name, price, qty=10, pkg="Bag", store="ABUniverse", **kw):   # ABUniverse: shipping is always free
    return dict({"id": f"{store}|{name}|M|{pkg}|{qty}|", "t": f"{store}|{name}", "store": store, "brand": "Brand", "line": name,
                 "size": "M", "pkg": pkg, "qty": qty, "cat": "diaper", "avail": True, "price": price}, **kw)


def sample(name, price, **kw):
    return row(name, price, **dict({"qty": 2, "pkg": "Sample"}, **kw))


# 40 bags at $2.00 each and one extreme listing at $20: the normal range ends at $2.00
MARKET = [row(f"Market{i}", 20) for i in range(40)] + [row("Extreme", 200)]


def report(prev, out):
    with tempfile.TemporaryDirectory() as tmp:
        for d, rows in (("prev", prev), ("out", out)):
            os.mkdir(os.path.join(tmp, d))
            json.dump({"rows": MARKET + rows}, open(os.path.join(tmp, d, "catalog-0.json"), "w"))
            json.dump({"stores": {}}, open(os.path.join(tmp, d, "meta.json"), "w"))
        return json.loads(subprocess.run([sys.executable, changes.__file__, os.path.join(tmp, "prev"), os.path.join(tmp, "out")],
                                         stdout=subprocess.PIPE, check=True).stdout)


class Samples(unittest.TestCase):
    def test_range_ignores_extreme_listings(self):
        self.assertAlmostEqual(changes.price_limits(MARKET)["diaper"], 2.0)

    def test_sample_in_range_is_reported_in_every_list(self):
        d = report([sample("Drop", 6), sample("Back", 3, avail=False), sample("Out", 3), sample("Gone", 3)],
                   [sample("Drop", 4), sample("Back", 3), sample("Out", 3, avail=False), sample("New", 3)])
        for key in ("price_changes", "back_in_stock", "out_of_stock", "new_listings", "removed_listings"):
            self.assertEqual(len(d[key]), 1, key)

    def test_dearer_samples_make_a_quiet_day(self):
        d = report([sample("Drop", 20), sample("Back", 12, avail=False), sample("Out", 12), sample("Gone", 12)],
                   [sample("Drop", 12), sample("Back", 12), sample("Out", 12, avail=False), sample("New", 12)])
        self.assertEqual(d["report"], "Dip Aisle: no price drops or stock changes today.")

    def test_unknown_delivered_price_and_tiny_bags(self):
        # Rearz quotes shipping under $100, so $1.50 each is before shipping; a "Bag" of 2 is a sample too
        d = report([], [sample("Quoted", 3, store="Rearz"), row("TinyBag", 12, qty=2), row("RealBag", 120)])
        self.assertEqual([x["item"] for x in d["new_listings"]], ["Brand RealBag (M Bag of 10) @ ABUniverse"])

    def test_left_out_sample_is_not_the_comparison(self):
        d = report([], [row("Bag", 30, ck="x"), sample("Same", 5, ck="x")])
        self.assertNotIn("best", d["new_listings"][0])
        self.assertNotIn("only listing", d["report"])


if __name__ == "__main__":
    unittest.main()
