"""Daily trade signals for the neocloud view. Free sources only; keyed sources stay off until
their GitHub Actions secret exists (see docs/API_KEYS.md).

  FINRA consolidated short interest (no key)          -> data/tidy/short_interest.csv
      twice-monthly short position and days to cover for NBIS, CRWV, IREN, APLD, NVDA
  Vast.ai marketplace offers (VAST_API_KEY)           -> data/tidy/marketplace_prices.csv
  RunPod GPU price list (RUNPOD_API_KEY)              -> data/tidy/marketplace_prices.csv
      second sources for H100/H200/B200/B300 rental prices beside Nebius spot
  OpenRouter rankings dataset (OPENROUTER_API_KEY)    -> data/tidy/openrouter_tokens.csv
      daily tokens for the top 50 models plus the rest (CC BY 4.0)
  SEC EDGAR 10-Q/10-K text (no key)                   -> data/tidy/capex_commentary.csv
      forward-looking capex sentences from each hyperscaler's latest filing
  SEC EDGAR filing index (no key)                     -> data/tidy/deal_filings.csv
      8-K item 1.01 (new material agreement) and 1.02 (terminated agreement) filings by
      neoclouds, plus Nebius 6-Ks, with the customers each one names

Credit spreads, Micron financials and memory share prices are collected by collectors/markets.py.
Usage: python -m collectors.signals [--only finra_si,vast,runpod,openrouter,capex_text,deals] [--dry-run]
"""

import argparse
import csv
import datetime as dt
import html
import json
import os
import re
import statistics as st
import sys
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path

from collectors.common import append_tidy
from collectors.markets import SEC_UA, WEB_UA, ProviderRefused, cik_map, fetch

SI_SYMBOLS = ["NBIS", "CRWV", "IREN", "APLD", "NVDA"]
SI_FIELDS = ["settlement_date", "symbol", "short_position", "previous_short_position",
             "avg_daily_volume", "days_to_cover", "change_pct"]

MARKET_FIELDS = ["date", "source", "gpu_model", "tier", "usd_per_gpu_hour", "low", "high", "offers"]
GPU_PATTERNS = [   # (regex on the provider's GPU name, our model name); first match wins
    (r"GB300", "GB300"), (r"GB200", "GB200"), (r"B300", "B300"), (r"B200", "B200"),
    (r"H200", "H200"), (r"H100", "H100"), (r"MI300X", "MI300X"), (r"A100", "A100"),
]

TOKEN_FIELDS = ["date", "model", "tokens", "as_of"]
CAPEX_FIELDS = ["ticker", "form", "period", "filed", "sentence", "url"]
DEAL_FIELDS = ["filed", "ticker", "form", "items", "kind", "counterparties", "snippet", "url"]

HYPERSCALERS = ["MSFT", "GOOGL", "AMZN", "META", "ORCL"]
# Neoclouds and GPU-hosting landlords whose contracts the trade depends on.
DEAL_TICKERS = ["CRWV", "NBIS", "IREN", "APLD", "WULF", "CIFR", "GLXY"]
COUNTERPARTIES = ["Microsoft", "OpenAI", "Meta", "Google", "Alphabet", "Amazon", "AWS", "Anthropic", "Oracle",
                  "Nvidia", "NVIDIA", "xAI", "Mistral", "Cohere", "IBM", "Fluidstack", "CoreWeave", "Nebius"]


def request(url, data=None, headers=None, timeout=60, retries=2):
    """GET or POST (when data is given) returning parsed JSON. Retries 429/5xx."""
    h = {"User-Agent": WEB_UA, "Accept": "application/json", **(headers or {})}
    body = None
    if data is not None:
        body = json.dumps(data).encode()
        h["Content-Type"] = "application/json"
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, body, h), timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            if (e.code == 429 or e.code >= 500) and attempt < retries:
                time.sleep(10 * (attempt + 1))
                continue
            print(f"HTTP {e.code} from {url.split('?')[0]}: {e.read()[:300]!r}", file=sys.stderr)
            raise


class NoKey(Exception):
    """The source needs a key that is not configured yet."""


def key(name):
    v = os.environ.get(name, "").strip()
    if not v:
        raise NoKey(f"{name} not set; see docs/API_KEYS.md")
    return v


def gpu_model(name):
    for pat, model in GPU_PATTERNS:
        if re.search(pat, name or "", re.I):
            return model
    return None


# --- FINRA short interest -----------------------------------------------------------------

def parse_short_interest(rows):
    out = []
    for r in rows:
        if not r.get("symbolCode") or not r.get("settlementDate"):
            continue
        out.append({"settlement_date": r["settlementDate"][:10], "symbol": r["symbolCode"],
                    "short_position": int(float(r.get("currentShortPositionQuantity") or 0)),
                    "previous_short_position": int(float(r.get("previousShortPositionQuantity") or 0)),
                    "avg_daily_volume": int(float(r.get("averageDailyVolumeQuantity") or 0)),
                    "days_to_cover": float(r.get("daysToCoverQuantity") or 0),
                    "change_pct": float(r.get("changePercent") or 0)})
    return out


def collect_finra_si(data_dir, dry_run=False):
    url = "https://api.finra.org/data/group/otcMarket/name/consolidatedShortInterest"
    since = (dt.date.today() - dt.timedelta(days=400)).isoformat()
    rows = []
    for s in SI_SYMBOLS:
        payload = {"compareFilters": [{"compareType": "EQUAL", "fieldName": "symbolCode", "fieldValue": s},
                                      {"compareType": "GTE", "fieldName": "settlementDate", "fieldValue": since}],
                   "limit": 60}
        got = request(url, payload)
        rows += parse_short_interest(got if isinstance(got, list) else [])
        time.sleep(1)
    print(f"finra short interest: {len(rows)} rows")
    if not rows:
        raise RuntimeError("no short interest rows")
    if not dry_run:
        append_tidy(data_dir / "tidy" / "short_interest.csv", rows, SI_FIELDS, key=("settlement_date", "symbol"))
    return rows


# --- Marketplace rental prices -------------------------------------------------------------

def summarise_offers(per_gpu, source, tier, date):
    """per_gpu: {model: [usd per GPU-hour, ...]} -> one row per model: median, low and high."""
    rows = []
    for model, prices in sorted(per_gpu.items()):
        prices = sorted(p for p in prices if p and p > 0)
        if not prices:
            continue
        rows.append({"date": date, "source": source, "gpu_model": model, "tier": tier,
                     "usd_per_gpu_hour": round(st.median(prices), 4), "low": round(prices[0], 4),
                     "high": round(prices[-1], 4), "offers": len(prices)})
    return rows


def parse_vast(payload, tier, date):
    per_gpu = {}
    for o in payload.get("offers", []):
        model = gpu_model(o.get("gpu_name"))
        n = o.get("num_gpus") or 0
        price = o.get("dph_total") if tier == "on_demand" else (o.get("min_bid") or o.get("dph_total"))
        if model and n and price:
            per_gpu.setdefault(model, []).append(float(price) / n)
    return summarise_offers(per_gpu, "vastai", tier, date)


def collect_vast(data_dir, dry_run=False):
    k = key("VAST_API_KEY")
    date = dt.date.today().isoformat()
    names = ["H100_SXM", "H100_NVL", "H100_PCIE", "H200", "H200_NVL", "B200", "B300"]
    rows = []
    for tier, kind in (("on_demand", "on-demand"), ("spot", "bid")):
        q = {"gpu_name": {"in": names}, "rentable": {"eq": True}, "rented": {"eq": False},
             "verified": {"eq": True}, "type": kind, "limit": 1000}
        try:
            rows += parse_vast(request("https://console.vast.ai/api/v0/bundles/", q,
                                       {"Authorization": f"Bearer {k}"}), tier, date)
        except urllib.error.HTTPError:
            if tier == "on_demand":
                raise
            print("vastai: interruptible (bid) offers not returned; on-demand kept", file=sys.stderr)
    print(f"vastai: {len(rows)} rows")
    if not rows:
        raise RuntimeError("no Vast.ai offers parsed")
    if not dry_run:
        append_tidy(data_dir / "tidy" / "marketplace_prices.csv", rows, MARKET_FIELDS, key=("date", "source"))
    return rows


RUNPOD_QUERY = """query { gpuTypes { id displayName securePrice communityPrice secureSpotPrice communitySpotPrice
  lowestPrice(input: {gpuCount: 1}) { minimumBidPrice uninterruptablePrice } } }"""


def parse_runpod(payload, date):
    per = {"on_demand": {}, "community": {}, "spot": {}}
    for g in (payload.get("data") or {}).get("gpuTypes") or []:
        model = gpu_model(f"{g.get('id')} {g.get('displayName')}")
        if not model:
            continue
        low = g.get("lowestPrice") or {}
        for tier, v in (("on_demand", g.get("securePrice")), ("community", g.get("communityPrice")),
                        ("spot", g.get("secureSpotPrice") or g.get("communitySpotPrice") or low.get("minimumBidPrice"))):
            if v:
                per[tier].setdefault(model, []).append(float(v))
    return [r for tier, d in per.items() for r in summarise_offers(d, "runpod", tier, date)]


def collect_runpod(data_dir, dry_run=False):
    k = key("RUNPOD_API_KEY")
    payload = request(f"https://api.runpod.io/graphql?api_key={k}", {"query": RUNPOD_QUERY})
    if payload.get("errors"):
        raise RuntimeError(f"runpod: {payload['errors'][:2]}")
    rows = parse_runpod(payload, dt.date.today().isoformat())
    print(f"runpod: {len(rows)} rows")
    if not rows:
        raise RuntimeError("no RunPod prices parsed")
    if not dry_run:
        append_tidy(data_dir / "tidy" / "marketplace_prices.csv", rows, MARKET_FIELDS, key=("date", "source"))
    return rows


# --- OpenRouter token volumes -------------------------------------------------------------

def parse_openrouter(payload):
    as_of = (payload.get("meta") or {}).get("as_of", "")
    return [{"date": r["date"], "model": r["model_permaslug"], "tokens": int(float(r["total_tokens"])), "as_of": as_of}
            for r in payload.get("data", []) if r.get("date") and r.get("model_permaslug")]


def collect_openrouter(data_dir, dry_run=False):
    k = key("OPENROUTER_API_KEY")
    start = (dt.date.today() - dt.timedelta(days=60)).isoformat()
    payload = request(f"https://openrouter.ai/api/v1/datasets/rankings-daily?start_date={start}",
                      headers={"Authorization": f"Bearer {k}"})
    rows = parse_openrouter(payload)
    print(f"openrouter: {len(rows)} rows")
    if not rows:
        raise RuntimeError("no OpenRouter rows")
    if not dry_run:
        append_tidy(data_dir / "tidy" / "openrouter_tokens.csv", rows, TOKEN_FIELDS, key=("date", "model"))
    return rows


# --- SEC text: capex commentary and deal filings ------------------------------------------

def plain_text(doc):
    doc = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", doc)
    doc = re.sub(r"(?s)<ix:header>.*?</ix:header>", " ", doc)
    doc = re.sub(r"<[^>]+>", " ", doc)
    return re.sub(r"\s+", " ", html.unescape(doc)).strip()


FORWARD = re.compile(r"\b(expect|anticipate|plan to|intend|outlook|guidance|next (?:fiscal )?year|20\d\d)", re.I)
# Financing and liquidity boilerplate that mentions capex without saying anything about it.
BOILERPLATE = re.compile(r"forward-looking statements|risk factors|Item \d|proceeds|general corporate purposes|"
                         r"sufficient to (?:meet|fund)|partially offset|working capital|repurchases|dividends", re.I)


def is_capex_outlook(s):
    """A sentence that says where capital expenditures are heading, not one that only mentions them."""
    return (bool(re.search(r"capital expenditure", s, re.I)) and bool(FORWARD.search(s))
            and bool(re.search(r"\b(expect|anticipate|plan|intend|outlook|guidance)", s, re.I))
            and not BOILERPLATE.search(s) and 60 <= len(s) <= 600)


def capex_sentences(text, limit=3):
    """Forward-looking sentences about capital expenditures, in filing order, deduplicated."""
    out, seen = [], set()
    for s in re.split(r"(?<=[.;])\s+(?=[A-Z])", text):
        if not is_capex_outlook(s):
            continue
        norm = re.sub(r"\W+", " ", s.lower())[:120]
        if norm in seen:
            continue
        seen.add(norm)
        out.append(s.strip())
        if len(out) >= limit:
            break
    return out


def filing_url(cik, acc, doc):
    return f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}/{doc}"


def recent_filings(subs):
    r = subs["filings"]["recent"]
    n = len(r["form"])
    get = lambda k, i: (r.get(k) or [""] * n)[i]
    return [{"form": r["form"][i], "acc": r["accessionNumber"][i], "doc": r["primaryDocument"][i],
             "filed": r["filingDate"][i], "period": get("reportDate", i), "items": get("items", i),
             "desc": get("primaryDocDescription", i)} for i in range(n)]


def _stored(path, col):
    if not path.exists():
        return set()
    with path.open(newline="") as f:
        return {r[col] for r in csv.DictReader(f)}


def collect_capex_text(data_dir, dry_run=False):
    path = data_dir / "tidy" / "capex_commentary.csv"
    have = set()   # filings that already gave an outlook sentence; others are read again
    if path.exists():
        with path.open(newline="") as f:
            have = {r["url"] for r in csv.DictReader(f) if is_capex_outlook(r["sentence"])}
    ciks = cik_map(json.loads(fetch("https://www.sec.gov/files/company_tickers.json", SEC_UA)))
    rows = []
    for t in HYPERSCALERS:
        subs = json.loads(fetch(f"https://data.sec.gov/submissions/CIK{ciks[t]}.json", SEC_UA))
        f = next((f for f in recent_filings(subs) if f["form"] in ("10-Q", "10-K")), None)
        if not f:
            continue
        url = filing_url(ciks[t], f["acc"], f["doc"])
        if url in have:
            continue
        for s in capex_sentences(plain_text(fetch(url, SEC_UA, timeout=120))):
            rows.append({"ticker": t, "form": f["form"], "period": f["period"], "filed": f["filed"], "sentence": s, "url": url})
        time.sleep(0.5)
    print(f"capex commentary: {len(rows)} new sentences")
    if not dry_run and rows:
        append_tidy(path, rows, CAPEX_FIELDS, key=("url", "sentence"))
    return rows


def deal_kind(form, items):
    items = items or ""
    if "1.02" in items:
        return "terminated"
    if "1.01" in items:
        return "new agreement"
    return "foreign filer report" if form.startswith("6-K") else ""


SELF_NAMES = {"CRWV": "CoreWeave", "NBIS": "Nebius"}


def deal_snippet(text, ticker=None):
    """Counterparties named in the filing (not the filer itself) and the first sentence that describes the agreement."""
    names = sorted({("Nvidia" if c == "NVIDIA" else "Alphabet" if c == "Google" else c)
                    for c in COUNTERPARTIES if re.search(rf"\b{re.escape(c)}\b", text)} - {SELF_NAMES.get(ticker)})
    m = re.search(r"[^.]{0,200}\b(agreement|contract|order form|master services|terminat)[^.]{0,300}\.", text, re.I)
    return names, (m.group(0).strip()[:400] if m else "")


def collect_deals(data_dir, dry_run=False, days=180):
    path = data_dir / "tidy" / "deal_filings.csv"
    have = _stored(path, "url")
    since = (dt.date.today() - dt.timedelta(days=days)).isoformat()
    ciks = cik_map(json.loads(fetch("https://www.sec.gov/files/company_tickers.json", SEC_UA)))
    rows, missing = [], []
    for t in DEAL_TICKERS:
        if t not in ciks:
            missing.append(t)
            continue
        subs = json.loads(fetch(f"https://data.sec.gov/submissions/CIK{ciks[t]}.json", SEC_UA))
        for f in recent_filings(subs):
            if f["filed"] < since:
                break
            kind = deal_kind(f["form"], f["items"])
            if not kind:
                continue
            url = filing_url(ciks[t], f["acc"], f["doc"])
            if url in have:
                continue
            names, snip = deal_snippet(plain_text(fetch(url, SEC_UA)), t)
            if kind == "foreign filer report" and not re.search(r"agreement|contract|customer", snip, re.I):
                continue   # 6-Ks also carry results and governance; keep the deal-like ones
            rows.append({"filed": f["filed"], "ticker": t, "form": f["form"], "items": f["items"], "kind": kind,
                         "counterparties": "; ".join(names), "snippet": snip, "url": url})
            time.sleep(0.3)
    print(f"deal filings: {len(rows)} new; no CIK for {missing or 'none'}")
    if not dry_run and rows:
        append_tidy(path, rows, DEAL_FIELDS, key=("url",))
    return rows


COLLECTORS = {"finra_si": collect_finra_si, "vast": collect_vast, "runpod": collect_runpod,
              "openrouter": collect_openrouter, "capex_text": collect_capex_text, "deals": collect_deals}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--only", default=",".join(COLLECTORS))
    p.add_argument("--data-dir", default="data")
    p.add_argument("--dry-run", action="store_true", help="fetch and parse, write nothing")
    args = p.parse_args(argv)
    failed, refused, waiting = [], [], []
    for name in args.only.split(","):
        try:
            COLLECTORS[name](Path(args.data_dir), args.dry_run)
        except NoKey as e:
            waiting.append(str(e))
        except urllib.error.HTTPError as e:
            (refused if e.code in (401, 403, 429) else failed).append(f"{name} (HTTP {e.code})")
            if e.code not in (401, 403, 429):
                traceback.print_exc()
        except ProviderRefused as e:
            print(e, file=sys.stderr)
            refused.append(f"{name} (refused)")
        except Exception:
            failed.append(name)
            traceback.print_exc()
    for w in waiting:
        print(f"skipped: {w}")
    if refused:
        print(f"::warning::refused by provider: {', '.join(refused)}")
    if failed:
        print(f"failed: {', '.join(failed)}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
