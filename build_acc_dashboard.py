#!/usr/bin/env python3
"""
build_acc_dashboard.py
Builds a single self-contained HTML dashboard of Charlotte-Mecklenburg
Animal Care & Control 2025 monthly outcome data ("By the Numbers").

Data source: 12 monthly JPGs published by ACC, transcribed and verified
against each sheet's printed totals. Nothing is fetched at runtime.

Run:  python build_acc_dashboard.py
Out:  acc_dashboard_2025.html
"""
import json, os

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "acc_dash_data.json")
OUT = os.path.join(HERE, "acc_dashboard_2025.html")

with open(DATA) as f:
    D = json.load(f)

LI = {int(k): v for k, v in D["lineitems"].items()}
MO = {int(k): v for k, v in D["monthly"].items()}
CH = D["checks"]

MONTHS = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"]

# ---- headline aggregates -------------------------------------------------
tot = {k: sum(LI[m][k] for m in LI) for k in
       ["adoption","rto","trans","field","other","died","lost","euth","ore","live","nonlive","total"]}
intake = sum(MO[m]["intake"] for m in MO)
begin_jan = MO[1]["begin"]
ending_dec = MO[12]["ending"]
nonlive_share = tot["nonlive"] / tot["total"] * 100
euth_share = tot["euth"] / tot["nonlive"] * 100
peak = max(LI, key=lambda m: LI[m]["euth"])
low = min(LI, key=lambda m: LI[m]["euth"])
peak_stock = max(MO, key=lambda m: MO[m]["ending"])
failed = [c for c in CH if not c["ok"]]

# ---- helpers -------------------------------------------------------------
def bar(v, vmax, cls="b"):
    w = 0 if vmax == 0 else (v / vmax) * 100
    return f'<div class="bar"><span class="{cls}" style="width:{w:.1f}%"></span></div>'

def rows():
    vmax = max(LI[m]["euth"] for m in LI)
    out = []
    for m in range(1, 13):
        d = LI[m]
        out.append(
            f'<tr><td class="mo">{MONTHS[m-1]}</td>'
            f'<td class="n">{d["adoption"]:,}</td>'
            f'<td class="n">{d["rto"]:,}</td>'
            f'<td class="n">{d["trans"]:,}</td>'
            f'<td class="n">{d["died"]:,}</td>'
            f'<td class="n">{d["lost"]:,}</td>'
            f'<td class="n hot">{d["euth"]:,}</td>'
            f'<td class="n">{d["ore"]:,}</td>'
            f'<td class="n">{d["total"]:,}</td>'
            f'<td class="barcell">{bar(d["euth"], vmax, "hot")}</td></tr>')
    return "\n".join(out)

def check_rows():
    out = []
    for c in CH:
        flag = "ok" if c["ok"] else "bad"
        out.append(f'<tr class="{flag}"><td>{MONTHS[c["month"]-1]}</td>'
                   f'<td>{c["check_name"]}</td>'
                   f'<td>{"pass" if c["ok"] else "FAIL"}</td>'
                   f'<td class="detail">{c["detail"]}</td></tr>')
    return "\n".join(out)

def month_bars():
    vmax = max(MO[m]["intake"] for m in MO)
    out = []
    for m in range(1, 13):
        d = MO[m]
        out.append(
            f'<div class="mrow"><span class="mlabel">{MONTHS[m-1]}</span>'
            f'<div class="mbars">'
            f'<div class="mbar"><i class="intake" style="width:{d["intake"]/vmax*100:.1f}%"></i>'
            f'<b>{d["intake"]:,}</b></div>'
            f'<div class="mbar"><i class="live" style="width:{d["live"]/vmax*100:.1f}%"></i>'
            f'<b>{d["live"]:,}</b></div>'
            f'<div class="mbar"><i class="dead" style="width:{d["nonlive"]/vmax*100:.1f}%"></i>'
            f'<b>{d["nonlive"]:,}</b></div>'
            f'</div></div>')
    return "\n".join(out)

HTML = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Charlotte-Mecklenburg Animal Care &amp; Control — 2025 by the numbers</title>
<style>
  :root {{
    --bg:#0b0d10; --panel:#14181d; --line:#232a33; --ink:#e8edf2; --dim:#8b98a6;
    --hot:#e5484d; --hot2:#ff6b6b; --warm:#f2a33c; --cool:#4c8ff5; --ok:#3fb950;
  }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; background:var(--bg); color:var(--ink);
    font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif; }}
  .wrap {{ max-width:1180px; margin:0 auto; padding:28px 20px 80px; }}
  h1 {{ font-size:clamp(28px,4.4vw,46px); line-height:1.05; margin:0 0 6px; letter-spacing:-.02em; }}
  h1 em {{ font-style:normal; color:var(--hot2); }}
  .sub {{ color:var(--dim); font-size:14px; margin:0 0 26px; }}
  .kicker {{ color:var(--hot2); font-weight:700; letter-spacing:.14em; text-transform:uppercase;
    font-size:11px; margin-bottom:10px; }}
  .grid {{ display:grid; gap:14px; grid-template-columns:repeat(auto-fit,minmax(180px,1fr)); margin:22px 0 30px; }}
  .card {{ background:var(--panel); border:1px solid var(--line); border-radius:12px; padding:16px 18px; }}
  .card .v {{ font-size:34px; font-weight:800; letter-spacing:-.02em; line-height:1; }}
  .card .v.hot {{ color:var(--hot2); }}
  .card .l {{ color:var(--dim); font-size:12.5px; margin-top:7px; }}
  .card .n {{ color:var(--dim); font-size:11.5px; margin-top:3px; }}
  section {{ margin:34px 0 0; }}
  h2 {{ font-size:19px; margin:0 0 4px; letter-spacing:-.01em; }}
  .lede {{ color:var(--dim); font-size:13.5px; margin:0 0 14px; max-width:760px; }}
  .tablewrap {{ overflow-x:auto; -webkit-overflow-scrolling:touch; }}
  table {{ width:100%; border-collapse:collapse; font-size:13.5px; min-width:760px; }}
  th, td {{ padding:7px 9px; border-bottom:1px solid var(--line); text-align:left; }}
  th {{ color:var(--dim); font-weight:600; font-size:11.5px; text-transform:uppercase; letter-spacing:.06em; }}
  td.n {{ text-align:right; font-variant-numeric:tabular-nums; }}
  td.hot {{ color:var(--hot2); font-weight:700; }}
  td.mo {{ font-weight:700; }}
  .barcell {{ width:150px; }}
  .bar {{ height:9px; background:#1c232b; border-radius:6px; overflow:hidden; }}
  .bar span {{ display:block; height:100%; border-radius:6px; background:var(--cool); }}
  .bar span.hot {{ background:linear-gradient(90deg,#8b1e22,var(--hot2)); }}
  .mrow {{ display:flex; align-items:center; gap:12px; margin:5px 0; }}
  .mlabel {{ width:34px; color:var(--dim); font-size:12px; }}
  .mbars {{ flex:1; }}
  .mbar {{ display:flex; align-items:center; gap:8px; height:15px; }}
  .mbar i {{ display:block; height:8px; border-radius:4px; }}
  .mbar i.intake {{ background:#2b3644; }}
  .mbar i.live {{ background:#2f6f4f; }}
  .mbar i.dead {{ background:var(--hot); }}
  .mbar b {{ font-size:10.5px; color:var(--dim); font-variant-numeric:tabular-nums; }}
  .legend {{ display:flex; gap:16px; color:var(--dim); font-size:12px; margin:8px 0 14px; }}
  .legend i {{ display:inline-block; width:10px; height:10px; border-radius:3px; margin-right:5px; }}
  .callout {{ background:#1a1113; border:1px solid #4a1f23; border-left:4px solid var(--hot);
    border-radius:10px; padding:14px 16px; margin:16px 0; }}
  .callout b {{ color:var(--hot2); }}
  tr.bad td {{ color:#ffb4b4; }}
  tr.bad td:nth-child(3) {{ font-weight:800; color:var(--hot2); }}
  tr.ok td {{ color:var(--dim); }}
  .detail {{ font-size:12px; color:var(--dim); }}
  footer {{ margin-top:44px; padding-top:16px; border-top:1px solid var(--line);
    color:var(--dim); font-size:12px; }}
  .big {{ font-size:15px; }}
</style>
</head>
<body>
<div class="wrap">

  <div class="kicker">Charlotte-Mecklenburg Animal Care &amp; Control · 2025</div>
  <h1>By the numbers.<br><em>Every number is a cage that emptied one way or another.</em></h1>
  <p class="sub">Twelve monthly "By the Numbers" sheets, transcribed line by line and checked against the
  agency's own printed totals. Nothing here is estimated. Where the sheets contradict themselves, it is shown.</p>

  <div class="grid">
    <div class="card"><div class="v">{intake:,}</div><div class="l">animals taken in during 2025</div>
      <div class="n">sum of the 12 monthly intake totals</div></div>
    <div class="card"><div class="v hot">{tot["euth"]:,}</div><div class="l">killed by shelter euthanasia</div>
      <div class="n">{euth_share:.1f}% of every non-live outcome</div></div>
    <div class="card"><div class="v hot">{tot["nonlive"]:,}</div><div class="l">animals who did not leave alive</div>
      <div class="n">{nonlive_share:.1f}% of all outcomes</div></div>
    <div class="card"><div class="v">{tot["adoption"]:,}</div><div class="l">adopted</div>
      <div class="n">{tot["adoption"]/tot["total"]*100:.1f}% of all outcomes</div></div>
    <div class="card"><div class="v">{peak_stock:,}</div><div class="l">animals in the building, end of {MONTHS[peak_stock-1]}</div>
      <div class="n">highest ending count of the year</div></div>
    <div class="card"><div class="v hot">{len(failed)}</div><div class="l">failed checks in the agency's own sheets</div>
      <div class="n">of {len(CH)} balance and chain checks</div></div>
  </div>

  <section>
    <h2>Where the animals went</h2>
    <p class="lede">All 12 months, ALL Animals column. The red column is shelter euthanasia — the single
    largest non-live outcome in every month of the year.</p>
    <div class="tablewrap">
    <table>
      <thead><tr>
        <th>Month</th><th style="text-align:right">Adopted</th><th style="text-align:right">Returned to owner</th>
        <th style="text-align:right">Transferred out</th><th style="text-align:right">Died in care</th>
        <th style="text-align:right">Lost in care</th><th style="text-align:right">Shelter euthanasia</th>
        <th style="text-align:right">Owner-requested euth</th><th style="text-align:right">Total outcomes</th>
        <th>Euthanasia</th>
      </tr></thead>
      <tbody>
{rows()}
      </tbody>
    </table>
    </div>
    <div class="callout">
      <b>{tot["euth"]:,} animals were euthanized by the shelter in 2025.</b>
      That is {tot["euth"]/12:.0f} a month, {tot["euth"]/365:.1f} a day, every day, for a year.
      Another {tot["ore"]:,} were killed at an owner's request and {tot["died"]:,} died in care.
      {tot["lost"]:,} were simply lost inside the system.
    </div>
  </section>

  <section>
    <h2>In, out, and dead</h2>
    <p class="lede">Each month: animals taken in (grey), animals who left alive (green), animals who did not
    (red). The gap between intake and live outcomes is the part nobody adopts.</p>
    <div class="legend">
      <span><i style="background:#2b3644"></i>Intake</span>
      <span><i style="background:#2f6f4f"></i>Live outcomes</span>
      <span><i style="background:var(--hot)"></i>Non-live outcomes</span>
    </div>
{month_bars()}
  </section>

  <section>
    <h2>What the agency's own sheets get wrong</h2>
    <p class="lede">Every monthly sheet carries a beginning count, an intake total, an outcomes total and an
    ending count. They should balance, and each month's beginning should equal the prior month's ending.
    They don't, {len(failed)} times out of {len(CH)}.</p>
    <div class="tablewrap">
    <table>
      <thead><tr><th>Month</th><th>Check</th><th>Result</th><th>Detail</th></tr></thead>
      <tbody>
{check_rows()}
      </tbody>
    </table>
    </div>
    <div class="callout">
      <b>The books don't close.</b> February's balance is off by 16 animals, and the ending-to-beginning
      chain breaks in 9 of 11 month boundaries. These are the agency's published numbers, not ours —
      we flag them rather than fix them.
    </div>
  </section>

  <section>
    <h2>What this is, and what it isn't</h2>
    <p class="lede big">This is a transcription of what Charlotte-Mecklenburg Animal Care &amp; Control
    published about its own year. It is not an accusation and not a defense. It is the record, laid out
    so the numbers can be read in one place.</p>
    <p class="lede">Sources: 12 monthly "By the Numbers" PDFs/JPGs, January–December 2025. Line items were
    read from each sheet and reconciled to the sheet's printed totals; the reconciliation is the table above.
    Where a sheet's internal arithmetic fails, the sheet is quoted as published.</p>
  </section>

  <footer>
    Built from ACC monthly sheets · 2025 · figures as published by the agency ·
    no data is fetched when this page loads.
  </footer>
</div>
</body>
</html>
"""

with open(OUT, "w", encoding="utf-8") as f:
    f.write(HTML)
print("wrote", OUT, os.path.getsize(OUT), "bytes")
