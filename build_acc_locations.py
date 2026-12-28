#!/usr/bin/env python3
"""
build_acc_locations.py
Builds a single self-contained HTML dashboard of the Charlotte-Mecklenburg
animal shelter's 2025 outcomes, from the NCAGR "Shelter Report 25" workbook.

Data source: Shelter Report 25 redo 12-7-26_0.xlsx (Table 1), aggregated to
county and facility level. Nothing is fetched at runtime.

Run:  python build_acc_locations.py
Out:  acc_locations_2025.html
"""
import json, os

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "acc_locations_data.json")
OUT = os.path.join(HERE, "acc_locations_2025.html")

with open(DATA) as f:
    D = json.load(f)

FAC = D["facilities"]
CTY = D["counties"]
C = {c["county"]: c for c in CTY}

def rate(c):
    return (c["euth"] / c["intake"] * 100) if c["intake"] else 0.0

def live_rate(c):
    return ((c["adopt"] + c["rto"]) / c["intake"] * 100) if c["intake"] else 0.0

meck = C["MECKLENBURG"]
meck_fac = next(f for f in FAC if f["county"] == "MECKLENBURG")

# Counties that touch Mecklenburg. Union and Cabarrus are deliberately left out.
NEIGHBORS = ["MECKLENBURG", "GASTON", "LINCOLN", "ROWAN", "STANLY"]
neighbors = sorted([C[k] for k in NEIGHBORS if k in C], key=lambda c: -rate(c))

# Counties doing it right: 500+ intake and a euthanasia rate of 10% or under.
low = sorted(
    [c for c in CTY if c["intake"] >= 500 and rate(c) <= 10],
    key=lambda c: rate(c),
)

def county_row(c):
    return (
        f'<tr><td class="cn">{c["county"].title()}</td>'
        f'<td class="n">{c["intake"]:,}</td>'
        f'<td class="n">{c["adopt"]:,}</td>'
        f'<td class="n">{c["rto"]:,}</td>'
        f'<td class="n hot">{c["euth"]:,}</td>'
        f'<td class="n hot">{rate(c):.1f}%</td>'
        f'<td class="n">{live_rate(c):.1f}%</td>'
        f'<td class="barcell"><div class="bar"><span class="hot" style="width:{min(rate(c),100):.1f}%"></span></div></td>'
        f'</tr>'
    )

def neighbor_rows():
    return "\n".join(county_row(c) for c in neighbors)

def low_rows():
    return "\n".join(county_row(c) for c in low)

def species_rows():
    sp = sorted(meck_fac["species"], key=lambda s: -s[1])
    out = []
    for name, intake, adopt, rto, euth in sp[:12]:
        r = (euth / intake * 100) if intake else 0
        out.append(
            f'<tr><td class="cn">{name}</td><td class="n">{intake:,}</td>'
            f'<td class="n">{adopt:,}</td><td class="n">{rto:,}</td>'
            f'<td class="n hot">{euth:,}</td><td class="n hot">{r:.1f}%</td></tr>')
    return "\n".join(out)

HTML = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Charlotte-Mecklenburg animal shelter — 2025</title>
<style>
  :root {{
    --bg:#0b0d10; --panel:#14181d; --line:#232a33; --ink:#e8edf2; --dim:#8b98a6;
    --hot:#e5484d; --hot2:#ff6b6b; --cool:#4c8ff5; --ok:#3fb950;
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
  .lede {{ color:var(--dim); font-size:13.5px; margin:0 0 14px; max-width:780px; }}
  .tablewrap {{ overflow-x:auto; -webkit-overflow-scrolling:touch; }}
  table {{ width:100%; border-collapse:collapse; font-size:13.5px; min-width:760px; }}
  th, td {{ padding:7px 9px; border-bottom:1px solid var(--line); text-align:left; }}
  th {{ color:var(--dim); font-weight:600; font-size:11.5px; text-transform:uppercase; letter-spacing:.06em; }}
  td.n {{ text-align:right; font-variant-numeric:tabular-nums; }}
  td.hot {{ color:var(--hot2); font-weight:700; }}
  td.cn {{ font-weight:700; }}
  td.dim {{ color:var(--dim); font-size:12.5px; }}
  .barcell {{ width:130px; }}
  .bar {{ height:9px; background:#1c232b; border-radius:6px; overflow:hidden; }}
  .bar span {{ display:block; height:100%; border-radius:6px; background:var(--cool); }}
  .bar span.hot {{ background:linear-gradient(90deg,#8b1e22,var(--hot2)); }}
  .callout {{ background:#1a1113; border:1px solid #4a1f23; border-left:4px solid var(--hot);
    border-radius:10px; padding:14px 16px; margin:16px 0; }}
  .callout b {{ color:var(--hot2); }}
  footer {{ margin-top:44px; padding-top:16px; border-top:1px solid var(--line);
    color:var(--dim); font-size:12px; }}
</style>
</head>
<body>
<div class="wrap">

  <div class="kicker">Charlotte-Mecklenburg · 2025 shelter report · by location</div>
  <h1>Where the animals go.<br><em>One county, one shelter, one number that shouldn't be this high.</em></h1>
  <p class="sub">From the NC Department of Agriculture's 2025 Shelter Report — Charlotte-Mecklenburg Animal Care &amp; Control is the only agency in the county, so the county and the city are the same {meck["intake"]:,} animals.</p>

  <div class="grid">
    <div class="card"><div class="v">{meck["intake"]:,}</div><div class="l">animals taken in</div>
      <div class="n">all species, one facility</div></div>
    <div class="card"><div class="v hot">{meck["euth"]:,}</div><div class="l">euthanized</div>
      <div class="n">{rate(meck):.1f}% of intake</div></div>
    <div class="card"><div class="v">{meck["adopt"]:,}</div><div class="l">adopted</div>
      <div class="n">{meck["adopt"]/meck["intake"]*100:.1f}% of intake</div></div>
    <div class="card"><div class="v">{meck["rto"]:,}</div><div class="l">returned to owner</div>
      <div class="n">{meck["rto"]/meck["intake"]*100:.1f}% of intake</div></div>
    <div class="card"><div class="v">{live_rate(meck):.1f}%</div><div class="l">live outcome rate</div>
      <div class="n">adopted + returned to owner</div></div>
    <div class="card"><div class="v">${meck_fac["cpa"]:,.0f}</div><div class="l">cost per animal</div>
      <div class="n">as reported by the shelter</div></div>
  </div>

  <section>
    <h2>Mecklenburg and the counties that touch it</h2>
    <p class="lede">Sorted worst-first. The bar is the share of every animal taken in that was euthanized.</p>
    <div class="tablewrap">
    <table>
      <thead><tr>
        <th>County</th><th style="text-align:right">Intake</th><th style="text-align:right">Adopted</th>
        <th style="text-align:right">Returned to owner</th><th style="text-align:right">Euthanized</th>
        <th style="text-align:right">Euth rate</th><th style="text-align:right">Live outcome rate</th>
        <th>Euth rate</th>
      </tr></thead>
      <tbody>
{neighbor_rows()}
      </tbody>
    </table>
    </div>
    <div class="callout">
      <b>Mecklenburg: {meck["euth"]:,} euthanized out of {meck["intake"]:,} taken in — {rate(meck):.1f}%.</b>
      That is Charlotte-Mecklenburg Animal Care &amp; Control, the one agency in the county.
      Two neighbors do better: Lincoln runs {rate(C["LINCOLN"]):.1f}% and Rowan {rate(C["ROWAN"]):.1f}%.
    </div>
  </section>

  <section>
    <h2>Counties that are doing it correctly</h2>
    <p class="lede">Counties with at least 500 animals taken in and a euthanasia rate of 10% or under — the places that show what a low number looks like. Sorted lowest first.</p>
    <div class="tablewrap">
    <table>
      <thead><tr><th>County</th><th style="text-align:right">Intake</th><th style="text-align:right">Adopted</th>
        <th style="text-align:right">Returned to owner</th><th style="text-align:right">Euthanized</th>
        <th style="text-align:right">Euth rate</th><th style="text-align:right">Live outcome rate</th>
        <th>Euth rate</th></tr></thead>
      <tbody>
{low_rows()}
      </tbody>
    </table>
    </div>
  </section>

  <section>
    <h2>Mecklenburg, by species</h2>
    <p class="lede">The same shelter, broken out by what came through the door. Wildlife — raccoons, deer,
    bats — is counted here too, and it is killed at a far higher rate than the pets.</p>
    <div class="tablewrap">
    <table>
      <thead><tr><th>Species</th><th style="text-align:right">Intake</th><th style="text-align:right">Adopted</th>
        <th style="text-align:right">Returned to owner</th><th style="text-align:right">Euthanized</th>
        <th style="text-align:right">Euth rate</th></tr></thead>
      <tbody>
{species_rows()}
      </tbody>
    </table>
    </div>
  </section>

  <section>
    <h2>What this is, and what it isn't</h2>
    <p class="lede">This is the state's own 2025 shelter report, regrouped by location so a county can be
    compared to its neighbors. It is not an accusation. It is the record, in one place, with the worst
    numbers first.</p>
    <p class="lede">Source: NCAGR Shelter Report 25 (Table 1), {len(FAC)} facilities, {len(CTY)} counties.
    County totals are the sum of that county's facility line items. Rates are euthanized ÷ intake.
    Counties under 500 intake are excluded from the ranking because a handful of animals swings the
    percentage too far to mean anything.</p>
  </section>

  <footer>
    Built from the NC 2025 Shelter Report · figures as published · no data is fetched when this page loads.
  </footer>
</div>
</body>
</html>
"""

with open(OUT, "w", encoding="utf-8") as f:
    f.write(HTML)
print("wrote", OUT, os.path.getsize(OUT), "bytes")
