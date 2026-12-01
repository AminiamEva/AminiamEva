"""Render the repository owner's GitHub contribution calendar as two SVGs."""

import argparse
from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256
import json
from math import dist, log1p
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET


WIDTH, HEIGHT = 900, 300
VIEWBOX = f"0 0 {WIDTH} {HEIGHT}"
SVG_NS = "http://www.w3.org/2000/svg"
THEMES = {
    "dark": ("#0c111b", "#e8edf5", "#aebcd2", ".24"),
    "light": ("#f7f7f4", "#333f50", "#52627a", ".23"),
}
QUERY = """
query ($login: String!, $from: DateTime!, $to: DateTime!) {
  user(login: $login) {
    contributionsCollection(from: $from, to: $to) {
      contributionCalendar {
        totalContributions
        weeks { contributionDays { date contributionCount } }
      }
    }
  }
}
"""


def parse_calendar(payload, start, end):
    """Validate the calendar before any generated files can be replaced."""
    if not isinstance(payload, dict) or payload.get("errors"):
        raise ValueError("GitHub GraphQL rejected the calendar query")

    days = {}
    try:
        calendar = payload["data"]["user"]["contributionsCollection"]["contributionCalendar"]
        total, weeks = calendar["totalContributions"], calendar["weeks"]
        if type(total) is not int or total < 0 or not isinstance(weeks, list):
            raise ValueError
        for week in weeks:
            entries = week["contributionDays"]
            if not isinstance(entries, list) or not 1 <= len(entries) <= 7:
                raise ValueError
            for entry in entries:
                raw_day, count = entry["date"], entry["contributionCount"]
                day = date.fromisoformat(raw_day)
                if day.isoformat() != raw_day or day in days or type(count) is not int or count < 0:
                    raise ValueError
                days[day] = count
        if sum(days.values()) != total or (
            days and (min(days) != start or max(days) != end or len(days) != (end - start).days + 1)
        ):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise ValueError("GitHub returned an invalid or incomplete contribution calendar") from None
    return days


def fetch_calendar(login, token, start, now):
    if not token:
        raise ValueError("Set GITHUB_TOKEN or CONTRIBUTION_TOKEN to query GitHub")
    body = {
        "query": QUERY,
        "variables": {
            "login": login,
            "from": datetime.combine(start, time.min, timezone.utc).isoformat(),
            "to": now.isoformat(),
        },
    }
    request = Request(
        "https://api.github.com/graphql",
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        with urlopen(request, timeout=30) as response:
            payload = json.load(response)
    except HTTPError as error:
        raise ValueError(f"GitHub GraphQL returned HTTP {error.code}") from None
    except (URLError, TimeoutError, OSError):
        raise ValueError("Could not retrieve the GitHub contribution calendar") from None
    except ValueError:
        raise ValueError("GitHub returned an unreadable GraphQL response") from None
    return parse_calendar(payload, start, now.date())


def layout(days, start, end):
    stars = []
    for day, count in sorted(days.items()):
        if count == 0:
            continue
        seed = sha256(day.isoformat().encode()).digest()
        x = 22 + 856 * (day - start).days / max(1, (end - start).days) + (seed[0] / 255 - .5) * 12
        strength = min(1, log1p(count) / log1p(48))
        radius = .62 + 1.55 * strength ** 1.6
        opacity = .28 + .61 * strength

        for offset in range(1, len(seed), 2):
            sample = int.from_bytes(seed[offset:offset + 2], "big") / 65535
            y = 20 + 260 * sample
            if all(dist((x, y), point) >= radius + other_radius + 1
                   for point, other_radius, _, _ in stars):
                break
        stars.append(((x, y), radius, opacity, count))
    return stars


def constellation_edges(stars):
    """Grow a few well-separated trees around nearby active stars."""
    # The upper quarter of active days supplies potential members.
    counts = sorted(count for _, _, _, count in stars)
    if len(counts) < 3:
        return []
    threshold = max(3, counts[3 * len(counts) // 4])
    active = sorted(
        (i for i, (_, _, _, count) in enumerate(stars) if count >= threshold),
        key=lambda i: (-stars[i][3], i),
    )
    points = [star[0] for star in stars]
    used, edges = set(), []
    for center in active:
        if any(dist(points[center], points[i]) < 76 for i in used):
            continue
        available = {
            i for i in active if i != center and dist(points[i], points[center]) <= 58
            and all(dist(points[i], points[j]) >= 64 for j in used)
        }
        group, tree = [center], []
        while available and len(group) < 5:
            length, parent, child = min(
                (dist(points[i], points[j]), i, j) for i in group for j in available
            )
            if length > 44:
                break
            tree.append((parent, child))
            group.append(child)
            available.remove(child)
        if len(group) >= 3:
            edges.extend(tree)
            used.update(group)
            if len(used) >= min(16, max(4, len(stars) // 12)):
                break
    return edges


def render(stars, edges, theme):
    background, star_color, line_color, line_opacity = THEMES[theme]
    svg = ET.Element("svg", {
        "xmlns": SVG_NS, "viewBox": VIEWBOX, "width": str(WIDTH), "height": str(HEIGHT),
        "role": "img", "aria-labelledby": "title",
    })
    ET.SubElement(svg, "title", id="title").text = "GitHub contribution star map"
    ET.SubElement(svg, "rect", width=str(WIDTH), height=str(HEIGHT), fill=background)
    connections = ET.SubElement(svg, "g", {
        "stroke": line_color, "stroke-opacity": line_opacity,
        "stroke-width": ".65", "stroke-linecap": "round",
    })
    for first, second in edges:
        (x1, y1), (x2, y2) = stars[first][0], stars[second][0]
        ET.SubElement(connections, "line", x1=f"{x1:.2f}", y1=f"{y1:.2f}",
                      x2=f"{x2:.2f}", y2=f"{y2:.2f}")

    # Rank by the stable, date-seeded y coordinate so a rolling window rarely changes the selection.
    twinkling = sorted(range(len(stars)), key=lambda i: stars[i][0][1] * 1009 % 1)
    phases = {i: phase for phase, i in enumerate(twinkling[:min(7, len(stars) // 20)])}
    if phases:
        ET.SubElement(svg, "style").text = """
@keyframes twinkle { 50% { opacity: var(--dim); } }
@media (prefers-reduced-motion: no-preference) {
  .twinkle { animation: twinkle var(--duration) ease-in-out var(--delay) infinite; }
}
"""
    points = ET.SubElement(svg, "g", fill=star_color)
    brightest = sorted(range(len(stars)), key=lambda i: (-stars[i][3], i))[:4]
    for i, ((x, y), radius, opacity, count) in enumerate(stars):
        if count >= 18 and i in brightest:
            ET.SubElement(points, "path", {
                "d": f"M{x - 3.6:.2f} {y:.2f}h7.2 M{x:.2f} {y - 3.6:.2f}v7.2",
                "stroke": star_color, "stroke-width": ".62", "stroke-opacity": ".53",
            })
        circle = ET.SubElement(points, "circle", cx=f"{x:.2f}", cy=f"{y:.2f}", r=f"{radius:.2f}",
                               opacity=f"{opacity:.2f}")
        if i in phases:
            phase = phases[i]
            circle.set("class", "twinkle")
            circle.set("style", f"--dim:{opacity * .76:.2f};--duration:{8 + phase}s;--delay:{-phase * 1.7:.1f}s")
    ET.indent(svg, space="  ")
    return ET.tostring(svg, encoding="utf-8", xml_declaration=True) + b"\n"


def write_assets(directory, days, start, end):
    stars = layout(days, start, end)
    edges = constellation_edges(stars)
    directory.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=directory) as temporary:
        staged = []
        for theme in THEMES:
            path = Path(temporary) / f"constellation-{theme}.svg"
            path.write_bytes(render(stars, edges, theme))
            svg = ET.parse(path).getroot()
            if svg.tag != f"{{{SVG_NS}}}svg" or svg.get("viewBox") != VIEWBOX:
                raise ValueError("Generated file has an invalid SVG root or viewBox")
            if len(svg.findall(f".//{{{SVG_NS}}}circle")) != len(stars):
                raise ValueError("Generated file has an incorrect star count")
            staged.append(path)
        for path in staged:
            path.replace(directory / path.name)


def main(login, directory):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    # Clamp February 29 to February 28 in the prior year.
    end = now.date()
    anniversary = end.replace(year=end.year - 1, day=28 if (end.month, end.day) == (2, 29) else end.day)
    start = anniversary + timedelta(days=1)
    token = os.environ.get("CONTRIBUTION_TOKEN") or os.environ.get("GITHUB_TOKEN")
    days = fetch_calendar(login, token, start, now)
    write_assets(directory, days, start, end)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("owner", help="GitHub repository owner login")
    parser.add_argument("directory", type=Path, help="destination for the two SVG files")
    args = parser.parse_args()
    try:
        main(args.owner, args.directory)
    except (ValueError, OSError, ET.ParseError) as error:
        parser.exit(1, f"{error}\n")
