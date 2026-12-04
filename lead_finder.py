#!/usr/bin/env python3
"""Marea Lead Finder: cerca attività in provincia di Cuneo e produce un CSV di lead.

Uso:
    export GOOGLE_PLACES_API_KEY=...
    python3 lead_finder.py                 # tutte le nicchie x comuni del config
    python3 lead_finder.py --niche maneggio --comune Barge
    python3 lead_finder.py --dry-run       # mostra le ricerche senza chiamare Google
"""
import argparse
import csv
import math
import os
import re
import sys
from datetime import date
from urllib.parse import urlparse

import requests
import yaml

SEARCH_URL = "https://places.googleapis.com/v1/places:searchText"
FIELD_MASK = ",".join([
    "places.id", "places.displayName", "places.formattedAddress",
    "places.nationalPhoneNumber", "places.internationalPhoneNumber",
    "places.websiteUri", "places.userRatingCount", "places.rating",
    "places.businessStatus", "places.googleMapsUri",
    "places.primaryTypeDisplayName", "nextPageToken",
])
HISTORY_COLUMNS = ["data", "place_id", "telefono", "canale", "esito"]


# ---------- regole pure (testate in tests/) ----------

def normalize_phone(raw):
    """Ritorna (e164, is_mobile) oppure (None, False) se il numero non è valido."""
    if not raw:
        return None, False
    s = re.sub(r"[^\d+]", "", raw.strip())
    if s.startswith("+"):
        digits = s[1:]
    elif s.startswith("00"):
        digits = s[2:]
    else:
        digits = "39" + s            # numero nazionale senza prefisso
    if not digits.isdigit() or not 8 <= len(digits) <= 15:
        return None, False
    if digits.startswith("39"):
        national = digits[2:]
        if national.startswith("3"):
            ok = 9 <= len(national) <= 10
            return ("+" + digits, True) if ok else (None, False)
        if national.startswith("0"):
            ok = 6 <= len(national) <= 11
            return ("+" + digits, False) if ok else (None, False)
        return None, False
    return "+" + digits, False       # estero: valido ma non italiano


def classify_website(url, cfg):
    """'none' | 'social_only' | 'weak_site' (da ristrutturare) | 'real_site'."""
    if not url or not url.strip():
        return "none"
    u = url.strip()
    if "//" not in u:
        u = "//" + u
    parsed = urlparse(u)
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    path = parsed.path or "/"
    wcfg = cfg["website"]
    for d in wcfg["social_domains"]:
        if host == d or host.endswith("." + d):
            return "social_only"
    for rule in wcfg["social_hosts_with_path"]:
        h = rule["host"]
        if (host == h or host.endswith("." + h)) and path.startswith(rule["path_prefix"]):
            return "social_only"
    for d in wcfg.get("weak_site_domains", []):
        if host == d or host.endswith("." + d):
            return "weak_site"
    if wcfg.get("weak_if_http") and parsed.scheme == "http":
        return "weak_site"
    return "real_site"


def in_area(address, cfg):
    prefixes = cfg["area"]["postal_prefixes"]
    return any(m.startswith(tuple(prefixes)) for m in re.findall(r"\b\d{5}\b", address or ""))


def priority_score(site_class, is_mobile, cfg):
    p = cfg["priority"]
    tier = {"none": p["no_site"], "social_only": p["social_only"], "weak_site": p["weak_site"], "real_site": p["real_site"]}[site_class]
    return tier + (p["mobile"] if is_mobile else 0)


def whatsapp_link(e164):
    return f"https://wa.me/{e164.lstrip('+')}" if e164 else ""


def load_history(path):
    ids, phones = set(), set()
    if not os.path.exists(path):
        return ids, phones
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row.get("place_id"):
                ids.add(row["place_id"].strip())
            e164, _ = normalize_phone(row.get("telefono", ""))
            if e164:
                phones.add(e164)
    return ids, phones


def build_leads(places, cfg, history_ids=frozenset(), history_phones=frozenset()):
    """Filtra, classifica, ordina e deduplica i risultati di Google. Ritorna (leads, scartati)."""
    leads, dropped = [], {}

    def drop(reason):
        dropped[reason] = dropped.get(reason, 0) + 1

    for p in places:
        pid = p.get("id")
        if not pid:
            continue
        if cfg.get("require_operational", True) and p.get("businessStatus", "OPERATIONAL") != "OPERATIONAL":
            drop("non operativa"); continue
        if (p.get("userRatingCount") or 0) < cfg["min_reviews"]:
            drop("poche recensioni"); continue
        if not in_area(p.get("formattedAddress"), cfg):
            drop("fuori area"); continue
        site_class = classify_website(p.get("websiteUri"), cfg)
        if site_class == "real_site" and cfg["website"]["real_site_mode"] == "exclude":
            drop("sito vero"); continue
        e164, is_mobile = normalize_phone(p.get("internationalPhoneNumber") or p.get("nationalPhoneNumber"))
        if cfg.get("require_mobile") and not is_mobile:
            drop("non cellulare"); continue
        if pid in history_ids or (e164 and e164 in history_phones):
            drop("già contattata"); continue
        leads.append({
            "place_id": pid,
            "nome": (p.get("displayName") or {}).get("text", ""),
            "categoria": (p.get("primaryTypeDisplayName") or {}).get("text", ""),
            "indirizzo": p.get("formattedAddress", ""),
            "telefono": e164 or "",
            "cellulare": "sì" if is_mobile else "no",
            "sito": p.get("websiteUri", ""),
            "tipo_sito": site_class,
            "recensioni": p.get("userRatingCount") or 0,
            "rating": p.get("rating", ""),
            "maps": p.get("googleMapsUri", ""),
            "whatsapp": whatsapp_link(e164) if is_mobile else "",
            "_score": priority_score(site_class, is_mobile, cfg),
        })

    leads.sort(key=lambda l: (l["_score"], l["recensioni"]), reverse=True)
    seen_ids, seen_phones, unique = set(), set(), []
    for l in leads:                   # stesso place_id o stesso numero: tiene il migliore
        if l["place_id"] in seen_ids:
            drop("duplicato"); continue
        if l["telefono"] and l["telefono"] in seen_phones:
            drop("telefono condiviso"); continue
        seen_ids.add(l["place_id"])
        if l["telefono"]:
            seen_phones.add(l["telefono"])
        unique.append(l)
    for i, l in enumerate(unique, 1):
        l["priorita"] = i
    return unique, dropped


# ---------- Google Places ----------

class RequestBudget:
    def __init__(self, limit):
        self.limit, self.used = limit, 0

    def take(self):
        if self.used >= self.limit:
            raise RuntimeError(f"Tetto di {self.limit} richieste raggiunto: fermo per non spendere altro.")
        self.used += 1


def search_places(query, api_key, cfg, budget):
    places, token = [], None
    for _ in range(cfg["search"]["max_pages"]):
        budget.take()
        body = {"textQuery": query, "languageCode": "it", "regionCode": "IT", "pageSize": 20}
        if token:
            body["pageToken"] = token
        r = requests.post(SEARCH_URL, json=body, timeout=30, headers={
            "X-Goog-Api-Key": api_key, "X-Goog-FieldMask": FIELD_MASK})
        if r.status_code != 200:
            raise RuntimeError(f"Google Places {r.status_code}: {r.text[:300]}")
        data = r.json()
        places += data.get("places", [])
        token = data.get("nextPageToken")
        if not token:
            break
    return places


def write_output(leads, path):
    cols = ["priorita", "nome", "categoria", "indirizzo", "telefono", "cellulare", "sito",
            "tipo_sito", "recensioni", "rating", "maps", "whatsapp", "place_id"]
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(leads)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--niche", help="una sola nicchia invece di quelle del config")
    ap.add_argument("--comune", help="un solo comune invece di quelli del config")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    with open(args.config, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    niches = [args.niche] if args.niche else cfg["niches"]
    comuni = [args.comune] if args.comune else cfg["comuni"]
    queries = [f"{n} {c}" for n in niches for c in comuni]

    if args.dry_run:
        print(f"{len(queries)} ricerche, fino a {len(queries) * cfg['search']['max_pages']} richieste:")
        print("\n".join(queries))
        return

    api_key = os.environ.get("GOOGLE_PLACES_API_KEY")
    if not api_key:
        sys.exit("Manca la variabile d'ambiente GOOGLE_PLACES_API_KEY.")

    budget = RequestBudget(cfg["search"]["max_requests_per_run"])
    all_places = []
    try:
        for q in queries:
            found = search_places(q, api_key, cfg, budget)
            print(f"  {q}: {len(found)} risultati")
            all_places += found
    except RuntimeError as e:
        print(f"ATTENZIONE: {e}", file=sys.stderr)

    ids, phones = load_history(cfg["files"]["history"])
    leads, dropped = build_leads(all_places, cfg, ids, phones)
    os.makedirs(cfg["files"]["output_dir"], exist_ok=True)
    out = os.path.join(cfg["files"]["output_dir"], f"leads_{date.today().isoformat()}.csv")
    write_output(leads, out)
    print(f"\n{len(leads)} lead in {out}")
    print("Scartati:", ", ".join(f"{k} {v}" for k, v in sorted(dropped.items())) or "nessuno")
    print(f"Richieste a Google: {budget.used}")


if __name__ == "__main__":
    main()
