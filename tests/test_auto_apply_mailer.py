import unittest

from careerhunter.auto_apply_mailer import extract_verified_apply_email, select_apply_candidates


class AutoApplyMailerTests(unittest.TestCase):
    def test_extracts_only_verified_corporate_apply_emails(self):
        self.assertEqual(
            extract_verified_apply_email("Please email your application to jobs@acme-ai.io with CV."),
            "jobs@acme-ai.io",
        )
        self.assertIsNone(extract_verified_apply_email("Email your application to recruiter@gmail.com"))
        self.assertIsNone(extract_verified_apply_email("Contact support@acme-ai.io for help"))
        self.assertIsNone(extract_verified_apply_email("General inquiries: info@acme-ai.io"))

    def test_respects_score_quota_and_dedup(self):
        payloads = [
            {"company": f"Co{i}", "title": "AI Engineer", "score": 82 + i, "job_url": f"https://co{i}.io/j", "description": f"Apply by email to careers@co{i}.io"}
            for i in range(5)
        ]
        chosen = select_apply_candidates(payloads, set(), set(), remaining_quota=3, min_score=80.0)
        self.assertEqual(len(chosen), 3)
        sent_addrs = {c["email"] for c in chosen}
        sent_keys = {c["key"] for c in chosen}
        # Same day remaining 0 -> none
        self.assertEqual(select_apply_candidates(payloads, sent_keys, sent_addrs, remaining_quota=0, min_score=80.0), [])
        # Next day -> only the 2 remaining unsent companies
        next_day = select_apply_candidates(payloads, sent_keys, sent_addrs, remaining_quota=3, min_score=80.0)
        self.assertEqual(len(next_day), 2)


if __name__ == "__main__":
    unittest.main()
