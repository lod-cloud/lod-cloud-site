#!/usr/bin/env python3
"""Propose candidate datasets for the catalogue from Wikidata (#104, prototype).

    scripts/discover_wikidata.py --out candidates.csv [--check]

Wikidata items with a "SPARQL endpoint URL" (P5305) are, with few exceptions, linked data
sources. This lists those whose endpoint is not already in data/datasets/ so that a maintainer
can look through them; nothing is submitted. Wikidata's data is CC0.

For each endpoint the report gives the Wikidata item(s), label, description, website and licence
(if recorded), and a `status`:

    new_host    no dataset in the catalogue uses this host: the likeliest real gaps
    host_known  the host is in the catalogue (another endpoint or a website), so this may be the
                same dataset, a sibling, or a second endpoint of a known dataset

`items` is more than 1 when several Wikidata items name the same endpoint: a service that hosts
many datasets (bio2rdf.org, sparql.hegroup.org) or a platform with one endpoint per customer.
Those are not duplicates; they need a decision on how to list them.

With --check each endpoint is asked once, with the link checker's rules (a request without a query
answered 200, 400 or 405 is alive), one at a time per host.

    --wikidata-json FILE    read a saved query result instead of asking Wikidata
    --save-wikidata FILE    keep the query result
"""
import argparse
import csv
import glob
import json
import re
import sys
import urllib.parse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_links  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
WDQS = "https://query.wikidata.org/sparql"
# Wikimedia asks automated clients to say who they are (a URL, not a person)
USER_AGENT = "lod-cloud-discovery (+https://github.com/lod-cloud/lod-cloud-site)"

QUERY = """
SELECT ?item ?itemLabel ?itemDescription ?endpoint ?website ?licenseLabel WHERE {
  ?item wdt:P5305 ?endpoint .
  OPTIONAL { ?item wdt:P856 ?website }
  OPTIONAL { ?item wdt:P275 ?license }
  SERVICE wikibase:label { bd:serviceParam wikibase:language "en,mul". }
}
"""

# Values of the property that are not endpoints of a dataset
NOT_ENDPOINT_HOSTS = {"wikiba.se"}  # wikibase:label, wikibase:around ... (the query service's own vocabulary)


def normalise(url):
    """(host without www, path without trailing slash, query), ignoring scheme and fragment."""
    p = urllib.parse.urlsplit(url.strip())
    return (p.netloc.lower().removeprefix("www."), p.path.rstrip("/"), p.query)


# Labels that say what the service is, not whose it is ("SPARQL query service")
GENERIC_LABEL = re.compile(r"^(wdqs\s+)?(sparql\s+)?(query\s+)?(service|endpoint|interface)(\s+url)?$", re.I)


def is_endpoint(url):
    p = urllib.parse.urlsplit(url.strip())
    return p.scheme in ("http", "https") and bool(p.netloc) and not p.fragment \
        and p.netloc.lower() not in NOT_ENDPOINT_HOSTS


def load_catalogue(data_dir):
    """(endpoints, hosts): normalised endpoint URLs, and the hosts of endpoints and websites."""
    endpoints, hosts = set(), set()
    for path in glob.glob(str(Path(data_dir) / "datasets" / "*.json")):
        record = json.load(open(path))
        for s in record.get("sparql") or []:
            url = s.get("access_url")
            if url:
                endpoints.add(normalise(url))
                hosts.add(normalise(url)[0])
        if record.get("website"):
            hosts.add(normalise(record["website"])[0])
    return endpoints, hosts


def fetch_wikidata():
    r = requests.get(WDQS, params={"query": QUERY}, timeout=120,
                     headers={"Accept": "application/sparql-results+json", "User-Agent": USER_AGENT})
    r.raise_for_status()
    return r.json()


def candidates(result, known_endpoints, known_hosts):
    """One candidate per endpoint not in the catalogue, from a Wikidata query result."""
    grouped = defaultdict(list)
    for row in result["results"]["bindings"]:
        endpoint = row["endpoint"]["value"].strip()
        if is_endpoint(endpoint):
            grouped[normalise(endpoint)].append(row)
    out = []
    for key, rows in grouped.items():
        if key in known_endpoints:
            continue
        items = {}
        for row in rows:
            q = row["item"]["value"].rsplit("/", 1)[-1]
            item = items.setdefault(q, {"label": "", "description": "", "websites": set(), "licenses": set()})
            label = row.get("itemLabel", {}).get("value", "")
            item["label"] = "" if label == q else label  # no label: the service shows the Q-number
            item["description"] = row.get("itemDescription", {}).get("value", "")
            if "website" in row:
                item["websites"].add(row["website"]["value"])
            lic = row.get("licenseLabel", {}).get("value", "")
            if lic and not lic.startswith("Q"):
                item["licenses"].add(lic)
        endpoint_url = sorted({r["endpoint"]["value"].strip() for r in rows})[0]
        first = sorted(items)[0]
        label = items[first]["label"]
        if GENERIC_LABEL.match(label.strip()):
            # name it by the site, so that the row says whose service it is
            sites = sorted(items[first]["websites"]) or [endpoint_url]
            label = "%s (%s)" % (normalise(sites[0])[0], label.strip())
        out.append({
            "status": "host_known" if key[0] in known_hosts else "new_host",
            "endpoint": endpoint_url,
            "label": label,
            "description": items[first]["description"],
            "website": " ".join(sorted(items[first]["websites"])),
            "license": "; ".join(sorted(items[first]["licenses"])),
            "items": len(items),
            "wikidata": " ".join("https://www.wikidata.org/entity/" + q for q in sorted(items)),
            "alive": "",
        })
    # new hosts first, a single item before shared endpoints, then by name
    out.sort(key=lambda c: (c["status"] != "new_host", c["items"] > 1, c["label"].lower() or "~", c["endpoint"]))
    return out


def check_alive(cands, timeout=20, workers=8):
    """Set `alive` to OK or the reason, asking each endpoint once, one at a time per host."""
    by_host = defaultdict(list)
    for c in cands:
        by_host[urllib.parse.urlsplit(c["endpoint"]).netloc.lower()].append(c)
    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT

    def run(group):
        for c in group:
            try:
                status, _ = check_links.check_one(session, c["endpoint"], {"sparql"}, timeout)
            except check_links.InvalidURL:
                status = "FAIL (invalid URL)"
            except check_links.ConnectionProblem as e:
                status = "FAIL (%s)" % e
            c["alive"] = status

    with ThreadPoolExecutor(workers) as pool:
        list(pool.map(run, by_host.values()))


COLUMNS = ["status", "alive", "label", "endpoint", "items", "website", "license", "description", "wikidata"]


def write_csv(cands, path):
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, COLUMNS, extrasaction="ignore")
        w.writeheader()
        w.writerows(cands)


def summary(cands, total_rows):
    n = defaultdict(int)
    for c in cands:
        n[c["status"]] += 1
    lines = ["%d endpoints in Wikidata not in the catalogue (from %d rows):" % (len(cands), total_rows),
             "  new_host:   %d (%d with one item, %d shared)" % (
                 n["new_host"], sum(1 for c in cands if c["status"] == "new_host" and c["items"] == 1),
                 sum(1 for c in cands if c["status"] == "new_host" and c["items"] > 1)),
             "  host_known: %d" % n["host_known"]]
    if any(c["alive"] for c in cands):
        ok = sum(1 for c in cands if c["alive"] == "OK")
        lines.append("  alive:      %d of %d checked" % (ok, sum(1 for c in cands if c["alive"])))
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--data", default=str(ROOT / "data"), help="the data directory (default: data/)")
    ap.add_argument("--out", required=True, help="CSV file to write")
    ap.add_argument("--check", action="store_true", help="ask each endpoint whether it is alive")
    ap.add_argument("--wikidata-json", help="read this saved query result instead of asking Wikidata")
    ap.add_argument("--save-wikidata", help="write the query result here")
    args = ap.parse_args(argv)

    if args.wikidata_json:
        result = json.load(open(args.wikidata_json))
    else:
        result = fetch_wikidata()
    if args.save_wikidata:
        json.dump(result, open(args.save_wikidata, "w"))
    endpoints, hosts = load_catalogue(args.data)
    cands = candidates(result, endpoints, hosts)
    if args.check:
        check_alive(cands)
    write_csv(cands, args.out)
    print(summary(cands, len(result["results"]["bindings"])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
