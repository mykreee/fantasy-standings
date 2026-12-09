"""Pulls ESPN fantasy basketball data and builds site/index.html:
an Overall tab plus one tab per matchup week (8-cat head-to-head)."""
import os
import sys
import html
import datetime
from pathlib import Path
from espn_api.basketball import League

LEAGUE_ID = int(os.environ["LEAGUE_ID"])
YEAR = int(os.environ.get("YEAR", "2027"))  # ESPN uses the season's END year (2026-27 = 2027)
ESPN_S2 = os.environ.get("ESPN_S2") or None  # only needed for private leagues
SWID = os.environ.get("SWID") or None

# (display name, possible ESPN stat keys)
CATS = [
    ("PTS", ["PTS"]), ("REB", ["REB"]), ("AST", ["AST"]), ("STL", ["STL"]),
    ("BLK", ["BLK"]), ("3PM", ["3PM", "3PTM"]), ("FG%", ["FG%"]), ("FT%", ["FT%"]),
]
PCT = {"FG%", "FT%"}


def get_stat(stats, keys):
    for k in keys:
        if k in stats:
            v = stats[k]
            if isinstance(v, dict):
                v = v.get("value")
            try:
                return float(v)
            except (TypeError, ValueError):
                return None
    return None


def get_result(stats, keys):
    for k in keys:
        v = stats.get(k)
        if isinstance(v, dict) and v.get("result") in ("WIN", "LOSS", "TIE"):
            return v["result"]
    return None


def fmt(cat, v):
    if v is None:
        return "–"
    if cat in PCT:
        return f"{v * 100:.1f}%" if v <= 1.0 else f"{v:.1f}%"
    return f"{v:,.0f}"


def rec(w, l, t):
    return f"{w}-{l}" + (f"-{t}" if t else "")


def get_week(league, p):
    """Returns a list of per-team rows for matchup period p, or None."""
    try:
        boxes = league.box_scores(matchup_period=p)
    except Exception as e:
        print(f"Week {p}: could not load ({e})")
        return None
    rows = []
    for b in boxes:
        home, away = b.home_team, b.away_team
        if not hasattr(home, "team_name") or not hasattr(away, "team_name"):
            continue  # bye week
        for me, opp, stats in ((home, away, b.home_stats), (away, home, b.away_stats)):
            stats = stats or {}
            vals = {c: get_stat(stats, k) for c, k in CATS}
            res = {c: get_result(stats, k) for c, k in CATS}
            rows.append({
                "name": me.team_name, "opp": opp.team_name, "vals": vals, "res": res,
                "w": sum(1 for r in res.values() if r == "WIN"),
                "l": sum(1 for r in res.values() if r == "LOSS"),
                "t": sum(1 for r in res.values() if r == "TIE"),
            })
    if not rows or all(v is None for r in rows for v in r["vals"].values()):
        return None
    rows.sort(key=lambda r: (-(r["w"] - r["l"]), -r["w"]))
    return rows


def week_table(rows):
    head = "".join(f"<th>{c}</th>" for c, _ in CATS)
    body = ""
    for r in rows:
        cells = ""
        for c, _ in CATS:
            cls = {"WIN": "win", "LOSS": "loss", "TIE": "tie"}.get(r["res"][c], "")
            cells += f'<td class="{cls}" data-v="{r["vals"][c] or 0}">{fmt(c, r["vals"][c])}</td>'
        body += (f'<tr><td class="name">{html.escape(r["name"])}</td>'
                 f'<td class="name">{html.escape(r["opp"])}</td>'
                 f'<td data-v="{r["w"] - r["l"]}"><b>{rec(r["w"], r["l"], r["t"])}</b></td>{cells}</tr>')
    return (f'<div class="wrap"><table class="sortable"><thead><tr><th>Team</th><th>Opponent</th>'
            f'<th>Cats</th>{head}</tr></thead><tbody>{body}</tbody></table></div>')


def main():
    league = League(league_id=LEAGUE_ID, year=YEAR, espn_s2=ESPN_S2, swid=SWID)
    current = (getattr(league, "currentMatchupPeriod", None)
               or getattr(league, "current_week", None) or 1)

    # ---- weekly data ----
    weeks = {}
    for p in range(1, int(current) + 1):
        data = get_week(league, p)
        if data:
            weeks[p] = data

    # cumulative category record per team
    cum = {}
    for rows in weeks.values():
        for r in rows:
            c = cum.setdefault(r["name"], [0, 0, 0])
            c[0] += r["w"]; c[1] += r["l"]; c[2] += r["t"]

    # ---- overall (season totals) ----
    teams = []
    for t in league.teams:
        stats = getattr(t, "stats", None) or {}
        teams.append({
            "name": t.team_name, "w": t.wins, "l": t.losses, "t": getattr(t, "ties", 0),
            "vals": {c: get_stat(stats, k) for c, k in CATS},
        })
    if all(v is None for r in teams for v in r["vals"].values()):
        first = getattr(league.teams[0], "stats", None) or {}
        print("No season stats found. Stat keys on first team:", sorted(first.keys()))
        sys.exit(1)

    n = len(teams)
    for c, _ in CATS:
        for r in teams:
            mine = r["vals"][c] if r["vals"][c] is not None else float("-inf")
            better = sum(1 for o in teams
                         if (o["vals"][c] if o["vals"][c] is not None else float("-inf")) > mine)
            r.setdefault("ranks", {})[c] = better + 1
    for r in teams:
        r["score"] = sum(n - rk + 1 for rk in r["ranks"].values())
        r["cat"] = cum.get(r["name"], [0, 0, 0])
    teams.sort(key=lambda r: (-r["score"], -r["w"]))

    head = "".join(f"<th>{c}</th>" for c, _ in CATS)
    body = ""
    for i, r in enumerate(teams, 1):
        cells = ""
        for c, _ in CATS:
            rk = r["ranks"][c]
            cls = "win" if rk == 1 else ""
            cells += f'<td class="{cls}" data-v="{r["vals"][c] or 0}">{fmt(c, r["vals"][c])}<sup>{rk}</sup></td>'
        cw, cl, ct = r["cat"]
        body += (f'<tr><td>{i}</td><td class="name">{html.escape(r["name"])}</td>'
                 f'<td data-v="{r["w"]}">{rec(r["w"], r["l"], r["t"])}</td>'
                 f'<td data-v="{cw - cl}">{rec(cw, cl, ct)}</td>{cells}'
                 f'<td data-v="{r["score"]}"><b>{r["score"]}</b></td></tr>')
    overall = (f'<div class="wrap"><table class="sortable"><thead><tr><th>#</th><th>Team</th>'
               f'<th>Matchups</th><th>Cat W-L-T</th>{head}<th>Score</th></tr></thead>'
               f'<tbody>{body}</tbody></table></div>')

    leaders = ""
    for c, _ in CATS:
        best = min(teams, key=lambda r: r["ranks"][c])
        leaders += (f'<div class="card"><span>{c}</span><b>{html.escape(best["name"])}</b>'
                    f'<small>{fmt(c, best["vals"][c])}</small></div>')

    # ---- assemble page ----
    buttons = '<button data-t="overall" class="on">Overall</button>'
    sections = (f'<section id="overall"><div class="sub">Season totals. Score = category-rank points '
                f'(best in a cat earns {n}, worst earns 1). Small number = rank in that cat. '
                f'Cat W-L-T = total category record across all weeks.</div>'
                f'<div class="leaders">{leaders}</div>{overall}</section>')
    for p, rows in sorted(weeks.items()):
        live = " (live)" if p == int(current) else ""
        buttons += f'<button data-t="week{p}">Wk {p}</button>'
        sections += (f'<section id="week{p}" hidden><h2>Week {p}{live}</h2>'
                     f'<div class="sub">Green = won the category, red = lost, grey = tie. '
                     f'Sorted by category record.</div>{week_table(rows)}</section>')

    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%b %d, %Y %H:%M UTC")
    page = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>8-Cat League</title>
<style>
:root{{--bg:#fff;--fg:#1a1a1a;--mut:#666;--line:#ddd;--card:#f5f5f5;--win:#d9f2d9;--loss:#f8dcdc;--tie:#e8e8e8;--on:#1a1a1a;--onfg:#fff}}
@media(prefers-color-scheme:dark){{:root{{--bg:#16181c;--fg:#eee;--mut:#999;--line:#333;--card:#22252b;--win:#1f4a2a;--loss:#552a2a;--tie:#34373d;--on:#eee;--onfg:#16181c}}}}
body{{font-family:system-ui,sans-serif;background:var(--bg);color:var(--fg);margin:auto;padding:16px;max-width:1100px}}
h1{{margin:0 0 4px}} h2{{margin:8px 0}} .sub{{color:var(--mut);margin:4px 0 12px;font-size:14px}}
.nav{{display:flex;gap:6px;flex-wrap:wrap;margin:12px 0}}
.nav button{{border:1px solid var(--line);background:var(--card);color:var(--fg);border-radius:6px;padding:6px 10px;cursor:pointer}}
.nav button.on{{background:var(--on);color:var(--onfg)}}
.leaders{{display:grid;grid-template-columns:repeat(auto-fill,minmax(120px,1fr));gap:8px;margin-bottom:16px}}
.card{{background:var(--card);border-radius:8px;padding:8px;display:flex;flex-direction:column}}
.card span{{color:var(--mut);font-size:12px}} .card small{{color:var(--mut)}}
.wrap{{overflow-x:auto}} table{{border-collapse:collapse;width:100%;font-size:14px}}
th,td{{padding:6px 8px;border-bottom:1px solid var(--line);text-align:right;white-space:nowrap}}
th{{cursor:pointer;position:sticky;top:0;background:var(--bg)}}
td.name,th:first-child,th:nth-child(2){{text-align:left}}
td.win{{background:var(--win)}} td.loss{{background:var(--loss)}} td.tie{{background:var(--tie)}}
sup{{color:var(--mut);margin-left:2px;font-size:10px}}
</style></head><body>
<h1>8-Cat League</h1>
<div class="sub">Updated {stamp}</div>
<div class="nav">{buttons}</div>
{sections}
<script>
const show=id=>{{
 document.querySelectorAll('section').forEach(s=>s.hidden=s.id!==id);
 document.querySelectorAll('.nav button').forEach(b=>b.classList.toggle('on',b.dataset.t===id));
 history.replaceState(null,'','#'+id);
}};
document.querySelectorAll('.nav button').forEach(b=>b.addEventListener('click',()=>show(b.dataset.t)));
const h=location.hash.slice(1); if(h&&document.getElementById(h)) show(h);
document.querySelectorAll('table.sortable').forEach(tbl=>{{
 tbl.querySelectorAll('th').forEach((th,i)=>th.addEventListener('click',()=>{{
  const tb=tbl.tBodies[0],rows=[...tb.rows],dir=th.dataset.d=th.dataset.d==='1'?-1:1;
  const val=r=>{{const c=r.cells[i];return c.dataset.v!==undefined?parseFloat(c.dataset.v):c.textContent.trim()}};
  rows.sort((a,b)=>{{const x=val(a),y=val(b);return (x>y?1:x<y?-1:0)*dir*(typeof x==='number'?-1:1)}});
  rows.forEach(r=>tb.appendChild(r));
 }}));
}});
</script></body></html>"""

    out = Path("site")
    out.mkdir(exist_ok=True)
    (out / "index.html").write_text(page, encoding="utf-8")
    print(f"Built site/index.html: {n} teams, {len(weeks)} weeks")


if __name__ == "__main__":
    main()
