"""Apply one workspace operation with an authorized GitHub CLI login.

Usage: gh auth status; python3 scripts/github_workspace.py < operation.json
Requires an existing dots-state branch. No credentials are handled here.
"""
import json
import re
import subprocess
import sys
from base64 import b64decode
from datetime import datetime, timezone
from urllib.parse import quote, unquote, urlsplit

from workspace_core import apply, artifact, claim_window_open, utc

REPO_ID = 1481690523
NAMES = {"xdxd-lab/ChatGPT-Dots-Workspace-", "xdxd-lab/ChatGPT_Dots_Workspace"}
STATE = "work-state.json"
BRANCH = "dots-state"


class GitHubError(RuntimeError):
    pass


def api(method, endpoint, payload=None):
    args = ["gh", "api", "--hostname", "github.com", "-X", method, endpoint]
    if payload is not None:
        args += ["--input", "-"]
    p = subprocess.run(args, input=json.dumps(payload) if payload is not None else None,
                       text=True, capture_output=True, timeout=30, check=False)
    if p.returncode:
        # Do not include credential-like environment details or the request body.
        error = re.search(r"\bHTTP \d{3}\b", p.stderr)
        raise GitHubError(error.group() if error else "GitHub access failed; check gh auth status")
    return json.loads(p.stdout)


def clock():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def run(op, request=api, now=clock):
    repo = request("GET", f"/repositories/{REPO_ID}")
    name = repo["full_name"]
    if int(repo["id"]) != REPO_ID or name not in NAMES:
        raise GitHubError("repository identity mismatch")
    root = f"/repos/{name}"
    ref = f"{root}/git/refs/heads/{BRANCH}"

    def read_head():
        return request("GET", ref)["object"]["sha"]

    def load_at(head):
        file = request("GET", f"{root}/contents/{STATE}?ref={head}")
        return json.loads(b64decode(file["content"]))

    if op["type"] in {"checkpoint", "complete", "release"} and ("url" in op or "sha" in op):
        a = artifact(op)
        parts = urlsplit(a["url"]).path.strip("/").split("/")
        project = f"/repos/{parts[0]}/{parts[1]}"
        request("GET", f"{project}/git/commits/{a['sha']}")
        if parts[2] in {"tree", "blob"} and len(parts) > 4:
            path = quote(unquote("/".join(parts[4:])), safe="/")
            node = request("GET", f"{project}/contents/{path}?ref={a['sha']}")
            if parts[2] == "blob" and (not isinstance(node, dict) or node.get("type") != "file"):
                raise GitHubError("pinned artifact URL does not reference a file")
            if parts[2] == "tree" and not isinstance(node, list):
                raise GitHubError("pinned artifact URL does not reference a directory")

    for _ in range(4):
        head = read_head()
        old = load_at(head)
        result = apply(old, op, now())
        if not result["changed"]:
            receipt = result["result"]
            if op["type"] == "claim":
                task = old["tasks"][op["task_id"]]
                claim = task.get("parallel_claims", {}).get(op["member"]) or task.get("claim", {})
                if claim.get("claim_id") != op.get("op_id") or utc(now()) >= utc(receipt["expires_at"]):
                    raise GitHubError("claim replay is no longer active; do not start work")
            return receipt
        commit = request("GET", f"{root}/git/commits/{head}")
        file_text = json.dumps(result["state"], ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        entries = [{"path": STATE, "mode": "100644", "type": "blob", "content": file_text}]
        delivery = result["result"].get("delivery")
        if delivery:
            entries.append({"path": f"{delivery['path']}/delivery.json", "mode": "100644",
                            "type": "blob", "content": json.dumps(delivery, ensure_ascii=False, indent=2,
                                                                sort_keys=True) + "\n"})
        tree = request("POST", f"{root}/git/trees", {
            "base_tree": commit["tree"]["sha"], "tree": entries,
        })
        change = request("POST", f"{root}/git/commits", {
            "tree": tree["sha"], "parents": [head],
            "message": f"Workspace {op['type']} {op['member']} {op['op_id']}",
        })
        if op["type"] == "claim" and not claim_window_open(old, op["member"], utc(now())):
            raise GitHubError("Taipei claim window ended before ref update; try again in your next window")
        try:
            moved = request("PATCH", ref, {"sha": change["sha"], "force": False})
            if moved.get("object", {}).get("sha") != change["sha"]:
                raise GitHubError("updated ref could not be verified")
            return result["result"]
        except (GitHubError, subprocess.TimeoutExpired):
            # A different head includes either a competitor's update or our committed
            # operation with a lost response. Reload it and replay the same op_id.
            if read_head() == head:
                raise
    raise GitHubError("state kept changing; stop and retry the same operation later")


if __name__ == "__main__":
    try:
        print(json.dumps(run(json.load(sys.stdin)), ensure_ascii=False, indent=2))
    except (ValueError, TypeError, KeyError, OSError, RuntimeError, subprocess.TimeoutExpired) as error:
        print(json.dumps({"error": str(error)}, ensure_ascii=False), file=sys.stderr)
        sys.exit(2)
