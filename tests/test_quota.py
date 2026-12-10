"""Unit tests for Copilot quota token sourcing and hints."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from canopy import quota


class CopilotQuotaTests(unittest.TestCase):
    def test_no_token_returns_hint(self):
        with tempfile.TemporaryDirectory() as d, \
                patch.dict("os.environ", {}, clear=True), \
                patch.object(quota, "COPILOT_TOKEN_FILE", Path(d) / "missing"):
            self.assertFalse(quota.copilot_enabled())
            self.assertEqual(quota.fetch_copilot(), {"hint": quota.COPILOT_HINT})

    def test_token_file_used(self):
        with tempfile.TemporaryDirectory() as d, patch.dict("os.environ", {}, clear=True):
            f = Path(d) / "tok"
            f.write_text("abc\n")
            with patch.object(quota, "COPILOT_TOKEN_FILE", f):
                self.assertEqual(quota.copilot_token(), "abc")

    def test_parse_premium(self):
        out = quota.parse_copilot_user({"quota_snapshots": {"premium_interactions": {
            "entitlement": 300, "remaining": 180, "percent_remaining": 60.0}}})
        self.assertEqual(out["month"]["detail"], "120/300")


if __name__ == "__main__":
    unittest.main()
