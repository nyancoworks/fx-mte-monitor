"""Fixed GitHub-only transport. Public output is limited to phase outcomes."""
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

OWNER = "nyancoworks"
SOURCE = f"{OWNER}/fx-monitor-data"
RESEARCH = f"{OWNER}/fx-mte-research"
EVIDENCE = f"{OWNER}/fx-mte-evidence"
OUTPUT = "main"
HEX = re.compile(r"[0-9a-f]{40}")
FILES = ("public_runner_entry.py", "accept_monitor_real.py", "audit_ny17.py",
         "monitor_foundation.py", "monitor_ny17.py", "quota_guard.py",
         "staged_accumulation_probe.py", "forward_load_probe.py", "explore_ohlc.py",
         "eval_development.py", "layered_study.py", "mte_core.py",
         "deep_exploration.py", "execution_audit.py")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def api(repo, path, token, data=None, missing=False):
    if not token or repo not in (SOURCE, RESEARCH, EVIDENCE) or (data is not None and repo != EVIDENCE):
        raise ValueError("invalid credential or destination")
    url = f"https://api.github.com/repos/{repo}"
    if path:
        url += f"/{path}"
    req = Request(url,
                  data=None if data is None else json.dumps(data).encode(),
                  headers={"Accept":"application/vnd.github+json","Authorization":f"Bearer {token}",
                           "X-GitHub-Api-Version":"2022-11-28","Content-Type":"application/json"},
                  method="GET" if data is None else "PUT")
    try:
        with build_opener(NoRedirect()).open(req, timeout=25) as response:
            raw = response.read(8_000_001)
            if len(raw) > 8_000_000:
                raise ValueError("response too large")
            return json.loads(raw)
    except HTTPError as exc:
        if exc.code == 404 and missing:
            return None
        raise


def blob_sha(raw):
    return hashlib.sha1(f"blob {len(raw)}\0".encode()+raw).hexdigest()


def decode(item):
    raw = base64.b64decode("".join(item["content"].split()),validate=True)
    if blob_sha(raw) != item["sha"]:
        raise ValueError("blob mismatch")
    return raw


def file(repo, path, ref, token):
    return decode(api(repo, f"contents/{path}?ref={ref}",token))


def receipt_path(sha):
    if not HEX.fullmatch(sha):
        raise ValueError("invalid source SHA")
    return f"observations/{sha}.json"


def existing(sha, token):
    result = api(EVIDENCE,f"contents/{receipt_path(sha)}?ref={OUTPUT}",token,missing=True)
    if result is None:
        return False
    record = json.loads(decode(result))
    validate(record,sha)
    return True


def validate(record,sha):
    if (record["source_sha"] != sha or record["schema"] != "mte_observation_v1"
            or record["research_only"] is not True or len(record["series"]) != 64):
        raise ValueError("invalid receipt")


def prepare(directory):
    print("MTE prepare: configuration", flush=True)
    source_token = os.environ["MTE_SOURCE_READ_TOKEN"]
    read_token = os.environ["MTE_RESEARCH_READ_TOKEN"]
    pin = os.environ["MTE_CODE_SHA"]
    if not HEX.fullmatch(pin):
        raise ValueError("invalid research pin")
    print("MTE prepare: source metadata", flush=True)
    head = api(SOURCE,"git/ref/heads/main",source_token)["object"]["sha"]
    source = json.loads(file(SOURCE,"data/source.json",head,source_token))
    print("MTE prepare: source cache", flush=True)
    files = api(SOURCE,f"contents/data?ref={head}",source_token)
    cache_oid = next(f["sha"] for f in files if f["name"]=="cache.json")
    raw = decode(api(SOURCE,f"git/blobs/{cache_oid}",source_token))
    print("MTE prepare: freshness", flush=True)
    observed = int(datetime.now(timezone.utc).timestamp())
    if not 0 <= observed-source["evaluated_at"] <= 900:
        raise ValueError("source is stale")
    (directory/"cache.json").write_bytes(raw)
    meta = {"source_sha":head,"cache_blob":cache_oid,"observed_at":observed,
            "evaluated_at":source["evaluated_at"],"source_run":source["run_id"],"research_sha":pin}
    (directory/"source.json").write_text(json.dumps(meta))
    print("MTE prepare: pinned research files", flush=True)
    code = directory/"code"
    code.mkdir()
    for name in FILES:
        (code/name).write_bytes(file(RESEARCH,name,pin,read_token))
    print("MTE prepare: private calculation", flush=True)
    subprocess.run([sys.executable,"-I","-c",
                    "import runpy,sys; sys.path.insert(0,sys.argv.pop(1)); "
                    "runpy.run_path(sys.path[0]+'/public_runner_entry.py',run_name='__main__')",
                    str(code),str(directory)],
                   cwd=directory,env={"PATH":os.defpath},stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL,timeout=90,check=True)
    print("MTE prepare: receipt validation", flush=True)
    output = json.loads((directory/"receipt.json").read_bytes())
    validate(output,head)
    return True


def publish(directory):
    path = directory/"receipt.json"
    if not path.exists():
        return False
    token = os.environ["MTE_RESULT_WRITE_TOKEN"]
    data = path.read_bytes()
    if len(data) > 64_000:
        raise ValueError("receipt exceeds size limit")
    sha = json.loads((directory/"source.json").read_bytes())["source_sha"]
    validate(json.loads(data),sha)
    target = f"contents/{receipt_path(sha)}"
    if existing(sha,token):
        return False
    try:
        result = api(EVIDENCE, target, token, {
            "branch": OUTPUT, "message": "Record research observation",
            "content": base64.b64encode(data).decode(),
        })
    except (HTTPError,OSError):
        if existing(sha,token):
            return False
        raise
    commit = result["commit"]["sha"]
    if not HEX.fullmatch(commit) or file(EVIDENCE, receipt_path(sha), commit, token) != data:
        raise ValueError("unverified publication")
    return True


if __name__ == "__main__":
    try:
        directory = Path(os.environ["RUNNER_TEMP"])/"mte-private"
        phase = sys.argv[1]
        if phase == "prepare":
            directory.mkdir(mode=0o700)
            changed = prepare(directory)
        elif phase == "publish":
            changed = publish(directory)
        else:
            raise ValueError("invalid phase")
        print("completed" if changed else "already recorded or no receipt")
    except Exception:
        print("MTE phase failed. Public diagnostics are restricted.")
        raise SystemExit(1) from None
