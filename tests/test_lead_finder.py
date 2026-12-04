import os, sys, unittest
import yaml
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import lead_finder as lf

with open(os.path.join(os.path.dirname(__file__), "..", "config.yaml"), encoding="utf-8") as f:
    CFG = yaml.safe_load(f)


def place(pid, name="X", addr="Via Roma 1, 12038 Savigliano CN, Italia", phone="333 123 4567",
          site=None, reviews=50, status="OPERATIONAL"):
    p = {"id": pid, "displayName": {"text": name}, "formattedAddress": addr,
         "internationalPhoneNumber": phone, "userRatingCount": reviews, "businessStatus": status}
    if site:
        p["websiteUri"] = site
    return p


class Tests(unittest.TestCase):
    def test_at1_phone(self):
        for raw in ["+39 333 123 4567", "0039 3331234567", "333-123-4567"]:
            self.assertEqual(lf.normalize_phone(raw), ("+393331234567", True))
        self.assertEqual(lf.normalize_phone("0172 123456"), ("+390172123456", False))
        self.assertEqual(lf.normalize_phone("+39 0172 12 34 56"), ("+390172123456", False))
        self.assertEqual(lf.normalize_phone("12345"), (None, False))
        self.assertEqual(lf.normalize_phone("+44 20 7946 0958"), ("+442079460958", False))

    def test_at2_site(self):
        for u in ["https://instagram.com/x", "https://m.facebook.com/x", "https://linktr.ee/x",
                  "https://wa.me/39333", "https://beacons.ai/x", "https://tiktok.com/@x",
                  "https://sites.google.com/view/x", "https://www.google.com/sites/x"]:
            self.assertEqual(lf.classify_website(u, CFG), "social_only", u)
        for u in ["https://impresa-rossi.wixsite.com/home", "https://xy.business.site", "http://rossi-edile.it"]:
            self.assertEqual(lf.classify_website(u, CFG), "weak_site", u)
        self.assertEqual(lf.classify_website("https://centro-bellezza.it", CFG), "real_site")
        self.assertEqual(lf.classify_website("https://www.google.com/maps/x", CFG), "real_site")
        self.assertEqual(lf.classify_website(None, CFG), "none")

    def test_at3_area(self):
        self.assertTrue(lf.in_area("Via Roma 1, 12038 Savigliano CN, Italia", CFG))
        self.assertFalse(lf.in_area("Via Po 1, 10100 Torino TO, Italia", CFG))

    def test_at4_duplicates(self):
        leads, d = lf.build_leads([place("A"), place("A", reviews=60),
                                   place("B", phone="+39 333 123 4567")], CFG)
        self.assertEqual(len(leads), 1)

    def test_at5_history(self):
        leads, d = lf.build_leads([place("A"), place("B", phone="0172 111111")], CFG,
                                  {"A"}, {"+390172111111"})
        self.assertEqual(leads, [])
        self.assertEqual(d["già contattata"], 2)

    def test_at6_order(self):
        ps = [place("sitovero", phone="333 000 0001", site="https://x.it", reviews=999),
              place("nosito_fisso", phone="0172 100001", reviews=20),
              place("social_cell", phone="333 000 0002", site="https://instagram.com/x", reviews=20),
              place("weak_cell", phone="333 000 0004", site="https://x.wixsite.com/y", reviews=20),
              place("nosito_cell", phone="333 000 0003", reviews=20)]
        leads, _ = lf.build_leads(ps, CFG)
        self.assertEqual([l["place_id"] for l in leads],
                         ["nosito_cell", "weak_cell", "social_cell", "nosito_fisso", "sitovero"])

    def test_at7_config(self):
        ps = [place("A", reviews=20)]
        self.assertEqual(len(lf.build_leads(ps, CFG)[0]), 1)
        self.assertEqual(len(lf.build_leads(ps, dict(CFG, min_reviews=30))[0]), 0)

    def test_filters(self):
        ps = [place("closed", status="CLOSED_PERMANENTLY"), place("out", addr="10100 Torino TO"),
              place("real", site="https://x.it")]
        excl = dict(CFG, website=dict(CFG["website"], real_site_mode="exclude"))
        leads, d = lf.build_leads(ps, excl)
        self.assertEqual(leads, [])
        self.assertEqual(d, {"non operativa": 1, "fuori area": 1, "sito vero": 1})


if __name__ == "__main__":
    unittest.main()
