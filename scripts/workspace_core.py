"""Task board reducer. CLI stdin {state,operation,now}; stdout {state,result,changed}.

Adapter supplies trusted UTC, verifies artifacts on GitHub, and commits changed
states only by compare-and-swap on the exact ref read. Recalculate on conflict.
"""
import copy
from datetime import datetime, timedelta
from hashlib import sha256
import json
import re
import sys

LEASE = timedelta(seconds=3600)
ID = re.compile(r"[A-Za-z0-9_#-]{1,96}")
URL = re.compile(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/(?:commit|tree|blob)/([0-9a-f]{40})(?:/[^?#]*)?")


class OperationError(ValueError):
    pass


def need(ok, error):
    if not ok:
        raise OperationError(error)


def utc(s):
    d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    need(d.utcoffset() == timedelta(0), "explicit UTC required")
    return d


def stamp(d):
    return d.isoformat().replace("+00:00", "Z")


def ident(s):
    need(isinstance(s, str) and ID.fullmatch(s) is not None, "invalid identifier")
    return s


def note(s, nonempty=False):
    need(isinstance(s, str) and len(s) <= 6000 and (not nonempty or bool(s.strip())), "invalid text")
    return s.strip()


def live(t, now):
    l = t.get("claim")
    return t["status"] == "open" and l is not None and now < utc(l["expires_at"])


def artifact(op):
    url, sha = op.get("url"), op.get("sha")
    match = URL.fullmatch(url) if isinstance(url, str) else None
    need(match and match[1] == sha, "artifact requires the matching full SHA and pinned GitHub URL")
    return {"sha": sha, "url": url, "note": note(op.get("note", ""))}


def scan(tasks, member, now):
    busy = {t["claim"]["member"] for t in tasks.values() if live(t, now)}
    locks = {t["resource_key"] for t in tasks.values() if live(t, now)}
    result = []
    for tid, t in sorted(tasks.items()):
        status = "complete" if t["status"] == "complete" else ("claimed" if live(t, now) else "ready")
        item = {"task_id": tid, "title": t["title"], "status": status,
                "resource_key": t["resource_key"],
                "claimable": status == "ready" and member not in busy and t["resource_key"] not in locks}
        if "claim" in t:
            item["claim" if status == "claimed" else "expired_claim"] = t["claim"]
        if t.get("checkpoints"):
            item["last_checkpoint"] = t["checkpoints"][-1]
        result.append(item)
    return result


def apply(state, op, now):
    now, kind, member = utc(now), op["type"], ident(op["member"])
    members = state["members"]
    need(len(members) == len(set(members)) == 3 and member in members, "member not on three-Dot roster")
    s = copy.deepcopy(state)
    tasks = s.setdefault("tasks", {})
    if kind == "scan" or (kind == "checkin" and not note(op.get("note", ""))):
        return {"state": state, "result": scan(tasks, member, now), "changed": False}
    need(kind in {"add", "checkin", "claim", "checkpoint", "release", "complete"}, "unknown operation")
    tx = ident(op["op_id"])
    history = s.setdefault("operations", {})
    digest = sha256(json.dumps(op, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    if tx in history:
        need(history[tx]["digest"] == digest, "op_id already used for a different operation")
        return {"state": state, "result": history[tx]["result"], "changed": False}

    if kind == "checkin":
        msg = note(op["note"], True)
        checkins = s.setdefault("checkins", {})
        if checkins.get(member, {}).get("note") == msg:
            return {"state": state, "result": scan(tasks, member, now), "changed": False}
        result = checkins[member] = {"at": stamp(now), "note": msg}
    else:
        tid = ident(op["task_id"])
        result = {"task_id": tid}
        if kind == "add":
            need(tid not in tasks, "task already exists")
            key = note(op.get("resource_key", tid), True).casefold()
            need(len(key) <= 200 and "\\" not in key and all(q not in ("", ".", "..") for q in key.split("/")),
                 "invalid resource key: use canonical relative path or identifier")
            tasks[tid] = {"title": note(op["title"], True), "description": note(op.get("description", "")),
                          "resource_key": key, "created_by": member, "created_at": stamp(now),
                          "status": "open", "checkpoints": []}
            result["status"] = "ready"
        else:
            t = tasks.get(tid)
            need(t is not None and t["status"] == "open", "task is missing or closed")
            if kind == "claim":
                need(not live(t, now), "task already claimed")
                need(not any(live(other, now) and
                             (other["claim"]["member"] == member or other["resource_key"] == t["resource_key"])
                             for other in tasks.values()), "member or resource already has an active claim")
                t["claim"] = {"claim_id": tx, "member": member, "claimed_at": stamp(now),
                              "expires_at": stamp(now + LEASE)}
                result.update(t["claim"])
                if t["checkpoints"]:
                    result["last_checkpoint"] = t["checkpoints"][-1]
            else:
                l = t.get("claim")
                cid = ident(op["claim_id"])
                need(live(t, now) and l["claim_id"] == cid and l["member"] == member, "active matching claim required")
                result["claim_id"] = cid
                if kind in {"checkpoint", "complete"} or "sha" in op or "url" in op:
                    a = {**artifact(op), "member": member, "claim_id": cid, "at": stamp(now)}
                    result["artifact"] = a
                    if kind == "complete":
                        t["completion"] = a
                    else:
                        t["checkpoints"].append(a)
                if kind in {"release", "complete"}:
                    t.pop("claim")
                    if kind == "complete":
                        t["status"] = "complete"
                result["status"] = {"checkpoint": "claimed", "release": "ready", "complete": "complete"}[kind]
    history[tx] = {"digest": digest, "result": copy.deepcopy(result)}
    return {"state": s, "result": result, "changed": True}


def main():
    try:
        x = json.load(sys.stdin)
        print(json.dumps(apply(x["state"], x["operation"], x["now"]), ensure_ascii=False))
    except (ValueError, TypeError, AttributeError, KeyError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
