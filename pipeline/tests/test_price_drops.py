"""python3 -m unittest discover pipeline/tests"""
import json, os, subprocess, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import email_html as mail

DAY = "2026-12-27"


def report(moves):
    """moves: {name: (yesterday's price, today's price)} -> (changes.json as a dict, plan.json, {edition: html + text})"""
    with tempfile.TemporaryDirectory() as tmp:
        for i, d in enumerate(("prev", "out")):
            os.mkdir(os.path.join(tmp, d))
            rows = [{"id": f"MyDips|{n}|M|Bag|10|", "t": f"MyDips|{n}", "store": "MyDips", "brand": "Brand", "line": n, "size": "M",
                     "pkg": "Bag", "qty": 10, "cat": "diaper", "avail": True, "price": p[i]} for n, p in moves.items()]
            json.dump({"rows": rows}, open(os.path.join(tmp, d, "catalog-0.json"), "w"))
            json.dump({"stores": {}}, open(os.path.join(tmp, d, "meta.json"), "w"))
        path = os.path.join(tmp, "changes.json")
        with open(path, "w") as f:
            subprocess.run([sys.executable, mail.__file__.replace("email_html", "changes"), os.path.join(tmp, "prev"), os.path.join(tmp, "out")],
                           stdout=f, check=True)
        plan = mail.build(path, DAY, os.path.join(tmp, "email"))
        sent = {k: open(v["html"]).read() + open(v["text"]).read() for k, v in plan.items() if v["send"]}
        return json.load(open(path)), plan, sent


class PriceDrops(unittest.TestCase):
    def test_only_drops_are_reported(self):
        d, plan, sent = report({"Cheaper": (50, 40), "Dearer": (40, 50), "Slightly": (50, 49)})
        self.assertEqual(d["banner"], "Dip Aisle: 2 price drops (all MyDips).")
        self.assertNotIn("Dearer", d["report"])
        self.assertEqual(plan["owner"]["subject"], "Diaper Aisle · Dec 27: 1 ↓")
        self.assertEqual(set(sent), {"owner", "public"})
        for text in sent.values():
            self.assertIn("Cheaper", text)
            self.assertIn("Dip Aisle: 1 price drop.", text)
            self.assertIn("PRICE DROPS · DIAPERS (1)", text)
            self.assertNotIn("Dearer", text)
            self.assertNotIn("Slightly", text)   # under EMAIL_MIN_PCT

    def test_only_increases_is_a_quiet_day(self):
        d, _, sent = report({"Dearer": (40, 50)})
        self.assertEqual((d["price_changes"], d["banner"], sent), ([], "Dip Aisle: no price drops or stock changes today.", {}))


if __name__ == "__main__":
    unittest.main()
