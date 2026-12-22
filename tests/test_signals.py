import datetime as dt
import unittest

from analysis import signals as an
from collectors import signals as col


class SignalCollectors(unittest.TestCase):
    def test_short_interest(self):
        rows = col.parse_short_interest([{"symbolCode": "NBIS", "settlementDate": "2026-11-28", "currentShortPositionQuantity": 30000000,
                                          "previousShortPositionQuantity": 28000000, "averageDailyVolumeQuantity": 12000000,
                                          "daysToCoverQuantity": 2.5, "changePercent": 7.14}, {"symbolCode": None}])
        self.assertEqual(rows, [{"settlement_date": "2026-11-28", "symbol": "NBIS", "short_position": 30000000,
                                 "previous_short_position": 28000000, "avg_daily_volume": 12000000, "days_to_cover": 2.5, "change_pct": 7.14}])

    def test_vast_per_gpu_median(self):
        payload = {"offers": [{"gpu_name": "H100 SXM", "num_gpus": 8, "dph_total": 16.0},
                              {"gpu_name": "H100 PCIE", "num_gpus": 1, "dph_total": 1.5},
                              {"gpu_name": "H100 SXM", "num_gpus": 2, "dph_total": 5.0},
                              {"gpu_name": "RTX 4090", "num_gpus": 1, "dph_total": 0.3}]}
        rows = col.parse_vast(payload, "on_demand", "2026-12-10")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["gpu_model"], "H100")
        self.assertEqual((rows[0]["usd_per_gpu_hour"], rows[0]["low"], rows[0]["high"], rows[0]["offers"]), (2.0, 1.5, 2.5, 3))

    def test_runpod(self):
        payload = {"data": {"gpuTypes": [
            {"id": "NVIDIA H100 80GB HBM3", "displayName": "H100 SXM", "securePrice": 2.99, "communityPrice": 2.69,
             "secureSpotPrice": 1.75, "lowestPrice": {"minimumBidPrice": 1.5}},
            {"id": "NVIDIA B200", "displayName": "B200", "securePrice": 5.99, "lowestPrice": {"minimumBidPrice": 3.6}}]}}
        rows = {(r["gpu_model"], r["tier"]): r["usd_per_gpu_hour"] for r in col.parse_runpod(payload, "2026-12-10")}
        self.assertEqual(rows[("H100", "on_demand")], 2.99)
        self.assertEqual(rows[("H100", "spot")], 1.75)
        self.assertEqual(rows[("B200", "spot")], 3.6)

    def test_openrouter(self):
        payload = {"data": [{"date": "2026-12-08", "model_permaslug": "anthropic/claude-x", "total_tokens": "1200000000"}],
                   "meta": {"as_of": "2026-12-09T00:00:00Z"}}
        self.assertEqual(col.parse_openrouter(payload),
                         [{"date": "2026-12-08", "model": "anthropic/claude-x", "tokens": 1200000000, "as_of": "2026-12-09T00:00:00Z"}])

    def test_capex_sentences(self):
        text = ("We expect capital expenditures to increase sequentially as we invest in AI infrastructure. "
                "Capital expenditures were $10 billion last year. "
                "See Risk Factors: capital expenditures will increase and that is a forward-looking statements matter.")
        self.assertEqual(col.capex_sentences(text), ["We expect capital expenditures to increase sequentially as we invest in AI infrastructure."])
        boiler = ("These proceeds will be used for general corporate purposes, including capital expenditures to scale AI infrastructure. "
                  "These increases were partially offset by $85.82 billion of capital expenditures, which we expect to continue.")
        self.assertEqual(col.capex_sentences(boiler), [])

    def test_deal_kind_and_snippet(self):
        self.assertEqual(col.deal_kind("8-K", "1.01,9.01"), "new agreement")
        self.assertEqual(col.deal_kind("8-K", "1.02"), "terminated")
        self.assertEqual(col.deal_kind("8-K", "2.02,9.01"), "")
        names, snip = col.deal_snippet("On Dec 1 the Company entered into a master services agreement with Microsoft Corporation for GPU capacity. NVIDIA also.")
        self.assertEqual(names, ["Microsoft", "Nvidia"])
        self.assertIn("master services agreement", snip)
        names, _ = col.deal_snippet("CoreWeave entered into an agreement with Meta.", "CRWV")
        self.assertEqual(names, ["Meta"])


class SignalAnalysis(unittest.TestCase):
    def test_credit_watch_on_widening(self):
        rows = [{"date": "2026-11-01", "series": "BAMLH0A3HYC", "pct": "9.0"},
                {"date": "2026-12-08", "series": "BAMLH0A3HYC", "pct": "9.8"},
                {"date": "2026-12-08", "series": "BAMLH0A0HYM2", "pct": "3.6"}]
        c = an.credit(rows, [], today=dt.date(2026, 12, 10))
        self.assertEqual(c["status"], "watch")
        self.assertEqual(next(s for s in c["spreads"] if s["series"] == "BAMLH0A3HYC")["chg_1m_bp"], 80)

    def test_credit_stale_when_collection_stops(self):
        rows = [{"date": "2026-12-16", "series": "BAMLH0A3HYC", "pct": "13.7"}]
        c = an.credit(rows, [], today=dt.date(2026, 12, 22))
        self.assertEqual((c["status"], c["stale_since"]), ("stale", "2026-12-16"))
        self.assertIn("not current", an.markdown({**an.build_signals(__import__("pathlib").Path("/nonexistent")), "credit": c}))

    def test_relative_to_nvda(self):
        days = [(dt.date(2026, 9, 1) + dt.timedelta(days=i)).isoformat() for i in range(100)]
        prices = [{"date": d, "symbol": "NVDA", "close": "100"} for d in days]
        prices += [{"date": d, "symbol": "NBIS", "close": str(100 - i * 0.5)} for i, d in enumerate(days)]
        p = an.positioning(prices, [], [])
        nbis = next(r for r in p["rows"] if r["symbol"] == "NBIS")
        self.assertLess(nbis["vs_nvda_1m"], 0)
        self.assertEqual(p["relative"][0]["points"][0][1], 100)

    def test_deal_flow_watch_when_losses_outnumber_wins(self):
        filings = [{"filed": "2026-12-01", "ticker": "CRWV", "form": "8-K", "items": "1.02", "kind": "terminated",
                    "counterparties": "Microsoft", "snippet": "", "url": "u"}]
        d = an.deal_flow(filings, [], [], today=dt.date(2026, 12, 10))
        self.assertEqual((d["status"], d["lost_30d"], d["new_30d"]), ("watch", 1, 0))

    def test_markdown_renders_with_no_data(self):
        from pathlib import Path
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            md = an.markdown(an.build_signals(Path(tmp)))
        self.assertIn("Waiting for the free key", md)


if __name__ == "__main__":
    unittest.main()
