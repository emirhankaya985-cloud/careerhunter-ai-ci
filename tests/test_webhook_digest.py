import unittest
from careerhunter.webhook_digest import job_dedup_key, post_with_retry, select_candidates


class _FakeResp:
    def __init__(self, status=200):
        self.status = status
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False


class WebhookDigestTests(unittest.TestCase):
    def test_daily_quota_and_deduplication(self):
        payloads = [
            {"company": f"Co{i}", "title": "AI Eng", "score": 90 + i, "job_url": f"https://example.com/{i}"}
            for i in range(8)
        ]
        # First batch: remaining quota 5 -> selects top 5
        first = select_candidates(payloads, set(), remaining_quota=5, min_score=85.0)
        self.assertEqual(len(first), 5)
        sent_keys = {c["key"] for c in first}

        # Second batch same day: remaining quota 0 -> selects 0
        self.assertEqual(select_candidates(payloads, sent_keys, remaining_quota=0, min_score=85.0), [])

        # Next day: remaining quota 5, but 5 already sent -> selects only the remaining 3 unsent
        next_day = select_candidates(payloads, sent_keys, remaining_quota=5, min_score=85.0)
        self.assertEqual(len(next_day), 3)
        self.assertTrue(all(c["key"] not in sent_keys for c in next_day))

    def test_retry_succeeds_after_transient_error(self):
        calls = {"n": 0}
        def flaky_opener(req, timeout=20):
            calls["n"] += 1
            if calls["n"] < 2:
                raise OSError("temporary network glitch")
            return _FakeResp(200)

        status = post_with_retry("https://example.com/hook", b"{}", attempts=3, backoff_seconds=(0.0, 0.0), opener=flaky_opener)
        self.assertEqual(status, 200)
        self.assertEqual(calls["n"], 2)


if __name__ == "__main__":
    unittest.main()
