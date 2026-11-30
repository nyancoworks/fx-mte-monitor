"""Periodic observation wrapper. Private values never go to stdout."""
import base64
import hashlib
import json
import os
from pathlib import Path
import sys
import time
from urllib.error import HTTPError

import runner

LIMIT_KIB = 512 * 1024
RESERVE_KIB = 1024
MAX_RECORD = 32_768
SCHEMA = "mte_forward_observation_v2"


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def fresh(evaluated, now):
    if type(evaluated) is not int or not 0 <= now - evaluated <= 900:
        raise ValueError("freshness")


def build(directory, now):
    meta = json.loads((directory / "source.json").read_bytes())
    record = json.loads((directory / "receipt.json").read_bytes())
    raw = (directory / "cache.json").read_bytes()
    runner.validate(record, meta["source_sha"])
    for key in ("source_sha", "cache_blob", "research_sha"):
        if not runner.HEX.fullmatch(meta[key]):
            raise ValueError("invalid SHA")
    if any(record.get(key) != value for key, value in meta.items()):
        raise ValueError("metadata mismatch")
    if runner.blob_sha(raw) != meta["cache_blob"] or hashlib.sha256(raw).hexdigest() != record["source_sha256"]:
        raise ValueError("raw hash mismatch")
    fresh(meta["evaluated_at"], now)
    if type(meta["source_run"]) is not int or meta["source_run"] <= 0:
        raise ValueError("invalid source run")
    if not meta["evaluated_at"] <= meta["observed_at"] <= now:
        raise ValueError("invalid observation time")
    series = record["series"]
    for item in series.values():
        if type(item["close_utc"]) is not int or item["close_utc"] > meta["observed_at"]:
            raise ValueError("unconfirmed bar")
        if len(item["ohlc_sha256"]) != 64 or any(c not in "0123456789abcdef" for c in item["ohlc_sha256"]):
            raise ValueError("invalid series hash")
    return {
        **meta,
        "schema": SCHEMA,
        "observation_id": digest(series),
        "collection_id": digest([meta["source_run"], meta["evaluated_at"], meta["cache_blob"]]),
        "research_only": True,
        "source_sha256": record["source_sha256"],
        "series": series,
        "recorded_at": now,
        "prediction": {
            "status": "not_computed", "market_state": None, "target": None,
            "probabilities": None, "horizon": None, "model_version": None,
            "parameters": None, "generated_at": None,
            "wait_reason": "model_output_unavailable", "cost_assumptions": None,
        },
    }


def find_existing(path, token, observation_id):
    item = runner.api(runner.EVIDENCE, f"contents/{path}?ref={runner.OUTPUT}", token, missing=True)
    if item is None:
        return False
    saved = json.loads(runner.decode(item))
    if (saved["schema"] != SCHEMA or saved["observation_id"] != observation_id
            or digest(saved["series"]) != observation_id):
        raise ValueError("invalid saved record")
    return True


def check_capacity(token):
    repo = runner.api(runner.EVIDENCE, "", token)
    size = repo.get("size")
    if (repo.get("private") is not True or repo.get("default_branch") != runner.OUTPUT
            or type(size) is not int or not 0 <= size < LIMIT_KIB - RESERVE_KIB):
        raise ValueError("capacity or destination")


def save(directory):
    record = build(directory, int(time.time()))
    token = os.environ["MTE_RESULT_WRITE_TOKEN"]
    # Empty API path means the repository metadata, not an alternate destination.
    check_capacity(token)
    observation_id = record["observation_id"]
    path = f"forward/observations/{observation_id}.json"
    if find_existing(path, token, observation_id):
        return False
    data = canonical(record) + b"\n"
    if len(data) > MAX_RECORD:
        raise ValueError("record too large")
    fresh(record["evaluated_at"], int(time.time()))
    try:
        result = runner.api(runner.EVIDENCE, f"contents/{path}", token, {
            "branch": runner.OUTPUT, "message": "Record forward observation",
            "content": base64.b64encode(data).decode(),
        })
    except (OSError, HTTPError):
        if find_existing(path, token, observation_id):
            return False
        raise
    commit = result["commit"]["sha"]
    if not runner.HEX.fullmatch(commit) or runner.file(runner.EVIDENCE, path, commit, token) != data:
        raise ValueError("invalid committed bytes")
    return True


def main():
    directory = Path(os.environ["RUNNER_TEMP"]) / "mte-forward"
    phase = sys.argv[1]
    if phase == "prepare":
        directory.mkdir(mode=0o700)
        runner.prepare(directory)
    elif phase == "publish":
        print("MTE forward: saved" if save(directory) else "MTE forward: unchanged")
    else:
        raise ValueError("invalid phase")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        print("MTE forward: stopped before completion. Public diagnostics are restricted.")
        raise SystemExit(1) from None
