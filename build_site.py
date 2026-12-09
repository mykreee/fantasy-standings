"""Pulls ESPN fantasy basketball data and builds site/index.html.
Overall tab + one tab per matchup week. In every table, each team is ranked
1..N in each of the 8 categories (ties share the better rank); rank = points (1st = 1 point), lowest total wins."""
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


def num(x):
    return f"{x:g}"


def rec(w, l, t):
    return f"{w}-{l}" + (f"-{t}" if t else "")


def grad(rk, n):
    """Green (best) -> red (worst) background for a rank."""
    t = (rk - 1) / (n - 1) if n > 1 else 0
    return f"background:hsl({120 * (1 - t):.0f} 65% 50% / .45)"


def rank_rows(rows):
    """Adds r['ranks'] (per cat, 1 = best, ties share the better rank) and r['pts'];
    sorts rows by points ascending (lowest = best)."""
    for c, _ in CATS:
        vals = [r["vals"][c] if r["vals"][c] is not None else float("-inf") for r in rows]
        for r, v in zip(rows, vals):
            r.setdefault("ranks", {})[c] = 1 + sum(1 for x in vals if x > v)
    for r in rows:
        r["pts"] = sum(r["ranks"].values())
    rows.sort(key=lambda r: (r["pts"], -r.get("w", 0)))
    for r in rows:  # place: tied points share a place
        r["place"] = 1 + sum(1 for o in rows if o["pts"] < r["pts"])


def get_week(league, p):
    """Returns per-team rows for matchup period p, or None."""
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
        for me, stats in ((home, b.home_stats), (away, b.away_stats)):
            stats = stats or {}
            res = {c: get_result(stats, k) for c, k in CATS}
            rows.append({
                "name": me.team_name,
                "vals": {c: get_stat(stats, k) for c, k in CATS},
                "w": sum(1 for r in res.values() if r == "WIN"),
                "l": sum(1 for r in res.values() if r == "LOSS"),
                "t": sum(1 for r in res.values() if r == "TIE"),
            })
    if not rows or all(v is None for r in rows for v in r["vals"].values()):
        return None
    return rows


def grid_table(rows, extra_head="", extra_cells=lambda r: ""):
    """Category-rank grid. rows must already be ranked/sorted."""
    n = len(rows)
    head = "".join(f"<th>{c}</th>" for c, _ in CATS)
    body = ""
    for r in rows:
        cells = ""
        for c, _ in CATS:
            rk = r["ranks"][c]
            cells += (f'<td style="{grad(rk, n)}" data-v="{-rk}">{fmt(c, r["vals"][c])}'
                      f'<sup>{num(rk)}</sup></td>')
        body += (f'<tr><td data-v="{-r["place"]}">{r["place"]}</td>'
                 f'<td class="name">{html.escape(r["name"])}</td>{extra_cells(r)}{cells}'
                 f'<td data-v="{-r["pts"]}"><b>{num(r["pts"])}</b></td></tr>')
    return (f'<div class="wrap"><table class="sortable"><thead><tr><th>#</th><th>Team</th>'
            f'{extra_head}{head}<th>Pts</th></tr></thead><tbody>{body}</tbody></table></div>')


def rank_table(rows):
    """Plain rank-by-category table (rows already ranked) with each team's weakest categories."""
    n = len(rows)
    head = "".join(f"<th>{c}</th>" for c, _ in CATS)
    body = ""
    for r in rows:
        worst = max(r["ranks"].values())
        weak = ", ".join(c for c, _ in CATS if r["ranks"][c] == worst)
        cells = "".join(
            f'<td class="rk" style="{grad(r["ranks"][c], n)}" data-v="{-r["ranks"][c]}">'
            f'{num(r["ranks"][c])}</td>' for c, _ in CATS)
        body += (f'<tr><td data-v="{-r["place"]}">{r["place"]}</td>'
                 f'<td class="name">{html.escape(r["name"])}</td>{cells}'
                 f'<td data-v="{-r["pts"]}"><b>{num(r["pts"])}</b></td>'
                 f'<td class="name">{weak} ({num(worst)})</td></tr>')
    return (f'<div class="wrap"><table class="sortable"><thead><tr><th>#</th><th>Team</th>{head}'
            f'<th>Pts</th><th>Needs work</th></tr></thead><tbody>{body}</tbody></table></div>')


def main():
    league = League(league_id=LEAGUE_ID, year=YEAR, espn_s2=ESPN_S2, swid=SWID)
    current = int(getattr(league, "currentMatchupPeriod", None)
                  or getattr(league, "current_week", None) or 1)

    # ---- weekly data ----
    weeks = {}
    for p in range(1, current + 1):
        data = get_week(league, p)
        if data:
            weeks[p] = data

    cum = {}        # team -> [weekly points, weeks counted, cat W, L, T]
    sections = ""
    buttons = '<button data-t="overall" class="on">Overall</button>'
    for p, rows in sorted(weeks.items()):
        decided = all(r["w"] + r["l"] + r["t"] == len(CATS) for r in rows)
        live = (p == current) and not decided
        rank_rows(rows)
        if not live:
            for r in rows:
                c = cum.setdefault(r["name"], [0, 0, 0, 0, 0])
                c[0] += r["pts"]; c[1] += 1; c[2] += r["w"]; c[3] += r["l"]; c[4] += r["t"]
        body = ""
        for r in rows:
            body += (f'<tr><td data-v="{-r["place"]}">{r["place"]}</td>'
                     f'<td class="name">{html.escape(r["name"])}</td>'
                     f'<td data-v="{-r["pts"]}"><b>{num(r["pts"])}</b></td>'
                     f'<td data-v="{r["w"] - r["l"]}">{rec(r["w"], r["l"], r["t"])}</td></tr>')
        board = (f'<div class="wrap narrow"><table class="sortable"><thead><tr><th>#</th><th>Team</th>'
                 f'<th>Points</th><th>Matchup cats</th></tr></thead><tbody>{body}</tbody></table></div>')
        tag = " (live, provisional)" if live else ""
        buttons += f'<button data-t="week{p}">Wk {p}</button>'
        sections += (
            f'<section id="week{p}" hidden><h2>Week {p}{tag}</h2>'
            f'<div class="sub">Each team is ranked 1-{len(rows)} in every category (1 = best). '
            f'Your rank is your points, so lowest total wins. Ties share the same rank (two teams tied for 4th both get 4). '
            f'Small number = rank in that category.</div>'
            f'{grid_table(rows)}'
            f'<h3>Week {p} rankings</h3>{board}'
            f'<h3>Rank by category</h3>'
            f'<div class="sub">Each team\'s rank in every category. "Needs work" lists the weakest category (its rank in brackets).</div>'
            f'{rank_table(rows)}</section>')

    # ---- overall: cumulative weekly points + season totals ----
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
    rank_rows(teams)

    lb = sorted(cum.items(), key=lambda kv: (kv[1][0], -kv[1][2]))
    lb_body = ""
    for name, (pts, wk, cw, cl, ct) in lb:
        place = 1 + sum(1 for _, v in lb if v[0] < pts)
        lb_body += (f'<tr><td data-v="{-place}">{place}</td><td class="name">{html.escape(name)}</td>'
                    f'<td data-v="{-pts}"><b>{num(pts)}</b></td><td data-v="{wk}">{wk}</td>'
                    f'<td data-v="{cw - cl}">{rec(cw, cl, ct)}</td></tr>')
    lb_html = (f'<div class="wrap narrow"><table class="sortable"><thead><tr><th>#</th><th>Team</th>'
               f'<th>Total pts</th><th>Weeks</th><th>H2H cats</th></tr></thead>'
               f'<tbody>{lb_body}</tbody></table></div>') if lb else \
        '<div class="sub">No completed weeks yet.</div>'

    leaders = ""
    for c, _ in CATS:
        best = min(teams, key=lambda r: r["ranks"][c])
        leaders += (f'<div class="card"><span>{c}</span><b>{html.escape(best["name"])}</b>'
                    f'<small>{fmt(c, best["vals"][c])}</small></div>')

    def season_cells(r):
        return f'<td data-v="{r["w"]}">{rec(r["w"], r["l"], r["t"])}</td>'

    overall = (
        f'<section id="overall"><h2>Season leaderboard</h2>'
        f'<div class="sub">Total of each completed week\'s points (lowest wins). '
        f'The live week is not counted until it is final.</div>{lb_html}'
        f'<h3>Category leaders</h3><div class="leaders">{leaders}</div>'
        f'<h3>Season totals</h3>'
        f'<div class="sub">Teams ranked 1-{len(teams)} on full-season category totals. Lowest points is best.</div>'
        f'{grid_table(teams, "<th>W-L</th>", season_cells)}'
        f'<h3>Season rank by category</h3>'
        f'<div class="sub">"Needs work" lists each team\'s weakest category (its rank in brackets).</div>'
        f'{rank_table(teams)}</section>')

    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%b %d, %Y %H:%M UTC")
    page = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>8-Cat League</title>
<style>
:root{{--bg:#fff;--fg:#1a1a1a;--mut:#666;--line:#ddd;--card:#f5f5f5;--on:#1a1a1a;--onfg:#fff}}
@media(prefers-color-scheme:dark){{:root{{--bg:#16181c;--fg:#eee;--mut:#999;--line:#333;--card:#22252b;--on:#eee;--onfg:#16181c}}}}
body{{font-family:system-ui,sans-serif;background:var(--bg);color:var(--fg);margin:auto;padding:16px;max-width:1100px}}
h1{{margin:0 0 4px}} h2{{margin:8px 0}} h3{{margin:24px 0 8px}} .sub{{color:var(--mut);margin:4px 0 12px;font-size:14px}}
.nav{{display:flex;gap:6px;flex-wrap:wrap;margin:12px 0}}
.nav button{{border:1px solid var(--line);background:var(--card);color:var(--fg);border-radius:6px;padding:6px 10px;cursor:pointer}}
.nav button.on{{background:var(--on);color:var(--onfg)}}
.leaders{{display:grid;grid-template-columns:repeat(auto-fill,minmax(120px,1fr));gap:8px;margin-bottom:8px}}
.card{{background:var(--card);border-radius:8px;padding:8px;display:flex;flex-direction:column}}
.card span{{color:var(--mut);font-size:12px}} .card small{{color:var(--mut)}}
.wrap{{overflow-x:auto}} .narrow{{max-width:520px}}
table{{border-collapse:collapse;width:100%;font-size:14px}}
th,td{{padding:6px 8px;border-bottom:1px solid var(--line);text-align:right;white-space:nowrap}}
th{{cursor:pointer;position:sticky;top:0;background:var(--bg)}}
td.name,th:nth-child(2){{text-align:left}}
td.rk{{text-align:center;font-weight:600}}
sup{{color:var(--mut);margin-left:2px;font-size:10px}}
</style></head><body>
<h1>8-Cat League</h1>
<div class="sub">Updated {stamp}</div>
<div class="nav">{buttons}</div>
{overall}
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
    print(f"Built site/index.html: {len(teams)} teams, {len(weeks)} weeks")


if __name__ == "__main__":
    main()
"""Pulls ESPN fantasy basketball data and builds site/index.html.
Overall tab + one tab per matchup week. In every table, each team is ranked
1..N in each of the 8 categories; rank = points (1st = 1 point), lowest total wins."""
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


def num(x):
    return f"{x:g}"


def rec(w, l, t):
    return f"{w}-{l}" + (f"-{t}" if t else "")


def grad(rk, n):
    """Green (best) -> red (worst) background for a rank."""
    t = (rk - 1) / (n - 1) if n > 1 else 0
    return f"background:hsl({120 * (1 - t):.0f} 65% 50% / .45)"


def rank_rows(rows):
    """Adds r['ranks'] (per cat, 1 = best, ties share the average rank) and r['pts'];
    sorts rows by points ascending (lowest = best)."""
    for c, _ in CATS:
        vals = [r["vals"][c] if r["vals"][c] is not None else float("-inf") for r in rows]
        for r, v in zip(rows, vals):
            greater = sum(1 for x in vals if x > v)
            equal = sum(1 for x in vals if x == v)
            r.setdefault("ranks", {})[c] = greater + (equal + 1) / 2
    for r in rows:
        r["pts"] = sum(r["ranks"].values())
    rows.sort(key=lambda r: (r["pts"], -r.get("w", 0)))
    for r in rows:  # place: tied points share a place
        r["place"] = 1 + sum(1 for o in rows if o["pts"] < r["pts"])


def get_week(league, p):
    """Returns per-team rows for matchup period p, or None."""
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
        for me, stats in ((home, b.home_stats), (away, b.away_stats)):
            stats = stats or {}
            res = {c: get_result(stats, k) for c, k in CATS}
            rows.append({
                "name": me.team_name,
                "vals": {c: get_stat(stats, k) for c, k in CATS},
                "w": sum(1 for r in res.values() if r == "WIN"),
                "l": sum(1 for r in res.values() if r == "LOSS"),
                "t": sum(1 for r in res.values() if r == "TIE"),
            })
    if not rows or all(v is None for r in rows for v in r["vals"].values()):
        return None
    return rows


def grid_table(rows, extra_head="", extra_cells=lambda r: ""):
    """Category-rank grid. rows must already be ranked/sorted."""
    n = len(rows)
    head = "".join(f"<th>{c}</th>" for c, _ in CATS)
    body = ""
    for r in rows:
        cells = ""
        for c, _ in CATS:
            rk = r["ranks"][c]
            cells += (f'<td style="{grad(rk, n)}" data-v="{-rk}">{fmt(c, r["vals"][c])}'
                      f'<sup>{num(rk)}</sup></td>')
        body += (f'<tr><td data-v="{-r["place"]}">{r["place"]}</td>'
                 f'<td class="name">{html.escape(r["name"])}</td>{extra_cells(r)}{cells}'
                 f'<td data-v="{-r["pts"]}"><b>{num(r["pts"])}</b></td></tr>')
    return (f'<div class="wrap"><table class="sortable"><thead><tr><th>#</th><th>Team</th>'
            f'{extra_head}{head}<th>Pts</th></tr></thead><tbody>{body}</tbody></table></div>')


def main():
    league = League(league_id=LEAGUE_ID, year=YEAR, espn_s2=ESPN_S2, swid=SWID)
    current = int(getattr(league, "currentMatchupPeriod", None)
                  or getattr(league, "current_week", None) or 1)

    # ---- weekly data ----
    weeks = {}
    for p in range(1, current + 1):
        data = get_week(league, p)
        if data:
            weeks[p] = data

    cum = {}        # team -> [weekly points, weeks counted, cat W, L, T]
    sections = ""
    buttons = '<button data-t="overall" class="on">Overall</button>'
    for p, rows in sorted(weeks.items()):
        decided = all(r["w"] + r["l"] + r["t"] == len(CATS) for r in rows)
        live = (p == current) and not decided
        rank_rows(rows)
        if not live:
            for r in rows:
                c = cum.setdefault(r["name"], [0, 0, 0, 0, 0])
                c[0] += r["pts"]; c[1] += 1; c[2] += r["w"]; c[3] += r["l"]; c[4] += r["t"]
        body = ""
        for r in rows:
            body += (f'<tr><td data-v="{-r["place"]}">{r["place"]}</td>'
                     f'<td class="name">{html.escape(r["name"])}</td>'
                     f'<td data-v="{-r["pts"]}"><b>{num(r["pts"])}</b></td>'
                     f'<td data-v="{r["w"] - r["l"]}">{rec(r["w"], r["l"], r["t"])}</td></tr>')
        board = (f'<div class="wrap narrow"><table class="sortable"><thead><tr><th>#</th><th>Team</th>'
                 f'<th>Points</th><th>Matchup cats</th></tr></thead><tbody>{body}</tbody></table></div>')
        tag = " (live, provisional)" if live else ""
        buttons += f'<button data-t="week{p}">Wk {p}</button>'
        sections += (
            f'<section id="week{p}" hidden><h2>Week {p}{tag}</h2>'
            f'<div class="sub">Each team is ranked 1-{len(rows)} in every category (1 = best). '
            f'Your rank is your points, so lowest total wins. Ties share the average rank. '
            f'Small number = rank in that category.</div>'
            f'{grid_table(rows)}'
            f'<h3>Week {p} rankings</h3>{board}</section>')

    # ---- overall: cumulative weekly points + season totals ----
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
    rank_rows(teams)

    lb = sorted(cum.items(), key=lambda kv: (kv[1][0], -kv[1][2]))
    lb_body = ""
    for name, (pts, wk, cw, cl, ct) in lb:
        place = 1 + sum(1 for _, v in lb if v[0] < pts)
        lb_body += (f'<tr><td data-v="{-place}">{place}</td><td class="name">{html.escape(name)}</td>'
                    f'<td data-v="{-pts}"><b>{num(pts)}</b></td><td data-v="{wk}">{wk}</td>'
                    f'<td data-v="{cw - cl}">{rec(cw, cl, ct)}</td></tr>')
    lb_html = (f'<div class="wrap narrow"><table class="sortable"><thead><tr><th>#</th><th>Team</th>'
               f'<th>Total pts</th><th>Weeks</th><th>H2H cats</th></tr></thead>'
               f'<tbody>{lb_body}</tbody></table></div>') if lb else \
        '<div class="sub">No completed weeks yet.</div>'

    leaders = ""
    for c, _ in CATS:
        best = min(teams, key=lambda r: r["ranks"][c])
        leaders += (f'<div class="card"><span>{c}</span><b>{html.escape(best["name"])}</b>'
                    f'<small>{fmt(c, best["vals"][c])}</small></div>')

    def season_cells(r):
        return f'<td data-v="{r["w"]}">{rec(r["w"], r["l"], r["t"])}</td>'

    overall = (
        f'<section id="overall"><h2>Season leaderboard</h2>'
        f'<div class="sub">Total of each completed week\'s points (lowest wins). '
        f'The live week is not counted until it is final.</div>{lb_html}'
        f'<h3>Category leaders</h3><div class="leaders">{leaders}</div>'
        f'<h3>Season totals</h3>'
        f'<div class="sub">Teams ranked 1-{len(teams)} on full-season category totals. Lowest points is best.</div>'
        f'{grid_table(teams, "<th>W-L</th>", season_cells)}</section>')

    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%b %d, %Y %H:%M UTC")
    page = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>8-Cat League</title>
<style>
:root{{--bg:#fff;--fg:#1a1a1a;--mut:#666;--line:#ddd;--card:#f5f5f5;--on:#1a1a1a;--onfg:#fff}}
@media(prefers-color-scheme:dark){{:root{{--bg:#16181c;--fg:#eee;--mut:#999;--line:#333;--card:#22252b;--on:#eee;--onfg:#16181c}}}}
body{{font-family:system-ui,sans-serif;background:var(--bg);color:var(--fg);margin:auto;padding:16px;max-width:1100px}}
h1{{margin:0 0 4px}} h2{{margin:8px 0}} h3{{margin:24px 0 8px}} .sub{{color:var(--mut);margin:4px 0 12px;font-size:14px}}
.nav{{display:flex;gap:6px;flex-wrap:wrap;margin:12px 0}}
.nav button{{border:1px solid var(--line);background:var(--card);color:var(--fg);border-radius:6px;padding:6px 10px;cursor:pointer}}
.nav button.on{{background:var(--on);color:var(--onfg)}}
.leaders{{display:grid;grid-template-columns:repeat(auto-fill,minmax(120px,1fr));gap:8px;margin-bottom:8px}}
.card{{background:var(--card);border-radius:8px;padding:8px;display:flex;flex-direction:column}}
.card span{{color:var(--mut);font-size:12px}} .card small{{color:var(--mut)}}
.wrap{{overflow-x:auto}} .narrow{{max-width:520px}}
table{{border-collapse:collapse;width:100%;font-size:14px}}
th,td{{padding:6px 8px;border-bottom:1px solid var(--line);text-align:right;white-space:nowrap}}
th{{cursor:pointer;position:sticky;top:0;background:var(--bg)}}
td.name,th:nth-child(2){{text-align:left}}
sup{{color:var(--mut);margin-left:2px;font-size:10px}}
</style></head><body>
<h1>8-Cat League</h1>
<div class="sub">Updated {stamp}</div>
<div class="nav">{buttons}</div>
{overall}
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
    print(f"Built site/index.html: {len(teams)} teams, {len(weeks)} weeks")


if __name__ == "__main__":
    main()
