"""One external clock tick. Only the GitHub CLI and Python stdlib are needed."""
import argparse
import json
import re
import subprocess
import time
from datetime import datetime, time as wall_time, timedelta
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Shanghai")
WORKFLOW = "00-daily-analysis.yml"


def due_date(now):
    """A delayed tick may recover one evening, never a future close."""
    local = now.astimezone(TZ)
    return local.date() if local.time() >= wall_time(21, 4) else local.date() - timedelta(days=1)


def api(path, payload=None):
    cmd = ["gh", "api", "-H", "X-GitHub-Api-Version: 2026-03-10", path]
    if payload is not None:
        cmd.extend(["--method", "POST", "--input", "-"])
    result = subprocess.run(cmd, input=json.dumps(payload) if payload else None,
                            capture_output=True, text=True, timeout=45)
    if result.returncode:
        # Never log headers, credentials, job logs or response bodies.
        status = re.search(r"HTTP [0-9]{3}", result.stderr)
        raise RuntimeError(f"GitHub API failed on {path}: {status[0] if status else 'check gh access'}")
    return json.loads(result.stdout)


def outcome(run_path, check_only):
    jobs = api(f"{run_path}/jobs")["jobs"]
    steps = {s["name"] for j in jobs for s in j["steps"] if s["conclusion"] == "success"}
    if check_only:
        if "确认交易日、回执与加密存档" in steps and not steps.intersection(
            {"执行股票分析", "验证飞书群并按运行模式投递", "留存密文", "保存加密回执"}
        ):
            return "check-only"
        raise RuntimeError("Could not verify a read-only check")
    if "到期日休市" in steps:
        return "market-closed"
    if "本期已有加密回执" in steps:
        return "already-delivered"
    if {"验证飞书群并按运行模式投递", "保存加密回执"} <= steps:
        artifacts = api(f"{run_path}/artifacts")["artifacts"]
        if any(a["name"] == "watchlist-receipt-v2" and not a["expired"] and a["size_in_bytes"] > 0
               for a in artifacts):
            return "receipt-saved"
    raise RuntimeError("No verified outcome for the due issue")


def tick(repo, now, *, deliver=False):
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise ValueError("Specify OWNER/REPO")
    day = due_date(now)
    if deliver and day.weekday() >= 5:
        return "weekend"
    root = f"repos/{repo}/actions"
    mode = "watchlist-auto" if deliver else "watchlist-check"
    request = {"ref": "main", "inputs": {"mode": mode, "trading_date": day.isoformat()}}
    # POST only once. On a lost response, inspect runs before the next tick.
    result = api(f"{root}/workflows/{WORKFLOW}/dispatches", request)
    run_id = int(result["workflow_run_id"])
    path = f"{root}/runs/{run_id}"
    print(f"{day} {mode} https://github.com/{repo}/actions/runs/{run_id}", flush=True)
    deadline = time.monotonic() + 35 * 60
    while time.monotonic() < deadline:
        run = api(path)
        if (run["event"] != "workflow_dispatch" or run["head_branch"] != "main"
                or run["path"] != f".github/workflows/{WORKFLOW}"):
            raise RuntimeError("Unexpected workflow run")
        if run["status"] == "completed":
            if run["conclusion"] != "success":
                raise RuntimeError(f"Workflow ended with {run['conclusion']}")
            return outcome(path, not deliver)
        time.sleep(20)
    raise TimeoutError("No final result after 35 minutes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo")
    parser.add_argument("--deliver", action="store_true", help="Deliver only the due issue if missing")
    args = parser.parse_args()
    print(tick(args.repo, datetime.now(TZ), deliver=args.deliver))
