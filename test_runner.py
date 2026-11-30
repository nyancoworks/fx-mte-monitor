import base64
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import runner


class RunnerTest(unittest.TestCase):
    def test_blob_and_fixed_destination(self):
        raw = b"fixture"
        item = {"sha":runner.blob_sha(raw),"content":base64.b64encode(raw).decode()}
        self.assertEqual(runner.decode(item),raw)
        with self.assertRaises(ValueError):
            runner.decode(dict(item,sha="0"*40))
        for repo in (runner.SOURCE, runner.RESEARCH):
            with self.assertRaises(ValueError):
                runner.api(repo, "contents/forbidden.json", "dummy", {})

    def test_duplicate_and_recovery(self):
        sha = "a"*40
        with TemporaryDirectory() as d:
            p = Path(d)
            (p/"source.json").write_text(json.dumps({"source_sha":sha}))
            (p/"receipt.json").write_text(json.dumps({"source_sha":sha,
                 "schema":"mte_observation_v1","research_only":True,
                 "series":{str(i):i for i in range(64)}}))
            with patch.dict("os.environ",{"MTE_RESULT_WRITE_TOKEN":"dummy"}), \
                 patch.object(runner,"existing",side_effect=[False,True,True]), \
                 patch.object(runner,"api",side_effect=OSError) as api:
                self.assertFalse(runner.publish(p))
                self.assertFalse(runner.publish(p))
                self.assertEqual(api.call_count, 1)
                self.assertEqual(api.call_args.args[0], runner.EVIDENCE)
                self.assertNotIn("sha", api.call_args.args[3])
