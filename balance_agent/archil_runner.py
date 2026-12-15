#!/usr/bin/env python3
"""Run the Shanhai balance simulator as parallel shards on Archil.

Architecture
------------
* One persistent Archil disk holds every run under ``runs/<run_id>/``.
* Each shard is an independent serverless exec.  The simulator source and
  the JSON config are sent into the sandbox base64-encoded, so the sandbox
  needs no repository checkout and -- importantly -- no credentials.
* Shard ``i`` writes exactly one file, ``runs/<run_id>/shard_<i>.json``,
  via a temporary file plus ``os.replace``.  No two sandboxes ever write
  the same path, so there is no shared-file write contention to coordinate.
* One final exec reads all shard files back off the disk (proving the data
  survived the sandboxes that produced it), writes ``aggregate.json`` next
  to them, and returns the whole run directory as a gzipped tarball.

Safety rails
------------
* The API key is read only from the ``ARCHIL_API_KEY`` environment variable
  (or supplied by an injected auth callback, e.g. a secret manager).  It is
  never accepted on the command line, never logged, and never sent into a
  sandbox.
* Redirects on authenticated requests are refused.
* HTTP 429 is a hard stop: no retries, and queued shards are not started.
  In fact nothing in this module retries any request.
* The number of planned exec calls is checked against a budget cap
  (default USD 30) *before* any API call is made; a plan over the cap is
  refused outright.  The estimate uses the published serverless exec call
  fee; disk storage for these small JSON results is negligible, but the cap
  is deliberately checked against planned calls so a runaway shard count
  can never be launched by accident.
* The one-time disk token returned at disk creation is discarded unread.

Standard library only.
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import hashlib
import io
import json
import os
import re
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

DEFAULT_CONTROL_HOST = "control.green.us-west-2.aws.prod.archil.com"
DEFAULT_BASE_IMAGE = "python:3.13"
DEFAULT_DISK_NAME = "shanhai-balance-agent"
DEFAULT_BUDGET_USD = 30.0
DISK_MOUNT = "/mnt/archil/data"
# Published serverless exec call fee: USD 0.05 per 1,000 calls.
EXEC_CALL_FEE_USD = 0.05 / 1000
# Sanity bound on fan-out; scale a run up with runs_per_combo, not by
# launching an unbounded number of sandboxes.
MAX_SHARDS = 256

_RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


class ArchilError(RuntimeError):
    """An Archil API or sandbox call failed.  Never retried automatically."""


class RateLimited(ArchilError):
    """HTTP 429.  Hard stop: do not retry, do not start queued work."""


class BudgetExceeded(ValueError):
    """The planned exec calls would exceed the budget cap."""


# ---------------------------------------------------------------------------
# Cost estimation / budget gate
# ---------------------------------------------------------------------------

def estimate_exec_cost_usd(exec_calls: int) -> float:
    """Estimated serverless exec call fees for ``exec_calls`` calls, in USD."""
    if exec_calls < 0:
        raise ValueError("exec_calls must be >= 0")
    return exec_calls * EXEC_CALL_FEE_USD


def planned_exec_calls(shards: int) -> int:
    """One exec per shard, plus one aggregate/read-back exec."""
    return shards + 1


def check_budget(shards: int, budget_usd: float = DEFAULT_BUDGET_USD) -> dict:
    """Return the cost plan, or raise BudgetExceeded before anything runs."""
    if shards < 1:
        raise ValueError("shards must be >= 1")
    if budget_usd <= 0:
        raise ValueError("budget_usd must be > 0")
    calls = planned_exec_calls(shards)
    estimate = estimate_exec_cost_usd(calls)
    plan = {
        "shards": shards,
        "planned_exec_calls": calls,
        "exec_call_fee_usd": EXEC_CALL_FEE_USD,
        "estimated_exec_cost_usd": round(estimate, 6),
        "budget_usd": budget_usd,
        "note": (
            "Estimate covers serverless exec call fees at the published "
            "rate; JSON results on the disk are small, so storage is "
            "negligible. Plans over the cap are refused before any API call."
        ),
    }
    if estimate > budget_usd:
        raise BudgetExceeded(
            f"planned {calls} exec calls would cost an estimated "
            f"${estimate:.4f}, over the ${budget_usd:.2f} cap; refusing to run"
        )
    if shards > MAX_SHARDS:
        raise ValueError(
            f"shards={shards} exceeds the {MAX_SHARDS}-shard sanity bound; "
            "raise runs_per_combo instead"
        )
    return plan


def make_run_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{stamp}-{uuid.uuid4().hex[:6]}"


def validate_run_id(run_id: str) -> str:
    if not _RUN_ID_RE.match(run_id) or ".." in run_id:
        raise ValueError(
            "run_id may contain only letters, digits, '.', '_' and '-', "
            "must start alphanumeric, and must not contain '..'"
        )
    return run_id


def shard_filename(shard_id: int) -> str:
    return f"shard_{shard_id:02d}.json"


# ---------------------------------------------------------------------------
# Sandbox commands (pure functions, so they can be tested without Archil)
# ---------------------------------------------------------------------------

def _heredoc(script: str) -> str:
    return "python3 - << 'PYEOF'\n" + script + "\nPYEOF"


def build_shard_command(
    simulator_source: "str | bytes",
    config: dict,
    run_id: str,
    shard_id: int,
    runs_per_combo: int,
    seed_base: int,
    disk_mount: str = DISK_MOUNT,
) -> str:
    """Shell command that runs one simulator shard inside a sandbox.

    The simulator source and config travel base64-encoded inside the
    command; no credentials of any kind are included.  The shard writes
    only its own ``shard_XX.json`` on the persistent disk and prints one
    ``SHARD_OK {...}`` line with the file's size and SHA-256.
    """
    validate_run_id(run_id)
    if isinstance(simulator_source, str):
        simulator_source = simulator_source.encode("utf-8")
    source_b64 = base64.b64encode(simulator_source).decode("ascii")
    config_b64 = base64.b64encode(
        json.dumps(config, ensure_ascii=False).encode("utf-8")
    ).decode("ascii")
    params = {
        "run_id": run_id,
        "shard_id": shard_id,
        "runs_per_combo": runs_per_combo,
        "seed_base": seed_base,
        "disk_mount": disk_mount,
        "filename": shard_filename(shard_id),
    }
    script = f'''
import base64, hashlib, importlib.util, json, os, sys, tempfile, time
from pathlib import Path

PARAMS = json.loads({json.dumps(json.dumps(params))})
SOURCE = base64.b64decode({source_b64!r})
CONFIG = json.loads(base64.b64decode({config_b64!r}).decode("utf-8"))

t0 = time.time()
work = Path(tempfile.mkdtemp(prefix="balance-shard-"))
module_path = work / "simulator.py"
module_path.write_bytes(SOURCE)
sys.path.insert(0, str(work))
spec = importlib.util.spec_from_file_location("simulator", module_path)
simulator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(simulator)

result = simulator.run_shard(
    CONFIG, PARAMS["shard_id"], PARAMS["runs_per_combo"], PARAMS["seed_base"]
)
raw = json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

out_dir = Path(PARAMS["disk_mount"]) / "runs" / PARAMS["run_id"]
out_dir.mkdir(parents=True, exist_ok=True)
final = out_dir / PARAMS["filename"]
# Unique temp name + atomic replace: this shard is the only writer of
# its own file, and readers never see a half-written shard.
tmp = out_dir / (PARAMS["filename"] + f".tmp.{{os.getpid()}}")
tmp.write_bytes(raw)
os.replace(tmp, final)
print("SHARD_OK " + json.dumps({{
    "shard_id": PARAMS["shard_id"],
    "file": PARAMS["filename"],
    "bytes": len(raw),
    "sha256": hashlib.sha256(raw).hexdigest(),
    "sandbox_seconds": round(time.time() - t0, 3),
}}))
'''
    return _heredoc(script)


def build_aggregate_command(
    run_id: str,
    shard_ids: "list[int]",
    disk_mount: str = DISK_MOUNT,
) -> str:
    """Shell command that aggregates a finished run and returns it.

    Runs in a fresh sandbox: it reads every expected shard file off the
    persistent disk, fails loudly if any is missing, writes
    ``aggregate.json`` beside them, then prints one ``AGGREGATE_OK {...}``
    line followed by the run directory as a base64 gzipped tarball.
    """
    validate_run_id(run_id)
    params = {
        "run_id": run_id,
        "files": [shard_filename(i) for i in shard_ids],
        "disk_mount": disk_mount,
    }
    script = f'''
import base64, hashlib, io, json, sys, tarfile
from pathlib import Path

PARAMS = json.loads({json.dumps(json.dumps(params))})
run_dir = Path(PARAMS["disk_mount"]) / "runs" / PARAMS["run_id"]
missing = [f for f in PARAMS["files"] if not (run_dir / f).is_file()]
if missing:
    print("AGGREGATE_MISSING " + json.dumps({{"missing": missing}}))
    sys.exit(4)

shards, manifest = [], []
for name in PARAMS["files"]:
    raw = (run_dir / name).read_bytes()
    shards.append(json.loads(raw.decode("utf-8")))
    manifest.append({{"file": name, "bytes": len(raw),
                      "sha256": hashlib.sha256(raw).hexdigest()}})
aggregate = {{"run_id": PARAMS["run_id"], "shard_count": len(shards),
              "manifest": manifest, "shards": shards}}
raw = json.dumps(aggregate, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
(run_dir / "aggregate.json").write_bytes(raw)
manifest.append({{"file": "aggregate.json", "bytes": len(raw),
                  "sha256": hashlib.sha256(raw).hexdigest()}})

buf = io.BytesIO()
with tarfile.open(fileobj=buf, mode="w:gz") as tf:
    for entry in manifest:
        tf.add(run_dir / entry["file"], arcname=entry["file"])
print("AGGREGATE_OK " + json.dumps({{"run_id": PARAMS["run_id"],
      "shard_count": len(shards), "manifest": manifest}}))
print(base64.b64encode(buf.getvalue()).decode("ascii"))
'''
    return _heredoc(script)


# ---------------------------------------------------------------------------
# Archil API client
# ---------------------------------------------------------------------------

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: D102
        raise ArchilError("redirect refused on authenticated request")


# An auth callback receives the prepared request.  It may mutate the
# request in place (e.g. attach a credential from a secret manager) and/or
# return a dict of extra headers to set.
AuthCallback = Callable[[urllib.request.Request], Optional[dict]]


class ArchilClient:
    """Minimal Archil REST client: disks + serverless exec, no retries."""

    def __init__(
        self,
        host: Optional[str] = None,
        auth_callback: Optional[AuthCallback] = None,
        base_image: str = DEFAULT_BASE_IMAGE,
    ) -> None:
        host = host or os.environ.get("ARCHIL_CONTROL_HOST") or DEFAULT_CONTROL_HOST
        host = host.strip()
        for prefix in ("https://", "http://"):
            if host.startswith(prefix):
                host = host[len(prefix):]
        host = host.rstrip("/")
        if not host or "/" in host or any(c.isspace() for c in host):
            raise ValueError(f"invalid Archil control host: {host!r}")
        self.host = host
        self.auth_callback = auth_callback
        self.base_image = base_image
        self.calls: list[dict] = []
        self._calls_lock = threading.Lock()

    # -- auth -------------------------------------------------------------
    def _authorize(self, req: urllib.request.Request) -> None:
        if self.auth_callback is not None:
            headers = self.auth_callback(req)
            for name, value in (headers or {}).items():
                req.add_header(name, value)
            return
        key = os.environ.get("ARCHIL_API_KEY")
        if not key:
            raise ArchilError(
                "ARCHIL_API_KEY is not set (and no auth callback was "
                "injected); export your own Archil API key first"
            )
        req.add_header("Authorization", f"Bearer {key}")

    # -- transport ----------------------------------------------------------
    def api(self, method: str, path: str, body: Any = None,
            timeout: float = 360) -> "tuple[int, Any]":
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(
            f"https://{self.host}{path}", data=data, method=method,
            headers={"Content-Type": "application/json"},
        )
        self._authorize(req)
        t0 = time.time()
        try:
            with urllib.request.build_opener(_NoRedirect()).open(
                req, timeout=timeout
            ) as resp:
                raw = resp.read()
                payload = json.loads(raw.decode("utf-8")) if raw else {}
                status = resp.status
        except urllib.error.HTTPError as exc:
            self._record(method, path, exc.code, t0)
            detail = exc.read().decode("utf-8", "replace")[:300]
            if exc.code == 429:
                raise RateLimited(
                    f"HTTP 429 {method} {path}: {detail} "
                    "(hard stop, no retry)"
                ) from None
            raise ArchilError(
                f"HTTP {exc.code} {method} {path}: {detail} (no retry)"
            ) from None
        self._record(method, path, status, t0)
        return status, payload

    def _record(self, method: str, path: str, status: int, t0: float) -> None:
        with self._calls_lock:
            self.calls.append({
                "method": method, "path": path, "status": status,
                "seconds": round(time.time() - t0, 3),
            })

    @property
    def exec_calls(self) -> int:
        with self._calls_lock:
            return sum(1 for c in self.calls if c["path"] == "/api/exec")

    # -- operations ---------------------------------------------------------
    def ensure_disk(self, name: str) -> "tuple[str, bool]":
        """Return (disk_id, created) for the named disk, creating it if needed."""
        _, payload = self.api("GET", "/api/disks", timeout=30)
        disks = payload.get("data") if isinstance(payload, dict) else []
        for disk in disks if isinstance(disks, list) else []:
            if isinstance(disk, dict) and disk.get("name") == name:
                disk_id = disk.get("diskId") or disk.get("id")
                if disk_id:
                    return disk_id, False
        _, payload = self.api("POST", "/api/disks", {"name": name}, timeout=60)
        data = payload.get("data", {}) if isinstance(payload, dict) else {}
        disk_id = data.get("diskId") or data.get("id")
        del payload, data  # one-time disk token discarded, never logged
        if not disk_id:
            raise ArchilError("disk creation returned no disk id")
        return disk_id, True

    def exec(self, disk_id: str, command: str, timeout: float = 360) -> dict:
        """One serverless exec with the disk mounted at /mnt/archil/data."""
        _, payload = self.api(
            "POST", "/api/exec",
            {"disks": {"data": disk_id}, "command": command,
             "baseImage": self.base_image},
            timeout=timeout,
        )
        return payload.get("data", {}) if isinstance(payload, dict) else {}


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

def _sentinel_line(stdout: str, marker: str) -> dict:
    for line in (stdout or "").splitlines():
        if line.startswith(marker + " "):
            return json.loads(line[len(marker) + 1:])
    raise ArchilError(f"sandbox output had no {marker} line: {(stdout or '')[:500]!r}")


def _require_exit_zero(result: dict, stage: str) -> None:
    if result.get("exitCode") != 0:
        raise ArchilError(
            f"{stage} exec exited {result.get('exitCode')}: "
            f"stdout={(result.get('stdout') or '')[:500]!r} "
            f"stderr={(result.get('stderr') or '')[:500]!r}"
        )


def _extract_run(blob: bytes, manifest: list[dict], dest: Path) -> list[dict]:
    """Safely unpack the returned tarball and verify every file's hash."""
    expected = {entry["file"]: entry for entry in manifest}
    dest.mkdir(parents=True, exist_ok=True)
    written = []
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tf:
        for member in tf.getmembers():
            name = Path(member.name).name  # flat names only, no traversal
            if not member.isfile() or name not in expected:
                continue
            raw = tf.extractfile(member).read()
            entry = expected[name]
            if len(raw) != entry["bytes"] or \
                    hashlib.sha256(raw).hexdigest() != entry["sha256"]:
                raise ArchilError(f"hash/size mismatch for returned {name}")
            (dest / name).write_bytes(raw)
            written.append(entry)
    missing = sorted(set(expected) - {e["file"] for e in written})
    if missing:
        raise ArchilError(f"returned archive was missing files: {missing}")
    return written


def run_on_archil(
    config: dict,
    simulator_source: "str | bytes",
    shards: int = 8,
    runs_per_combo: int = 200,
    seed_base: int = 1,
    disk_name: str = DEFAULT_DISK_NAME,
    run_id: Optional[str] = None,
    budget_usd: float = DEFAULT_BUDGET_USD,
    max_parallel: int = 8,
    output_dir: "str | Path" = "results",
    client: Optional[ArchilClient] = None,
    exec_timeout: float = 360,
    disk_mount: str = DISK_MOUNT,
) -> dict:
    """Fan shards out over Archil sandboxes, then aggregate and read back.

    Returns (and writes to ``<output_dir>/<run_id>/run_summary.json``) a
    summary with the cost plan, every API call made, per-shard receipts and
    the verified local files.  Raises before any API call if the planned
    exec calls exceed ``budget_usd``; raises :class:`RateLimited` without
    retrying if Archil answers 429.
    """
    if runs_per_combo < 1:
        raise ValueError("runs_per_combo must be >= 1")
    if max_parallel < 1:
        raise ValueError("max_parallel must be >= 1")
    plan = check_budget(shards, budget_usd)  # gate first, network later
    run_id = validate_run_id(run_id or make_run_id())
    client = client or ArchilClient()
    shard_ids = list(range(shards))
    t_start = time.time()

    disk_id, disk_created = client.ensure_disk(disk_name)

    stop = threading.Event()

    def run_shard_exec(shard_id: int) -> dict:
        if stop.is_set():
            raise ArchilError(f"shard {shard_id} not started: run already failed")
        command = build_shard_command(
            simulator_source, config, run_id, shard_id, runs_per_combo, seed_base,
            disk_mount=disk_mount,
        )
        t0 = time.time()
        result = client.exec(disk_id, command, timeout=exec_timeout)
        _require_exit_zero(result, f"shard {shard_id}")
        receipt = _sentinel_line(result.get("stdout") or "", "SHARD_OK")
        receipt["wall_seconds"] = round(time.time() - t0, 3)
        receipt["timing"] = result.get("timing")
        return receipt

    receipts: list[dict] = []
    first_error: Optional[BaseException] = None
    with concurrent.futures.ThreadPoolExecutor(
        max_workers=min(max_parallel, shards)
    ) as pool:
        futures = {pool.submit(run_shard_exec, i): i for i in shard_ids}
        for future in concurrent.futures.as_completed(futures):
            try:
                receipts.append(future.result())
            except BaseException as exc:  # fail fast; queued shards stop
                stop.set()
                if first_error is None:
                    first_error = exc
    if first_error is not None:
        raise first_error
    receipts.sort(key=lambda r: r["shard_id"])
    shards_wall = round(time.time() - t_start, 3)

    t0 = time.time()
    result = client.exec(
        disk_id, build_aggregate_command(run_id, shard_ids, disk_mount=disk_mount), timeout=exec_timeout
    )
    _require_exit_zero(result, "aggregate")
    stdout = result.get("stdout") or ""
    meta = _sentinel_line(stdout, "AGGREGATE_OK")
    lines = [ln for ln in stdout.splitlines() if ln.strip()]
    blob = base64.b64decode("".join(
        ln for ln in lines if not ln.startswith("AGGREGATE_OK ")
    ))
    dest = Path(output_dir) / run_id
    files = _extract_run(blob, meta["manifest"], dest)

    summary = {
        "run_id": run_id,
        "disk_name": disk_name,
        "disk_created": disk_created,
        "disk_path": f"runs/{run_id}/",
        "shards": shards,
        "runs_per_combo": runs_per_combo,
        "seed_base": seed_base,
        "max_parallel": max_parallel,
        "cost_plan": plan,
        "exec_calls_made": client.exec_calls,
        "estimated_exec_cost_usd": round(
            estimate_exec_cost_usd(client.exec_calls), 6
        ),
        "shards_wall_seconds": shards_wall,
        "aggregate_wall_seconds": round(time.time() - t0, 3),
        "total_wall_seconds": round(time.time() - t_start, 3),
        "shard_receipts": receipts,
        "aggregate_timing": result.get("timing"),
        "files": files,
        "local_dir": str(dest),
        "api_calls": list(client.calls),
    }
    (dest / "run_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return summary


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run parallel game-balance simulation shards on Archil."
    )
    parser.add_argument("--config", default="configs/example_config.json",
                        help="JSON balance config (default: %(default)s)")
    parser.add_argument("--simulator", default=None,
                        help="simulator.py to ship into the sandboxes "
                             "(default: simulator.py beside this file)")
    parser.add_argument("--shards", type=int, default=8,
                        help="parallel sandbox shards (default: %(default)s)")
    parser.add_argument("--runs-per-combo", type=int, default=200,
                        help="simulated runs per config combination per shard "
                             "(default: %(default)s)")
    parser.add_argument("--seed-base", type=int, default=1)
    parser.add_argument("--disk-name", default=DEFAULT_DISK_NAME)
    parser.add_argument("--run-id", default=None,
                        help="default: UTC timestamp plus a short random suffix")
    parser.add_argument("--budget-usd", type=float, default=DEFAULT_BUDGET_USD,
                        help="hard cap on estimated exec call fees; plans over "
                             "it are refused before any API call "
                             "(default: %(default)s)")
    parser.add_argument("--max-parallel", type=int, default=8)
    parser.add_argument("--output-dir", default="results")
    parser.add_argument("--base-image", default=DEFAULT_BASE_IMAGE)
    parser.add_argument("--exec-timeout", type=float, default=360)
    parser.add_argument("--dry-run", action="store_true",
                        help="print the plan and cost estimate; no API calls, "
                             "no API key needed")
    args = parser.parse_args(argv)

    config = json.loads(Path(args.config).read_text(encoding="utf-8"))
    simulator_path = Path(args.simulator) if args.simulator else \
        Path(__file__).with_name("simulator.py")
    simulator_source = simulator_path.read_bytes()
    run_id = validate_run_id(args.run_id or make_run_id())
    plan = check_budget(args.shards, args.budget_usd)

    if args.dry_run:
        sample = build_shard_command(
            simulator_source, config, run_id, 0, args.runs_per_combo, args.seed_base
        )
        print(json.dumps({
            "dry_run": True, "run_id": run_id, "disk_name": args.disk_name,
            "runs_per_combo": args.runs_per_combo, "seed_base": args.seed_base,
            "max_parallel": args.max_parallel, "cost_plan": plan,
            "shard_command_bytes": len(sample.encode("utf-8")),
            "simulator_bytes": len(simulator_source),
        }, indent=2))
        return 0

    summary = run_on_archil(
        config, simulator_source, shards=args.shards,
        runs_per_combo=args.runs_per_combo, seed_base=args.seed_base,
        disk_name=args.disk_name, run_id=run_id, budget_usd=args.budget_usd,
        max_parallel=args.max_parallel, output_dir=args.output_dir,
        client=ArchilClient(base_image=args.base_image),
        exec_timeout=args.exec_timeout,
    )
    print(json.dumps({
        k: summary[k] for k in (
            "run_id", "disk_name", "disk_path", "shards", "runs_per_combo",
            "exec_calls_made", "estimated_exec_cost_usd",
            "shards_wall_seconds", "aggregate_wall_seconds",
            "total_wall_seconds", "local_dir",
        )
    }, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ArchilError, BudgetExceeded, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(1)
