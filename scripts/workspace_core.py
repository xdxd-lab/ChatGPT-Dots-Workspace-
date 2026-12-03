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


def deliveries(t):
    if "deliveries" in t:
        return t["deliveries"]
    if "completion" in t:
        # Old boards stored one completion but never created a version folder.
        return [{**t["completion"], "version": "v001", "late": False, "legacy": True}]
    return []


def prior_claim(t, history, tid, cid):
    for l in (t.get("claim"), t.get("claim_history", {}).get(cid)):
        if l is not None and l["claim_id"] == cid:
            return l
    # Old boards did not archive overwritten/released claims on each task.
    # Their accepted claim operation receipts uniquely identify task and owner.
    r = history.get(cid, {}).get("result", {})
    if (r.get("claim_id") == cid and r.get("task_id") == tid
            and {"claimed_at", "expires_at", "member"} <= r.keys()
            and utc(r["expires_at"]) - utc(r["claimed_at"]) == LEASE):
        return r
    return None


def save_claim(t):
    l = t.get("claim")
    if l is not None:
        t.setdefault("claim_history", {})[l["claim_id"]] = l


def make_delivery(t, tid, member, cid, now, a, late):
    rows = t.setdefault("deliveries", deliveries(t))
    v = f"v{len(rows) + 1:03d}"
    author = member.replace("#", "-")
    when = now.strftime("%Y%m%dT%H%M%SZ")
    d = {**a, "version": v, "author": author, "late": late,
         "path": f"完工物件/{tid}/{v}__{author}__{when}"}
    rows.append(d)
    return d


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
        if deliveries(t):
            item["deliveries"] = deliveries(t)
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
            need(t is not None, "task is missing")
            if kind == "claim":
                need(t["status"] == "open", "task is closed")
                need(not live(t, now), "task already claimed")
                need(not any(live(other, now) and
                             (other["claim"]["member"] == member or other["resource_key"] == t["resource_key"])
                             for other in tasks.values()), "member or resource already has an active claim")
                save_claim(t)
                t["claim"] = {"claim_id": tx, "member": member, "claimed_at": stamp(now),
                              "expires_at": stamp(now + LEASE)}
                result.update(t["claim"])
                if t["checkpoints"]:
                    result["last_checkpoint"] = t["checkpoints"][-1]
            else:
                l = t.get("claim")
                cid = ident(op["claim_id"])
                is_current = live(t, now) and l["claim_id"] == cid and l["member"] == member
                result["claim_id"] = cid
                if kind == "complete":
                    previous = prior_claim(t, history, tid, cid)
                    is_late = (not is_current and previous is not None
                               and previous["member"] == member and now >= utc(previous["expires_at"]))
                    need(is_current or is_late, "active matching or expired historical claim required")
                    a = {**artifact(op), "member": member, "claim_id": cid, "at": stamp(now)}
                    d = make_delivery(t, tid, member, cid, now, a, is_late)
                    result.update(artifact=a, delivery=d)
                    if is_current:
                        save_claim(t)
                        t["completion"] = a
                        t["status"] = "complete"
                        t.pop("claim")
                    result["status"] = ("complete" if t["status"] == "complete"
                                        else "claimed" if live(t, now) else "ready")
                else:
                    need(is_current, "active matching claim required")
                    if kind == "checkpoint" or "sha" in op or "url" in op:
                        a = {**artifact(op), "member": member, "claim_id": cid, "at": stamp(now)}
                        result["artifact"] = a
                        t["checkpoints"].append(a)
                    if kind == "release":
                        save_claim(t)
                        t.pop("claim")
                    result["status"] = "ready" if kind == "release" else "claimed"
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
