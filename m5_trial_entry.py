"""Manual MTE trial, with separate source and destination credentials."""
import base64
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from time import time
from urllib.error import HTTPError

import runner

TRIAL_PREFIX = "forward/m5-capture-trial/"
PIN = "9c49d877b0123e53af70b43dc252b6b624cc41de"
PRIVATE_FILES = ("m5_isolated_capture.py", "m5_latency_trace.py", "intraday_80_probe.py",
                 "accept_monitor_real.py", "audit_ny17.py", "monitor_foundation.py",
                 "monitor_ny17.py", "quota_guard.py")


def prepare(directory):
    directory.mkdir(mode=0o700)
    commit = os.environ["M5_SOURCE_COMMIT"]
    seen = int(os.environ["M5_DETECTED_UTC"])
    started = int(time())
    def stage_time(name):
        value = (directory.parent / f"mte-{name}.txt").read_text().strip()
        return int(datetime.fromisoformat(value).timestamp())

    dispatched, runner_started = stage_time("dispatch"), stage_time("runner")
    if not runner.HEX.fullmatch(commit) or not 0 < seen <= dispatched <= runner_started <= started or started-seen >= 300:
        raise ValueError("invalid detection")
    source_token = os.environ["MTE_SOURCE_READ_TOKEN"]
    research_token = os.environ["MTE_RESEARCH_READ_TOKEN"]
    meta = json.loads(runner.file(runner.SOURCE,"data/source.json",commit,source_token))
    evaluated = meta["evaluated_at"]
    boundary = (evaluated//300+1)*300
    if not 0 < evaluated <= seen <= started < boundary:
        raise ValueError("freshness")
    items = runner.api(runner.SOURCE,f"contents/data?ref={commit}",source_token)
    blob = next(x["sha"] for x in items if x["name"]=="cache.json")
    if not runner.HEX.fullmatch(blob):
        raise ValueError("invalid blob")
    raw = runner.decode(runner.api(runner.SOURCE,f"git/blobs/{blob}",source_token))
    read = int(time())
    if read >= boundary:
        raise ValueError("late read")
    (directory/"cache.json").write_bytes(raw)
    args = dict(source_sha=commit,source_digest=hashlib.sha256(raw).hexdigest(),
                evaluated=evaluated,commit_seen=seen,read_at=read)
    (directory/"args.json").write_text(json.dumps(args))
    for name in PRIVATE_FILES:
        (directory/name).write_bytes(runner.file(runner.RESEARCH,name,PIN,research_token))
    script = ("import json,sys; from pathlib import Path; "
              "sys.path.insert(0, '.'); from m5_isolated_capture import prepare; "
              "r=prepare(Path('cache.json').read_bytes(),**json.loads(Path('args.json').read_text())); "
              "Path('record.json').write_text(json.dumps(r,sort_keys=True,separators=(',',':')))")
    subprocess.run([sys.executable,"-I","-c",script],cwd=directory,
                   env={"PATH":os.defpath},stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                   timeout=20,check=True)
    (directory/"cache.json").unlink()
    metrics = dict(evaluated=evaluated,detected=seen,dispatched=dispatched,runner_started=runner_started,prepare_started=started,
                   read_complete=read,verified=int(time()),requests=5+len(PRIVATE_FILES))
    (directory/"metrics.json").write_text(json.dumps(metrics))


def publish(directory):
    token = os.environ["MTE_RESULT_WRITE_TOKEN"]
    record = (directory/"record.json").read_bytes()
    value = json.loads(record)
    metrics = json.loads((directory/"metrics.json").read_bytes())
    if (len(record)>16384 or value["schema"]!="mte_m5_isolated_capture_v1"
            or value["prediction"]!="not_computed" or len(value["series"])!=16
            or not runner.HEX.fullmatch(value["source_sha"])):
        raise ValueError("invalid capture record")
    identity = hashlib.sha256(json.dumps([value["source_sha"],value["evaluated_at"]]).encode()).hexdigest()
    path = TRIAL_PREFIX+identity+".json"
    requests = metrics.pop("requests")

    def api(route, **kwargs):
        nonlocal requests
        requests += 1
        return runner.api(runner.EVIDENCE,route,token,**kwargs)

    repo = api("")
    if repo.get("private") is not True or repo.get("default_branch") != runner.OUTPUT or not 0 <= repo["size"] < 523264:
        raise ValueError("destination or capacity")

    def existing():
        head = api(f"git/ref/heads/{runner.OUTPUT}")["object"]["sha"]
        saved = api(f"contents/{path}?ref={head}",missing=True)
        return None if saved is None else runner.decode(saved)

    prior = existing()
    if prior is not None:
        if prior != record:
            raise ValueError("trial conflict")
        print("MTE trial already present")
        return
    try:
        result = api(f"contents/{path}",data={"branch":runner.OUTPUT,
                     "message":"Record isolated M5 trial",
                     "content":base64.b64encode(record).decode("ascii")})
    except (OSError,HTTPError):
        if existing() != record:
            raise
        print("MTE trial recovered; save timing unavailable")
        return
    saved_at = int(time())
    commit = result["commit"]["sha"]
    if not runner.HEX.fullmatch(commit) or runner.decode(api(f"contents/{path}?ref={commit}")) != record:
        raise ValueError("trial readback mismatch")
    boundary = (metrics["evaluated"]//300+1)*300
    # Public output deliberately omits commit, price source, and exact wall times.
    stages = dict(detect_to_dispatch=metrics["dispatched"]-metrics["detected"],
                  runner_queue=metrics["runner_started"]-metrics["dispatched"],
                  runner_setup=metrics["prepare_started"]-metrics["runner_started"],
                  prepare_to_read=metrics["read_complete"]-metrics["prepare_started"],
                  validation=metrics["verified"]-metrics["read_complete"],
                  save=saved_at-metrics["verified"],readback=int(time())-saved_at,
                  saved_before_boundary=saved_at<boundary,github_requests=requests)
    print(json.dumps(stages,sort_keys=True))


if __name__ == "__main__":
    try:
        folder = Path(os.environ["RUNNER_TEMP"])/"mte-m5-trial"
        {"prepare":prepare,"publish":publish}[sys.argv[1]](folder)
    except Exception:
        print("MTE trial stopped; public diagnostics restricted.")
        sys.exit(1)
