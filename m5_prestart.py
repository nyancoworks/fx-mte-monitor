"""Single natural-slot M5 capture with bounded requests and private evidence."""
from base64 import b64encode
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
import os
import re
import sys
from time import sleep, time
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener

import runner

PAIRS = {"EURUSD","USDJPY","GBPUSD","USDCHF","USDCAD","AUDUSD","NZDUSD","EURJPY",
         "EURGBP","AUDNZD","EURAUD","GBPJPY","AUDJPY","NZDJPY","CADJPY","CHFJPY"}
PREFIX = "forward/m5-auto-trial/"
MONITOR = "nyancoworks/fx-mte-monitor"


class Gate(Exception):
    pass


class GitHub:
    def __init__(self):
        self.count = 0
        self.elapsed = []

    def request(self, repo, path, token, *, body=None, raw=False, deadline=None):
        if self.count >= 14:
            raise Gate("api_budget_exhausted")
        timeout = 10 if deadline is None else min(10, deadline - time())
        if timeout <= 0:
            raise Gate("acquisition_deadline")
        req = Request(f"https://api.github.com/repos/{repo}/{path}",
                      data=None if body is None else json.dumps(body).encode(),
                      headers={"Accept":"application/vnd.github.raw+json" if raw else "application/vnd.github+json",
                               "Authorization":f"Bearer {token}", "X-GitHub-Api-Version":"2022-11-28",
                               "Content-Type":"application/json"},
                      method="GET" if body is None else "PUT")
        self.count += 1
        started = time()
        try:
            with build_opener(runner.NoRedirect()).open(req, timeout=timeout) as response:
                data = response.read(8_000_001)
        finally:
            self.elapsed.append(round(time() - started, 3))
        if deadline is not None and time() >= deadline:
            raise Gate("acquisition_deadline")
        if len(data) > 8_000_000:
            raise Gate("response_size")
        return data if raw else json.loads(data)


def bars(raw, slot):
    source = json.loads(raw)
    if not PAIRS <= source.keys():
        raise Gate("missing_series")
    out = {}
    for pair in sorted(PAIRS):
        # FX Monitor cache timestamps identify the bar's open.
        values = [bar for bar in source[pair]["m5"] if bar["timestamp"] == slot - 300]
        if len(values) != 1:
            raise Gate("missing_or_duplicate_bar")
        bar = values[0]
        prices = [bar[key] for key in ("open", "high", "low", "close")]
        if (any(type(p) not in (int, float) or not math.isfinite(p) or p <= 0 for p in prices)
                or not prices[2] <= min(prices[0],prices[3]) <= max(prices[0],prices[3]) <= prices[1]):
            raise Gate("invalid_bar")
        out[pair] = sha256(json.dumps(prices,separators=(",",":")).encode()).hexdigest()
    return out


def capture(api, slot, deadline, ready):
    token = os.environ["MTE_SOURCE_READ_TOKEN"]
    for at in sorted({max(ready, slot), *(slot+x for x in (67,121,175,229,282)
                                            if slot+x > ready)}):
        if at >= deadline:
            break
        sleep(max(0, at-time()))
        response = api.request(runner.SOURCE, "commits?sha=main&path=data/source.json&per_page=1",
                               token, deadline=deadline)
        if not response:
            continue
        entry = response[0]
        commit = entry["sha"]
        if (not runner.HEX.fullmatch(commit) or entry["commit"]["message"] != "Save scheduled FX observations"
                or not slot <= int(datetime.fromisoformat(entry["commit"]["committer"]["date"]).timestamp()) < deadline):
            continue
        seen = time()
        meta = json.loads(api.request(runner.SOURCE,f"contents/data/source.json?ref={commit}",
                                      token,raw=True,deadline=deadline))
        evaluated, run_id = meta["evaluated_at"], meta["run_id"]
        if (meta["source_repository"] != "nyancoworks/fx-monitor" or type(run_id) is not int or run_id <= 0
                or not runner.HEX.fullmatch(meta.get("source_commit", ""))
                or type(evaluated) is not int or not slot <= evaluated <= seen < deadline):
            raise Gate("source_identity")
        raw = api.request(runner.SOURCE,f"contents/data/cache.json?ref={commit}",token,
                          raw=True,deadline=deadline)
        read = time()
        series = bars(raw, slot)
        return {"status":"acquired","source_sha":commit,"source_run":run_id,"evaluated_at":evaluated,
                "source_sha256":sha256(raw).hexdigest(),"detected_at":seen,"read_at":read,
                "verified_at":time(),"series":series}
    raise Gate("source_not_detected")


def trial():
    # Finite slots come from a repository variable approved for this trial only.
    # Inputs select a slot but cannot authorize one or supply a destination.
    value = os.environ["MTE_M5_SLOT"]
    if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:00\+09:00",value):
        raise Gate("invalid_slot")
    slot = int(datetime.fromisoformat(value).timestamp())
    if slot % 3600 != 3000 or value not in os.environ.get("MTE_M5_TRIAL_SLOTS","").split():
        raise Gate("slot_not_approved")
    ready = time()
    if not slot-180 <= ready < slot+900:
        raise Gate("outside_trial_window")
    deadline = slot + 300
    api = GitHub()
    run_id = int(os.environ["GITHUB_RUN_ID"])
    gh_token = os.environ["GH_TOKEN"]
    run = api.request(MONITOR,f"actions/runs/{run_id}",gh_token)
    jobs = api.request(MONITOR,f"actions/runs/{run_id}/jobs",gh_token)
    job, = (job for job in jobs["jobs"] if job["name"] == "capture")
    dispatched = datetime.fromisoformat(run["created_at"]).timestamp()
    started = datetime.fromisoformat(job["started_at"]).timestamp()
    if not dispatched <= started <= ready:
        raise Gate("invalid_runner_times")
    status = "queue_deadline" if started >= deadline else "setup_deadline"
    record = {"status":status}
    if ready < deadline:
        try:
            record = capture(api,slot,deadline,ready)
        except Gate as exc:
            record = {"status":str(exc)}
        except HTTPError as exc:
            record = {"status":"rate_limited" if exc.code in (403,429) and
                      (exc.code == 429 or exc.headers.get("Retry-After") or
                       exc.headers.get("X-RateLimit-Remaining") == "0") else "source_http_error"}
        except (URLError, TimeoutError):
            record = {"status":"source_transport_error"}
    token = os.environ["MTE_RESULT_WRITE_TOKEN"]
    destination = api.request(runner.EVIDENCE,"",token)
    if destination.get("private") is not True or destination.get("default_branch") != "main" or not 0 <= destination.get("size",523264)<523264:
        raise Gate("destination_rejected")
    record.update(schema="mte_m5_auto_trial_v1",slot=slot,deadline=deadline,workflow_run=run_id,
                  dispatched_at=dispatched,runner_started_at=started,ready_at=ready,
                  prediction="not_computed",requests_before_save=api.count,response_seconds=api.elapsed)
    data = json.dumps(record,sort_keys=True,separators=(",",":")).encode()
    path = f"contents/{PREFIX}{slot}.json"
    save_started = time()
    saved = None
    try:
        response = api.request(runner.EVIDENCE,path,token,
                               body={"branch":"main","message":"Record bounded M5 trial",
                                     "content":b64encode(data).decode()})
        saved = time()
        commit = response["commit"]["sha"]
    except (HTTPError, URLError, TimeoutError) as exc:
        if isinstance(exc, HTTPError) and exc.code not in (409,422,500,502,503,504):
            raise
        prior = api.request(runner.EVIDENCE,f"commits?sha=main&path={PREFIX}{slot}.json&per_page=1",token)
        if not prior:
            raise Gate("save_unconfirmed")
        commit = prior[0]["sha"]
    readback_started = time()
    if not runner.HEX.fullmatch(commit) or api.request(runner.EVIDENCE,f"{path}?ref={commit}",token,raw=True) != data:
        raise Gate("readback_mismatch")
    print(json.dumps({"status":record["status"],"requests":api.count,"queue_seconds":started-dispatched,
                      "detection_seconds":round(record["detected_at"]-max(ready,slot),3) if "detected_at" in record else None,
                      "acquisition_seconds":round(record["read_at"]-record["detected_at"],3) if "read_at" in record else None,
                      "api_response_seconds":api.elapsed,
                      "save_seconds":round(saved-save_started,3) if saved is not None else None,
                      "readback_seconds":round(time()-readback_started,3),
                      "save_before_m5_boundary":saved<deadline if saved is not None else None,
                      "prediction":"not_computed"}))


if __name__ == "__main__":
    try:
        trial()
    except Exception:
        print("MTE M5 trial stopped; private details restricted.", file=sys.stderr)
        sys.exit(1)
