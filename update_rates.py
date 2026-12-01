#!/usr/bin/env python3
"""Optional US 2Y/10Y Treasury par yields, with independently validated sources.

Primary: official US Treasury XML yield-curve feed (same CMT concept as DGS2/DGS10).
Fallback: FRED DGS2/DGS10 CSV. Neither needs a personal API key.
Failures never replace an existing rate file with fake/empty observations.
"""
from __future__ import annotations

import csv
import io
import os
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timezone
from pathlib import Path

OUT = Path(__file__).resolve().parent / 'data' / 'us_treasury_latest.csv'
USER_AGENT = 'AI-Investment-Radar/3.1 (personal research, public Treasury data)'
XML_BASE = 'https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml'
FRED_BASE = 'https://fred.stlouisfed.org/graph/fredgraph.csv'


def get_bytes(url, timeout=10):
    request=urllib.request.Request(url,headers={'User-Agent':USER_AGENT,'Accept':'application/xml,text/csv,*/*'})
    with urllib.request.urlopen(request,timeout=timeout) as rsp:
        return rsp.read()


def tag_local(x):
    return x.rsplit('}',1)[-1].split(':')[-1].upper()


def parse_treasury_xml(raw):
    """Read Atom/m:properties/d:NEW_DATE + BC_2YEAR/BC_10YEAR, namespace agnostic.

    Reject HTML/error payloads, empty tags, and implausible rates. Output date->(2y,10y).
    """
    root=ET.fromstring(raw)
    result={}
    for entry in root.iter():
        if tag_local(entry.tag)!='ENTRY':continue
        fields={tag_local(el.tag):(el.text or '').strip() for el in entry.iter()}
        daytxt=fields.get('NEW_DATE') or fields.get('DATE')
        y2txt=fields.get('BC_2YEAR') or fields.get('BC_2YR')
        y10txt=fields.get('BC_10YEAR') or fields.get('BC_10YR')
        if not daytxt or not y2txt or not y10txt:continue
        try:
            d=date.fromisoformat(daytxt[:10])
            a=float(y2txt); b=float(y10txt)
            if -3.0 <= a<=25.0 and -3.0 <= b<=25.0:
                result[d.isoformat()]=(a,b)
        except (ValueError,TypeError):continue
    if not result:raise ValueError('Treasury XML had no validated 2Y/10Y observations')
    return result


def parse_fred_csv(raw, sid):
    try:src=raw.decode('utf-8-sig')
    except UnicodeDecodeError as exc:raise ValueError('Invalid FRED CSV encoding') from exc
    reader=csv.DictReader(io.StringIO(src))
    if sid not in (reader.fieldnames or []):raise ValueError(f'Missing {sid} FRED column')
    dates={}
    for row in reader:
        d=row.get('observation_date') or row.get('DATE') or ''
        v=row.get(sid) or ''
        if not v or v=='.':continue
        try:
            parsed=date.fromisoformat(d)
            val=float(v)
            if -3 <=val<=25:dates[parsed.isoformat()]=val
        except (ValueError,TypeError):continue
    if not dates:raise ValueError(f'FRED {sid} returned no valid observations')
    return dates


def get_treasury_years(now=None, downloader=get_bytes, pause=time.sleep):
    yr=(now or datetime.now(timezone.utc).date()).year
    records={}
    # Two yearly requests give enough history for >=20 observation comparisons.
    errors=[]
    for year in (yr-1,yr):
        url=f'{XML_BASE}?data=daily_treasury_yield_curve&field_tdr_date_value={year}'
        try:
            raw=downloader(url)
            records.update(parse_treasury_xml(raw))
        except Exception as exc:
            errors.append(f'{year}: {type(exc).__name__}: {str(exc)[:90]}')
        pause(.2)
    if not records:
        raise RuntimeError('Official Treasury requests both failed: '+'; '.join(errors))
    return records


def get_fred(now=None, downloader=get_bytes):
    yr=(now or datetime.now(timezone.utc).date()).year
    result={}
    for sid in ('DGS2','DGS10'):
        u=f'{FRED_BASE}?id={sid}&cosd={yr-2}-01-01'
        result[sid]=parse_fred_csv(downloader(u),sid)
    shared=set(result['DGS2']) & set(result['DGS10'])
    return {d:(result['DGS2'][d],result['DGS10'][d]) for d in shared}


def validate_rates(rows,now=None):
    now=now or datetime.now(timezone.utc).date()
    if len(rows)<20:raise ValueError(f'Too few common Treasury observations: {len(rows)}')
    ordered=sorted(rows)
    if ordered[-1]>now.isoformat():raise ValueError('Future-dated Treasury observation')
    age=(now-date.fromisoformat(ordered[-1])).days
    if age>15:raise ValueError(f'Stale Treasury rates: {ordered[-1]} ({age} calendar days)')
    for d,(y2,y10) in rows.items():
        if not (-3<=y2<=25 and -3<=y10<=25):
            raise ValueError(f'Bad rate for {d}')
    return ordered[-320:]


def write_rates(rows,path=None,now=None,source="Unknown"):
    path=path if path is not None else OUT
    dates=validate_rates(rows,now=now)
    path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_suffix('.tmp')
    try:
        with temp.open('w',newline='',encoding='utf-8') as f:
            w=csv.writer(f)
            w.writerow(['Date','DGS2','DGS10','Source'])
            for d in dates:
                a,b=rows[d]
                w.writerow([d,f'{a:.3f}',f'{b:.3f}',source])
        os.replace(temp,path)
    finally:
        if temp.exists():temp.unlink()
    return dates[-1]


def main():
    attempts=[]
    for name,getter in [('U.S. Treasury official XML',get_treasury_years),('FRED H.15 CSV',get_fred)]:
        try:
            data=getter()
            latest=write_rates(data,source=name)
            print(f'RATES OK: {name}; {len(data)} validated points; latest {latest}',flush=True)
            return 0
        except Exception as exc:
            attempts.append(f'{name}: {type(exc).__name__}: {str(exc)[:160]}')
    print('RATES UNAVAILABLE: '+' | '.join(attempts)+'; previous rate file kept unchanged',file=sys.stderr)
    return 1

if __name__=='__main__':raise SystemExit(main())
