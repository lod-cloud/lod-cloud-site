import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import discover_wikidata as dw


def row(q, endpoint, label=None, website=None, license=None):
    r = {"item": {"value": "http://www.wikidata.org/entity/" + q},
         "itemLabel": {"value": label or q},
         "endpoint": {"value": endpoint}}
    if website:
        r["website"] = {"value": website}
    if license:
        r["licenseLabel"] = {"value": license}
    return r


class TestNormalise(unittest.TestCase):
    def test_ignores_scheme_www_trailing_slash_and_fragment(self):
        self.assertEqual(dw.normalise("http://www.Example.org/sparql/"), dw.normalise("https://example.org/sparql#x"))

    def test_query_string_matters(self):
        self.assertNotEqual(dw.normalise("https://a.org/q?x=1"), dw.normalise("https://a.org/q?x=2"))

    def test_is_endpoint(self):
        self.assertTrue(dw.is_endpoint("https://example.org/sparql"))
        self.assertFalse(dw.is_endpoint("http://wikiba.se/ontology#label"))
        self.assertFalse(dw.is_endpoint("https://example.org/page#fragment"))
        self.assertFalse(dw.is_endpoint("ftp://example.org/sparql"))
        self.assertFalse(dw.is_endpoint("not a url"))


class TestCandidates(unittest.TestCase):
    def setUp(self):
        self.known = {dw.normalise("https://known.org/sparql")}
        self.hosts = {"known.org", "site.org"}

    def run_rows(self, rows):
        return dw.candidates({"results": {"bindings": rows}}, self.known, self.hosts)

    def test_known_endpoint_is_left_out(self):
        self.assertEqual(self.run_rows([row("Q1", "http://www.known.org/sparql/")]), [])

    def test_status_by_host(self):
        c = self.run_rows([row("Q1", "https://new.org/sparql"), row("Q2", "https://known.org/other"),
                           row("Q3", "https://site.org/sparql")])
        self.assertEqual({x["endpoint"]: x["status"] for x in c},
                         {"https://new.org/sparql": "new_host", "https://known.org/other": "host_known",
                          "https://site.org/sparql": "host_known"})
        self.assertEqual(c[0]["status"], "new_host")  # new hosts first

    def test_rows_of_one_item_are_merged(self):
        c = self.run_rows([row("Q1", "https://new.org/sparql", "A", "https://a.org/"),
                           row("Q1", "https://new.org/sparql", "A", "https://b.org/", "CC0")])
        self.assertEqual(len(c), 1)
        self.assertEqual((c[0]["items"], c[0]["website"], c[0]["license"]), (1, "https://a.org/ https://b.org/", "CC0"))

    def test_shared_endpoint_counts_items_and_sorts_after_single(self):
        c = self.run_rows([row("Q1", "https://shared.org/sparql", "X"), row("Q2", "https://shared.org/sparql", "Y"),
                           row("Q3", "https://alone.org/sparql", "Z")])
        self.assertEqual([x["endpoint"] for x in c], ["https://alone.org/sparql", "https://shared.org/sparql"])
        self.assertEqual(c[1]["items"], 2)

    def test_unlabelled_item_has_no_label(self):
        self.assertEqual(self.run_rows([row("Q9", "https://new.org/sparql")])[0]["label"], "")

    def test_generic_label_is_named_by_its_site(self):
        c = self.run_rows([row("Q1", "https://new.org/sparql", "SPARQL query service", "https://www.lingualibre.org/"),
                           row("Q2", "https://other.org/q", "Query Service"),
                           row("Q3", "https://real.org/sparql", "Real Name")])
        self.assertEqual({x["endpoint"]: x["label"] for x in c},
                         {"https://new.org/sparql": "lingualibre.org (SPARQL query service)",
                          "https://other.org/q": "other.org (Query Service)", "https://real.org/sparql": "Real Name"})

    def test_ontology_terms_are_not_endpoints(self):
        self.assertEqual(self.run_rows([row("Q1", "http://wikiba.se/ontology#label")]), [])


class TestCatalogueAndCsv(unittest.TestCase):
    def test_load_catalogue(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "datasets").mkdir()
            (Path(d) / "datasets" / "a.json").write_text(json.dumps(
                {"sparql": [{"access_url": "https://x.org/sparql"}], "website": "https://www.y.org/"}))
            endpoints, hosts = dw.load_catalogue(d)
        self.assertEqual(endpoints, {("x.org", "/sparql", "")})
        self.assertEqual(hosts, {"x.org", "y.org"})

    def test_csv_and_summary(self):
        c = [{"status": "new_host", "alive": "OK", "label": "A", "endpoint": "https://a.org/s", "items": 1,
              "website": "", "license": "", "description": "d, with comma", "wikidata": "w"}]
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "c.csv"
            dw.write_csv(c, p)
            rows = list(csv.DictReader(open(p)))
        self.assertEqual(rows[0]["description"], "d, with comma")
        self.assertIn("1 of 1 checked", dw.summary(c, 3))


if __name__ == "__main__":
    unittest.main()
