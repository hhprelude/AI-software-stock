"""Regression tests for the 2026-11-20 SEC/Treasury/CI hotfix.

NO live public-site requests; mocks are deliberate to prove error/caching paths.
"""
import io
import json
import tempfile
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
import requests

import update_fundamentals as fin
import update_rates as rates


class NullYF:
    def Ticker(self, ticker):
        raise RuntimeError('Quotes disabled in offline unit test')


class FakeResponse:
    def __init__(self, content=None, status_code=200):
        self.status_code=status_code
        self.content=content
    def raise_for_status(self):
        if self.status_code>=400:
            r=requests.Response();r.status_code=self.status_code
            raise requests.HTTPError(f'{self.status_code} Client Error',response=r)
    def json(self):return self.content


class FakeSEC:
    def __init__(self, statuses):
        self.statuses=iter(statuses)
        self.urls=[]
    def get(self,url,headers=None,timeout=None):
        self.urls.append(url)
        x=next(self.statuses)
        if isinstance(x,Exception):raise x
        if isinstance(x,int):return FakeResponse(status_code=x)
        return FakeResponse(content=x)


REVENUE={'us-gaap':{'Revenues':{'units':{'USD':[
    {'start':'2024-01-01','end':'2024-12-31','val':100,'filed':'2025-02-01','form':'10-K'},
    {'start':'2025-01-01','end':'2025-12-31','val':140,'filed':'2026-02-01','form':'10-K'},
]}}}}


def test_reviewed_cik_map_fully_covers_watchlist_and_hyperscalers():
    assert set(fin.STOCKS + list(fin.HYPERSCALERS)).issubset(fin.CIK_MAP)
    assert fin.CIK_MAP['GOOG']==fin.CIK_MAP['GOOGL']==1652044
    assert fin.CIK_MAP['TSM']==1046179
    assert fin.CIK_MAP['MSFT']==789019
    assert len(fin.STOCKS)==19


def test_sec_pinned_cik_avoids_company_tickers_403_and_uses_official_api():
    src=FakeSEC([{'facts':REVENUE}]*22)
    with patch.object(fin.time,'sleep',return_value=None):
        res=fin.build_financials(requests_mod=src,yf=NullYF(),ua='Research-Group real.name@university.edu')
    assert res['stocks']['CRWD']['secStatus']=='ok'
    assert res['stocks']['CRWD']['revenueYoY']==pytest.approx(40.0)
    assert res['stocks']['MSFT']['secStatus']=='ok'
    assert all(url.startswith('https://data.sec.gov/api/xbrl/companyfacts/CIK') for url in src.urls)
    assert all('company_tickers' not in url for url in src.urls)
    assert len(res['stocks'])==19
    assert len(res['hyperscalers'])==4


def test_sec_403_does_not_retry_or_crawl_unnecessarily():
    src=FakeSEC([403,403])
    with patch.object(fin.time,'sleep',return_value=None):
        res=fin.build_financials(requests_mod=src,yf=NullYF(),ua='Research real@school.edu')
    assert len(src.urls)==2
    assert res['stocks']['CRWD']['secStatus']=='error'
    assert res['stocks']['NET']['secStatus']=='error'
    assert res['stocks']['MSFT']['secStatus']=='blocked'
    assert res['hyperscalers']['GOOG']['status']=='blocked'
    assert '403' in ' '.join(res['notes'])


def test_sec_403_preserves_previous_verified_filing_with_cached_status():
    prior={'stocks':{'CRWD':{'secStatus':'ok','revenueYoY':42.0,'revenueFiled':'2026-09-01',
                            'revenuePeriod':'2026-06-30','secSource':'https://data.sec.gov/a'}}}
    src=FakeSEC([403,403])
    with patch.object(fin.time,'sleep',return_value=None):
        res=fin.build_financials(previous=prior,requests_mod=src,yf=NullYF(),ua='Research real@school.edu')
    row=res['stocks']['CRWD']
    assert row['secStatus']=='cached'
    assert row['revenueYoY']==42.0
    assert row['revenueFiled']=='2026-09-01'


def test_temporary_sec_503_retry_then_success():
    src=FakeSEC([503,{'facts':REVENUE}])
    obj, url=fin.fetch_sec_by_cik(789019,{'User-Agent':'Research user@uni.edu'},src,sleep=lambda t:None)
    assert 'facts' in obj and len(src.urls)==2
    assert url.endswith('CIK0000789019.json')


def test_very_low_unverified_pe_and_tsm_adr_ps_suppressed():
    class Quotes:
        def Ticker(self,t):
            class Q:
                info={'forwardPE':3.32,'priceToSalesTrailing12Months':.37,'marketCap':781179879424}
            return Q()
    for sym in ('MU','TSM'):
        r=fin.try_yahoo(sym,Quotes())
        assert r['forwardPE'] is None
        assert r['yahooPS'] is None
        assert r['valuationWarnings']


SAMPLE_XML=b'''<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:m="http://schemas.microsoft.com/ado/2007/08/dataservices/metadata" xmlns:d="http://schemas.microsoft.com/ado/2007/08/dataservices">
<entry><content><m:properties><d:NEW_DATE>2026-11-18T00:00:00</d:NEW_DATE><d:BC_2YEAR>4.12</d:BC_2YEAR><d:BC_10YEAR>5.11</d:BC_10YEAR></m:properties></content></entry>
<entry><content><m:properties><d:NEW_DATE>2026-11-19T00:00:00</d:NEW_DATE><d:BC_2YEAR>4.16</d:BC_2YEAR><d:BC_10YEAR>5.13</d:BC_10YEAR></m:properties></content></entry>
</feed>'''


def test_treasury_official_xml_namespace_and_values():
    d=rates.parse_treasury_xml(SAMPLE_XML)
    assert d['2026-11-19']==pytest.approx((4.16,5.13))
    assert len(d)==2


def test_treasury_xml_html_is_rejected_not_silently_recorded():
    with pytest.raises((ValueError,Exception)):
        rates.parse_treasury_xml(b'<html><body>Access denied</body></html>')


def test_fred_csv_parses_new_and_old_date_column():
    sample=b'observation_date,DGS2\n2026-11-18,4.12\n2026-11-19,.\n'
    d=rates.parse_fred_csv(sample,'DGS2')
    assert d=={'2026-11-18':4.12}
    with pytest.raises(ValueError):rates.parse_fred_csv(sample,'DGS10')


def test_treasury_fallback_to_current_year_when_previous_year_unavailable():
    def getter(u):
        if '2025' in u:raise TimeoutError('year 2025 network timeout')
        return SAMPLE_XML
    data=rates.get_treasury_years(now=date(2026,11,20),downloader=getter,pause=lambda _:None)
    assert '2026-11-19' in data


def test_atomic_rate_write_validation_does_not_overwrite_good_file(tmp_path):
    target=tmp_path/'rates.csv';target.write_text('original-good-data',encoding='utf-8')
    with pytest.raises(ValueError,match='Too few'):
        rates.write_rates({'2026-11-19':(4.,5.)},path=target,now=date(2026,11,20))
    assert target.read_text()=='original-good-data'
    d={str(date(2026,11,20)-timedelta(days=k)):(4+k*.001,5+k*.001) for k in range(40)}
    latest=rates.write_rates(d,path=target,now=date(2026,11,20))
    assert latest=='2026-11-20'
    assert 'DGS2,DGS10' in target.read_text()


def test_stale_rates_must_be_rejected():
    d={str(date(2026,10,1)-timedelta(days=k)):(4.,5.) for k in range(40)}
    with pytest.raises(ValueError,match='Stale'):
        rates.validate_rates(d,now=date(2026,11,20))


def test_stale_future_rates_must_be_rejected():
    d={str(date(2026,11,21)-timedelta(days=k)):(4.,5.) for k in range(40)}
    with pytest.raises(ValueError,match='Future'):
        rates.validate_rates(d,now=date(2026,11,20))


def test_rate_main_uses_fred_when_official_treasury_down(monkeypatch,tmp_path):
    target=tmp_path/'rates.csv'
    monkeypatch.setattr(rates,'OUT',target)
    monkeypatch.setattr(rates,'get_treasury_years',lambda :(_ for _ in ()).throw(TimeoutError('Treasury down')))
    today=date.today()
    d={(today-timedelta(days=k)).isoformat():(4.1,5.2) for k in range(35)}
    monkeypatch.setattr(rates,'get_fred',lambda :d)
    assert rates.main()==0
    assert target.exists() and 'DGS2,DGS10' in target.read_text()


def test_rate_main_both_offline_preserves_existing_data(monkeypatch,tmp_path):
    target=tmp_path/'rates.csv'; target.write_text('last_verified_rates')
    monkeypatch.setattr(rates,'OUT',target)
    monkeypatch.setattr(rates,'get_treasury_years',lambda :(_ for _ in ()).throw(TimeoutError('down')))
    monkeypatch.setattr(rates,'get_fred',lambda :(_ for _ in ()).throw(TimeoutError('down')))
    assert rates.main()==1
    assert target.read_text()=='last_verified_rates'


def test_sec_403_not_declared_as_official_new_data():
    src=FakeSEC([403,403])
    with patch.object(fin.time,'sleep',return_value=None):
        res=fin.build_financials(requests_mod=src,yf=NullYF(),ua='Team real@school.edu')
    assert all(x['revenueYoY'] is None for x in res['stocks'].values())
    assert sum(x['secStatus']=='ok' for x in res['stocks'].values())==0
