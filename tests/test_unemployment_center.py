import unittest
from unittest.mock import patch

import httpx

from careerhunter.unemployment_center import board_key, discover

URL = "https://jobs.lever.co/example/abc"
ROW = dict(company="Example", title="Junior Software Engineer", location="TR", applyUrl=URL)
POST = dict(id="abc", text=ROW["title"], hostedUrl=URL, categories={"location": "Istanbul"})


class DiscoveryTests(unittest.TestCase):
    def scan(self, rows, posts=None, companies=(), existing=(), status=200):
        def mock(client, url, **kw):
            req = httpx.Request("GET", url)
            if "api.lever.co" in url:
                return httpx.Response(200, json=[POST] if posts is None else posts, request=req)
            data = [dict(ROW, id=123)] if "ids" in kw["params"] else rows
            return httpx.Response(status, json={"jobs": data}, request=req)

        with patch("httpx.Client") as factory:
            factory.return_value.__enter__.return_value.get.side_effect = lambda *a, **kw: mock(None, *a, **kw)
            return discover(companies, existing, 1)

    def test_verified_once(self):
        jobs, stats = self.scan([ROW, dict(ROW, applyUrl=URL+"/apply")])
        self.assertEqual((stats["verified"], stats["boards"], jobs[0].job_id), (1, 1, "abc"))
        self.assertFalse(self.scan([ROW], existing=jobs)[0])
        self.assertFalse(self.scan([ROW], companies=[{"lever": "example"}])[0])

    def test_missing_and_closed(self):
        self.assertEqual(len(self.scan([dict(id=123)])[0]), 1)
        self.assertFalse(self.scan([dict(ROW, closed=True), {}, None])[0])
        self.assertFalse(self.scan([ROW], posts=[])[0])

    def test_location_and_id(self):
        for post in [dict(POST, categories={"location": "USA"}), dict(POST, id="wrong"),
                     dict(POST, hostedUrl=URL+"x"), dict(POST, text="Senior Engineer")]:
            self.assertFalse(self.scan([ROW], posts=[post])[0])

    def test_rate_limit(self):
        jobs, stats = self.scan([], status=429)
        self.assertEqual((jobs, stats["failures"], stats["pages"]), ([], 1, 0))

    def test_domains(self):
        self.assertEqual(board_key("https://job-boards.greenhouse.io/acme/jobs/12"),
                         ("greenhouse", "acme", "12"))
        self.assertEqual(board_key("https://jobs.ashbyhq.com/acme/ab/application"),
                         ("ashby", "acme", "ab"))
        for url in [None, "http://jobs.lever.co/a/b", "https://jobs.lever.co.evil/a/b",
                    "https://jobs.lever.co/../b", "https://jobs.lever.co@evil/a/b"]:
            self.assertIsNone(board_key(url))
