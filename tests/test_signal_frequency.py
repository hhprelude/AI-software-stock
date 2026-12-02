import csv
from datetime import date, timedelta
from pathlib import Path
import tempfile
import unittest
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import signal_frequency as sf


def fixture(tmp, days=750, missing=None, trend=0.001):
    # Synthetic monotonic, risk-free-looking data ONLY tests code paths.
    d=date(2020,1,1)
    records=[]
    count=0
    while count < days:
        if d.weekday()<5:
            for t,mult in (("SPY",1.),("IGV",1.+trend),("SMH",1.-trend)):
                if missing != (t,count):
                    records.append((d.isoformat(),t,100*(mult**count)))
            count += 1
        d+=timedelta(days=1)
    path=tmp/"ai_prices.csv"
    with path.open('w',newline='') as f:
        w=csv.writer(f);w.writerow(['Date','Ticker','AdjClose','Close','Volume'])
        for dt,t,p in records:w.writerow([dt,t,p,p,100000])
    return path

class FrequencyTests(unittest.TestCase):
    def test_full_analysis_and_frequency(self):
        with tempfile.TemporaryDirectory() as folder:
            path=fixture(Path(folder))
            rep=sf.run(path,Path(folder)/'out')
            self.assertTrue(rep['frequency']['combined']['weeks_with_signal']>10)
            self.assertTrue((Path(folder)/'out'/'weekly_signals.csv').exists())
    def test_partial_week_exclusion(self):
        with tempfile.TemporaryDirectory() as folder:
            d,p,h,c=sf.load(fixture(Path(folder),days=746))
            a=sf.build_weeks(d,p,include_last_partial=True)
            b=sf.build_weeks(d,p,include_last_partial=False)
            self.assertIn(len(a)-len(b),(0,1))
    def test_bearish_signal_observed_without_future_returns(self):
        with tempfile.TemporaryDirectory() as folder:
            d,p,_,_=sf.load(fixture(Path(folder),trend=-0.001))
            rows=sf.build_weeks(d,p)
            self.assertTrue(any(r['combined']==-1 for r in rows))
            self.assertTrue(any(r['A']==-1 and r['B']==-1 for r in rows))

    def test_no_lookahead_prefix(self):
        with tempfile.TemporaryDirectory() as folder:
            d,p,h,c=sf.load(fixture(Path(folder)))
            all_rows=sf.build_weeks(d,p)
            cut=650
            prefix=sf.build_weeks(d[:cut],{t:p[t][:cut] for t in sf.TICKERS})
            for x,y in zip(prefix,all_rows):
                self.assertEqual(x,y)
    def test_zero_missing_not_filled(self):
        with tempfile.TemporaryDirectory() as folder:
            d,p,h,c=sf.load(fixture(Path(folder),missing=("IGV",500)))
            self.assertIsNone(p['IGV'][500])
            out=sf.build_weeks(d,p)
            self.assertTrue(any(r['B'] is None for r in out if r['date']>d[500].isoformat()))
    def test_duplicate_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            path=fixture(Path(folder))
            with path.open('a') as f:f.write('2020-01-01,SPY,99,99,1\n')
            with self.assertRaisesRegex(ValueError,'Duplicate'):sf.load(path)
    def test_stale_empty_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'a.csv';path.write_text('Date,Ticker,AdjClose\n')
            with self.assertRaises(ValueError):sf.load(path)
    def test_exact_c_threshold(self):
        with tempfile.TemporaryDirectory() as folder:
            d,p,_,_=sf.load(fixture(Path(folder)))
            r=sf.build_weeks(d,p,c_threshold_pp=1)
            self.assertTrue(any(x['C']==1 for x in r))
    def test_state_transitions(self):
        r=[{'date':'2021-01-01','combined':0},
           {'date':'2021-01-08','combined':1},
           {'date':'2021-01-15','combined':1},
           {'date':'2021-01-22','combined':-1}]
        s=sf.field_summary(r,'combined')
        self.assertEqual(s['state_transitions'],2)
        self.assertEqual(s['direct_reversals'],1)
    def test_price_coverage_fail_closed(self):
        with tempfile.TemporaryDirectory() as folder:
            p=fixture(Path(folder));lines=p.read_text().splitlines()
            p.write_text('\n'.join(l for l in lines if not (',IGV,' in l and len(l.split(',')[0])>0 and l.split(',')[0].endswith('01'))) + '\n')
            # if omission not enough, force removal of 10% of IGV rows
            lines=p.read_text().splitlines()
            p.write_text('\n'.join(l for i,l in enumerate(lines) if not (',IGV,' in l and i%10==0))+'\n')
            with self.assertRaisesRegex(ValueError,'coverage'):sf.load(p)

if __name__=='__main__':unittest.main()
