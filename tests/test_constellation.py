from datetime import date, timedelta
from math import dist
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from scripts import constellation


START = date(2025, 1, 1)
END = START + timedelta(days=364)
NS = {"svg": constellation.SVG_NS}


def response(counts):
    entries = [
        {"date": (START + timedelta(days=i)).isoformat(), "contributionCount": count}
        for i, count in enumerate(counts)
    ]
    return {"data": {"user": {"contributionsCollection": {"contributionCalendar": {
        "totalContributions": sum(counts),
        "weeks": [{"contributionDays": entries[i:i + 7]} for i in range(0, len(entries), 7)],
    }}}}}


class CalendarTests(unittest.TestCase):
    def test_valid_and_empty_calendars(self):
        end = START + timedelta(days=2)
        self.assertEqual(
            constellation.parse_calendar(response([0, 11, 2]), START, end),
            {START: 0, START + timedelta(days=1): 11, end: 2},
        )
        days = constellation.parse_calendar(response([]), START, END)
        self.assertEqual(days, {})
        for days in ({}, constellation.parse_calendar(response([0]), START, START)):
            svg = ET.fromstring(constellation.render(constellation.layout(days, START, END), [], "dark"))
            self.assertEqual(svg.findall(".//svg:circle", NS), [])

    def test_rejects_malformed_calendars(self):
        malformed = [{"errors": [{}], **response([1, 2])}, {}, None, response([True, 2]), response([-1, 2])]
        for key, value in (("date", "2025-01-01"), ("date", "2025-01-99"), ("contributionCount", 200)):
            payload = response([1, 2])
            calendar = payload["data"]["user"]["contributionsCollection"]["contributionCalendar"]
            calendar["weeks"][0]["contributionDays"][1][key] = value
            malformed.append(payload)
        malformed.append(response([1]))
        for payload in malformed:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                constellation.parse_calendar(payload, START, START + timedelta(days=1))


class ArtworkTests(unittest.TestCase):
    def setUp(self):
        self.days = {
            START + timedelta(days=i): i * 17 % 11 * 3 if i % 2 else 0
            for i in range(365)
        }
        self.days[END] = 2**31 - 1
        self.stars = constellation.layout(self.days, START, END)
        self.edges = constellation.constellation_edges(self.stars)

    def test_star_layout_and_scale(self):
        self.assertEqual(len(self.stars), sum(count > 0 for count in self.days.values()))
        for (x, y), radius, opacity, count in self.stars:
            self.assertTrue(16 <= x <= 884 and 20 <= y <= 280)
            self.assertTrue(1.50 <= radius <= 2.50 and .59 <= opacity <= .90)
        self.assertLess(self.stars[0][1], self.stars[-1][1])
        rearranged = dict(reversed(list(self.days.items())))
        self.assertEqual(self.stars, constellation.layout(rearranged, START, END))
        rolling_start, rolling_end = START + timedelta(days=1), END + timedelta(days=1)
        moved = constellation.layout(self.days, rolling_start, rolling_end)
        self.assertEqual([point[1] for point, *_ in self.stars], [point[1] for point, *_ in moved])

    def test_low_counts_stay_visible_beside_extreme_counts(self):
        days = {START + timedelta(days=i): count for i, count in enumerate((1, 3, 100, 2**31 - 1))}
        sizes_and_opacities = [star[1:3] for star in constellation.layout(days, START, END)]
        (low_radius, low_opacity), (usual_radius, usual_opacity), peak, extreme = sizes_and_opacities
        self.assertGreaterEqual(low_radius, 1.50)
        self.assertGreaterEqual(low_opacity, .59)
        self.assertGreater(usual_radius, low_radius)
        self.assertGreater(usual_opacity, low_opacity)
        self.assertEqual(peak, extreme)

    def test_edges_make_small_trees(self):
        self.assertTrue(self.edges)
        neighbors = {}
        for a, b in self.edges:
            self.assertNotEqual(a, b)
            self.assertTrue(0 <= a < len(self.stars) and 0 <= b < len(self.stars))
            self.assertGreaterEqual(min(self.stars[a][3], self.stars[b][3]), 3)
            self.assertLessEqual(dist(self.stars[a][0], self.stars[b][0]), 44)
            self.assertNotIn(b, neighbors.setdefault(a, set()))
            neighbors[a].add(b)
            neighbors.setdefault(b, set()).add(a)
        remaining = set(neighbors)
        while remaining:
            pending, group = [remaining.pop()], set()
            while pending:
                member = pending.pop()
                if member not in group:
                    group.add(member)
                    pending.extend(neighbors[member] - group)
            self.assertTrue(3 <= len(group) <= 5)
            self.assertEqual(sum(len(neighbors[i]) for i in group), 2 * (len(group) - 1))
            remaining.difference_update(group)

    def test_svg_is_valid_deterministic_and_theme_geometry_matches(self):
        variants = {}
        for theme in constellation.THEMES:
            image = constellation.render(self.stars, self.edges, theme)
            self.assertEqual(image, constellation.render(self.stars, self.edges, theme))
            svg = ET.fromstring(image)
            self.assertEqual(svg.get("viewBox"), "0 0 900 300")
            self.assertIsNotNone(svg.find("svg:title", NS))
            self.assertEqual(len(svg.findall(".//svg:circle", NS)), len(self.stars))
            self.assertEqual(svg.findall(".//svg:text", NS), [])
            twinkling = svg.findall('.//svg:circle[@class="twinkle"]', NS)
            self.assertTrue(0 < len(twinkling) <= 7)
            self.assertEqual(len({star.get("style") for star in twinkling}), len(twinkling))
            self.assertIn("(prefers-reduced-motion: no-preference)", svg.find("svg:style", NS).text)
            variants[theme] = [
                (node.tag, tuple((key, value) for key, value in node.attrib.items()
                                 if key not in {"fill", "stroke", "stroke-opacity"}))
                for node in svg.iter()
            ]
        self.assertEqual(variants["dark"], variants["light"])

    def test_failed_generation_preserves_both_previous_assets(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            constellation.write_assets(directory, self.days, START, END)
            previous = {path: path.read_bytes() for path in directory.glob("*.svg")}
            self.assertEqual(len(previous), 2)
            with patch.object(constellation, "fetch_calendar", side_effect=ValueError):
                with self.assertRaises(ValueError):
                    constellation.main("example", directory)
            valid_empty_svg = constellation.render([], [], "dark")
            with patch.object(constellation, "render", side_effect=[valid_empty_svg, b"<bad>"]):
                with self.assertRaises(ET.ParseError):
                    constellation.write_assets(directory, {}, START, END)
            self.assertEqual(previous, {path: path.read_bytes() for path in directory.glob("*.svg")})


if __name__ == "__main__":
    unittest.main()
