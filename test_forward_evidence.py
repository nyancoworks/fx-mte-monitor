import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import forward_evidence as forward
import runner


class ForwardTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        raw = b"fixture"
        self.meta = {"source_sha": "a" * 40, "research_sha": "b" * 40,
                     "cache_blob": runner.blob_sha(raw), "source_run": 1,
                     "evaluated_at": 1000, "observed_at": 1010}
        series = {f"EUR{i:02}/H1": {"close_utc": 999, "ohlc_sha256": "c" * 64}
                  for i in range(64)}
        self.receipt = {**self.meta, "schema": "mte_observation_v1", "series": series,
                        "research_only": True, "source_sha256": hashlib.sha256(raw).hexdigest()}
        (self.root / "cache.json").write_bytes(raw)
        self.write()

    def write(self):
        (self.root / "source.json").write_text(json.dumps(self.meta))
        (self.root / "receipt.json").write_text(json.dumps(self.receipt))

    def test_freshness_and_uncomputed_prediction(self):
        record = forward.build(self.root, 1900)
        self.assertEqual(record["prediction"]["status"], "not_computed")
        self.assertIsNone(record["prediction"]["probabilities"])
        with self.assertRaises(ValueError):
            forward.build(self.root, 1901)
        with self.assertRaises(ValueError):
            forward.build(self.root, 999)

    def test_price_identity_ignores_non_price_commit(self):
        first = forward.build(self.root, 1020)
        self.meta["source_sha"] = self.receipt["source_sha"] = "d" * 40
        self.meta["source_run"] = self.receipt["source_run"] = 2
        self.write()
        second = forward.build(self.root, 1020)
        self.assertEqual(first["observation_id"], second["observation_id"])
        self.assertNotEqual(first["collection_id"], second["collection_id"])
        self.receipt["series"]["EUR00/H1"]["close_utc"] += 1
        self.write()
        self.assertNotEqual(first["observation_id"], forward.build(self.root, 1020)["observation_id"])

    def test_hash_and_sha_mismatch(self):
        self.receipt["research_sha"] = "d" * 40
        self.write()
        with self.assertRaises(ValueError):
            forward.build(self.root, 1020)
        self.receipt["research_sha"] = self.meta["research_sha"]
        self.write()
        (self.root / "cache.json").write_bytes(b"corrupted")
        with self.assertRaises(ValueError):
            forward.build(self.root, 1020)

    def test_capacity_and_auth_stop_before_write(self):
        for reply in ({}, {"private": True, "default_branch": "main",
                           "size": forward.LIMIT_KIB - forward.RESERVE_KIB},
                      {"private": False, "default_branch": "main", "size": 0}):
            with patch.object(runner, "api", return_value=reply):
                with self.assertRaises(ValueError):
                    forward.check_capacity("fixture")
        with patch.object(runner, "api", side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                forward.check_capacity("fixture")
