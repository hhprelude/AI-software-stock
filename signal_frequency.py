#!/usr/bin/env python3
"""IGV/SMH 2027 hypothesis: retrospective *signal-frequency* diagnostic.

Input: 3.0/3.0.1 data/ai_prices.csv with Date,Ticker,AdjClose,Close,Volume.
No network/API calls, no future returns, no trade decisions, no parameter fitting.
The last calendar week is excluded if data ends before Friday by default.
"""
from __future__ import annotations
import argparse
import csv
import hashlib
import json
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from pathlib import Path

TICKERS = ("IGV", "SMH", "SPY")
MAP = {1: "강화", -1: "약화", 0: "중립", None: "자료부족"}


def load(path: Path):
    raw = path.read_bytes()
    if not raw:
        raise ValueError("Empty input CSV")
    h = hashlib.sha256(raw).hexdigest()
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        req = {"Date", "Ticker", "AdjClose"}
        if not req.issubset(reader.fieldnames or []):
            raise ValueError(f"Expected CSV columns {sorted(req)}")
        values: dict[str, dict[date, float]] = {t: {} for t in TICKERS}
        for row in reader:
            t = (row.get("Ticker") or "").strip().upper()
            if t not in TICKERS:
                continue
            d = date.fromisoformat((row.get("Date") or "").strip())
            try:
                p = float(row["AdjClose"])
            except (TypeError, ValueError) as e:
                raise ValueError(f"Bad AdjClose for {t} {d}") from e
            if not (0 < p < 1e12):
                raise ValueError(f"Invalid AdjClose for {t} {d}: {p}")
            if d in values[t]:
                raise ValueError(f"Duplicate {t} {d}")
            values[t][d] = p
    dates = sorted(values["SPY"])
    if len(dates) < 260:
        raise ValueError("Need >= 260 SPY trading sessions for the frequency diagnostic")
    # SPY calendar is canonical; missing ETF prices are NEVER forward-filled.
    seq = {t: [values[t].get(d) for d in dates] for t in TICKERS}
    coverage = {t: {"present": sum(x is not None for x in seq[t]),
                    "required": len(dates),
                    "pct": round(100 * sum(x is not None for x in seq[t]) / len(dates), 3)} for t in TICKERS}
    # Missing dates in historical universe can be a provider fault; do not silently
    # shift 200-session windows by intersecting away missing days.
    if any(coverage[t]["pct"] < 98 for t in TICKERS):
        raise ValueError(f"ETF adjusted-price coverage <98%: {coverage}")
    return dates, seq, h, coverage


def rolling_sma(arr, i, n):
    if i < n - 1:
        return None
    part = arr[i - n + 1:i + 1]
    if any(x is None for x in part):
        return None
    return sum(part) / n


def sign_versus_ma(value, ma):
    if value is None or ma is None:
        return None
    return 1 if value > ma else (-1 if value < ma else 0)


def build_weeks(dates, seq, c_threshold_pp=3.0, include_last_partial=False):
    # One observation per ISO week: last existing U.S. session from SPY calendar.
    weekly_indices = {}
    for i, d in enumerate(dates):
        iso = d.isocalendar()
        weekly_indices[(iso.year, iso.week)] = i
    indices = sorted(weekly_indices.values())
    if indices and dates[indices[-1]].weekday() < 4 and not include_last_partial:
        indices = indices[:-1]
    ratio = [(a / b if a is not None and b is not None and b > 0 else None)
             for a, b in zip(seq["IGV"], seq["SMH"])]
    ra = [sign_versus_ma(ratio[i], rolling_sma(ratio, i, 200)) for i in indices]
    rb = [sign_versus_ma(seq["IGV"][i], rolling_sma(seq["IGV"], i, 200)) for i in indices]
    rows = []
    for j, i in enumerate(indices):
        d = dates[i]
        # A and B require four consecutive weekly observations, including this week.
        def last_four(vals):
            if j < 3 or any(v is None for v in vals[j-3:j+1]):
                return None
            z = vals[j-3:j+1]
            if all(v == 1 for v in z):
                return 1
            if all(v == -1 for v in z):
                return -1
            return 0
        A, B = last_four(ra), last_four(rb)
        c = None
        if i >= 60 and all(seq[t][k] is not None for t in ("IGV", "SPY") for k in (i, i-60)):
            igv = (seq["IGV"][i] / seq["IGV"][i-60] - 1) * 100
            spy = (seq["SPY"][i] / seq["SPY"][i-60] - 1) * 100
            dpp = igv - spy
            c = 1 if dpp >= c_threshold_pp else (-1 if dpp <= -c_threshold_pp else 0)
        else:
            dpp = None
        if A is None:
            combined = None
        elif A == 1 and (B == 1 or c == 1):
            combined = 1
        elif A == -1 and (B == -1 or c == -1):
            combined = -1
        elif B is None and c is None:
            combined = None
        else:
            combined = 0
        rows.append({"date": d.isoformat(), "A": A, "B": B, "C": c,
                     "IGV_minus_SPY_60d_pp": round(dpp, 4) if dpp is not None else None,
                     "combined": combined})
    return rows


def sequences(rows, field):
    """Consecutive nonmissing segments, null values interrupt runs."""
    runs = []
    prev, start = None, None
    for r in rows:
        v = r[field]
        if v is None:
            if start is not None:
                runs.append({"state": MAP[prev], "start": start, "end": last,
                             "weeks": n})
                start = None
            prev = None
            continue
        if start is None or v != prev:
            if start is not None:
                runs.append({"state": MAP[prev], "start": start, "end": last,
                             "weeks": n})
            start, prev, n = r["date"], v, 0
        n += 1
        last = r["date"]
    if start is not None:
        runs.append({"state": MAP[prev], "start": start, "end": last, "weeks": n})
    return runs


def field_summary(rows, field):
    vals = [r[field] for r in rows]
    known = [v for v in vals if v is not None]
    cnt = Counter(known)
    runs = sequences(rows, field)
    transitions = 0
    direct_reversals = 0
    year_transitions = defaultdict(int)
    month_transitions = defaultdict(int)
    for i in range(1, len(rows)):
        a, b = rows[i-1][field], rows[i][field]
        if a is not None and b is not None and a != b:
            transitions += 1
            year_transitions[rows[i]["date"][:4]] += 1
            month_transitions[rows[i]["date"][:7]] += 1
            if a * b == -1:
                direct_reversals += 1
    known_years = sorted({r["date"][:4] for r in rows if r[field] is not None})
    known_months = sorted({r["date"][:7] for r in rows if r[field] is not None})
    year_week_counts = Counter(r["date"][:4] for r in rows if r[field] is not None)
    return {"weeks_with_signal":len(known), "weeks_missing":len(vals)-len(known),
            "year_weeks_with_signal":dict(sorted(year_week_counts.items())),
            "state_weeks":{MAP[k]:cnt[k] for k in (1,0,-1)},
            "active_pct":round(100*(cnt[1]+cnt[-1])/len(known),2) if known else None,
            "state_transitions":transitions, "direct_reversals":direct_reversals,
            "year_transitions":{y:year_transitions[y] for y in known_years},
            "month_transitions":{m:month_transitions[m] for m in known_months},
            "runs":runs,
            "longest_neutral_weeks":max((run["weeks"] for run in runs if run["state"]=="중립"),default=0),
            "avg_non_neutral_run_weeks": round(sum(run["weeks"] for run in runs if run["state"]!="중립")/
                                               max(1,sum(run["state"]!="중립" for run in runs)),2)}


def diagnose(rows, max_annual_transitions=8, max_neutral_weeks=52):
    combined = field_summary(rows,"combined")
    per_year = combined["year_transitions"]
    # This is a descriptive usability check, not a validation of predictive accuracy.
    return {"churn_warning_years": [y for y,n in per_year.items() if n>max_annual_transitions],
            "long_neutral_warning": combined["longest_neutral_weeks"]>=max_neutral_weeks,
            "descriptive_limits_not_optimized": {
                "max_transitions_per_calendar_year": max_annual_transitions,
                "max_neutral_run_weeks":max_neutral_weeks},
            "NOT_A_TRADING_SIGNAL":True}


def run(input_path, out_dir, c_threshold_pp=3.0, include_last_partial=False):
    input_path=Path(input_path)
    dates,seq,digest,coverage=load(input_path)
    weeks=build_weeks(dates,seq,c_threshold_pp,include_last_partial)
    report={"name":"ETF signal frequency / descriptive only",
            "created_UTC":datetime.now(timezone.utc).isoformat(),
            "input_name":input_path.name,"input_SHA256":digest,
            "coverage":coverage,
            "parameters":{"A_ratio_MA_sessions":200,"A_consecutive_weeks":4,
                          "B_IGV_MA_sessions":200,"B_consecutive_weeks":4,
                          "C_IGV_vs_SPY_return_sessions":60,
                          "C_threshold_pp":c_threshold_pp,
                          "combined":"A same direction AND (B or C same direction)",
                          "weekly_last_trading_session":True,
                          "exclude_unfinished_final_week":not include_last_partial},
            "range":{"first_market_date":dates[0].isoformat(),
                     "last_market_date":dates[-1].isoformat(),
                     "first_week":weeks[0]["date"] if weeks else None,
                     "last_week":weeks[-1]["date"] if weeks else None},
            "frequency":{f:field_summary(weeks,f) for f in ("A","B","C","combined")},
            "diagnostic":diagnose(weeks),
            "scope":"NO forward returns, NO performance optimization, NO validated trading signals"}
    out_dir=Path(out_dir)
    out_dir.mkdir(parents=True,exist_ok=True)
    with (out_dir/"signal_frequency_report.json").open("w",encoding="utf-8") as f:
        json.dump(report,f,ensure_ascii=False,indent=2)
    with (out_dir/"weekly_signals.csv").open("w",encoding="utf-8",newline="") as f:
        w=csv.writer(f)
        w.writerow(["Date","A","B","C","IGV_minus_SPY_60d_pp","Combined"])
        for row in weeks:
            w.writerow([row["date"], MAP[row["A"]], MAP[row["B"]], MAP[row["C"]],
                        row["IGV_minus_SPY_60d_pp"],MAP[row["combined"]]])
    print(f"Source SHA256: {digest}; dates {dates[0]} .. {dates[-1]}")
    print("ETF coverage:",coverage)
    print("Weekly signal rows:",len(weeks))
    for fld in ("A","B","C","combined"):
        s=report["frequency"][fld]
        print(f" {fld}: available={s['weeks_with_signal']} active={s['active_pct']}% "
              f"switches={s['state_transitions']} reversals={s['direct_reversals']} "
              f"max neutral={s['longest_neutral_weeks']} weeks")
        print("   annual state transitions:",s["year_transitions"])
    print("Outputs:",out_dir/"weekly_signals.csv",out_dir/"signal_frequency_report.json")
    return report


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--prices",default="data/ai_prices.csv")
    p.add_argument("--out-dir",default="signal_frequency_output")
    p.add_argument("--c-threshold-pp",type=float,default=3.0)
    p.add_argument("--include-last-partial-week",action="store_true")
    args=p.parse_args()
    if not (0 < args.c_threshold_pp <= 100):
        p.error("C threshold must be >0 and <=100 percent points")
    try:
        run(args.prices,args.out_dir,args.c_threshold_pp,args.include_last_partial_week)
    except Exception as e:
        p.exit(2,f"Signal frequency diagnostic FAILED: {e}\n")

if __name__=="__main__":
    main()
