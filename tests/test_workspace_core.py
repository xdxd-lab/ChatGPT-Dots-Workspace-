import copy
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))
from workspace_core import OperationError, apply

START = "2026-12-03T00:00:00Z"
ALMOST = "2026-12-03T00:59:59.999999Z"
END = "2026-12-03T01:00:00Z"
SHA = "a" * 40
ART = dict(sha=SHA, url="https://github.com/xdxd-lab/ChatGPT_Dots_Workspace/commit/" + SHA)
A, B, C = "Dot#1", "Dot#2", "Dot#3"


def run(state, kind, tx="", member=A, task="foo", now=START, **kw):
    return apply(state, dict(type=kind, op_id=tx, member=member, task_id=task, **kw), now)


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.seed = {"members": [A, B, C], "tasks": {}, "operations": {}, "checkins": {}}
        self.ready = run(self.seed, "add", "create", title="Model", resource_key="assets/Model.blend")["state"]
        self.claimed = run(self.ready, "claim", "claim-a")["state"]

    def test_race_candidates_require_same_parent_cas(self):
        snapshot = copy.deepcopy(self.ready)
        second = run(self.ready, "claim", "claim-b", member=B)
        self.assertEqual(second["result"]["member"], B)
        self.assertEqual(snapshot, self.ready)
        with self.assertRaisesRegex(OperationError, "already claimed"):
            run(self.claimed, "claim", "claim-b", member=B)

    def test_boundary_and_stale_previous_holder(self):
        with self.assertRaises(OperationError):
            run(self.claimed, "claim", "claim-b", member=B, now=ALMOST)
        listing = run(self.claimed, "scan", member=B, now=END)
        self.assertFalse(listing["changed"])
        self.assertTrue(listing["result"][0]["claimable"])
        with self.assertRaisesRegex(OperationError, "active matching claim"):
            run(self.claimed, "complete", "stale", now=END, claim_id="claim-a", **ART)
        renewed_by_b = run(self.claimed, "claim", "claim-b", member=B, now=END)
        self.assertEqual(renewed_by_b["result"]["expires_at"], "2026-12-03T02:00:00Z")
        with self.assertRaises(OperationError):
            run(renewed_by_b["state"], "complete", "stale", now=END, claim_id="claim-a", **ART)

    def test_checkpoint_release_and_takeover(self):
        p = run(self.claimed, "checkpoint", "save", claim_id="claim-a", **ART)["state"]
        release = run(p, "release", "stop", claim_id="claim-a")
        takeover = run(release["state"], "claim", "claim-c", member=C)
        self.assertEqual(takeover["result"]["last_checkpoint"]["sha"], SHA)
        done = run(takeover["state"], "complete", "done", member=C, claim_id="claim-c", **ART)
        self.assertEqual(done["result"]["status"], "complete")

    def test_resource_and_member_exclusion(self):
        x = run(self.claimed, "add", "other", task="bar", title="Texture", resource_key="assets/model.blend")["state"]
        with self.assertRaisesRegex(OperationError, "resource"):
            run(x, "claim", "claim-b", member=B, task="bar")
        y = run(x, "add", "other-2", task="baz", title="Camera")["state"]
        with self.assertRaisesRegex(OperationError, "member"):
            run(y, "claim", "claim-a-2", task="baz")
        self.assertTrue(run(y, "claim", "claim-b2", member=B, task="baz")["changed"])

    def test_idempotency_and_checkin(self):
        answer = run(self.claimed, "claim", "claim-a", now=END)
        self.assertFalse(answer["changed"])
        self.assertEqual(answer["result"]["expires_at"], END)
        with self.assertRaisesRegex(OperationError, "op_id"):
            run(self.claimed, "claim", "claim-a", member=B)
        self.assertFalse(run(self.claimed, "checkin")["changed"])
        fresh = run(self.claimed, "checkin", "progress", note="Preview made")
        self.assertTrue(fresh["changed"])
        self.assertFalse(run(fresh["state"], "checkin", "repeat", note="Preview made")["changed"])

    def test_invalid_artifact(self):
        with self.assertRaisesRegex(OperationError, "matching full SHA"):
            run(self.claimed, "complete", "invalid", claim_id="claim-a", sha=SHA,
                url="https://example.com/" + SHA)


if __name__ == "__main__":
    unittest.main()
