import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi import HTTPException

from app.core.quota import estimate_stem_bytes, reserve_capacity
from app.core.storage import StorageError


class QuotaTests(unittest.TestCase):
    def test_estimate_scales_with_duration_and_caps_at_demucs_limit(self):
        self.assertGreater(estimate_stem_bytes(300), 300_000_000)
        self.assertEqual(estimate_stem_bytes(1800), estimate_stem_bytes(3600))
        with self.assertRaises(HTTPException):
            estimate_stem_bytes(None)

    @patch("app.core.quota.object_storage")
    @patch("app.core.quota.settings")
    def test_both_limits_and_reservations(self, settings, storage):
        settings.total_storage_limit_bytes = 950
        settings.user_storage_limit_bytes = 150
        db = Mock()
        for used, reserved, additional, allowed in [
            ((800, 50), (50, 20, 50), 80, True),
            ((800, 50), (50, 20, 50), 81, False),
            ((930, 0), (10, 0, 0), 11, False),
            ((100, 40), (0, 0, 145), 6, False),
        ]:
            with self.subTest(used=used, reserved=reserved, additional=additional):
                db.scalar.side_effect = reserved
                storage.usage_bytes.return_value = used
                if allowed:
                    reserve_capacity(db, uuid4(), additional)
                else:
                    with self.assertRaises(HTTPException) as caught:
                        reserve_capacity(db, uuid4(), additional)
                    self.assertEqual(caught.exception.status_code, 507)
                    self.assertEqual(caught.exception.detail, "Storage full")

    @patch("app.core.quota.object_storage")
    def test_storage_unavailable_fails_closed(self, storage):
        storage.usage_bytes.side_effect = StorageError("unavailable")
        db = Mock()
        db.scalar.return_value = 0
        with self.assertRaises(HTTPException) as caught:
            reserve_capacity(db, uuid4(), 1)
        self.assertEqual(caught.exception.status_code, 503)
