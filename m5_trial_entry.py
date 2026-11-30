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



class StaleCapture(ValueError):
    pass


def prepare(directory):
    directory.mkdir(mode=0o700)
    started = int(time())

    def stage_time(name):
        value = (directory.parent / f"mte-{name}.txt").read_text().strip()
        return int(datetime.fromisoformat(value).timestamp())

    dispatched, runner_started = stage_time("dispatch"), stage_time("runner")
    if not 0 < dispatched <= runner_started <= started:
        raise ValueError("invalid GitHub run timestamps")
    source_token = os.environ["MTE_SOURCE_READ_TOKEN"]
    research_token = os.environ["MTE_RESEARCH_READ_TOKEN"]
    detection_started = int(time())
    commit = runner.api(runner.SOURCE,"git/ref/heads/main",source_token)["object"]["sha"]
    seen = int(time())
    if not runner.HEX.fullmatch(commit) or not started <= detection_started <= seen:
        raise ValueError("invalid source head observation")
    meta = json.loads(runner.file(runner.SOURCE,"data/source.json",commit,source_token))
    evaluated = meta["evaluated_at"]
    boundary = (evaluated//300+1)*300
    if type(evaluated) is not int or not 0 < evaluated <= seen < boundary:
        raise StaleCapture("source evaluation is outside the current five-minute interval")
    items = runner.api(runner.SOURCE,f"contents/data?ref={commit}",source_token)
    blob = next(x["sha"] for x in items if x["name"]=="cache.json")
    if not runner.HEX.fullmatch(blob):
        raise ValueError("invalid blob")
    raw = runner.decode(runner.api(runner.SOURCE,f"git/blobs/{blob}",source_token))
    read = int(time())
    if read >= boundary:
        raise StaleCapture("source read finished at or after the next boundary")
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
    metrics = dict(evaluated=evaluated,detected=seen,dispatched=dispatched,runner_started=runner_started,
                   prepare_started=started,detection_started=detection_started,
                   read_complete=read,verified=int(time()),requests=6+len(PRIVATE_FILES))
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
    stages = dict(pre_dispatch_detection=None,
                  runner_queue=metrics["runner_started"]-metrics["dispatched"],
                  runner_setup=metrics["prepare_started"]-metrics["runner_started"],
                  runner_detection=metrics["detected"]-metrics["detection_started"],
                  pinned_head_to_read=metrics["read_complete"]-metrics["detected"],
                  validation=metrics["verified"]-metrics["read_complete"],
                  save=saved_at-metrics["verified"],readback=int(time())-saved_at,
                  evaluation_to_save=saved_at-metrics["evaluated"],
                  read_before_boundary=metrics["read_complete"]<boundary,
                  saved_before_boundary=saved_at<boundary,github_requests=requests)
    print(json.dumps(stages,sort_keys=True))


if __name__ == "__main__":
    try:
        folder = Path(os.environ["RUNNER_TEMP"])/"mte-m5-trial"
        {"prepare":prepare,"publish":publish}[sys.argv[1]](folder)
    except StaleCapture as error:
        print(f"MTE trial stopped: {error}.")
        sys.exit(1)
    except HTTPError as error:
        print(f"MTE trial stopped: GitHub HTTP {error.code}; repository details restricted.")
        sys.exit(1)
    except Exception:
        print("MTE trial stopped; public diagnostics restricted.")
        sys.exit(1)
