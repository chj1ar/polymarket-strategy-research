import unittest

from backtest import paper_trade, run_backtest, sampled_frames, weather_inputs
from data import bounds, settlement_source, stamp
from pipeline import replay


def quotes(at, bid=.35, ask=.4, size=12):
    return dict(at=at, quotes={"yes":[bid,12,ask,size]}, fees={"condition":[.05,1]})


def event(key="target", decision=100, resolved=210):
    return dict(key=key, station="KLGA", series="test", target="2026-07-01",
                decision_at=decision, resolved_at=resolved, winner=0,
                bins=[dict(id="condition",yes="yes",no="no",high=78.5,label="78°F or below",min_size=5),
                      dict(id="upper",yes="upper-yes",no="upper-no",high=None,label="79°F or above",min_size=5)],
                forecasts={model:{"available_at":decision,"value":value}
                           for model,value in (("GFS",79),("NAM",80))})


class PipelineRegressionTests(unittest.TestCase):
    def test_noaa_primary_with_weather_underground_fallback(self):
        rule = ("The resolution source for this market will be information from NOAA. "
                'Use the "Show Hourly Data" button. Weather Underground is the secondary source.')
        self.assertEqual(settlement_source(rule), "NOAA hourly observations")

    def test_signed_bucket_bounds(self):
        self.assertEqual(bounds("-5--4°F"),(-5.5,-3.5))
        self.assertEqual(bounds("-6°F or below"),(None,-5.5))

    def test_gamma_timestamp_accepts_truncated_fraction_and_hour_offset(self):
        self.assertEqual(stamp("2026-11-28 06:12:31.76869+00"),stamp("2026-11-28T06:12:31.768690Z"))

    def test_signal_uses_only_quotes_available_at_cutoff(self):
        target = event()
        target["frames"] = [quotes(95),quotes(101),quotes(128),quotes(133)]
        signal, fill = sampled_frames(target,30,10)
        self.assertEqual(signal["at"],95)
        self.assertEqual(fill["at"],133)
        self.assertEqual(sampled_frames(target,30,2),(None,None))

    def test_training_excludes_outcomes_and_forecasts_arriving_late(self):
        target = event()
        prior_known = event("known",20,99)
        prior_unknown = event("unknown",55,101)
        prior_missing = event("future forecast",20,98)
        prior_missing["forecasts"]["NAM"]["available_at"] = 21
        self.assertIsNone(weather_inputs(prior_missing))
        result = run_backtest([prior_known,prior_unknown,prior_missing,target],"2026-07-01","2026-07-01",
                              source="trade",edge=.05,size=10,delay=30,tolerance=10,weight=.25,min_train=1,stress=.01)
        row = next(r for r in result["days"] if r["key"]=="target")
        self.assertEqual(row["training_days"],1)

    def test_delayed_fill_respects_price_and_depth(self):
        target = event()
        signal = quotes(100)
        for fill in (quotes(130,ask=.41),quotes(130,size=9)):
            result = paper_trade(target,[.6,.4],signal,fill,.05,10,.01)
            self.assertEqual(result["status"],"unfilled")
        fill = paper_trade(target,[.6,.4],signal,quotes(130,ask=.39),.05,10,.01)
        self.assertEqual(fill["status"],"filled")
        self.assertAlmostEqual(fill["pnl"],10-3.9-.11895)
        self.assertLess(fill["stressed_pnl"],fill["pnl"])

    def test_archive_changes_need_snapshot_and_respect_clock(self):
        records = [(1000,"yes","price_change",None,None,"SELL",.1,100),
                   (2000,"yes","book","[[0.35,15]]","[[0.4,12]]",None,None,None),
                   (3000,"yes","price_change",None,None,"SELL",.4,0),
                   (3010,"yes","price_change",None,None,"SELL",.41,11)]
        first, second = replay(records,[2,3],{},"file")
        self.assertEqual(first["quotes"]["yes"],[.35,15,.4,12])
        self.assertEqual(second["quotes"]["yes"],[.35,15,None,None])


if __name__=="__main__":
    unittest.main()
