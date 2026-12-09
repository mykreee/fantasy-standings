"""Pulls ESPN fantasy basketball data and builds site/index.html.
Overall tab + one tab per matchup week. In every table, each team is ranked
1..N in each of the 8 categories (ties share the better rank); rank = points (1st = 1 point), lowest total wins."""
import os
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
ET = ZoneInfo("America/New_York")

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


def live_week_totals(league, p, sp, rows):
    """ESPN's matchup totals can lag until a day is finalized. For a week still in progress,
    rebuild each team's totals by adding up every day's started players (bench/IR excluded),
    then recompute each matchup's category W-L-T. Returns True if rows were updated."""
    keys = [k for _, ks in CATS for k in ks if k not in PCT] + ["FGM", "FGA", "FTM", "FTA"]
    days = [d for d in week_days(league, p, sp) if d <= sp]
    tot = {}
    try:
        for d in days:
            for b in league.box_scores(scoring_period=d, matchup_total=False):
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


def grid_table(rows, extra_head="", extra_cells=lambda r: "", name_head="Team"):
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
        body += (f'<tr><td data-v="{-r["place"]}">{r["place"]}</td>'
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
_debug_printed = False


def make_player(name, team, d, scope):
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
    counting = [vals[c] or 0 for c, _ in CATS if c not in PCT]
    if not (any(counting) or (fga or 0) > 0 or (fta or 0) > 0):
        return None  # did not play
    min_fga, min_fta = MIN_ATT[scope]
    rv = dict(vals)
    if fga is not None and fga < min_fga:
        rv["FG%"] = None
    if fta is not None and fta < min_fta:
        rv["FT%"] = None
    return {"name": f"{name} ({team})", "vals": vals, "rank_vals": rv}


def players_from_boxes(boxes, scope):
    rows = []
    for b in boxes:
        for team, lineup in ((b.home_team, getattr(b, "home_lineup", [])),
                             (b.away_team, getattr(b, "away_lineup", []))):
            if not hasattr(team, "team_abbrev"):
                continue
            for pl in lineup:
                r = make_player(pl.name, team.team_abbrev, pl.points_breakdown or {}, scope)
                if r:
                    rows.append(r)
    return rows


def players_from_rosters(league):
    rows = []
    for t in league.teams:
        for pl in t.roster:
            d = (pl.stats.get(f"{YEAR}_total") or {}).get("total") or {}
            r = make_player(pl.name, t.team_abbrev, d, "season")
            if r:
                rows.append(r)
    return rows


def top5_cards(rows):
    out = ""
    for c, _ in CATS:
        pool = [r for r in rows if r["rank_vals"][c] is not None]
        pool.sort(key=lambda r: -r["rank_vals"][c])
        items = "".join(
            f'<li><span>{html.escape(r["name"])}</span><b>{fmt(c, r["vals"][c])}</b></li>'
            for r in pool[:5])
        out += f'<div class="pcard"><div class="ph">{c}</div><ol>{items}</ol></div>'
    return out


def player_section(sid, title, sub, rows):
    if not rows:
        return ""
    ranked = [dict(r) for r in rows]
    rank_rows(ranked)
    return (
        f'<section id="{sid}" hidden><h2>{title}</h2><div class="sub">{sub}</div>'
        f'<h3>Top 5 in each category</h3><div class="pgrid">{top5_cards(rows)}</div>'
        f'<h3>Top 5 players overall</h3>'
        f'<div class="sub">All {len(rows)} players who played are ranked 1-{len(rows)} in each '
        f'category (same as the teams); ranks add up to points, lowest wins. '
        f'FG%/FT% need a minimum number of attempts.</div>'
        f'{grid_table(ranked[:5], name_head="Player")}</section>')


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


def schedule_section(league, current, sp):
    """One tab: fantasy matchups, NBA game calendar, games-per-team and back-to-back tables."""
    ps = getattr(league, "pro_schedule", None) or {}
    days = week_days(league, current, sp)

    games = {d: {} for d in days}  # day -> {(away, home): tip-off ms}
    for tid, by_period in ps.items():
        for d in days:
            for g in (by_period or {}).get(str(d), []) or []:
                games[d][(g["awayProTeamId"], g["homeProTeamId"])] = g["date"]

    # calendar date for each scoring period (anchored on any day that has games)
    dates, anchor = {}, None
    for d in days:
        if games[d]:
            ms = min(games[d].values())
            dates[d] = datetime.datetime.fromtimestamp(ms / 1000, tz=ET).date()
            anchor = anchor or (d, dates[d])
    for d in days:
        if d not in dates and anchor:
            dates[d] = anchor[1] + datetime.timedelta(days=d - anchor[0])

    def day_label(d):
        dt = dates.get(d)
        return f"{dt:%a} {dt.month}/{dt.day}" if dt else f"Day {d}"

    # --- calendar ---
    cal = ""
    for d in days:
        items = sorted(games[d].items(), key=lambda kv: kv[1])
        rows = "".join(f'<div class="g">{pro_name(a)} @ {pro_name(h)}</div>' for (a, h), _ in items) \
            or '<div class="g" style="color:var(--mut)">No games</div>'
        cls = "day today" if d == sp else "day"
        cal += f'<div class="{cls}"><div class="dh">{day_label(d)} <small>({len(items)})</small></div>{rows}</div>'

    # --- games per NBA team + back-to-backs ---
    team_days = {}
    for d in days:
        for (a, h) in games[d]:
            team_days.setdefault(a, set()).add(d)
            team_days.setdefault(h, set()).add(d)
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

    # --- fantasy matchups ---
    fm = ""
    try:
        for b in league.box_scores(matchup_period=current):
            h, a = b.home_team, b.away_team
            if not hasattr(h, "team_name") or not hasattr(a, "team_name"):
                continue
            hs = rec(getattr(b, "home_wins", 0), getattr(b, "home_losses", 0), getattr(b, "home_ties", 0))
            as_ = rec(getattr(b, "away_wins", 0), getattr(b, "away_losses", 0), getattr(b, "away_ties", 0))
            fm += (f'<tr><td class="name">{html.escape(h.team_name)}</td><td>{hs}</td><td>vs</td>'
                   f'<td>{as_}</td><td class="name">{html.escape(a.team_name)}</td></tr>')
    except Exception as e:
        print(f"Schedule: could not load fantasy matchups ({e})")
    fm_html = (f'<h3>Fantasy matchups</h3><div class="wrap narrow"><table><tbody>{fm}</tbody></table></div>'
               if fm else "")

    total = sum(len(games[d]) for d in days)
    return (
        f'<section id="schedule" hidden><h2>Week {current} schedule</h2>'
        f'<div class="sub">{total} NBA games over {len(days)} days (times are Eastern). '
        f'Today is outlined.</div>{fm_html}'
        f'<h3>NBA game calendar</h3><div class="wrap"><div class="cal">{cal}</div></div>'
        f'<h3>Games this week</h3><div class="sub">Teams with the most games are green.</div>{games_tbl}'
        f'<h3>Back-to-backs</h3><div class="sub">Teams playing two nights in a row inside this week '
        f'(a back-to-back that starts the day before the week is not counted).</div>{b2b_tbl}</section>')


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

    # ---- player leaders: today, yesterday, this week, season ----
    sp = int(getattr(league, "scoringPeriodId", 0) or 0)
    ptabs = []  # (sid, button label, title, subtitle, rows)
    for sid, label, d in (("ptoday", "Players: Today", sp), ("pyesterday", "Yesterday", sp - 1)):
        if d < 1:
            continue
        try:
            rows = players_from_boxes(league.box_scores(scoring_period=d, matchup_total=False), "day")
        except Exception as e:
            print(f"{label}: could not load ({e})")
            continue
        suffix = " (so far)" if sid == "ptoday" else ""
        ptabs.append((sid, label, f"Player leaders: {label.replace('Players: ', '')}{suffix}",
                      "Stats from this one day only.", rows))
    try:
        rows = players_from_boxes(league.box_scores(matchup_period=current), "week")
        ptabs.append(("pweek", "Week", f"Player leaders: Week {current} (so far)",
                      "Stats for this matchup week.", rows))
    except Exception as e:
        print(f"Players week: could not load ({e})")
    try:
        ptabs.append(("pseason", "Season", "Player leaders: Season",
                      "Full-season totals for players on a roster in this league.",
                      players_from_rosters(league)))
    except Exception as e:
        print(f"Players season: could not load ({e})")

    player_buttons, player_sections = "", ""
    for sid, label, title, sub, rows in ptabs:
        sec = player_section(sid, title, sub, rows)
        if sec:
            player_buttons += f'<button data-t="{sid}">{label}</button>'
            player_sections += sec
    sched_section, sched_button = "", ""
    try:
        sched_section = schedule_section(league, current, sp)
        sched_button = '<button data-t="schedule">Schedule</button>'
    except Exception as e:
        print(f"Schedule: could not build ({e})")
    buttons = buttons.replace("Overall</button>", "Overall</button>" + sched_button + player_buttons, 1)
    sections = sched_section + player_sections + sections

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
.pgrid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:8px}}
.pcard{{background:var(--card);border-radius:8px;padding:8px}} .ph{{font-weight:700;margin-bottom:4px}}
.pcard ol{{margin:0;padding-left:20px;font-size:13px}} .pcard li{{padding:2px 0}}
.pcard li span{{display:inline-block;max-width:150px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;vertical-align:bottom}}
.pcard li b{{float:right}}
.cal{{display:grid;grid-template-columns:repeat(7,minmax(110px,1fr));gap:6px;min-width:780px}}
.day{{background:var(--card);border-radius:8px;padding:6px;font-size:12px}}
.day.today{{outline:2px solid #3b82f6}} .dh{{font-weight:700;margin-bottom:4px}}
.dh small{{color:var(--mut);font-weight:400}} .g{{padding:1px 0;white-space:nowrap}}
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
