"""Regression for pinning and the strict five-minute boundary."""
import base64
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import m5_trial_entry as trial


class AutoCaptureTest(unittest.TestCase):
    def test_pin_once_no_secret_or_source_sha_in_output(self):
        for late in (False,True):
            with TemporaryDirectory() as root:
                base = Path(root)
                commit, raw = "a"*40, b"{}"
                def stamp(x):
                    return datetime.fromtimestamp(x,timezone.utc).isoformat()
                (base/"mte-dispatch.txt").write_text(stamp(3060))
                (base/"mte-runner.txt").write_text(stamp(3061))
                seen_path = []
                blob = trial.runner.blob_sha(raw)
                def api(repo,path,token):
                    seen_path.append(path)
                    if path=="git/ref/heads/main":
                        return {"object":{"sha":commit}}
                    if path==f"contents/data?ref={commit}":
                        return [{"name":"cache.json","sha":blob}]
                    if path==f"git/blobs/{blob}":
                        return {"sha":blob,"content":base64.b64encode(raw).decode()}
                    raise AssertionError(path)
                def file(repo,path,ref,token):
                    if repo==trial.runner.SOURCE:
                        self.assertEqual(ref,commit)
                        return b'{"evaluated_at":3030}'
                    self.assertEqual(ref,trial.PIN)
                    return b""
                folder = base/"trial"
                with (patch.dict(trial.os.environ,{"MTE_SOURCE_READ_TOKEN":"reader","MTE_RESEARCH_READ_TOKEN":"research"},clear=True),
                      patch.object(trial,"time",side_effect=[3062,3063,3064,3300 if late else 3070,3072]),
                      patch.object(trial.runner,"api",side_effect=api),
                      patch.object(trial.runner,"file",side_effect=file),
                      patch.object(trial.subprocess,"run") as child):
                    if late:
                        with self.assertRaises(trial.StaleCapture):
                            trial.prepare(folder)
                        child.assert_not_called()
                    else:
                        trial.prepare(folder)
                        self.assertEqual(child.call_args.kwargs["env"],{"PATH":trial.os.defpath})
                        receipt=json.loads((folder/"args.json").read_text())
                        self.assertEqual(receipt["source_sha"],commit)
                        self.assertEqual(receipt["source_digest"],sha256(raw).hexdigest())
                        self.assertEqual(receipt["commit_seen"],3064)
                        self.assertFalse((folder/"cache.json").exists())
                self.assertEqual(seen_path.count("git/ref/heads/main"),1)
