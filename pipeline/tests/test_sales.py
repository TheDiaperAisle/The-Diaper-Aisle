"""python3 -m unittest discover pipeline/tests"""
import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import email_html as mail
import sales

T = "2026-12-26"


def prices(now, n=10, cut=None):
    """n AgeComfort listings that were $100 since October; the first `cut` (default all) cost `now` today"""
    return {"AgeComfort": [(f"p{i}", now if cut is None or i < cut else 100, [["2026-10-01", 100, 1]]) for i in range(n)]}


def msg(**o):
    offer = {"pct": 15, "scope": "all", "how": "code", "code": "BX15", "from": T, "until": "2026-12-27", "except": [], "terms": ""}
    return {"id": "m1", "from": "orderdesk@agecomfort.com", "received": T, "subject": "Sale", "store": "AgeComfort", "offers": [{**offer, **o}]}


def run(m, now=100, cut=None, have=None, seen=None):
    have, seen = have if have is not None else [], seen if seen is not None else {}
    return sales.update(have, seen, [m] if m else [], prices(now, cut=cut), T), have, seen


class Sales(unittest.TestCase):
    def test_code_sale_is_published_and_applied(self):
        rep, have, seen = run(msg())
        self.assertEqual((rep["new"], rep["check"], seen), (have, [], {"m1": T}))
        self.assertNotIn("apply", have[0])

    def test_discount_already_in_prices_is_not_applied(self):
        for how in ("code", "unstated"):
            rep, have, _ = run(msg(how=how), now=85)
            self.assertEqual((have[0]["apply"], have[0]["note"]), (False, sales.IN_PRICES))

    def test_unclear_goes_to_owner_only(self):
        for o in ({"how": "unstated", "code": ""}, {"terms": "buy 4 bags"}, {"scope": "some"}, {"until": None}, {"pct": None}, {"pct": 95},
                  {"code": "<b>x</b>"}, {"code": ""}, {"until": "2027-06-01"}, {"except": ["nope"]}):
            rep, have, _ = run(msg(**o))
            self.assertEqual((have, len(rep["check"])), ([], 1), o)
        self.assertEqual(run(msg(), now=85, cut=4)[1], [])   # only part of the store dropped
        self.assertEqual(run({**msg(), "from": "sale@agecomfort.com.evil.test"})[1], [])

    def test_ignored(self):
        for o in ({"personal": True}, {"scope": "other"}, {"until": "2026-12-25"}):
            rep, have, _ = run(msg(**o))
            self.assertEqual((have, rep["check"]), ([], []))

    def test_reminder_extension_and_seen(self):
        old = {"store": "AgeComfort", "pct": 15, "code": "BX15", "from": T, "until": "2026-12-27"}
        rep, have, _ = run(msg(until="2026-12-30"), have=[old])
        self.assertEqual((len(have), have[0]["until"], rep["new"]), (1, "2026-12-30", []))
        self.assertEqual(run(msg(), seen={"m1": "2026-12-25"})[1], [])

    def test_second_check_of_the_day_announces_only_what_is_new(self):
        _, have, seen = run(msg())
        rep, have, _ = run({**msg(pct=20, code="BX20"), "id": "m2"}, have=have, seen=seen)
        self.assertEqual(([s["pct"] for s in rep["new"]], len(rep["active"])), ([20], 2))

    def test_sales_only_report(self):
        import json, subprocess, tempfile
        rep, _, _ = run(msg())
        with tempfile.NamedTemporaryFile("w", suffix=".json") as f:
            json.dump(rep, f)
            f.flush()
            d = json.loads(subprocess.run([sys.executable, mail.__file__.replace("email_html", "changes"), "--sales", f.name],
                                          capture_output=True, check=True, text=True).stdout)
        self.assertEqual((d["issues"], d["price_changes"], d["banner"]), ([], [], "Dip Aisle: 1 new store sale (AgeComfort 15%)."))
        self.assertIn("Store sales</div>", mail.render(d, T))

    def test_running_sale_stops_applying_once_prices_drop(self):
        old = {"store": "AgeComfort", "pct": 15, "code": "BX15", "from": "2026-12-25", "until": "2026-12-27"}
        self.assertIs(run(None, now=85, have=[old])[1][0]["apply"], False)

    def test_public_email_hides_sales_to_check(self):
        import changes
        s = {"store": "AgeComfort", "pct": 15, "code": "BX15", "from": T, "until": "2026-12-27"}
        c = {"store": "MyDips", "pct": 10, "why": "no end date"}
        d = {"new_sales": [s], "active_sales": [s], "sales_to_check": [c], "issues": ["boom"],
             "banner": "Dip Aisle: 1 new store sale (AgeComfort 15%); 1 sale to check; 1 problem to check.",
             "report": "\n".join(["x", "", "PROBLEMS (1)", "- boom", "", "SALES TO CHECK (1)", changes.check_line(c), "", "STORE SALES (1)", changes.sale_line(s)])}
        p = mail.public_view(d)
        for text in (p["report"], mail.render(p, T)):
            self.assertIn("BX15", text)
            self.assertNotIn("MyDips: ", text)
            self.assertNotIn("no end date", text.lower())
        self.assertEqual(p["banner"], "Dip Aisle: 1 new store sale (AgeComfort 15%).")
        self.assertIn("No end date", mail.render(d, T))


if __name__ == "__main__":
    unittest.main()
