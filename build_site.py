"""Pulls ESPN fantasy basketball data and builds site/index.html.
Overall tab + one tab per matchup week. In every table, each team is ranked
1..N in each of the 8 categories (ties share the better rank); rank = points (1st = 1 point), lowest total wins."""
import os
import re
import json
import urllib.parse
import sys
import html
import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from espn_api.basketball import League
try:
    from espn_api.basketball.constant import PRO_TEAM_MAP
except Exception:  # fall back to raw ids
    PRO_TEAM_MAP = {}
try:
    from espn_api.basketball.constant import STATS_MAP, STAT_ID_MAP
except Exception:
    STATS_MAP, STAT_ID_MAP = {}, {"00": "total", "10": "projected", "01": "last_7", "02": "last_15", "03": "last_30"}
ET = ZoneInfo("America/New_York")
PRO_ID = {v: k for k, v in PRO_TEAM_MAP.items()}

LEAGUE_ID = int(os.environ["LEAGUE_ID"])
YEAR = int(os.environ.get("YEAR") or "2027")  # ESPN uses the season's END year (2026-27 = 2027)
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
        return f"{v * 100:.2f}%" if v <= 1.0 else f"{v:.2f}%"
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
        vals = [(r.get("rank_vals") or r["vals"])[c]
                if (r.get("rank_vals") or r["vals"])[c] is not None else float("-inf") for r in rows]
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
        # a matchup is final only once ESPN names a winner (or a tie); a missing/unknown value counts as not final
        final = str(getattr(b, "winner", "UNDECIDED")).upper() in ("HOME", "AWAY", "TIE")
        for me, stats in ((home, b.home_stats), (away, b.away_stats)):
            stats = stats or {}
            res = {c: get_result(stats, k) for c, k in CATS}
            rows.append({
                "name": me.team_name,
                "vals": {c: get_stat(stats, k) for c, k in CATS},
                "w": sum(1 for r in res.values() if r == "WIN"),
                "l": sum(1 for r in res.values() if r == "LOSS"),
                "t": sum(1 for r in res.values() if r == "TIE"),
                "final": final,
            })
    if not rows or all(v is None for r in rows for v in r["vals"].values()):
        return None
    return rows


_DAILY = {}


def daily_boxes(league, d):
    """Box scores for one scoring day, fetched once per run."""
    if d not in _DAILY:
        _DAILY[d] = league.box_scores(scoring_period=d, matchup_total=False)
    return _DAILY[d]


def live_week_totals(league, p, sp, rows):
    """ESPN's matchup totals can lag until a day is finalized. For a week still in progress,
    rebuild each team's totals by adding up every day's started players (bench/IR excluded),
    then recompute each matchup's category W-L-T. Returns True if rows were updated."""
    keys = [k for _, ks in CATS for k in ks if k not in PCT] + ["FGM", "FGA", "FTM", "FTA"]
    days = [d for d in week_days(league, p, sp) if d <= sp]
    tot = {}
    try:
        for d in days:
            for b in daily_boxes(league, d):
                for team, lineup in ((b.home_team, getattr(b, "home_lineup", [])),
                                     (b.away_team, getattr(b, "away_lineup", []))):
                    if not hasattr(team, "team_name"):
                        continue
                    t = tot.setdefault(team.team_name, {k: 0.0 for k in keys})
                    for pl in lineup:
                        if getattr(pl, "slot_position", "") in ("BE", "IR"):
                            continue
                        bd = pl.points_breakdown or {}
                        for k in keys:
                            t[k] += get_stat(bd, [k]) or 0.0
    except Exception as e:
        print(f"Week {p}: live totals failed, using ESPN's totals ({e})")
        return False
    if not tot or not all(r["name"] in tot for r in rows):
        print(f"Week {p}: live totals incomplete, using ESPN's totals")
        return False
    for r in rows:
        t = tot[r["name"]]
        vals = {}
        for c, ks in CATS:
            if c == "FG%":
                vals[c] = t["FGM"] / t["FGA"] if t["FGA"] else None
            elif c == "FT%":
                vals[c] = t["FTM"] / t["FTA"] if t["FTA"] else None
            else:
                vals[c] = sum(t[k] for k in ks if k in t)
        r["vals"] = vals
    # matchup category record: compare each team with its opponent
    for b in league.box_scores(matchup_period=p):
        h, a = b.home_team, b.away_team
        if not hasattr(h, "team_name") or not hasattr(a, "team_name"):
            continue
        hr = next((r for r in rows if r["name"] == h.team_name), None)
        ar = next((r for r in rows if r["name"] == a.team_name), None)
        if not hr or not ar:
            continue
        for x in (hr, ar):
            x["w"] = x["l"] = x["t"] = 0
        for c, _ in CATS:
            hv, av = hr["vals"][c], ar["vals"][c]
            if hv is None or av is None or hv == av:
                hr["t"] += 1; ar["t"] += 1
            elif hv > av:
                hr["w"] += 1; ar["l"] += 1
            else:
                hr["l"] += 1; ar["w"] += 1
    print(f"Week {p}: live totals built from {len(days)} days of player box scores")
    return True


def place_cell(p):
    """Rank cell; the top three get a gold/silver/bronze chip."""
    chip = f'<span class="medal m{p}">{p}</span>' if p in (1, 2, 3) else f"{p}"
    return f'<td data-v="{-p}">{chip}</td>'


def grid_table(rows, extra_head="", extra_cells=lambda r: "", name_head="Team", n_total=None):
    """Category-rank grid. rows must already be ranked/sorted.
    n_total = size of the full ranked pool when only the top rows are shown, so colors
    run green (1st) to red (last of the whole pool), not last of the rows displayed."""
    n = n_total or len(rows)
    head = "".join(f"<th>{c}</th>" for c, _ in CATS)
    body = ""
    for r in rows:
        cells = ""
        for c, _ in CATS:
            rk = r["ranks"][c]
            star = "*" if c in r.get("unq", ()) else ""
            att = (r.get("att") or {}).get(c)
            att_html = f'<br><small class="att">{num(att[0])}/{num(att[1])}</small>' if att else ""
            cells += (f'<td style="{grad(rk, n)}" data-v="{-rk}">{fmt(c, r["vals"][c])}{star}'
                      f'<sup>{num(rk)}</sup>{att_html}</td>')
        body += (f'<tr>{place_cell(r["place"])}'
                 f'<td class="name">{name_html(r)}</td>{extra_cells(r)}{cells}'
                 f'<td data-v="{-r["pts"]}"><b>{num(r["pts"])}</b></td></tr>')
    return (f'<div class="wrap"><table class="sortable"><thead><tr><th>#</th><th>{name_head}</th>'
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
        body += (f'<tr>{place_cell(r["place"])}'
                 f'<td class="name">{html.escape(r["name"])}</td>{cells}'
                 f'<td data-v="{-r["pts"]}"><b>{num(r["pts"])}</b></td>'
                 f'<td class="name">{weak} ({num(worst)})</td></tr>')
    return (f'<div class="wrap"><table class="sortable"><thead><tr><th>#</th><th>Team</th>{head}'
            f'<th>Pts</th><th>Needs work</th></tr></thead><tbody>{body}</tbody></table></div>')


def leader_cards(rows):
    """Cards showing the top team (all teams if tied) in each category."""
    out = ""
    for c, _ in CATS:
        top = [r for r in rows if r["ranks"][c] == 1]
        v = top[0]["vals"][c]
        if v is None or v == 0:
            names, val = "–", ""
        else:
            names, val = ", ".join(html.escape(r["name"]) for r in top), fmt(c, v)
        out += f'<div class="card"><span>{c}</span><b>{names}</b><small>{val}</small></div>'
    return out


# Minimum attempts (FGA, FTA) for a player to be ranked in FG% / FT%; adjust to taste.
MIN_ATT = {"day": (5, 4), "week": (20, 8), "season": (100, 40)}
# Minimum attempts per GAME PLAYED (FGA, FTA). A player's minimum is this times their games played
# (week: games played this week; season: GP). MIN_ATT week/season is only a fallback if GP is unknown.
PER_GAME_MIN = MIN_ATT["day"]
CAT_KEYS = dict(CATS)
PD = {}  # playerId -> pop-up HTML
_debug_printed = False


def did_play(d):
    vals = [get_stat(d, k) or 0 for c, k in CATS if c not in PCT]
    return any(vals) or (get_stat(d, ["FGA"]) or 0) > 0 or (get_stat(d, ["FTA"]) or 0) > 0


def name_html(r):
    n = html.escape(r["name"])
    if r.get("fa"):
        n = n.replace("(FA)", '<span class="fatag">FA</span>')
    if r.get("pid") in PD:
        return f'<span class="pn" data-pid="{r["pid"]}">{n}</span>'
    return n


def make_player(name, team, d, scope, pid=None, gp=None):
    """Turns one player's stat dict into a row, or None if they didn't play."""
    global _debug_printed
    if d and not _debug_printed:
        print("Player stat keys (first player):", sorted(d.keys()))
        _debug_printed = True
    vals = {c: get_stat(d, k) for c, k in CATS}
    fgm, fga = get_stat(d, ["FGM"]), get_stat(d, ["FGA"])
    ftm, fta = get_stat(d, ["FTM"]), get_stat(d, ["FTA"])
    if vals["FG%"] is None and fga and fgm is not None:
        vals["FG%"] = fgm / fga
    if vals["FT%"] is None and fta and ftm is not None:
        vals["FT%"] = ftm / fta
    if not did_play(d):
        return None  # did not play
    if scope == "day":
        gp = 1
    elif gp is None and scope == "season":
        gp = get_stat(d, ["GP"])
    if gp:
        min_fga, min_fta = PER_GAME_MIN[0] * gp, PER_GAME_MIN[1] * gp
    else:
        min_fga, min_fta = MIN_ATT[scope]
    rv = dict(vals)
    att, unq = {}, set()
    for cat, made, tried, lo in (("FG%", fgm, fga, min_fga), ("FT%", ftm, fta, min_fta)):
        if tried is not None and made is not None:
            att[cat] = (made, tried)
        # Below the minimum attempts: still ranked by their percentage, but under everyone who
        # qualified (the -10 offset), so 100% on 1 shot can't top the list and the order among
        # the unqualified still follows the percentage.
        if tried is not None and tried < lo and rv[cat] is not None:
            rv[cat] = rv[cat] - 10
            unq.add(cat)
    return {"name": f"{name} ({team})", "vals": vals, "rank_vals": rv, "att": att, "unq": unq,
            "pid": pid, "gp": gp}


def players_from_boxes(boxes, scope, gp_map=None):
    rows = []
    for b in boxes:
        for team, lineup in ((b.home_team, getattr(b, "home_lineup", [])),
                             (b.away_team, getattr(b, "away_lineup", []))):
            if not hasattr(team, "team_abbrev"):
                continue
            for pl in lineup:
                r = make_player(pl.name, team.team_abbrev, pl.points_breakdown or {}, scope,
                                pid=pl.playerId, gp=(gp_map or {}).get(pl.playerId))
                if r:
                    rows.append(r)
    return rows


def players_from_rosters(league):
    rows = []
    for t in league.teams:
        for pl in t.roster:
            d = (pl.stats.get(f"{YEAR}_total") or {}).get("total") or {}
            r = make_player(pl.name, t.team_abbrev, d, "season", pid=pl.playerId)
            if r:
                rows.append(r)
    return rows


def top5_cards(rows):
    out = ""
    for c, _ in CATS:
        pool = [r for r in rows if r["rank_vals"][c] is not None and c not in r.get("unq", ())]
        pool.sort(key=lambda r: -r["rank_vals"][c])
        items = "".join(
            f'<li><span>{name_html(r)}</span><b>{fmt(c, r["vals"][c])}</b></li>'
            for r in pool[:5])
        out += f'<div class="pcard"><div class="ph">{c}</div><ol>{items}</ol></div>'
    return out


def fa_day_stats(league, n_days):
    """{playerId: {scoring day: stat dict}} for the most-owned free agents (ESPN player cards,
    which list each of the last n_days scoring days as its own split)."""
    out = {}
    ids = [pl.playerId for pl in get_free_agents(league)]
    skip = set(STAT_ID_MAP)  # season / last-N / projected splits; single days are the rest
    for i in range(0, len(ids), 100):
        try:
            data = league.espn_request.get_player_card(ids[i:i + 100], n_days)
        except Exception as e:
            print(f"Free agent daily stats: request failed ({e})")
            continue
        for entry in data.get("players", []) or []:
            pl = (entry.get("playerPoolEntry") or {}).get("player") or entry.get("player") or {}
            pid = pl.get("id") or entry.get("id")
            for split in pl.get("stats", []) or []:
                if split.get("seasonId") != YEAR or split.get("statSourceId", 0) != 0:
                    continue
                if str(split.get("id", ""))[:2] in skip:
                    continue
                day, st = split.get("scoringPeriodId"), split.get("stats")
                if day and st:
                    out.setdefault(pid, {})[int(day)] = {
                        STATS_MAP.get(k, k): v for k, v in st.items() if STATS_MAP.get(k) != ""}
    days_seen = sorted({d for v in out.values() for d in v})
    print(f"Free agent daily stats: {len(out)} players, days {days_seen[:1]}..{days_seen[-1:]}")
    return out


def sum_days(ds):
    tot = {}
    for d in ds:
        for k, v in d.items():
            if k in ("FG%", "FT%", "GP") or not isinstance(v, (int, float)):
                continue
            tot[k] = tot.get(k, 0) + v
    for pc, m, a in (("FG%", "FGM", "FGA"), ("FT%", "FTM", "FTA")):
        if tot.get(a):
            tot[pc] = tot.get(m, 0) / tot[a]
    return tot


def fa_rows(league, scope, fa_days, wanted=()):
    """Free-agent rows for a tab: scope 'day' (one day in wanted), 'week' (days in wanted) or 'season'."""
    rows = []
    for pl in get_free_agents(league):
        if scope == "season":
            d = ((getattr(pl, "stats", None) or {}).get(f"{YEAR}_total") or {}).get("total") or {}
            r = make_player(pl.name, "FA", d, "season", pid=pl.playerId)
        else:
            per = fa_days.get(pl.playerId) or {}
            ds = [per[x] for x in wanted if x in per and did_play(per[x])]
            if not ds:
                continue
            if scope == "day":
                r = make_player(pl.name, "FA", ds[0], "day", pid=pl.playerId)
            else:
                r = make_player(pl.name, "FA", sum_days(ds), "week", pid=pl.playerId, gp=len(ds))
        if r:
            r["fa"] = True
            rows.append(r)
    return rows


def player_section(sid, title, sub, rows, rows_all=None):
    if not rows and not rows_all:
        return ""

    def body(rs):
        if not rs:
            return '<div class="sub">No players.</div>'
        ranked = [dict(r) for r in rs]
        rank_rows(ranked)
        return (
            f'<h3>Top 5 in each category</h3><div class="pgrid">{top5_cards(rs)}</div>'
            f'<h3>Top 5 players overall</h3>'
            f'<div class="sub">All {len(rs)} players who played are ranked 1-{len(rs)} in each '
            f'category (same as the teams); ranks add up to points, lowest wins. '
            f'FG%/FT% need a minimum number of attempts ({PER_GAME_MIN[0]} FGA and {PER_GAME_MIN[1]} FTA for each game played): players below it are marked * and ranked under everyone who '
            f'qualified (by percentage among themselves). Makes/attempts are shown under each percentage. Click a player\'s name for full stats and this week\'s games.</div>'
            f'{grid_table(ranked[:5], name_head="Player", n_total=len(rs))}')

    inner = (body(rows) if rows_all is None else
             f'<div class="pl-ro">{body(rows)}</div><div class="pl-all">{body(rows_all)}</div>')
    return (f'<div class="pane" id="{sid}" data-top="pstats" hidden><h2>{title}</h2>'
            f'<div class="sub">{sub}</div>{inner}</div>')


def week_log(league, current, sp, days):
    """playerId -> {day: stat dict} for every day of this week (up to today) that the player played."""
    log = {}
    for d in [x for x in days if x <= sp]:
        try:
            boxes = daily_boxes(league, d)
        except Exception as e:
            print(f"Week log: day {d} failed ({e})")
            continue
        for b in boxes:
            for lineup in (getattr(b, "home_lineup", []), getattr(b, "away_lineup", [])):
                for pl in lineup:
                    bd = pl.points_breakdown or {}
                    if did_play(bd):
                        log.setdefault(pl.playerId, {})[d] = bd
    return log


def day_dates(league, days):
    ps = getattr(league, "pro_schedule", None) or {}
    dates, anchor = {}, None
    for d in days:
        ms = [g["date"] for byp in ps.values() for g in (byp or {}).get(str(d), []) or []]
        if ms:
            dates[d] = datetime.datetime.fromtimestamp(min(ms) / 1000, tz=ET).date()
            anchor = anchor or (d, dates[d])
    if anchor:
        for d in days:
            dates.setdefault(d, anchor[1] + datetime.timedelta(days=d - anchor[0]))
    return dates


def _cv(d, key, avg):
    v = get_stat(d, ["3PM", "3PTM"] if key == "3PM" else [key])
    if v is None:
        return "–"
    if key in PCT:
        return fmt(key, v)
    return f"{v:.1f}" if avg else f"{v:,.0f}"


def _pair(d, mk, ak, avg):
    m, a = get_stat(d, [mk]), get_stat(d, [ak])
    if m is None or a is None:
        return "–"
    return f"{m:.1f}/{a:.1f}" if avg else f"{m:.0f}/{a:.0f}"


def split_row(label, d, avg, gp):
    cells = [str(int(gp)) if gp else "–", _cv(d, "MIN", avg)]
    cells += [_cv(d, c, avg) for c in ("PTS", "REB", "AST", "STL", "BLK", "3PM")]
    cells += [_pair(d, "FGM", "FGA", avg), _cv(d, "FG%", avg), _pair(d, "FTM", "FTA", avg),
              _cv(d, "FT%", avg), _cv(d, "TO", avg)]
    return f'<tr><td class="l">{label}</td>' + "".join(f"<td>{c}</td>" for c in cells) + "</tr>"


def day_line(bd):
    parts = []
    for c in ("PTS", "REB", "AST", "STL", "BLK", "3PM"):
        v = get_stat(bd, CAT_KEYS[c])
        if v is not None:
            parts.append(f"{v:.0f} {c}")
    for lab, mk, ak, pc in (("FG", "FGM", "FGA", "FG%"), ("FT", "FTM", "FTA", "FT%")):
        pr = _pair(bd, mk, ak, False)
        if pr != "–":
            parts.append(f"{lab} {pr}")
        elif get_stat(bd, [pc]) is not None:
            parts.append(f"{pc} {fmt(pc, get_stat(bd, [pc]))}")
    return " · ".join(parts)


def player_detail(league, team, pl, log, days, dates, sp):
    """Pop-up HTML: full stats splits plus this week's games (played and upcoming)."""
    stats = getattr(pl, "stats", None) or {}
    tid = PRO_ID.get(pl.proTeam)
    sched = (getattr(league, "pro_schedule", None) or {}).get(tid, {})
    played = log.get(pl.playerId, {})
    rows = ""
    for label, key, kind in (("Season avg", f"{YEAR}_total", "avg"), ("Season total", f"{YEAR}_total", "total"),
                             ("Last 7", f"{YEAR}_last_7", "avg"), ("Last 15", f"{YEAR}_last_15", "avg"),
                             ("Last 30", f"{YEAR}_last_30", "avg")):
        sp_ = stats.get(key) or {}
        d = sp_.get(kind)
        if d:
            rows += split_row(label, d, kind == "avg", get_stat(sp_.get("total") or {}, ["GP"]))
    stats_tbl = ('<div class="wrap"><table><thead><tr><th class="l"></th><th>GP</th><th>MIN</th><th>PTS</th>'
                 '<th>REB</th><th>AST</th><th>STL</th><th>BLK</th><th>3PM</th><th>FG</th><th>FG%</th><th>FT</th>'
                 f'<th>FT%</th><th>TO</th></tr></thead><tbody>{rows}</tbody></table></div>') if rows else \
        '<div class="sub">No season stats available.</div>'

    wk, n_pl, n_up = "", 0, 0
    for d in days:
        g = (sched.get(str(d)) or [None])[0]
        dt = dates.get(d)
        lab = f"{dt:%a} {dt.month}/{dt.day}" if dt else f"Day {d}"
        if g:
            home = g["homeProTeamId"] == tid
            opp = f"{'vs' if home else '@'} {pro_name(g['awayProTeamId'] if home else g['homeProTeamId'])}"
        else:
            opp = "–"
        if d in played:
            cls, txt, n_pl = "played", day_line(played[d]), n_pl + 1
        elif g and d >= sp:
            cls, txt, n_up = "upc", ("Today (no stats yet)" if d == sp else "Upcoming"), n_up + 1
        elif g:
            cls, txt = "dnp", "Did not play"
        else:
            cls, txt = "off", "No game"
        wk += f'<tr class="{cls}"><td class="l">{lab}</td><td class="l">{opp}</td><td class="l">{txt}</td></tr>'

    status = str(getattr(pl, "injuryStatus", "") or "").upper()
    inj = (f' · <b class="warn">{status.replace("_", " ").title()}</b>'
           if status not in ("", "ACTIVE", "NONE") else "")
    return (
        f'<div class="pd"><h3 style="margin-top:0">{html.escape(pl.name)}</h3>'
        f'<div class="sub">{getattr(pl, "position", "")} · {pl.proTeam} · {html.escape(team.team_name)} '
        f'{"" if team.team_name == FA_LABEL else "(" + (getattr(pl, "lineupSlot", "") or "n/a") + ")"}{inj}</div>'
        f'<h4>Stats</h4>{stats_tbl}'
        f'<h4>This week: {n_pl} played, {n_up} to go</h4>'
        f'<div class="wrap"><table><thead><tr><th class="l">Day</th><th class="l">Opponent</th>'
        f'<th class="l">Result</th></tr></thead><tbody>{wk}</tbody></table></div></div>')


def pro_name(tid):
    return PRO_TEAM_MAP.get(tid, str(tid))


def week_days(league, current, sp):
    """All scoring days (played and upcoming) of matchup week `current`.
    league.matchup_ids only lists days that already have scores, so prefer ESPN's full
    matchup-period settings (if they look like scoring days that include today) and
    otherwise pad the played days out to a full week."""
    mp = getattr(getattr(league, "settings", None), "matchup_periods", None) or {}
    full = mp.get(str(current)) or mp.get(current)
    try:
        full = sorted(int(x) for x in full) if full else []
    except (TypeError, ValueError):
        full = []
    all_ids = getattr(league, "matchup_ids", None) or {}
    played = sorted(int(x) for x in (all_ids.get(current) or []))
    if len(full) > 1 and sp in full and all(d in full for d in played):
        print(f"Schedule days (from ESPN settings): {full}")
        return full
    if played:
        # assume the length of an earlier full week, or 7 days
        lens = [len(v) for k, v in all_ids.items() if k < current and v]
        n = max(max(lens) if lens else 7, len(played))
        days = list(range(played[0], played[0] + n))
        print(f"Schedule days (played {played}, padded to {n}): {days}  [settings said {full}]")
        return days
    days = list(range(sp, sp + 7))
    print(f"Schedule days (fallback from today): {days}  [settings said {full}]")
    return days


OUT_STATUSES = {"OUT", "SUSPENSION", "INJURY_RESERVE", "IR"}
STATUS_LABEL = {"OUT": "Out", "DAY_TO_DAY": "Day-to-day", "SUSPENSION": "Suspended",
                "INJURY_RESERVE": "Injury reserve", "QUESTIONABLE": "Questionable",
                "DOUBTFUL": "Doubtful", "PROBABLE": "Probable"}
MAX_NEWS_LOOKUPS = 60
FA_POOL = 300  # how many of the most-owned free agents/waiver players to check for injuries
FA_LABEL = "Free agent"
APP_NAME = "Eight Lives"
LOGO_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200">'
    '<defs><clipPath id="ball"><circle cx="100" cy="112" r="78"/></clipPath></defs>'
    '<polygon points="40,78 50,16 98,46" fill="#F28C28" stroke="#1B1B1F" stroke-width="7" stroke-linejoin="round"/>'
    '<polygon points="160,78 150,16 102,46" fill="#F28C28" stroke="#1B1B1F" stroke-width="7" stroke-linejoin="round"/>'
    '<polygon points="54,62 58,34 80,48" fill="#FFC9A0"/><polygon points="146,62 142,34 120,48" fill="#FFC9A0"/>'
    '<circle cx="100" cy="112" r="78" fill="#F28C28"/>'
    '<g clip-path="url(#ball)" fill="none" stroke="#1B1B1F" stroke-width="5" stroke-linecap="round" opacity=".55">'
    '<path d="M38 52 C74 92 74 134 38 176"/><path d="M162 52 C126 92 126 134 162 176"/></g>'
    '<circle cx="100" cy="112" r="78" fill="none" stroke="#1B1B1F" stroke-width="7"/>'
    '<g fill="none" stroke-linecap="round">'
    '<circle cx="100" cy="92" r="16" stroke="#1B1B1F" stroke-width="16"/><circle cx="100" cy="132" r="20" stroke="#1B1B1F" stroke-width="16"/>'
    '<circle cx="100" cy="92" r="16" stroke="#FFF4E0" stroke-width="8"/><circle cx="100" cy="132" r="20" stroke="#FFF4E0" stroke-width="8"/></g>'
    '</svg>'
)
FA_TEAM = type("FATeam", (), {"team_name": FA_LABEL})  # stand-in "team" for free agents
_FA = {}


def get_free_agents(league):
    """Most-owned free agents / waiver players, fetched once per run."""
    if "pl" not in _FA:
        try:
            _FA["pl"] = list(league.free_agents(size=FA_POOL))
        except Exception as e:
            print(f"Free agents: could not load ({e})")
            _FA["pl"] = []
    return _FA["pl"]
HINT_RE = re.compile(r"(until|return|re-?evaluat|week-to-week|day-to-day|\bweeks?\b|\bmonths?\b|rest of the (?:season|year)"
                     r"|for the season|indefinite|timetable|expected to (?:miss|be out)|out for|will miss|sidelined)", re.I)


SEASON_RE = re.compile(r"(rest of the (?:season|year)|for the (?:season|year)|season-ending|"
                       r"out for the (?:season|year)|done for the (?:season|year))", re.I)


def fetch_news(league, pid, limit=3):
    """Latest ESPN news items for a player: [{'published', 'headline', 'story'}]. [] on any problem."""
    try:
        import requests
        r = requests.get(league.espn_request.NEWS_ENDPOINT, params={"playerId": pid}, timeout=10)
        feed = (r.json().get("news") or {}).get("feed") or []
    except Exception as e:
        print(f"Injuries: news lookup failed for {pid} ({e})")
        return []
    out = []
    for item in feed[:limit]:
        story = re.sub(r"<[^>]+>", " ", item.get("story", "") or "")
        out.append({"published": (item.get("published") or "")[:10],
                    "headline": item.get("headline", "") or "",
                    "story": re.sub(r"\s+", " ", story).strip()})
    return out


def fetch_cards(league, ids):
    """ESPN player-card data (rating, ownership, expected return) for player ids: {id: player dict}."""
    out = {}
    for i in range(0, len(ids), 40):
        try:
            data = league.espn_request.get_player_card(ids[i:i + 40], league.finalScoringPeriod)
        except Exception as e:
            print(f"Injuries: player-card lookup failed ({e})")
            continue
        for item in data.get("players", []):
            out[item.get("id")] = item.get("player") or item
    return out


def parse_return_date(v):
    """ESPN's expectedReturnDate is usually [year, month, day, ...]; tolerate a ms timestamp too."""
    try:
        if isinstance(v, (list, tuple)) and len(v) >= 3:
            return datetime.date(int(v[0]), int(v[1]), int(v[2]))
        if isinstance(v, (int, float)) and v > 1e9:
            return datetime.datetime.fromtimestamp(v / (1000 if v > 1e11 else 1), tz=ET).date()
    except Exception:
        pass
    return None


def news_hint(items):
    """First sentence in the latest news that talks about how long the player will be out."""
    for n in items or []:
        for sent in re.split(r"(?<=[.!?])\s+", f'{n["headline"]}. {n["story"]}'):
            if HINT_RE.search(sent):
                sent = sent.strip()
                return sent if len(sent) <= 120 else sent[:117].rstrip() + "..."
    return ""


def injury_section(league):
    """Tab listing every rostered player (and top free agents) who is out, then everyone day-to-day,
    best player first, with expected return. Click a name for news, games missed and averages."""
    ps = getattr(league, "pro_schedule", None) or {}
    pro_ids = {v: k for k, v in PRO_TEAM_MAP.items()}
    today = datetime.datetime.now(ET).date()
    seen_status = set()
    season_end = None  # date of the last scheduled NBA game
    for byp in ps.values():
        for games in (byp or {}).values():
            for g in games or []:
                gd = datetime.datetime.fromtimestamp(g["date"] / 1000, tz=ET).date()
                if season_end is None or gd > season_end:
                    season_end = gd

    def upcoming_games(pro_team):
        tid = pro_ids.get(pro_team)
        out = []
        for games in (ps.get(tid) or {}).values():
            for g in games or []:
                dt = datetime.datetime.fromtimestamp(g["date"] / 1000, tz=ET)
                if dt.date() >= today:
                    opp = g["awayProTeamId"] if g["homeProTeamId"] == tid else g["homeProTeamId"]
                    out.append((dt, ("vs " if g["homeProTeamId"] == tid else "@ ") + pro_name(opp)))
        return sorted(out)

    def add(pl, team, slot, fa=False):
        st = (getattr(pl, "injuryStatus", "") or "ACTIVE").upper()
        if st == "ACTIVE":
            return
        seen_status.add(st)
        entries.append({"pl": pl, "team": team, "st": st, "exp": getattr(pl, "expected_return_date", None),
                        "games": upcoming_games(pl.proTeam), "slot": slot, "fa": fa,
                        "rank": None, "own": None, "hint": ""})

    entries = []
    for t in league.teams:
        for pl in t.roster:
            add(pl, t.team_name, getattr(pl, "lineupSlot", "") or "")
    for pl in get_free_agents(league):
        add(pl, FA_LABEL, "", fa=True)
    print("Injuries: statuses seen:", sorted(seen_status), f"({len(entries)} players)")

    # ESPN player-card data: season rating (for sorting), ownership, and a return date if it has one
    cards = fetch_cards(league, [e["pl"].playerId for e in entries])
    for e in entries:
        raw = cards.get(e["pl"].playerId) or {}
        if not e["exp"]:
            e["exp"] = parse_return_date(raw.get("expectedReturnDate"))
        e["rank"] = ((raw.get("ratings") or {}).get("0") or {}).get("totalRanking")
        e["own"] = (raw.get("ownership") or {}).get("percentOwned")

    # news (injury specifics + a return timeline when there is no date)
    news = {}
    for e in sorted(entries, key=lambda e: e["st"] not in OUT_STATUSES)[:MAX_NEWS_LOOKUPS]:
        news[e["pl"].playerId] = fetch_news(league, e["pl"].playerId)
    for e in entries:
        e["hint"] = "" if e["exp"] else news_hint(news.get(e["pl"].playerId))
        e["missed"] = sum(1 for dt, _ in e["games"] if dt.date() < e["exp"]) if e["exp"] else None
    print(f"Injuries: {sum(1 for e in entries if e['exp'])} with a return date, "
          f"{sum(1 for e in entries if not e['exp'] and e['hint'])} with a timeline from news, "
          f"{sum(1 for e in entries if e['rank'])} with an ESPN rating")

    # best-to-worst sort key: ESPN season rating, else ownership %, else season stats
    def season_avg(pl):
        return ((pl.stats.get(f"{YEAR}_total") or {}).get("avg")) or {}

    pool = [season_avg(e["pl"]) for e in entries if season_avg(e["pl"])]
    zs = {}
    for c, ks in CATS:
        xs = [v for v in (get_stat(a, ks) for a in pool) if v is not None]
        if len(xs) > 1:
            mu = sum(xs) / len(xs)
            sd = (sum((x - mu) ** 2 for x in xs) / len(xs)) ** 0.5 or 1
            zs[c] = (mu, sd)

    def zscore(pl):
        a = season_avg(pl)
        return sum((get_stat(a, ks) - zs[c][0]) / zs[c][1] for c, ks in CATS
                   if c in zs and get_stat(a, ks) is not None) if a else -99

    have_rank = sum(1 for e in entries if e["rank"]) >= max(1, len(entries) // 2)
    have_own = sum(1 for e in entries if e["own"] is not None) >= max(1, len(entries) // 2)
    basis = "ESPN's season player rating" if have_rank else \
            "ownership %" if have_own else "season stats"
    print(f"Injuries: sorting best to worst by {basis}")

    def sort_key(e):
        if have_rank:
            return (e["rank"] is None, e["rank"] or 0, -zscore(e["pl"]), e["pl"].name)
        if have_own:
            return (e["own"] is None, -(e["own"] or 0), -zscore(e["pl"]), e["pl"].name)
        return (-zscore(e["pl"]), e["pl"].name)

    def fmt_date(d):
        return f"{d:%a} {d.month}/{d.day}"

    def is_season(e):
        """Out for the season: ESPN's return date is after the last NBA game, or the news says so."""
        if e["exp"]:
            return season_end is not None and e["exp"] > season_end
        return bool(SEASON_RE.search(e["hint"] or ""))

    def ret_html(e):
        if is_season(e):
            return '<b class="warn">Season</b>'
        return html.escape(fmt_date(e["exp"])) if e["exp"] else "TBD"

    def avg_line(pl):
        avg = season_avg(pl)
        total = (pl.stats.get(f"{YEAR}_total") or {}).get("total") or {}
        if not avg:
            return "No season stats yet."
        bits = []
        for c, ks in CATS:
            v = get_stat(avg, ks)
            val = fmt(c, v) if c in PCT else (f"{v:.1f}" if v is not None else "–")
            bits.append(f"{val} {c.rstrip('%')}")
        gp = total.get("GP")
        mn = avg.get("MIN") or avg.get("MPG")
        extra = (f"{gp:g} GP" if isinstance(gp, (int, float)) else "") + \
                (f" · {mn:.1f} MIN" if isinstance(mn, (int, float)) else "")
        return " · ".join(bits) + (f"<br><small>{extra}</small>" if extra else "")

    def panel(e):
        pl = e["pl"]
        nxt = ", ".join(f"{fmt_date(dt.date())} {opp}" for dt, opp in e["games"][:3]) or "None scheduled"
        in_lineup = e["slot"] not in ("", "BE", "IR")
        items = news.get(pl.playerId) or []
        news_html = "".join(
            f'<div class="nw"><b>{html.escape(n["headline"])}</b> <small>{html.escape(n["published"])}</small>'
            f'<div>{html.escape(n["story"][:700])}</div></div>' for n in items
        ) or '<div class="sub">No recent news found.</div>'
        missed = "" if e["missed"] is None else f"<div><b>Games missed before return:</b> about {e['missed']}</div>"
        rank = f'<div><b>ESPN season rank:</b> #{e["rank"]}</div>' if e["rank"] else ""
        warn = ('<div class="warn">In an active lineup slot (' + html.escape(e["slot"]) + ') on '
                + html.escape(e["team"]) + '</div>') if in_lineup else ""
        return (f'<div class="panel">{warn}'
                f'<div><b>Status:</b> {html.escape(STATUS_LABEL.get(e["st"], e["st"].title()))}</div>'
                f'<div><b>Expected return:</b> {ret_html(e)}</div>'
                f'{"<div><b>News timeline:</b> " + html.escape(e["hint"]) + "</div>" if e["hint"] else ""}'
                f'{missed}{rank}'
                f'<div><b>Fantasy team:</b> {html.escape(e["team"])} ({html.escape(e["slot"] or "–")})</div>'
                f'<div><b>Next games:</b> {html.escape(nxt)}</div>'
                f'<div><b>Season averages:</b> {avg_line(pl)}</div>'
                f'<h4>Latest news</h4>{news_html}</div>')

    def table(group):
        if not group:
            return '<div class="sub">None right now.</div>'
        body = ""
        for e in sorted(group, key=sort_key):
            pl = e["pl"]
            lineup = e["slot"] not in ("", "BE", "IR")
            fa = " fa" if e["fa"] else ""
            team = f"<i>{html.escape(e['team'])}</i>" if e["fa"] else html.escape(e["team"])
            slot = "<b class=warn>" + html.escape(e["slot"]) + "</b>" if lineup else \
                html.escape(e["slot"] or ("FA" if e["fa"] else "–"))
            ret = ret_html(e)
            body += (f'<tr class="pl{fa}"><td class="name"><a class="plink">{html.escape(pl.name)}</a></td>'
                     f'<td>{"#" + str(e["rank"]) if e["rank"] else "–"}</td>'
                     f'<td>{html.escape(pl.proTeam)}</td><td>{team}</td><td>{slot}</td>'
                     f'<td>{html.escape(STATUS_LABEL.get(e["st"], e["st"].title()))}</td><td>{ret}</td></tr>'
                     f'<tr class="det{fa}" hidden><td colspan="7">{panel(e)}</td></tr>')
        return ('<div class="wrap"><table class="inj"><thead><tr><th>Player</th><th>Rank</th><th>NBA</th>'
                '<th>Fantasy team</th><th>Slot</th><th>Status</th><th>Expected return</th></tr></thead>'
                f'<tbody>{body}</tbody></table></div>')

    outs = [e for e in entries if e["st"] in OUT_STATUSES]
    dtds = [e for e in entries if e["st"] not in OUT_STATUSES]
    return (
        f'<section id="injuries" hidden><h2>Injuries</h2>'
        f'<div class="sub">Sorted best to worst by {html.escape(basis)}. Click a name for injury news, games '
        f'missed and season averages. A <b class="warn">red</b> slot means the player is in an active lineup '
        f'spot. Expected return is a date; <b class="warn">Season</b> means out for the season and TBD means no date yet. '
        f'Free agents are the {FA_POOL} most-owned available players.</div>'
        f'<label class="sub"><input type="checkbox" id="fa-toggle" checked> Show free agents</label>'
        f'<h3>Out ({len(outs)})</h3>{table(outs)}'
        f'<h3>Day-to-day / questionable ({len(dtds)})</h3>{table(dtds)}</section>')


MAX_SCHED_WEEKS = 12  # how many weeks (this week + upcoming) the Schedule tab lets you page through


def days_for_week(league, w, current, sp):
    """Scoring days of matchup week w (this week or a later one)."""
    if w == current:
        return week_days(league, current, sp)
    mp = getattr(getattr(league, "settings", None), "matchup_periods", None) or {}
    full = mp.get(str(w)) or mp.get(w)
    try:
        full = sorted(int(x) for x in full) if full else []
    except (TypeError, ValueError):
        full = []
    if len(full) > 1:
        return full
    cur = week_days(league, current, sp)  # fallback: stack 7-day weeks after this one
    start = cur[-1] + 1 + 7 * (w - current - 1)
    return list(range(start, start + 7))


def fantasy_matchups_html(league, w, current):
    rows = ""
    for b in league.box_scores(matchup_period=w):
        h, a = b.home_team, b.away_team
        if not hasattr(h, "team_name") or not hasattr(a, "team_name"):
            continue
        if w == current:
            hs = rec(getattr(b, "home_wins", 0), getattr(b, "home_losses", 0), getattr(b, "home_ties", 0))
            as_ = rec(getattr(b, "away_wins", 0), getattr(b, "away_losses", 0), getattr(b, "away_ties", 0))
        else:
            hs = as_ = "–"
        rows += (f'<tr><td class="name">{html.escape(h.team_name)}</td><td>{hs}</td><td>vs</td>'
                 f'<td>{as_}</td><td class="name">{html.escape(a.team_name)}</td></tr>')
    return (f'<h3>Fantasy matchups</h3><div class="wrap narrow"><table><tbody>{rows}</tbody></table></div>'
            if rows else "")


def schedule_week(ps, days, sp, fm_html):
    """Calendar + games-per-team + back-to-backs for one matchup week. Returns (html, date range, game count)."""
    prev = days[0] - 1  # also loaded so a back-to-back that starts the night before the week is counted
    games = {d: {} for d in days + [prev]}
    for tid, by_period in ps.items():
        for d in games:
            for g in (by_period or {}).get(str(d), []) or []:
                games[d][(g["awayProTeamId"], g["homeProTeamId"])] = g["date"]

    dates, anchor = {}, None
    for d in days:
        if games[d]:
            dates[d] = datetime.datetime.fromtimestamp(min(games[d].values()) / 1000, tz=ET).date()
            anchor = anchor or (d, dates[d])
    for d in days:
        if d not in dates and anchor:
            dates[d] = anchor[1] + datetime.timedelta(days=d - anchor[0])
    if days[0] in dates:
        dates[prev] = dates[days[0]] - datetime.timedelta(days=1)

    def day_label(d):
        dt = dates.get(d)
        return f"{dt:%a} {dt.month}/{dt.day}" if dt else f"Day {d}"

    cal = ""
    for d in days:
        items = sorted(games[d].items(), key=lambda kv: kv[1])
        rows = "".join(f'<div class="g">{pro_name(a)} @ {pro_name(h)}</div>' for (a, h), _ in items) \
            or '<div class="g" style="color:var(--mut)">No games</div>'
        cls = "day today" if d == sp else "day"
        cal += f'<div class="{cls}"><div class="dh">{day_label(d)} <small>({len(items)})</small></div>{rows}</div>'

    team_days, prev_teams = {}, set()
    for d in days:
        for (a, h) in games[d]:
            team_days.setdefault(a, set()).add(d)
            team_days.setdefault(h, set()).add(d)
    for (a, h) in games[prev]:
        prev_teams.update((a, h))
    counts = {t: len(v) for t, v in team_days.items()}
    order = sorted(counts, key=lambda t: (-counts[t], pro_name(t)))
    n = len(order)
    body = ""
    for t in order:
        rk = 1 + sum(1 for o in counts.values() if o > counts[t])
        play = ", ".join(f"{dates[d]:%a}" if d in dates else str(d) for d in sorted(team_days[t]))
        body += (f'<tr><td class="name">{pro_name(t)}</td>'
                 f'<td style="{grad(rk, n)}" data-v="{counts[t]}"><b>{counts[t]}</b></td>'
                 f'<td class="name">{play}</td></tr>')
    games_tbl = ('<div class="wrap narrow"><table class="sortable"><thead><tr><th>Team</th><th>Games</th>'
                 f'<th>Days</th></tr></thead><tbody>{body}</tbody></table></div>')

    b2b = {}
    for t, ds in team_days.items():
        pairs = [(d, d + 1) for d in sorted(ds) if d + 1 in ds]
        if t in prev_teams and days[0] in ds:
            pairs.insert(0, (prev, days[0]))
        if pairs:
            b2b[t] = pairs
    body = ""
    for t in sorted(b2b, key=lambda t: (-len(b2b[t]), pro_name(t))):
        nights = ", ".join(
            f"{dates[a]:%a}-{dates[b]:%a}" if a in dates and b in dates else f"{a}-{b}"
            for a, b in b2b[t])
        body += (f'<tr><td class="name">{pro_name(t)}</td><td data-v="{len(b2b[t])}"><b>{len(b2b[t])}</b></td>'
                 f'<td class="name">{nights}</td></tr>')
    b2b_tbl = ('<div class="wrap narrow"><table class="sortable"><thead><tr><th>Team</th><th>Back-to-backs</th>'
               f'<th>Nights</th></tr></thead><tbody>{body}</tbody></table></div>') if body else \
        '<div class="sub">No back-to-backs this week.</div>'

    total = sum(len(games[d]) for d in days)
    rng = ""
    if days[0] in dates and days[-1] in dates:
        a_, b_ = dates[days[0]], dates[days[-1]]
        rng = f"{a_:%b} {a_.day} - {b_:%b} {b_.day}"
    content = (
        f'<div class="sub">{total} NBA games over {len(days)} days (times are Eastern). Today is outlined.</div>'
        f'{fm_html}<h3>NBA game calendar</h3><div class="wrap"><div class="cal">{cal}</div></div>'
        f'<h3>Games this week</h3><div class="sub">Teams with the most games are green.</div>{games_tbl}'
        f'<h3>Back-to-backs</h3><div class="sub">Teams playing two nights in a row (includes a back-to-back '
        f'that starts the night before the week begins).</div>{b2b_tbl}')
    return content, rng, total


def schedule_section(league, current, sp):
    """One tab: pick this week or any upcoming week (dropdown or Prev/Next)."""
    ps = getattr(league, "pro_schedule", None) or {}
    mp = getattr(getattr(league, "settings", None), "matchup_periods", None) or {}
    try:
        weeks = sorted(int(k) for k in mp if int(k) >= current)
    except (TypeError, ValueError):
        weeks = []
    if not weeks:
        weeks = list(range(current, current + 6))
    weeks = weeks[:MAX_SCHED_WEEKS]

    panes, opts, fm_ok = "", "", True
    for w in weeks:
        days = days_for_week(league, w, current, sp)
        fm_html = ""
        if fm_ok:
            try:
                fm_html = fantasy_matchups_html(league, w, current)
            except Exception as e:
                print(f"Schedule: fantasy matchups unavailable from week {w} on ({e})")
                fm_ok = False
        content, rng, total = schedule_week(ps, days, sp, fm_html)
        if total == 0 and w != current:
            continue  # past the end of the NBA season
        first = not panes
        tag = " (this week)" if w == current else ""
        opts += f'<option value="{w}">Week {w}{(" · " + rng) if rng else ""}{tag}</option>'
        panes += (f'<div class="swk" data-w="{w}"{"" if first else " hidden"}>'
                  f'<h3 style="margin-top:12px">Week {w}{(" · " + rng) if rng else ""}{tag}</h3>{content}</div>')
    return (
        '<section id="schedule" hidden><h2>Schedule</h2>'
        '<div class="schbar"><button id="schprev">&larr; Previous</button>'
        f'<select id="schsel">{opts}</select><button id="schnext">Next &rarr;</button></div>'
        f'{panes}</section>')


def overview_block(label, rows):
    """Compact card: top 5 players overall + the #1 player in each category."""
    if not rows:
        return ""
    ranked = [dict(r) for r in rows]
    rank_rows(ranked)
    top = "".join(f'<li><span>{name_html(r)}</span><b>{num(r["pts"])}</b></li>' for r in ranked[:5])
    cats = ""
    for c, _ in CATS:
        pool = [r for r in rows if r["rank_vals"][c] is not None and c not in r.get("unq", ())]
        if not pool:
            continue
        best = max(pool, key=lambda r: r["rank_vals"][c])
        cats += (f'<tr><td class="l">{c}</td><td class="l">{name_html(best)}</td>'
                 f'<td>{fmt(c, best["vals"][c])}</td></tr>')
    return (f'<div class="pcard"><div class="ph">{label}</div>'
            f'<div class="sub">Top 5 players overall (points, lowest wins)</div><ol>{top}</ol>'
            f'<div class="sub">Best in each category</div><table><tbody>{cats}</tbody></table></div>')


ALL_SPLITS = (("Season avg", "total", "avg"), ("Season total", "total", "total"),
              ("Last 7 (avg)", "last_7", "avg"), ("Last 15 (avg)", "last_15", "avg"),
              ("Last 30 (avg)", "last_30", "avg"))


def _cell(d, key, avg):
    v = get_stat(d, ["3PM", "3PTM"] if key == "3PM" else [key])
    return _cv(d, key, avg), (v if v is not None else -1)


def player_pool(league):
    """(owner label, player, is_free_agent) for every rostered player, then the free agents."""
    pool = [(t.team_name, pl, False) for t in league.teams for pl in t.roster]
    return pool + [(FA_LABEL, pl, True) for pl in get_free_agents(league)]


def all_players_section(league):
    """One tab with every player's stats. Dropdowns: stat split, and rostered / free agents / both."""
    heads = ["MIN", "PTS", "REB", "AST", "STL", "BLK", "3PM", "FG", "FG%", "FT", "FT%", "TO"]
    head = ('<th class="l">Player</th><th class="l">NBA</th><th class="l">Fantasy team</th><th>GP</th>'
            + "".join(f"<th>{h}</th>" for h in heads))
    pool = player_pool(league)
    tables, opts = "", ""
    for i, (label, key, kind) in enumerate(ALL_SPLITS):
        avg = kind == "avg"
        rows = []
        for owner, pl, fa in pool:
            sp_ = (getattr(pl, "stats", None) or {}).get(f"{YEAR}_{key}") or {}
            d = sp_.get(kind)
            if not d:
                continue
            gp = get_stat(sp_.get("total") or {}, ["GP"])
            cells = [(str(int(gp)) if gp else "–", gp or 0)]
            cells += [_cell(d, c, avg) for c in ("MIN", "PTS", "REB", "AST", "STL", "BLK", "3PM")]
            cells += [(_pair(d, "FGM", "FGA", avg), get_stat(d, ["FGM"]) or 0), _cell(d, "FG%", avg),
                      (_pair(d, "FTM", "FTA", avg), get_stat(d, ["FTM"]) or 0), _cell(d, "FT%", avg),
                      _cell(d, "TO", avg)]
            rows.append((get_stat(d, ["PTS"]) or 0, pl, owner, fa, cells))
        rows.sort(key=lambda r: -r[0])
        body = ""
        for _, pl, owner, fa, cells in rows:
            nm = html.escape(pl.name)
            if pl.playerId in PD:
                nm = f'<span class="pn" data-pid="{pl.playerId}">{nm}</span>'
            body += (f'<tr class="{"fa" if fa else "ro"}"><td class="l">{nm}</td><td class="l">{pl.proTeam}</td>'
                     f'<td class="l">{html.escape(owner)}</td>'
                     + "".join(f'<td data-v="{v}">{txt}</td>' for txt, v in cells) + "</tr>")
        tables += (f'<div class="wrap apt" data-i="{i}"{"" if i == 0 else " hidden"}>'
                   f'<table class="sortable"><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>')
        opts += f'<option value="{i}">{label}</option>'
    return (f'<section id="allp" hidden data-own="ro"><h2>All players</h2>'
            f'<div class="sub">Click a column to sort, click a name for full stats and this week\'s games. '
            f'Free agents are the {FA_POOL} most-owned available players.</div>'
            f'<select id="apown"><option value="ro">Rostered players</option>'
            f'<option value="fa">Free agents</option><option value="both">Both</option></select> '
            f'<select id="apsel">{opts}</select> '
            f'<input id="apq" placeholder="Search player, NBA team or fantasy team..." '
            f'style="width:100%;max-width:340px;padding:6px;margin:0 0 8px 6px">{tables}</section>')


CMP_SPLITS = (("season", "total", "avg"), ("l7", "last_7", "avg"), ("l15", "last_15", "avg"), ("l30", "last_30", "avg"))
CMP_KEYS = ["GP", "MIN", "PTS", "REB", "AST", "STL", "BLK", "3PM", "FGM", "FGA", "FG%", "FTM", "FTA", "FT%", "TO"]


def compare_data(league):
    """{playerId: {n: name, t: NBA team, o: owner, s: {split: [values in CMP_KEYS order]}}} for the compare tool."""
    out = {}
    for owner, pl, fa in player_pool(league):
        stats = getattr(pl, "stats", None) or {}
        splits = {}
        for sk, key, kind in CMP_SPLITS:
            sp_ = stats.get(f"{YEAR}_{key}") or {}
            d = sp_.get(kind)
            if not d:
                splits[sk] = None
                continue
            row = [get_stat(sp_.get("total") or {}, ["GP"])]
            for k in CMP_KEYS[1:]:
                v = get_stat(d, ["3PM", "3PTM"] if k == "3PM" else [k])
                row.append(None if v is None else round(v, 4))
            splits[sk] = row
        if any(splits.values()):
            out[pl.playerId] = {"n": pl.name, "t": pl.proTeam, "o": owner, "s": splits}
    return out


def compare_section():
    ins = "".join(f'<input class="cmpin" list="cmpl" placeholder="Player {i}" autocomplete="off">' for i in range(1, 5))
    return ('<section id="compare" hidden><h2>Compare players</h2>'
            '<div class="sub">Start typing a name and pick from the list (rostered players and free agents). '
            'Pick 2-4 players. Green marks the best value in each row; the last row counts how many of the 8 '
            'categories each player leads.</div>'
            f'<div class="cmpbar">{ins}<select id="cmpsplit"><option value="all">All splits</option>'
            '<option value="season">Season</option><option value="l7">Last 7</option>'
            '<option value="l15">Last 15</option><option value="l30">Last 30</option></select>'
            '<button id="cmpclr">Clear</button></div><datalist id="cmpl"></datalist>'
            '<div id="cmpout"><div class="sub">Pick at least two players.</div></div></section>')


CMP_JS = """
const CMP=__CMP__;
const CK=['GP','MIN','PTS','REB','AST','STL','BLK','3PM','FGM','FGA','FG%','FTM','FTA','FT%','TO'];
const CATK=['PTS','REB','AST','STL','BLK','3PM','FG%','FT%'];
const SPN={season:'Season average',l7:'Last 7',l15:'Last 15',l30:'Last 30'};
const cmpLab=id=>CMP[id].n+' ('+CMP[id].t+') \u2013 '+CMP[id].o;
const byLab={};
const cdl=document.getElementById('cmpl');
if(cdl)for(const id in CMP){const l=cmpLab(id);byLab[l]=id;const o=document.createElement('option');o.value=l;cdl.appendChild(o);}
const cv=(id,sp,k)=>{const r=CMP[id].s[sp];return r?r[CK.indexOf(k)]:null;};
const cf=(k,v)=>{if(v===null||v===undefined)return '\u2013';if(k==='FG%'||k==='FT%')return (v<=1?v*100:v).toFixed(2)+'%';if(k==='GP')return String(Math.round(v));return v.toFixed(1);};
const cpair=(id,sp,m,a)=>{const x=cv(id,sp,m),y=cv(id,sp,a);return (x===null||y===null)?'\u2013':x.toFixed(1)+'/'+y.toFixed(1);};
function cmpTable(ids,sp){
 const best={};
 CATK.concat(['TO']).forEach(k=>{const vs=ids.map(i=>cv(i,sp,k)).filter(v=>v!==null);
  best[k]=vs.length?(k==='TO'?Math.min(...vs):Math.max(...vs)):null;});
 const isBest=(i,k)=>{const v=cv(i,sp,k);return v!==null&&best[k]!==null&&v===best[k];};
 const led=ids.map(i=>CATK.filter(k=>isBest(i,k)).length);
 const row=(lab,fn,hk)=>'<tr><td class="l">'+lab+'</td>'+ids.map(i=>'<td'+(hk&&isBest(i,hk)?' class="best"':'')+'>'+fn(i)+'</td>').join('')+'</tr>';
 let h='<h3>'+SPN[sp]+'</h3><div class="wrap"><table class="cmp"><thead><tr><th class="l"></th>'+
  ids.map(i=>'<th><span class="pn" data-pid="'+i+'">'+CMP[i].n+'</span><br><small>'+CMP[i].t+' \u00b7 '+CMP[i].o+'</small></th>').join('')+'</tr></thead><tbody>';
 [['GP'],['MIN']].forEach(r=>{h+=row(r[0],i=>cf(r[0],cv(i,sp,r[0])));});
 ['PTS','REB','AST','STL','BLK','3PM'].forEach(k=>{h+=row(k,i=>cf(k,cv(i,sp,k)),k);});
 h+=row('FG',i=>cpair(i,sp,'FGM','FGA'));
 h+=row('FG%',i=>cf('FG%',cv(i,sp,'FG%')),'FG%');
 h+=row('FT',i=>cpair(i,sp,'FTM','FTA'));
 h+=row('FT%',i=>cf('FT%',cv(i,sp,'FT%')),'FT%');
 h+=row('TO (lower is better)',i=>cf('TO',cv(i,sp,'TO')),'TO');
 h+='<tr class="led"><td class="l">Categories led</td>'+led.map(n=>'<td><b>'+n+'/8</b></td>').join('')+'</tr>';
 return h+'</tbody></table></div>';
}
function cmpRender(){
 const ids=[...document.querySelectorAll('.cmpin')].map(i=>byLab[i.value]).filter((v,j,a)=>v&&a.indexOf(v)===j);
 const out=document.getElementById('cmpout');if(!out)return;
 if(ids.length<2){out.innerHTML='<div class="sub">Pick at least two players.</div>';return;}
 const sel=document.getElementById('cmpsplit').value;
 out.innerHTML=(sel==='all'?['season','l7','l15','l30']:[sel]).map(sp=>cmpTable(ids,sp)).join('');
}
document.querySelectorAll('.cmpin').forEach(i=>i.addEventListener('input',cmpRender));
const cs=document.getElementById('cmpsplit');if(cs)cs.addEventListener('change',cmpRender);
const cc=document.getElementById('cmpclr');
if(cc)cc.addEventListener('click',()=>{document.querySelectorAll('.cmpin').forEach(i=>i.value='');cmpRender();});
const apo=document.getElementById('apown');
if(apo)apo.addEventListener('change',()=>{document.getElementById('allp').dataset.own=apo.value;});
const psel=document.getElementById('poolsel');
if(psel)psel.addEventListener('change',()=>{document.getElementById('pstats').dataset.pool=psel.value;});
const ssel=document.getElementById('schsel');
if(ssel){
 const schShow=()=>document.querySelectorAll('.swk').forEach(p=>p.hidden=p.dataset.w!==ssel.value);
 ssel.addEventListener('change',schShow);
 document.getElementById('schprev').addEventListener('click',()=>{if(ssel.selectedIndex>0){ssel.selectedIndex--;schShow();}});
 document.getElementById('schnext').addEventListener('click',()=>{if(ssel.selectedIndex<ssel.options.length-1){ssel.selectedIndex++;schShow();}});
}
"""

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
    wk_nav = ""
    buttons = '<button data-t="overall" class="on">Overall</button>'
    for p, rows in sorted(weeks.items()):
        # past weeks are always final; the current week is final only when every matchup has a winner
        decided = all(r.get("final") for r in rows)
        live = (p == current) and not decided
        if live:
            sp0 = int(getattr(league, "scoringPeriodId", 0) or 0)
            live_week_totals(league, p, sp0, rows)
        rank_rows(rows)
        if not live:
            for r in rows:
                c = cum.setdefault(r["name"], [0, 0, 0, 0, 0])
                c[0] += r["pts"]; c[1] += 1; c[2] += r["w"]; c[3] += r["l"]; c[4] += r["t"]
        body = ""
        for r in rows:
            body += (f'<tr>{place_cell(r["place"])}'
                     f'<td class="name">{html.escape(r["name"])}</td>'
                     f'<td data-v="{-r["pts"]}"><b>{num(r["pts"])}</b></td>'
                     f'<td data-v="{r["w"] - r["l"]}">{rec(r["w"], r["l"], r["t"])}</td></tr>')
        board = (f'<div class="wrap narrow"><table class="sortable"><thead><tr><th>#</th><th>Team</th>'
                 f'<th>Points</th><th>Matchup cats</th></tr></thead><tbody>{body}</tbody></table></div>')
        tag = " (live, provisional)" if live else ""
        wk_nav += f'<button data-t="week{p}">Wk {p}</button>'
        sections += (
            f'<div class="pane" id="week{p}" data-top="weeks" hidden><h2>Week {p}{tag}</h2>'
            f'<div class="sub">Each team is ranked 1-{len(rows)} in every category (1 = best). '
            f'Your rank is your points, so lowest total wins. Ties share the same rank (two teams tied for 4th both get 4). '
            f'Small number = rank in that category.</div>'
            f'{grid_table(rows)}'
            f'<h3>Week {p} rankings</h3>{board}'
            f'<h3>Rank by category</h3>'
            f'<div class="sub">Each team\'s rank in every category. "Needs work" lists the weakest category (its rank in brackets).</div>'
            f'{rank_table(rows)}</div>')
    if weeks:  # newest week is the one shown first
        newest = max(weeks)
        sections = sections.replace(f'id="week{newest}" data-top', f'id="week{newest}" data-default="1" data-top', 1)
    weeks_section = (f'<section id="weeks" hidden><div class="snav" data-top="weeks">{wk_nav}</div>{sections}</section>'
                     if wk_nav else "")
    weeks_button = '<button data-t="weeks">Weeks</button>' if wk_nav else ""

    # ---- player leaders: today, yesterday, this week, season ----
    sp = int(getattr(league, "scoringPeriodId", 0) or 0)
    gp_map = {}
    days = []
    PD.clear()
    try:
        days = week_days(league, current, sp)
        log = week_log(league, current, sp, days)
        gp_map = {pid: len(v) for pid, v in log.items()}
        dates = day_dates(league, days)
        for t in league.teams:
            for pl in t.roster:
                PD[pl.playerId] = player_detail(league, t, pl, log, days, dates, sp)
        for pl in get_free_agents(league):
            PD[pl.playerId] = player_detail(league, FA_TEAM, pl, log, days, dates, sp)
        print(f"Player pop-ups built for {len(PD)} players")
    except Exception as e:
        print(f"Player pop-ups: could not build ({e})")
    fa_days = {}
    try:
        if get_free_agents(league):
            n_days = max(len([d for d in days if d <= sp]), 2) + 2
            fa_days = fa_day_stats(league, n_days)
    except Exception as e:
        print(f"Free agent daily stats: could not build ({e})")
    week_so_far = [d for d in days if d <= sp]
    ptabs = []  # (sid, button label, title, subtitle, rostered rows, all-players rows)
    for sid, label, d in (("ptoday", "Players: Today", sp), ("pyesterday", "Yesterday", sp - 1)):
        if d < 1:
            continue
        try:
            rows = players_from_boxes(daily_boxes(league, d), "day")
        except Exception as e:
            print(f"{label}: could not load ({e})")
            continue
        suffix = " (so far)" if sid == "ptoday" else ""
        ptabs.append((sid, label, f"Player leaders: {label.replace('Players: ', '')}{suffix}",
                      "Stats from this one day only.", rows, rows + fa_rows(league, "day", fa_days, [d])))
    try:
        rows = players_from_boxes(league.box_scores(matchup_period=current), "week", gp_map)
        ptabs.append(("pweek", "Week", f"Player leaders: Week {current} (so far)",
                      "Stats for this matchup week.", rows, rows + fa_rows(league, "week", fa_days, week_so_far)))
    except Exception as e:
        print(f"Players week: could not load ({e})")
    try:
        ptabs.append(("pseason", "Season", "Player leaders: Season",
                      "Full-season totals.",
                      players_from_rosters(league), None))
        ptabs[-1] = ptabs[-1][:5] + (ptabs[-1][4] + fa_rows(league, "season", fa_days),)
    except Exception as e:
        print(f"Players season: could not load ({e})")

    player_buttons, player_sections = "", ""
    has_fa = any(r.get("fa") for t in ptabs for r in t[5])
    for sid, label, title, sub, rows, rows_all in ptabs:
        sec = player_section(sid, title, sub, rows, rows_all if has_fa else None)
        if sec:
            player_buttons += f'<button data-t="{sid}">{label.replace("Players: ", "")}</button>'
            player_sections += sec
    by_id = {t[0]: t[4] for t in ptabs}
    by_all = {t[0]: t[5] for t in ptabs}
    ov = (("ptoday", "Today (so far)"), ("pweek", "This week"), ("pseason", "Season"))
    blocks = "".join(overview_block(lbl, by_id.get(sid) or []) for sid, lbl in ov)
    blocks_all = "".join(overview_block(lbl, by_all.get(sid) or []) for sid, lbl in ov)
    grid_style = 'style="grid-template-columns:repeat(auto-fit,minmax(300px,1fr))"'
    ov_html = (f'<div class="pl-ro"><div class="pgrid" {grid_style}>{blocks}</div></div>'
               f'<div class="pl-all"><div class="pgrid" {grid_style}>{blocks_all}</div></div>' if has_fa else
               f'<div class="pgrid" {grid_style}>{blocks}</div>')
    pool_bar = ('<div class="schbar"><label>Show: <select id="poolsel"><option value="ro">Rostered players</option>'
                '<option value="all">All players (including free agents)</option></select></label>'
                '<span class="sub" style="margin:0">Free agents are tagged <span class="fatag">FA</span></span></div>'
                if has_fa else "")
    pstats_section, pstats_button = "", ""
    if player_sections:
        pstats_section = (
            f'<section id="pstats" hidden data-pool="ro">{pool_bar}<div class="snav" data-top="pstats">'
            f'<button data-t="povr">Overview</button>{player_buttons}</div>'
            f'<div class="pane" id="povr" data-top="pstats" hidden><h2>Player stats at a glance</h2>'
            f'<div class="sub">Top of today, this week and the season. Open a tab above for the full top 5 in every category.</div>'
            f'{ov_html}</div>'
            f'{player_sections}</section>')
        pstats_button = '<button data-t="pstats">Player stats</button>'
    allp_section, allp_button = "", ""
    cmp_section, cmp_button, cmp_data = "", "", {}
    try:
        allp_section = all_players_section(league)
        allp_button = '<button data-t="allp">All players</button>'
    except Exception as e:
        print(f"All players: could not build ({e})")
    try:
        cmp_data = compare_data(league)
        cmp_section = compare_section()
        cmp_button = '<button data-t="compare">Compare</button>'
    except Exception as e:
        print(f"Compare: could not build ({e})")
    sched_section, sched_button = "", ""
    try:
        sched_section = schedule_section(league, current, sp)
        sched_button = '<button data-t="schedule">Schedule</button>'
    except Exception as e:
        print(f"Schedule: could not build ({e})")
    inj_section, inj_button = "", ""
    try:
        inj_section = injury_section(league)
        inj_button = '<button data-t="injuries">Injuries</button>'
    except Exception as e:
        print(f"Injuries: could not build ({e})")
    buttons = buttons.replace("Overall</button>", "Overall</button>" + sched_button + inj_button
                              + pstats_button + allp_button + cmp_button + weeks_button, 1)
    sections = sched_section + inj_section + pstats_section + allp_section + cmp_section + weeks_section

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
        lb_body += (f'<tr>{place_cell(place)}<td class="name">{html.escape(name)}</td>'
                    f'<td data-v="{-pts}"><b>{num(pts)}</b></td><td data-v="{wk}">{wk}</td>'
                    f'<td data-v="{cw - cl}">{rec(cw, cl, ct)}</td></tr>')
    lb_html = (f'<div class="wrap narrow"><table class="sortable"><thead><tr><th>#</th><th>Team</th>'
               f'<th>Total pts</th><th>Weeks</th><th>H2H cats</th></tr></thead>'
               f'<tbody>{lb_body}</tbody></table></div>') if lb else \
        '<div class="sub">No completed weeks yet.</div>'

    leaders = leader_cards(teams)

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

    favicon = urllib.parse.quote(LOGO_SVG, safe="")
    pd_json = json.dumps(PD).replace("</", "<\\/")
    cmp_json = json.dumps(cmp_data, separators=(",", ":")).replace("</", "<\\/")
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%b %d, %Y %H:%M UTC")
    page = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{APP_NAME}</title>
<link rel="icon" type="image/svg+xml" href="data:image/svg+xml,{favicon}">
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Big+Shoulders+Display:wght@600;700;800&family=Public+Sans:wght@400;600;700&display=swap" rel="stylesheet">
<style>
:root{{--floor:#ECEEF2;--surface:#fff;--surface2:#F5F6F9;--hover:#F1F3F8;--fg:#1B1D2A;--mut:#5B6275;--line:#DADEE7;
--ink:#161826;--orange:#F28C28;--ora-ink:#B94E00;--blue:#2F5BEA;--blue-soft:#E3EAFE;--red:#C62828;
--on:#1B1D2A;--onfg:#fff;--shadow:0 1px 2px rgba(22,24,38,.06),0 6px 18px rgba(22,24,38,.06);
--display:'Big Shoulders Display','Arial Narrow','Roboto Condensed',Impact,sans-serif;
--body:'Public Sans',system-ui,-apple-system,'Segoe UI',Roboto,sans-serif}}
@media(prefers-color-scheme:dark){{:root{{--floor:#0E1016;--surface:#171A23;--surface2:#1D212C;--hover:#1F2431;--fg:#E9ECF3;--mut:#98A0B3;--line:#2A2F3C;
--ora-ink:#F5A04A;--blue:#8DA8FF;--blue-soft:#232C4D;--red:#FF7A7A;--on:#F28C28;--onfg:#101218;--shadow:0 1px 2px rgba(0,0,0,.4)}}}}
*{{box-sizing:border-box}}
html{{scroll-padding-top:64px}}
body{{margin:0;background:var(--floor);color:var(--fg);font:15px/1.5 var(--body);-webkit-font-smoothing:antialiased}}
.page{{max-width:1180px;margin:0 auto;padding:20px 16px 56px}}
h1,h2,h3,h4{{font-family:var(--display);margin:0;line-height:1.1}}
h2{{font-size:32px;font-weight:800;margin:6px 0 10px}}
h3{{font-size:22px;font-weight:700;margin:30px 0 8px}}
h4{{font-size:18px;font-weight:700}}
.sub{{color:var(--mut);margin:4px 0 12px;font-size:14px;max-width:78ch}}
a{{color:var(--blue)}}
/* hero */
.hero{{position:relative;overflow:hidden;background:var(--ink);color:#fff;border-bottom:4px solid var(--orange)}}
.hero .court{{position:absolute;right:0;top:0;height:100%;width:min(640px,70%);pointer-events:none}}
.hero-in{{position:relative;max-width:1180px;margin:0 auto;padding:22px 16px;display:flex;align-items:center;gap:18px}}
.logo svg{{width:84px;height:84px;display:block;filter:drop-shadow(0 4px 10px rgba(0,0,0,.35))}}
.hero h1{{font-size:60px;font-weight:800;letter-spacing:.5px;text-transform:uppercase;line-height:.95}}
.hero .tag{{color:#B9BED0;font-size:14px;margin-top:6px}}
/* navigation */
.navbar{{position:sticky;top:0;z-index:20;background:var(--surface);border-bottom:1px solid var(--line);box-shadow:var(--shadow)}}
.nav{{max-width:1180px;margin:0 auto;padding:0 8px;display:flex;gap:2px;overflow-x:auto;scrollbar-width:none}}
.nav::-webkit-scrollbar{{display:none}}
.nav button{{flex:none;background:none;border:0;border-bottom:4px solid transparent;color:var(--mut);padding:13px 14px 9px;font:700 19px/1 var(--display);letter-spacing:.3px;cursor:pointer;transition:color .15s,border-color .15s}}
.nav button:hover{{color:var(--fg)}}
.nav button.on{{color:var(--fg);border-bottom-color:var(--orange)}}
.snav{{display:flex;gap:6px;flex-wrap:wrap;margin:4px 0 16px}}
.snav button{{border:1px solid var(--line);background:var(--surface);color:var(--fg);border-radius:8px;padding:7px 14px;font:600 14px var(--body);cursor:pointer}}
.snav button:hover{{border-color:var(--mut)}}
.snav button.on{{background:var(--on);color:var(--onfg);border-color:var(--on)}}
/* controls */
button,input,select{{font:inherit}}
input,select{{border:1px solid var(--line);background:var(--surface);color:var(--fg);border-radius:8px;padding:8px 10px;min-height:38px}}
.schbar button,.cmpbar button{{border:1px solid var(--line);background:var(--surface);color:var(--fg);border-radius:8px;padding:8px 14px;min-height:38px;font-weight:600;cursor:pointer}}
.schbar button:hover,.cmpbar button:hover{{border-color:var(--mut)}}
:focus-visible{{outline:3px solid var(--blue);outline-offset:2px}}
.schbar{{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:8px 0 14px}}
.schbar select{{flex:1;min-width:200px;max-width:360px}}
.cmpbar{{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 14px}}
.cmpbar input{{min-width:200px;flex:1}}
/* tables */
.wrap{{overflow-x:auto}}
.wrap:has(>table){{background:var(--surface);border:1px solid var(--line);border-radius:10px;box-shadow:var(--shadow)}}
.narrow{{max-width:560px}}
.apt{{max-height:75vh;overflow:auto}}
table{{border-collapse:separate;border-spacing:0;width:100%;font-size:14px;font-variant-numeric:tabular-nums}}
th{{background:var(--surface);color:var(--mut);font-weight:600;font-size:12.5px;cursor:pointer;position:sticky;top:0;z-index:1;border-bottom:2px solid var(--fg);padding:10px;text-align:right;white-space:nowrap}}
th:hover{{color:var(--fg)}}
td{{padding:8px 10px;border-bottom:1px solid var(--line);text-align:right;white-space:nowrap}}
tbody tr:last-child td{{border-bottom:0}}
tbody tr:hover td{{background:var(--hover)}}
td.name,th:nth-child(2){{text-align:left}}
td.l,th.l{{text-align:left}}
td:first-child:not(.l):not(.name){{color:var(--mut);font-family:var(--display);font-size:17px;font-weight:700}}
td.rk{{text-align:center;font-weight:700}}
sup{{color:var(--mut);margin-left:2px;font-size:10px}}
.medal{{display:inline-flex;align-items:center;justify-content:center;width:26px;height:26px;border-radius:50%;font:800 16px var(--display);color:#1B1D2A}}
.medal.m1{{background:#F2C14E}}.medal.m2{{background:#C9CED8}}.medal.m3{{background:#D9915B}}
/* leader + player cards */
.leaders{{display:grid;grid-template-columns:repeat(auto-fill,minmax(130px,1fr));gap:10px;margin-bottom:8px}}
.card{{background:var(--surface);border:1px solid var(--line);border-left:4px solid var(--orange);border-radius:8px;padding:9px 11px;display:flex;flex-direction:column;box-shadow:var(--shadow)}}
.card span{{color:var(--mut);font:700 18px var(--display)}}
.card b{{font-size:14px;line-height:1.25}}
.card small{{color:var(--mut);font-variant-numeric:tabular-nums}}
.pgrid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:12px}}
.pcard{{background:var(--surface);border:1px solid var(--line);border-radius:10px;padding:12px 14px;box-shadow:var(--shadow)}}
.ph{{font:800 24px var(--display);margin-bottom:6px;padding-bottom:6px;border-bottom:3px solid var(--orange)}}
.pcard ol{{margin:0;padding-left:22px;font-size:14px}}
.pcard li{{padding:3px 0}}
.pcard li::marker{{color:var(--ora-ink);font-weight:700}}
.pcard li span{{display:inline-block;max-width:190px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;vertical-align:bottom}}
.pcard li b{{float:right;font-variant-numeric:tabular-nums}}
.pcard table td{{padding:4px 6px;font-size:13px}}
.pcard .sub{{margin:10px 0 4px;font-size:12.5px}}
/* schedule calendar */
.cal{{display:grid;grid-template-columns:repeat(7,minmax(118px,1fr));gap:8px;min-width:830px;padding:2px}}
.day{{background:var(--surface);border:1px solid var(--line);border-radius:8px;overflow:hidden;font-size:12.5px}}
.dh{{background:var(--ink);color:#fff;font:700 17px var(--display);padding:6px 9px;margin:0}}
.dh small{{color:#B9BED0;font:400 12px var(--body)}}
.day.today .dh{{background:var(--orange);color:#1B1D2A}}
.day.today .dh small{{color:#3a2a10}}
.g{{padding:4px 9px;white-space:nowrap;border-top:1px solid var(--line)}}
.g:first-of-type{{border-top:0}}
/* injuries */
.inj td,.inj th{{text-align:left}}
.inj tr.pl{{cursor:pointer}}
.plink{{text-decoration:underline dotted;text-underline-offset:3px;font-weight:600}}
.inj tr.det td{{white-space:normal;background:var(--surface2)}}
.panel{{display:grid;gap:4px;padding:8px 4px;font-size:13px}}
.panel h4{{margin:10px 0 2px;font-size:17px}}
.nw{{padding:6px 0;border-top:1px solid var(--line)}}
.warn{{color:var(--red)}}
.hint{{font-style:italic;color:var(--mut)}}
.att{{color:var(--mut);font-size:10px}}
.fatag{{font-size:10.5px;font-weight:700;padding:1px 6px;border-radius:5px;background:var(--blue-soft);color:var(--blue);margin-left:3px}}
/* toggles driven by JS */
#pstats .pl-all{{display:none}}
#pstats[data-pool=all] .pl-ro{{display:none}}
#pstats[data-pool=all] .pl-all{{display:block}}
#allp[data-own=ro] tr.fa{{display:none}}
#allp[data-own=fa] tr.ro{{display:none}}
#injuries.nofa tr.fa{{display:none}}
/* compare */
table.cmp td,table.cmp th{{text-align:center}}
table.cmp td.l,table.cmp th.l{{text-align:left}}
table.cmp td.best{{background:hsl(120 55% 45% / .38);font-weight:700}}
table.cmp tr.led td{{border-top:2px solid var(--fg);font-size:15px}}
/* player pop-up */
#pm{{position:fixed;inset:0;background:rgba(10,12,20,.6);z-index:50;display:flex;align-items:flex-start;justify-content:center;padding:24px 10px;overflow:auto}}
#pm[hidden]{{display:none}}
.pmbox{{background:var(--surface);color:var(--fg);border-radius:14px;padding:20px;max-width:920px;width:100%;position:relative;border-top:6px solid var(--orange);box-shadow:0 20px 60px rgba(0,0,0,.4);animation:pop .16s ease-out}}
.pmx{{position:absolute;top:6px;right:12px;border:0;background:none;color:var(--mut);font-size:30px;line-height:1;cursor:pointer}}
.pmx:hover{{color:var(--fg)}}
.pn{{cursor:pointer;text-decoration:underline dotted;text-underline-offset:3px}}
.pn:hover{{color:var(--blue)}}
.pd h3{{font-size:34px;margin:0 0 2px}}
.pd h4{{margin:16px 0 6px}}
.pd table td,.pd table th{{text-align:right}}
.pd td.l,.pd th.l{{text-align:left}}
.pd tr.played td{{background:hsl(120 50% 45% / .22)}}
.pd tr.upc td{{background:hsl(215 80% 55% / .20)}}
.pd tr.dnp td{{background:hsl(0 60% 50% / .18)}}
.pd tr.off{{color:var(--mut)}}
@keyframes pop{{from{{opacity:0;transform:translateY(8px)}}to{{opacity:1;transform:none}}}}
@media(max-width:640px){{
 .hero-in{{padding:16px 12px;gap:12px}}.logo svg{{width:60px;height:60px}}.hero h1{{font-size:40px}}
 .hero .court{{opacity:.6}}.page{{padding:14px 10px 48px}}h2{{font-size:27px}}
 .nav button{{font-size:17px;padding:12px 11px 8px}}th,td{{padding:7px 8px}}.pmbox{{padding:14px}}
}}
@media(prefers-reduced-motion:reduce){{*{{animation:none!important;transition:none!important}}}}
</style></head><body>
<header class="hero">
<svg class="court" viewBox="0 0 600 220" preserveAspectRatio="xMaxYMid slice" aria-hidden="true" fill="none" stroke="#F28C28" stroke-opacity=".30" stroke-width="2.5">
<rect x="430" y="62" width="160" height="96"/><circle cx="430" cy="110" r="46"/><circle cx="574" cy="110" r="8"/><path d="M588 96V124"/>
<path d="M600 18H540A120 120 0 0 0 540 202H600"/><path d="M430 62V158" stroke-dasharray="6 7"/></svg>
<div class="hero-in"><span class="logo">{LOGO_SVG}</span><div><h1>{APP_NAME}</h1>
<div class="tag">8-category league &middot; Updated {stamp}</div></div></div></header>
<div class="navbar"><div class="nav">{buttons}</div></div>
<main class="page">
{overall}
{sections}
</main>
<div id="pm" hidden><div class="pmbox"><button class="pmx" aria-label="Close">&times;</button><div id="pmb"></div></div></div>
<script>
const PD={pd_json};
const secs=[...document.querySelectorAll('section')],last={{}};
const show=id=>{{
 const el=document.getElementById(id); if(!el) return;
 let top=id,pane=null;
 if(el.classList.contains('pane')){{top=el.dataset.top;pane=id;last[top]=id;}}
 else if(last[id]) pane=last[id];
 else {{const f=document.querySelector('.pane[data-top="'+id+'"][data-default]')||document.querySelector('.pane[data-top="'+id+'"]'); if(f) pane=f.id;}}
 secs.forEach(s=>s.hidden=s.id!==top);
 document.querySelectorAll('.nav button').forEach(b=>b.classList.toggle('on',b.dataset.t===top));
 if(pane){{
  document.querySelectorAll('.pane[data-top="'+top+'"]').forEach(p=>p.hidden=p.id!==pane);
  document.querySelectorAll('.snav[data-top="'+top+'"] button').forEach(b=>b.classList.toggle('on',b.dataset.t===pane));
 }}
 history.replaceState(null,'','#'+(pane||top));
}};
document.querySelectorAll('.nav button,.snav button').forEach(b=>b.addEventListener('click',()=>show(b.dataset.t)));
""" + CMP_JS.replace("__CMP__", cmp_json) + f"""
const aps=document.getElementById('apsel');
if(aps)aps.addEventListener('change',()=>document.querySelectorAll('.apt').forEach(t=>t.hidden=t.dataset.i!==aps.value));
const apq=document.getElementById('apq');
if(apq)apq.addEventListener('input',()=>{{const v=apq.value.toLowerCase();
 document.querySelectorAll('.apt tbody tr').forEach(r=>r.hidden=!r.textContent.toLowerCase().includes(v));}});
const h=location.hash.slice(1); if(h&&document.getElementById(h)) show(h);
const pm=document.getElementById('pm'),pmb=document.getElementById('pmb');
document.addEventListener('click',e=>{{
 const n=e.target.closest('.pn');
 if(n){{pmb.innerHTML=PD[n.dataset.pid]||'<p>No details available.</p>';pm.hidden=false;return;}}
 if(e.target===pm||e.target.closest('.pmx'))pm.hidden=true;
}});
document.addEventListener('keydown',e=>{{if(e.key==='Escape')pm.hidden=true;}});
const fat=document.getElementById('fa-toggle');
if(fat) fat.addEventListener('change',()=>document.getElementById('injuries').classList.toggle('nofa',!fat.checked));
document.querySelectorAll('tr.pl').forEach(r=>r.addEventListener('click',()=>{{
 const d=r.nextElementSibling; d.hidden=!d.hidden;
}}));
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
