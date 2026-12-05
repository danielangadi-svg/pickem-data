"""Pull the data Daniel's weekly pick'em research needs into one file.

Writes data/latest.md (read by the scheduled research task) and data/latest.json.

1. Odds + confirmed kick-off times for the next 6 days, from The Odds API
   (all UK bookmakers it carries), for the Premier League, Championship,
   League One and League Two. Needs the ODDS_API_KEY secret.
2. League tables (GF/GA/points) and xG / xGA per team from FotMob's public
   stats feed. This part is best-effort: if FotMob refuses or a league has no
   xG coverage, the file says so for that league and the research task falls
   back to asking for a footystats screenshot of just that league.
"""

import json
import os
import statistics
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests

UK = ZoneInfo("Europe/London")
NOW = datetime.now(timezone.utc)
HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept": "application/json",
}

LEAGUES = [
    # (label, Odds API sport key, FotMob league id)
    ("Premier League", "soccer_epl", 47),
    ("Championship", "soccer_efl_champ", 48),
    ("League One", "soccer_england_league1", 108),
    ("League Two", "soccer_england_league2", 109),
]

problems = []


# ---------------------------------------------------------------- odds
def fetch_odds(sport_key, api_key):
    resp = requests.get(
        f"https://api.the-odds-api.com/v4/sports/{sport_key}/odds",
        params={
            "apiKey": api_key,
            "regions": "uk",
            "markets": "h2h",
            "oddsFormat": "decimal",
            "dateFormat": "iso",
            "commenceTimeFrom": NOW.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "commenceTimeTo": (NOW + timedelta(days=6)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
        timeout=30,
    )
    remaining = resp.headers.get("x-requests-remaining")
    resp.raise_for_status()
    return resp.json(), remaining


def summarise_event(ev):
    home, away = ev["home_team"], ev["away_team"]
    ko = datetime.fromisoformat(ev["commence_time"].replace("Z", "+00:00")).astimezone(UK)
    prices = {home: {}, "Draw": {}, away: {}}
    for book in ev.get("bookmakers", []):
        for market in book.get("markets", []):
            if market.get("key") != "h2h":
                continue
            for out in market.get("outcomes", []):
                if out["name"] in prices:
                    prices[out["name"]][book["title"]] = out["price"]
    outcomes = []
    for label, side in (("Home", home), ("Draw", "Draw"), ("Away", away)):
        books = prices[side]
        # Drop stale/suspended quotes (e.g. 1.04 when everyone else says 3.00).
        if len(books) >= 3:
            mid = statistics.median(books.values())
            books = {t: p for t, p in books.items() if p >= mid * 0.6}
        vals = list(books.values())
        named = {t: p for t, p in books.items()}
        outcomes.append({
            "outcome": label,
            "team": side,
            "median": round(statistics.median(vals), 2) if vals else None,
            "min": min(vals) if vals else None,
            "max": max(vals) if vals else None,
            "n_books": len(vals),
            "by_book": named,
        })
    return {
        "kickoff_uk": ko.strftime("%a %d %b %H:%M"),
        "kickoff_iso": ko.isoformat(),
        "home": home,
        "away": away,
        "saturday_1230_excluded": ko.weekday() == 5 and (ko.hour, ko.minute) < (15, 0),
        "odds": outcomes,
    }


# ---------------------------------------------------------------- FotMob
def get_json(url, **params):
    r = requests.get(url, params=params, headers=HEADERS, timeout=30)
    r.raise_for_status()
    return r.json()


def parse_table(league_json):
    """FotMob's table shape has moved around over time; search defensively."""
    rows = []

    def walk(node):
        if isinstance(node, dict):
            if isinstance(node.get("all"), list) and node["all"] and "scoresStr" in node["all"][0]:
                rows.extend(node["all"])
                return
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    xg_rows = []

    def walk_xg(node):
        # FotMob's table also carries an "xg" view with xg / xgConceded per team.
        if isinstance(node, dict):
            if isinstance(node.get("xg"), list) and node["xg"] and isinstance(node["xg"][0], dict) \
                    and "xgConceded" in node["xg"][0]:
                xg_rows.extend(node["xg"])
                return
            for v in node.values():
                walk_xg(v)
        elif isinstance(node, list):
            for v in node:
                walk_xg(v)

    walk(league_json.get("table", league_json))
    walk_xg(league_json.get("table", league_json))
    table = {}
    for row in rows:
        try:
            gf, ga = (int(x) for x in row["scoresStr"].split("-"))
        except Exception:
            gf = ga = None
        table[row["name"]] = {
            "pos": row.get("idx"), "played": row.get("played"), "pts": row.get("pts"),
            "gf": gf, "ga": ga,
        }
    table_xg = {r.get("name"): (r.get("xg"), r.get("xgConceded")) for r in xg_rows}
    return table, table_xg


def parse_xg(league_json):
    """Fetch every team stat FotMob lists whose name mentions expected goals."""
    stats = {}
    teams_stats = (league_json.get("stats") or {}).get("teams") or []
    for s in teams_stats:
        name = (s.get("name") or "") + " " + (s.get("header") or "")
        url = s.get("fetchAllUrl")
        if not url or "expected" not in name.lower() and "xg" not in name.lower():
            continue
        data = get_json(url)
        top = (data.get("TopLists") or [{}])[0]
        stats[s.get("header") or s.get("name")] = {
            row["ParticipantName"]: row.get("StatValue") for row in top.get("StatList", [])
        }
    return stats


FOTMOB_URLS = [
    "https://www.fotmob.com/api/data/leagues",
    "https://www.fotmob.com/api/leagues",
]


def fetch_fotmob(league_id):
    errors = []
    for url in FOTMOB_URLS:
        try:
            league_json = get_json(url, id=league_id, ccode3="GBR")
        except Exception as exc:
            errors.append(f"{url}: {exc}")
            continue
        table, table_xg = parse_table(league_json)
        try:
            xg_stats = parse_xg(league_json)
        except Exception as exc:
            errors.append(f"stats lists: {exc}")
            xg_stats = {}
        if table_xg and any(v[0] is not None for v in table_xg.values()):
            xg_stats.setdefault("table expected goals", {t: v[0] for t, v in table_xg.items()})
            xg_stats.setdefault("table xg conceded", {t: v[1] for t, v in table_xg.items()})
        return table, xg_stats, errors
    raise RuntimeError(" | ".join(errors))


def fetch_understat_epl():
    """Premier League only. Season xG/xGA summed from Understat's team match history."""
    season = NOW.year if NOW.month >= 7 else NOW.year - 1
    html = requests.get(f"https://understat.com/league/EPL/{season}", headers=HEADERS, timeout=30).text
    marker = "teamsData = JSON.parse('"
    start = html.index(marker) + len(marker)
    raw = html[start:html.index("')", start)]
    data = json.loads(raw.encode().decode("unicode_escape"))
    xg, xga = {}, {}
    for team in data.values():
        hist = team.get("history", [])
        xg[team["title"]] = round(sum(float(h["xG"]) for h in hist), 1)
        xga[team["title"]] = round(sum(float(h["xGA"]) for h in hist), 1)
    return xg, xga


def pick_stat(xg_stats, *needles, exclude=()):
    for header, values in xg_stats.items():
        h = header.lower()
        if all(n in h for n in needles) and not any(e in h for e in exclude):
            return values
    return {}


# ---------------------------------------------------------------- output
def main():
    api_key = os.environ.get("ODDS_API_KEY")
    if not api_key:
        problems.append("ODDS_API_KEY is not set, so no odds were pulled.")

    out = {"pulled_utc": NOW.isoformat(), "leagues": []}
    remaining = None

    for label, sport_key, fotmob_id in LEAGUES:
        league = {"league": label, "fixtures": [], "table": [], "notes": []}

        if api_key:
            try:
                events, remaining = fetch_odds(sport_key, api_key)
                league["fixtures"] = sorted(
                    (summarise_event(e) for e in events), key=lambda f: f["kickoff_iso"]
                )
                if not events:
                    league["notes"].append("No fixtures in the next 6 days (cup weekend or break).")
            except Exception as exc:
                league["notes"].append(f"Odds pull failed: {exc}")

        table, xg, xga = {}, {}, {}
        try:
            table, xg_stats, errs = fetch_fotmob(fotmob_id)
            xg = pick_stat(xg_stats, "expected", exclude=("conceded", "against", "difference"))
            xga = pick_stat(xg_stats, "conceded") or pick_stat(xg_stats, "against")
        except Exception as exc:
            league["notes"].append(f"FotMob pull failed ({str(exc)[:300]}).")
        if label == "Premier League" and not xg:
            try:
                xg, xga = fetch_understat_epl()
                league["notes"].append("xG/xGA from Understat (FotMob unavailable).")
            except Exception as exc:
                league["notes"].append(f"Understat pull failed ({str(exc)[:200]}).")
        if not table and (xg or xga):
            table = {t: {"pos": None, "played": None, "pts": None, "gf": None, "ga": None} for t in xg}
        if not xg:
            league["notes"].append("No xG for this league: ask Daniel for a footystats screenshot of it.")
        try:
            for team, row in sorted(table.items(), key=lambda kv: kv[1]["pos"] or 99):
                xg_val, xga_val = xg.get(team), xga.get(team)
                row = dict(row, team=team, xg=xg_val, xga=xga_val)
                if xg_val is not None and row["gf"] is not None:
                    row["gf_minus_xg"] = round(row["gf"] - xg_val, 1)
                if xga_val is not None and row["ga"] is not None:
                    row["ga_minus_xga"] = round(row["ga"] - xga_val, 1)
                league["table"].append(row)
            if not table:
                league["notes"].append("No league table pulled.")
        except Exception as exc:
            league["notes"].append(f"Table build failed ({exc}).")

        out["leagues"].append(league)

    out["odds_api_requests_remaining"] = remaining
    out["problems"] = problems

    os.makedirs("data", exist_ok=True)
    with open("data/latest.json", "w") as f:
        json.dump(out, f, indent=1)
    with open("data/latest.md", "w") as f:
        f.write(render_md(out))
    print(render_md(out)[:3000])


def fmt(x):
    return "-" if x is None else (f"{x:.2f}" if isinstance(x, float) else str(x))


def render_md(out):
    pulled = datetime.fromisoformat(out["pulled_utc"]).astimezone(UK)
    lines = [f"# Pick'em data pulled {pulled:%a %d %b %Y %H:%M} UK time", ""]
    lines.append("Odds: The Odds API, UK bookmakers, decimal, match result. "
                 "Kick-offs are confirmed UK times. xG/xGA: FotMob season totals. "
                 "GF-xG > 0 = finishing above process; GA-xGA < 0 = conceding less than process.")
    for p in out["problems"]:
        lines.append(f"**PROBLEM:** {p}")
    for lg in out["leagues"]:
        lines += ["", f"## {lg['league']}"]
        for n in lg["notes"]:
            lines.append(f"_Note: {n}_")
        if lg["fixtures"]:
            lines.append("")
            lines.append("| Kick-off (UK) | Fixture | Home | Draw | Away | Books |")
            lines.append("|---|---|---|---|---|---|")
            for fx in lg["fixtures"]:
                h, d, a = fx["odds"]
                flag = " (Sat pre-3pm: EXCLUDED)" if fx["saturday_1230_excluded"] else ""
                lines.append(
                    f"| {fx['kickoff_uk']}{flag} | {fx['home']} v {fx['away']} | "
                    f"{fmt(h['median'])} ({fmt(h['min'])}-{fmt(h['max'])}) | "
                    f"{fmt(d['median'])} | "
                    f"{fmt(a['median'])} ({fmt(a['min'])}-{fmt(a['max'])}) | {h['n_books']} |"
                )
            lines.append("")
            lines.append("Named prices (home / draw / away):")
            for fx in lg["fixtures"]:
                h, d, a = fx["odds"]
                parts = []
                for book in sorted(h["by_book"])[:5]:
                    parts.append(f"{book} {fmt(h['by_book'].get(book))}/{fmt(d['by_book'].get(book))}/{fmt(a['by_book'].get(book))}")
                lines.append(f"- {fx['home']} v {fx['away']}: " + "; ".join(parts))
        if lg["table"]:
            lines.append("")
            lines.append("| Pos | Team | P | Pts | GF | GA | xG | xGA | xGD | GF-xG | GA-xGA |")
            lines.append("|---|---|---|---|---|---|---|---|---|---|---|")
            for r in lg["table"]:
                xgd = round(r["xg"] - r["xga"], 1) if r.get("xg") is not None and r.get("xga") is not None else None
                lines.append(
                    f"| {fmt(r['pos'])} | {r['team']} | {fmt(r['played'])} | {fmt(r['pts'])} | "
                    f"{fmt(r['gf'])} | {fmt(r['ga'])} | {fmt(r.get('xg'))} | {fmt(r.get('xga'))} | "
                    f"{fmt(xgd)} | {fmt(r.get('gf_minus_xg'))} | {fmt(r.get('ga_minus_xga'))} |"
                )
    lines += ["", f"Odds API requests left this month: {fmt(out['odds_api_requests_remaining'])}"]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    main()
    sys.exit(0)
