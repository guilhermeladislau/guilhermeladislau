#!/usr/bin/env python3
"""Regenerate the dynamic parts of the GitHub profile README.

Writes the SVG cards in assets/ and rewrites the marked sections of README.md.
Only public data is used: public repositories and public events.
Standard library only, so the workflow needs no install step.

Usage:  GH_TOKEN=<token> python scripts/update_profile.py
"""

from __future__ import annotations

import datetime as dt
import html
import json
import os
import re
import sys
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path

try:
    from zoneinfo import ZoneInfo

    TZ = ZoneInfo(os.environ.get("PROFILE_TZ", "America/Sao_Paulo"))
except Exception:  # tzdata missing (e.g. bare Windows Python): fall back to UTC
    TZ = dt.timezone.utc

USER = os.environ.get("GH_USER", "guilhermeladislau")
TOKEN = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
# The profile repo itself is left out of the project list.
SELF_REPO = (os.environ.get("GITHUB_REPOSITORY") or f"{USER}/{USER}").split("/")[-1]

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
README = ROOT / "README.md"

NOW = dt.datetime.now(TZ)
TODAY = NOW.date()

# Theme: black terminal with dark red, matching the rest of the profile.
BG = "#000000"
PANEL = "#0d0d0d"
BORDER = "#222222"
RED = "#8b0000"  # fills only: too dark for text on black
RED_TEXT = "#e5484d"  # 5.4:1 on black
TEXT = "#f0f0f0"
DIM = "#8a8a8a"  # 6.1:1 on black
TRACK = "#1a1a1a"
MONO = "'JetBrains Mono','Fira Code','Cascadia Mono',Consolas,'DejaVu Sans Mono',Menlo,monospace"

MAX_ACTIVITY = 8
MAX_STARS = 3  # keep stars from crowding out actual work
MAX_PROJECTS = 4
MAX_LANGUAGES = 6


# --------------------------------------------------------------------------- API


def request(url: str, payload: dict | None = None):
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "profile-readme-updater",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN}"
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as err:
        raise SystemExit(f"GitHub API {err.code} for {url}: {err.read().decode(errors='replace')[:300]}")


def graphql(query: str, **variables):
    body = request("https://api.github.com/graphql", {"query": query, "variables": variables})
    if body.get("errors"):
        raise SystemExit(f"GraphQL error: {json.dumps(body['errors'])[:500]}")
    return body["data"]


PROFILE_QUERY = """
query($login: String!) {
  user(login: $login) {
    name login location company createdAt
    followers { totalCount }
    pullRequests { totalCount }
    repositories(first: 100, ownerAffiliations: OWNER, privacy: PUBLIC, isFork: false,
                 orderBy: {field: PUSHED_AT, direction: DESC}) {
      totalCount
      nodes {
        name description url stargazerCount isArchived pushedAt
        primaryLanguage { name }
        languages(first: 20, orderBy: {field: SIZE, direction: DESC}) {
          edges { size node { name } }
        }
      }
    }
  }
}
"""


def fetch_profile() -> dict:
    user = graphql(PROFILE_QUERY, login=USER)["user"]
    if user is None:
        raise SystemExit(f"user {USER!r} not found")
    return user


def fetch_contributions(created_at: str) -> dict:
    """All-time contribution totals and the daily calendar, one alias per year."""
    created = dt.datetime.fromisoformat(created_at.replace("Z", "+00:00"))
    now_utc = dt.datetime.now(dt.timezone.utc)
    fields = (
        "totalCommitContributions totalPullRequestContributions "
        "contributionCalendar { totalContributions weeks { contributionDays { date contributionCount } } }"
    )
    parts = []
    for year in range(created.year, now_utc.year + 1):
        start = max(created, dt.datetime(year, 1, 1, tzinfo=dt.timezone.utc))
        end = min(now_utc, dt.datetime(year, 12, 31, 23, 59, 59, tzinfo=dt.timezone.utc))
        parts.append(
            f'y{year}: contributionsCollection(from: "{start.isoformat()}", to: "{end.isoformat()}") {{ {fields} }}'
        )
    query = 'query($login: String!) { user(login: $login) { %s } }' % " ".join(parts)
    years = graphql(query, login=USER)["user"]

    days: dict[dt.date, int] = {}
    totals = Counter()
    per_year: dict[int, int] = {}
    for alias, data in years.items():
        cal = data["contributionCalendar"]
        per_year[int(alias[1:])] = cal["totalContributions"]
        totals["contributions"] += cal["totalContributions"]
        totals["commits"] += data["totalCommitContributions"]
        for week in cal["weeks"]:
            for day in week["contributionDays"]:
                days[dt.date.fromisoformat(day["date"])] = day["contributionCount"]
    return {"days": dict(sorted(days.items())), "totals": totals, "per_year": per_year}


def fetch_events() -> list[dict]:
    return request(f"https://api.github.com/users/{USER}/events/public?per_page=100")


# ----------------------------------------------------------------------- helpers


def esc(value) -> str:
    return html.escape(str(value), quote=True)


def md_escape(value: str) -> str:
    """Neutralise characters that would break a markdown table cell or link text."""
    return re.sub(r"([|\[\]<>`*_])", r"\\\1", value.replace("\n", " ").strip())


def local_date(iso: str) -> dt.date:
    return dt.datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(TZ).date()


def streaks(days: dict[dt.date, int]) -> tuple[int, int]:
    """(current, longest) run of days with at least one contribution.

    An empty today does not break the current streak: the day is not over yet.
    """
    ordered = [(d, c) for d, c in days.items() if d <= TODAY]
    longest = run = 0
    for _, count in ordered:
        run = run + 1 if count else 0
        longest = max(longest, run)
    current = 0
    i = len(ordered) - 1
    if i >= 0 and ordered[i][0] == TODAY and ordered[i][1] == 0:
        i -= 1
    while i >= 0 and ordered[i][1] > 0:
        current += 1
        i -= 1
    return current, longest


def plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def short_repo(full_name: str) -> str:
    owner, _, name = full_name.partition("/")
    return name if owner.lower() == USER.lower() else full_name


# ------------------------------------------------------------------------ SVG


def window(width: int, height: int, title: str, body: str, label: str, extra_css: str = "") -> str:
    """Terminal-window frame shared by every card."""
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-label="{esc(label)}">
<title>{esc(label)}</title>
<style>
text {{ font-family: {MONO}; }}
.t {{ fill: {TEXT}; }} .d {{ fill: {DIM}; }} .r {{ fill: {RED_TEXT}; }} .b {{ font-weight: 700; }}
@keyframes fade {{ from {{ opacity: 0; }} }}
@keyframes rise {{ from {{ opacity: 0; transform: translateY(6px); }} }}
{extra_css}
@media (prefers-reduced-motion: reduce) {{ * {{ animation: none !important; }} }}
</style>
<rect x="0.5" y="0.5" width="{width - 1}" height="{height - 1}" rx="10" fill="{BG}" stroke="{BORDER}"/>
<path d="M10.5 0.5 H{width - 10.5} A10 10 0 0 1 {width - 0.5} 10.5 V32 H0.5 V10.5 A10 10 0 0 1 10.5 0.5 Z" fill="{PANEL}"/>
<line x1="0.5" y1="32" x2="{width - 0.5}" y2="32" stroke="{BORDER}"/>
<circle cx="18" cy="16.5" r="5" fill="{RED}"/><circle cx="34" cy="16.5" r="5" fill="#333"/><circle cx="50" cy="16.5" r="5" fill="#333"/>
<text x="{width / 2}" y="21" text-anchor="middle" font-size="12" class="d">{esc(title)}</text>
{body}
</svg>
"""


def stats_card(profile: dict, contrib: dict) -> str:
    totals = contrib["totals"]
    current, longest = streaks(contrib["days"])
    stars = sum(r["stargazerCount"] for r in profile["repositories"]["nodes"])
    rows = [
        ("contributions", f"{totals['contributions']:,}", "all time"),
        (f"in {TODAY.year}", f"{contrib['per_year'].get(TODAY.year, 0):,}", "contributions"),
        ("commits", f"{totals['commits']:,}", "all time"),
        ("pull requests", f"{profile['pullRequests']['totalCount']:,}", "opened"),
        ("stars earned", f"{stars:,}", f"on {plural(profile['repositories']['totalCount'], 'repo')}"),
        ("current streak", plural(current, "day"), "and counting" if current else "start one today"),
        ("longest streak", plural(longest, "day"), "best run"),
    ]
    width, height = 420, 240
    lines = []
    for i, (key, value, note) in enumerate(rows):
        y = 62 + i * 24
        delay = 0.15 + i * 0.08
        lines.append(
            f'<g style="animation: rise .5s ease-out {delay:.2f}s backwards">'
            f'<text x="22" y="{y}" font-size="13"><tspan class="r">›</tspan> <tspan class="t">{esc(key)}</tspan></text>'
            f'<text x="262" y="{y}" font-size="13" text-anchor="end" class="t b">{esc(value)}</text>'
            f'<text x="276" y="{y}" font-size="12" class="d">{esc(note)}</text></g>'
        )
    label = (
        f"GitHub stats for {USER}: {totals['contributions']} contributions, {totals['commits']} commits, "
        f"{profile['pullRequests']['totalCount']} pull requests, {stars} stars, "
        f"current streak {current} days, longest streak {longest} days"
    )
    return window(width, height, "~/stats", "\n".join(lines), label)


def language_totals(profile: dict) -> list[tuple[str, float]]:
    sizes = Counter()
    for repo in profile["repositories"]["nodes"]:
        if repo["name"] == SELF_REPO:
            continue
        for edge in repo["languages"]["edges"]:
            sizes[edge["node"]["name"]] += edge["size"]
    total = sum(sizes.values()) or 1
    return [(name, size / total * 100) for name, size in sizes.most_common(MAX_LANGUAGES)]


def languages_card(langs: list[tuple[str, float]]) -> str:
    width, height = 420, 240
    bar_x, bar_w = 22, 376
    lines = []
    if not langs:
        lines.append('<text x="22" y="70" font-size="13" class="d">no public code yet</text>')
    top = langs[0][1] if langs else 1
    for i, (name, pct) in enumerate(langs):
        y = 58 + i * 29
        delay = 0.15 + i * 0.08
        # Bars are scaled to the top language so small ones stay visible.
        fill = max(4.0, bar_w * pct / top)
        lines.append(
            f'<g style="animation: fade .4s ease-out {delay:.2f}s backwards">'
            f'<text x="{bar_x}" y="{y}" font-size="13" class="t">{esc(name)}</text>'
            f'<text x="{bar_x + bar_w}" y="{y}" font-size="12" text-anchor="end" class="d">{pct:.1f}%</text>'
            f'<rect x="{bar_x}" y="{y + 7}" width="{bar_w}" height="6" rx="3" fill="{TRACK}"/>'
            f'<rect class="bar" x="{bar_x}" y="{y + 7}" width="{fill:.1f}" height="6" rx="3" '
            f'fill="{RED_TEXT if i == 0 else RED}" style="animation-delay: {delay + 0.1:.2f}s"/></g>'
        )
    css = (
        "@keyframes grow { from { transform: scaleX(0); } }\n"
        ".bar { transform-box: fill-box; transform-origin: left; animation: grow .9s cubic-bezier(.2,.8,.2,1) backwards; }"
    )
    label = "Most used languages in public repositories: " + ", ".join(f"{n} {p:.1f}%" for n, p in langs)
    return window(width, height, "~/languages", "\n".join(lines), label, css)


def nice_ceiling(value: int) -> int:
    for step in (4, 8, 12, 16, 20, 40, 60, 80, 100, 200, 400, 800):
        if value <= step:
            return step
    return ((value // 100) + 1) * 100


def activity_card(days: dict[dt.date, int], span: int = 30) -> str:
    width, height = 840, 250
    left, right, top, bottom = 52, 816, 56, 206
    dates = [TODAY - dt.timedelta(days=span - 1 - i) for i in range(span)]
    counts = [days.get(d, 0) for d in dates]
    ymax = nice_ceiling(max(counts + [1]))
    step_x = (right - left) / (span - 1)

    def px(i: int) -> float:
        return left + i * step_x

    def py(v: int) -> float:
        return bottom - (bottom - top) * v / ymax

    parts = []
    for k in range(5):  # horizontal grid
        v = ymax * k / 4
        y = py(v)
        parts.append(f'<line x1="{left}" y1="{y:.1f}" x2="{right}" y2="{y:.1f}" stroke="{TRACK}"/>')
        parts.append(f'<text x="{left - 10}" y="{y + 4:.1f}" font-size="11" text-anchor="end" class="d">{v:g}</text>')
    for i, d in enumerate(dates):  # x labels every 5 days, always the last one
        if (span - 1 - i) % 5 == 0:
            parts.append(
                f'<text x="{px(i):.1f}" y="{bottom + 22}" font-size="11" text-anchor="middle" class="d">{d:%m-%d}</text>'
            )

    points = [(px(i), py(c)) for i, c in enumerate(counts)]
    line = "M" + " L".join(f"{x:.1f},{y:.1f}" for x, y in points)
    area = f"{line} L{right},{bottom} L{left},{bottom} Z"
    parts.append(
        '<defs><linearGradient id="g" x1="0" y1="0" x2="0" y2="1">'
        f'<stop offset="0" stop-color="{RED}" stop-opacity=".55"/><stop offset="1" stop-color="{RED}" stop-opacity="0"/>'
        "</linearGradient></defs>"
    )
    parts.append(f'<path d="{area}" fill="url(#g)" style="animation: fade 1s ease-out .6s backwards"/>')
    parts.append(
        f'<path class="line" d="{line}" pathLength="1" fill="none" stroke="{RED_TEXT}" stroke-width="2" '
        'stroke-linejoin="round" stroke-linecap="round"/>'
    )
    for i, ((x, y), c) in enumerate(zip(points, counts)):
        if c:
            parts.append(
                f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3" fill="{BG}" stroke="{RED_TEXT}" stroke-width="1.5" '
                f'style="animation: fade .3s ease-out {0.3 + 1.4 * i / span:.2f}s backwards"><title>{dates[i]}: {c}</title></circle>'
            )
    total = sum(counts)
    best = max(counts)
    parts.append(
        f'<text x="{left}" y="46" font-size="12"><tspan class="r">›</tspan> '
        f'<tspan class="t">{plural(total, "contribution")}</tspan><tspan class="d"> in the last {span} days · '
        f"best day {best} · {sum(1 for c in counts if c)} active days</tspan></text>"
    )
    css = (
        "@keyframes draw { from { stroke-dashoffset: 1; } }\n"
        ".line { stroke-dasharray: 1; stroke-dashoffset: 0; animation: draw 1.8s ease-in-out .2s backwards; }"
    )
    label = f"{total} contributions in the last {span} days, best day {best}"
    return window(width, height, "~/activity --last 30d", "\n".join(parts), label, css)


def terminal_header(profile: dict, contrib: dict, last_push: tuple[str, dt.date] | None) -> str:
    """Animated terminal: commands type themselves, then the live status prints."""
    char_w, size, line_h = 8.4, 14, 25
    pad_x, first_y = 24, 64
    prompt = "0xguilherme@kali:~$ "
    current, _ = streaks(contrib["days"])
    this_year = contrib["per_year"].get(TODAY.year, 0)

    status = []
    if profile.get("location"):
        status.append(("location", profile["location"]))
    if profile.get("company"):
        status.append(("org", profile["company"].lstrip("@")))
    if last_push:
        status.append(("last push", f"{last_push[0]} · {last_push[1]:%Y-%m-%d}"))
    streak = f" · {current}-day streak" if current else ""
    status.append((f"{TODAY.year}", f"{plural(this_year, 'contribution')}{streak}"))

    who = (profile.get("name") or USER).lower()
    script = [
        ("cmd", "whoami"),
        ("out", [(who, "t b"), ("  //  ", "d"), ("cybersecurity · software development · random things", "r")]),
        ("cmd", "./status --live"),
        *[("out", [("[+] ", "r"), (f"{k:<11}", "d"), (v, "t")]) for k, v in status],
        ("cursor", None),
    ]

    def text(x: float, y: float, chunks, extra: str = "") -> str:
        content = "".join(f'<tspan class="{cls}">{esc(s)}</tspan>' for s, cls in chunks)
        n = sum(len(s) for s, _ in chunks)
        # textLength pins the advance width, so the typing covers line up in any monospace font.
        return (
            f'<text x="{x:.1f}" y="{y}" font-size="{size}" textLength="{n * char_w:.1f}" '
            f'lengthAdjust="spacing" xml:space="preserve"{extra}>{content}</text>'
        )

    body, t = [], 0.5
    for i, (kind, payload) in enumerate(script):
        y = first_y + i * line_h
        if kind == "cmd":
            body.append(text(pad_x, y, [(prompt, "r b")], f' style="animation: fade 0s {t:.2f}s backwards"'))
            x = pad_x + len(prompt) * char_w
            body.append(text(x, y, [(payload, "t")], f' style="animation: fade 0s {t:.2f}s backwards"'))
            dur = 0.075 * len(payload)
            # A black cover steps right one character at a time, revealing the command.
            body.append(
                f'<rect class="cover" x="{x - 1:.1f}" y="{y - size}" width="{len(payload) * char_w + 2:.1f}" '
                f'height="{size + 6}" fill="{BG}" style="animation: type {dur:.2f}s steps({len(payload)}) {t + 0.35:.2f}s backwards"/>'
            )
            t += 0.35 + dur + 0.3
        elif kind == "out":
            body.append(text(pad_x, y, payload, f' style="animation: fade 0s {t:.2f}s backwards"'))
            t += 0.12
        else:
            body.append(text(pad_x, y, [(prompt, "r b")], f' style="animation: fade 0s {t:.2f}s backwards"'))
            x = pad_x + len(prompt) * char_w + 2
            body.append(
                f'<rect x="{x:.1f}" y="{y - size + 1}" width="{char_w:.1f}" height="{size + 3}" fill="{RED_TEXT}" '
                f'style="animation: fade 0s {t:.2f}s backwards, blink 1.1s step-end {t:.2f}s infinite"/>'
            )

    height = first_y + (len(script) - 1) * line_h + 26
    css = (
        "@keyframes type { from { opacity: 1; transform: translateX(0); } to { opacity: 1; transform: translateX(100%); } }\n"
        "@keyframes blink { 50% { opacity: 0; } }\n"
        ".cover { opacity: 0; transform-box: fill-box; }"
    )
    label = f"{prompt}whoami: {who}, cybersecurity, software development, random things. " + "; ".join(
        f"{k}: {v}" for k, v in status
    )
    return window(840, height, f"{prompt.rstrip(' $')} — zsh", "\n".join(body), label, css)


# --------------------------------------------------------------------- README


def describe_events(events: list[dict]) -> list[dict]:
    """Turn raw public events into readable entries, merging repeated pushes."""
    entries: list[dict] = []
    pushes: dict[tuple, dict] = {}
    for ev in events:
        repo = ev["repo"]["name"]
        url = f"https://github.com/{repo}"
        at = ev["created_at"]  # ISO 8601 UTC, so it sorts as a string
        day = local_date(at)
        p = ev.get("payload") or {}
        kind = ev["type"]
        text = None
        if kind == "PushEvent":
            key = (day, repo)
            if key in pushes:
                pushes[key]["count"] += 1
                pushes[key]["at"] = max(pushes[key]["at"], at)
                continue
            entry = {"at": at, "day": day, "icon": "↑", "verb": "pushed to", "repo": repo, "url": url, "count": 1}
            pushes[key] = entry
            entries.append(entry)
            continue
        if kind == "CreateEvent" and p.get("ref_type") == "repository":
            text = ("✦", "created")
        elif kind == "WatchEvent":
            text = ("★", "starred")
        elif kind == "ForkEvent":
            text = ("⑂", "forked")
        elif kind == "PublicEvent":
            text = ("◉", "open-sourced")
        elif kind == "ReleaseEvent" and p.get("action") == "published":
            tag = (p.get("release") or {}).get("tag_name", "")
            text = ("◆", f"released {tag} of".replace("  ", " "))
        elif kind == "PullRequestEvent":
            pr = p.get("pull_request") or {}
            num = p.get("number") or pr.get("number")
            action = "merged" if p.get("action") == "closed" and pr.get("merged") else p.get("action")
            if action in ("opened", "merged", "reopened"):
                text = ("⇄", f"{action} PR #{num} in")
                url = pr.get("html_url") or f"{url}/pull/{num}"
        elif kind == "IssuesEvent" and p.get("action") in ("opened", "closed"):
            num = (p.get("issue") or {}).get("number")
            text = ("!", f"{p['action']} issue #{num} in")
            url = (p.get("issue") or {}).get("html_url") or url
        if text:
            entries.append({"at": at, "day": day, "icon": text[0], "verb": text[1], "repo": repo, "url": url, "count": 1})
    # The events API is not strictly chronological.
    entries.sort(key=lambda e: e["at"], reverse=True)
    stars = [e for e in entries if e["icon"] == "★"][MAX_STARS:]
    return [e for e in entries if e not in stars][:MAX_ACTIVITY]


def activity_markdown(entries: list[dict]) -> str:
    if not entries:
        return "<sub>no public activity in the last 90 days</sub>"
    lines = []
    for e in entries:
        times = f" <sub>×{e['count']}</sub>" if e["count"] > 1 else ""
        lines.append(
            f"- `{e['day']:%Y-%m-%d}` {e['icon']} {e['verb']} [{md_escape(short_repo(e['repo']))}]({e['url']}){times}"
        )
    return "\n".join(lines)


def projects_markdown(repos: list[dict]) -> str:
    if not repos:
        return "<sub>nothing public yet</sub>"
    rows = ["| project | about | stack | ★ | last push |", "| --- | --- | --- | :-: | --- |"]
    for r in repos:
        about = md_escape(r["description"]) if r.get("description") else "—"
        lang = (r.get("primaryLanguage") or {}).get("name") or "—"
        rows.append(
            f"| [**{md_escape(r['name'])}**]({r['url']}) | {about} | `{lang}` | {r['stargazerCount']} "
            f"| `{local_date(r['pushedAt']):%Y-%m-%d}` |"
        )
    return "\n".join(rows)


def replace_section(text: str, name: str, body: str, inline: bool = False) -> str:
    pattern = re.compile(rf"(<!-- {name}:start -->)(.*?)(<!-- {name}:end -->)", re.S)
    if not pattern.search(text):
        raise SystemExit(f"README.md is missing the <!-- {name}:start --> / <!-- {name}:end --> markers")
    sep = "" if inline else "\n"
    return pattern.sub(lambda m: f"{m.group(1)}{sep}{body}{sep}{m.group(3)}", text)


# ----------------------------------------------------------------------- main


def write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    old = path.read_text(encoding="utf-8") if path.exists() else None
    if old != content:
        path.write_text(content, encoding="utf-8", newline="\n")
        print(f"updated {path.relative_to(ROOT)}")


def main() -> None:
    if not TOKEN:
        raise SystemExit("set GH_TOKEN (or GITHUB_TOKEN): the GraphQL API needs a token")

    profile = fetch_profile()
    contrib = fetch_contributions(profile["createdAt"])
    events = fetch_events()

    repos = [r for r in profile["repositories"]["nodes"] if r["name"] != SELF_REPO and not r["isArchived"]]
    own_push = next(
        (e for e in events if e["type"] == "PushEvent" and e["repo"]["name"].split("/")[-1] != SELF_REPO), None
    )
    last_push = (short_repo(own_push["repo"]["name"]), local_date(own_push["created_at"])) if own_push else None

    write(ASSETS / "terminal.svg", terminal_header(profile, contrib, last_push))
    write(ASSETS / "stats.svg", stats_card(profile, contrib))
    write(ASSETS / "languages.svg", languages_card(language_totals(profile)))
    write(ASSETS / "activity.svg", activity_card(contrib["days"]))

    readme = README.read_text(encoding="utf-8")
    readme = replace_section(readme, "activity", activity_markdown(describe_events(events)))
    readme = replace_section(readme, "projects", projects_markdown(repos[:MAX_PROJECTS]))
    readme = replace_section(readme, "sync", f"{TODAY:%Y-%m-%d}", inline=True)
    write(README, readme)


if __name__ == "__main__":
    sys.exit(main())
