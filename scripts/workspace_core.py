"""Task board reducer. CLI stdin {state,operation,now}; stdout {state,result,changed}.

Adapter supplies trusted UTC, verifies artifacts on GitHub, and commits changed
states only by compare-and-swap on the exact ref read. Recalculate on conflict.
"""
import copy
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import re
import sys

LEASE = timedelta(seconds=3600)
TAIPEI = timezone(timedelta(hours=8))
CLAIM_SLOT = {"Dot#1": 0, "Dot#2": 1, "Dot#3": 2}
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


def claim_window_open(state, member, now):
    """Restrict new claims only; the configured clock is Taipei time."""
    if state.get("claim_windows_enabled") is not True:
        return True
    slot = CLAIM_SLOT.get(member)
    return slot is not None and (now.astimezone(TAIPEI).minute // 10) % 3 == slot


def accepted_receipts(history, tid):
    for cid, op in history.items():
        r = op.get("result", {})
        if (isinstance(r, dict) and r.get("claim_id") == cid and r.get("task_id") == tid
                and {"claimed_at", "expires_at", "member"} <= r.keys()
                and utc(r["expires_at"]) - utc(r["claimed_at"]) == LEASE):
            yield r


def original(t, history, tid):
    if "original_claim" in t:
        return t["original_claim"]
    # Compatibility with snapshots before the first-claim anchor was stored.
    leases = [*t.get("claim_history", {}).values(), *accepted_receipts(history, tid)]
    if t.get("claim"):
        leases.append(t["claim"])
    return min(leases, key=lambda l: utc(l["claimed_at"]), default=None)


def parallel(t, first, now):
    if t["status"] == "closed":
        return False
    if t.get("mode") == "parallel":
        return True
    if first is None or now < utc(first["expires_at"]):
        return False
    # Old code marked a successor's completion terminal even after reopening.
    # Restore that opportunity only when old timestamps establish it.
    return (t["status"] == "open" or
            (t["status"] == "complete" and t.get("completion", {}).get("at") is not None
             and utc(t["completion"]["at"]) >= utc(first["expires_at"])))


def active_leases(t, first, now):
    if t["status"] != "open" and not parallel(t, first, now):
        return {}
    candidates = list(t.get("parallel_claims", {}).values())
    if t.get("claim"):
        candidates.append(t["claim"])
    return {l["member"]: l for l in candidates if now < utc(l["expires_at"])}


def prior_claim(t, history, tid, cid):
    for l in (t.get("claim"), t.get("claim_history", {}).get(cid),
              *t.get("parallel_claims", {}).values()):
        if l is not None and l["claim_id"] == cid:
            return l
    return next((r for r in accepted_receipts(history, tid) if r["claim_id"] == cid), None)


def archive(t, l):
    if l is not None:
        t.setdefault("claim_history", {})[l["claim_id"]] = l


def remove_claim(t, l):
    archive(t, l)
    if t.get("claim", {}).get("claim_id") == l["claim_id"]:
        del t["claim"]
    enrolled = t.get("parallel_claims", {})
    if enrolled.get(l["member"], {}).get("claim_id") == l["claim_id"]:
        del enrolled[l["member"]]


def normalize_parallel(t, first, now):
    t.update(status="open", mode="parallel", original_claim=first)
    enrolled = t.setdefault("parallel_claims", {})
    l = t.pop("claim", None)
    if l and now < utc(l["expires_at"]):
        enrolled.setdefault(l["member"], l)
    else:
        archive(t, l)
    for l in list(enrolled.values()):
        if now >= utc(l["expires_at"]):
            remove_claim(t, l)


def members_with_attempts(t, first, history, tid):
    found = {l["member"] for l in t.get("claim_history", {}).values()}
    found.update(t.get("parallel_claims", {}))
    found.update(l["member"] for l in accepted_receipts(history, tid))
    found.update(r["member"] for r in deliveries(t))
    if t.get("claim"):
        found.add(t["claim"]["member"])
    if first is not None:
        found.add(first["member"])
    return found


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


def make_delivery(t, tid, member, cid, now, a, late):
    rows = t.setdefault("deliveries", deliveries(t))
    v = f"v{len(rows) + 1:03d}"
    author = member.replace("#", "-")
    when = now.strftime("%Y%m%dT%H%M%SZ")
    d = {**a, "version": v, "author": author, "late": late,
         "path": f"完工物件/{tid}/{v}__{author}__{when}"}
    rows.append(d)
    return d


def scan(tasks, history, member, now, allowed):
    anchors = {tid: original(t, history, tid) for tid, t in tasks.items()}
    active = {tid: active_leases(t, anchors[tid], now) for tid, t in tasks.items()}
    busy = {m for holders in active.values() for m in holders}
    result = []
    for tid, t in sorted(tasks.items()):
        first = anchors[tid]
        is_parallel = parallel(t, first, now)
        status = ("parallel" if is_parallel else t["status"] if t["status"] != "open"
                  else "claimed" if active[tid] else "ready")
        blocked = any(other != tid and leases and tasks[other]["resource_key"] == t["resource_key"]
                      for other, leases in active.items())
        eligible = is_parallel and member not in members_with_attempts(t, first, history, tid)
        item = {"task_id": tid, "title": t["title"], "status": status,
                "resource_key": t["resource_key"], "claimable":
                (status == "ready" or eligible) and member not in busy and not blocked and allowed,
                "claim_window_open": allowed}
        if "claim" in t:
            item["claim" if status == "claimed" else "expired_claim"] = t["claim"]
        if is_parallel:
            item.update(parallel_claims=active[tid], original_claim=first)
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
    history = s.setdefault("operations", {})
    allowed = claim_window_open(s, member, now)
    if kind == "scan" or (kind == "checkin" and not note(op.get("note", ""))):
        return {"state": state, "result": scan(tasks, history, member, now, allowed), "changed": False}
    need(kind in {"add", "checkin", "claim", "checkpoint", "release", "complete"}, "unknown operation")
    tx = ident(op["op_id"])
    digest = sha256(json.dumps(op, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    if tx in history:
        need(history[tx]["digest"] == digest, "op_id already used for a different operation")
        return {"state": state, "result": history[tx]["result"], "changed": False}

    if kind == "checkin":
        msg = note(op["note"], True)
        checkins = s.setdefault("checkins", {})
        if checkins.get(member, {}).get("note") == msg:
            return {"state": state, "result": scan(tasks, history, member, now, allowed), "changed": False}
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
            need(t is not None and t["status"] != "closed", "task is missing or closed")
            first = original(t, history, tid)
            is_parallel = parallel(t, first, now)
            if first is not None:
                t.setdefault("original_claim", first)
            active = {x: active_leases(other, original(other, history, x), now)
                      for x, other in tasks.items()}
            member_busy = any(member in holders for holders in active.values())
            resource_busy = any(x != tid and holders and tasks[x]["resource_key"] == t["resource_key"]
                                for x, holders in active.items())
            if is_parallel:
                normalize_parallel(t, first, now)
            if kind == "claim":
                need(allowed, "outside this Dot's Taipei claim window")
                need(t["status"] == "open", "task is closed")
                need(is_parallel or not active[tid], "task already claimed")
                need(not member_busy and not resource_busy, "member or resource already has an active claim")
                if is_parallel:
                    need(member not in members_with_attempts(t, first, history, tid),
                         "member already has an authorized attempt for this task")
                deadline = now + LEASE
                if first and not is_parallel:
                    # An early release permits another claimant without extending the original window.
                    deadline = min(deadline, utc(first["expires_at"]))
                l = {"claim_id": tx, "member": member, "claimed_at": stamp(now),
                     "expires_at": stamp(deadline), "mode": "parallel" if is_parallel else "exclusive",
                     "work_branch": f"work/{tid}/{tx}"}
                if is_parallel:
                    t["parallel_claims"][member] = l
                else:
                    archive(t, t.get("claim"))
                    t["claim"] = l
                    t.setdefault("original_claim", l)
                result.update(l)
                if t["checkpoints"]:
                    result["last_checkpoint"] = t["checkpoints"][-1]
            else:
                l = active[tid].get(member)
                cid = ident(op["claim_id"]) if op.get("claim_id") is not None else None
                current = l is not None and l["claim_id"] == cid
                result["claim_id"] = cid
                if kind == "complete":
                    previous = prior_claim(t, history, tid, cid) if cid is not None else None
                    late = (not current and previous is not None and previous["member"] == member
                            and now >= utc(previous["expires_at"]))
                    correction = (previous is not None and previous["member"] == member
                                  and any(row["claim_id"] == cid and row["member"] == member
                                          for row in deliveries(t)))
                    need(current or late or correction,
                         "active matching, expired historical, or already-delivered matching claim required")
                    a = {**artifact(op), "member": member, "claim_id": cid, "at": stamp(now)}
                    d = make_delivery(t, tid, member, cid, now, a, late)
                    result.update(artifact=a, delivery=d)
                    if current:
                        remove_claim(t, l)
                        t.setdefault("completion", a)
                        if not is_parallel:
                            t["status"] = "complete"
                    result["status"] = "parallel" if is_parallel else (
                        "complete" if t["status"] == "complete" else "claimed" if active[tid] else "ready")
                else:
                    need(current, "active matching claim required")
                    if kind == "checkpoint" or "sha" in op or "url" in op:
                        a = {**artifact(op), "member": member, "claim_id": cid, "at": stamp(now)}
                        result["artifact"] = a
                        t["checkpoints"].append(a)
                    if kind == "release":
                        remove_claim(t, l)
                    result["status"] = "parallel" if is_parallel else (
                        "ready" if kind == "release" else "claimed")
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
