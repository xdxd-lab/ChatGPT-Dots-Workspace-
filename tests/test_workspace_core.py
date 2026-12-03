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
        late = run(self.claimed, "complete", "late-a", now=END, claim_id="claim-a", **ART)
        self.assertEqual(late["result"]["status"], "ready")
        self.assertEqual(late["result"]["delivery"]["path"],
                         "完工物件/foo/v001__Dot-1__20261203T010000Z")
        self.assertTrue(late["result"]["delivery"]["late"])
        self.assertNotIn("completion", late["state"]["tasks"]["foo"])
        renewed_by_b = run(late["state"], "claim", "claim-b", member=B, now=END)
        self.assertEqual(renewed_by_b["result"]["expires_at"], "2026-12-03T02:00:00Z")
        while_active = run(renewed_by_b["state"], "complete", "late-active", now=END, claim_id="claim-a", **ART)
        self.assertEqual(while_active["result"]["status"], "claimed")
        self.assertEqual(while_active["state"]["tasks"]["foo"]["claim"]["claim_id"], "claim-b")
        with self.assertRaises(OperationError):
            run(while_active["state"], "checkpoint", "stale", now=END, claim_id="claim-a", **ART)
        done = run(while_active["state"], "complete", "normal-b", member=B, now=END,
                   claim_id="claim-b", **ART)
        self.assertEqual(done["result"]["delivery"]["version"], "v003")
        self.assertEqual(done["result"]["status"], "complete")
        self.assertFalse(done["result"]["delivery"]["late"])
        late_again = run(done["state"], "complete", "after-b", now=END, claim_id="claim-a", **ART)
        t = late_again["state"]["tasks"]["foo"]
        self.assertEqual(t["completion"]["member"], B)
        self.assertEqual(late_again["result"]["delivery"]["version"], "v004")
        self.assertEqual(t["deliveries"][:3], done["state"]["tasks"]["foo"]["deliveries"])
        self.assertEqual(len({r["path"] for r in t["deliveries"]}), 4)
        replay = run(late_again["state"], "complete", "after-b", now=END, claim_id="claim-a", **ART)
        self.assertFalse(replay["changed"])
        self.assertEqual(replay["result"]["delivery"]["version"], "v004")
        with self.assertRaisesRegex(OperationError, "op_id"):
            run(late_again["state"], "complete", "after-b", now=END, claim_id="claim-a", note="new", **ART)

    def test_racing_deliveries_require_reallocating_version(self):
        head = run(self.claimed, "claim", "claim-b", member=B, now=END)["state"]
        a = run(head, "complete", "late-a", now=END, claim_id="claim-a", **ART)
        b = run(head, "complete", "normal-b", member=B, now=END, claim_id="claim-b", **ART)
        self.assertEqual(a["result"]["delivery"]["version"], "v001")
        self.assertEqual(b["result"]["delivery"]["version"], "v001")
        # Adapter's same-parent CAS admits one candidate; recompute the loser.
        retry = run(b["state"], "complete", "late-a", now=END, claim_id="claim-a", **ART)
        self.assertEqual(retry["result"]["delivery"]["version"], "v002")
        self.assertEqual(retry["state"]["tasks"]["foo"]["deliveries"][0], b["result"]["delivery"])

    def test_historical_proof_and_legacy_completion(self):
        second = run(self.claimed, "claim", "claim-b", member=B, now=END)
        done = run(second["state"], "complete", "normal-b", member=B, now=END,
                   claim_id="claim-b", **ART)["state"]
        old = done["tasks"]["foo"]
        del old["claim_history"], old["deliveries"]
        report = run(done, "scan", member=C, now=END)["result"][0]["deliveries"]
        self.assertTrue(report[0]["legacy"])
        self.assertNotIn("path", report[0])
        with self.assertRaisesRegex(OperationError, "historical"):
            run(done, "complete", "wrong-owner", member=C, now=END, claim_id="claim-a", **ART)
        with self.assertRaisesRegex(OperationError, "historical"):
            run(done, "complete", "fake", member=A, now=END, claim_id="invented", **ART)
        r = run(done, "complete", "late", member=A, now=END, claim_id="claim-a", **ART)
        self.assertEqual(r["result"]["delivery"]["version"], "v002")
        self.assertEqual(r["state"]["tasks"]["foo"]["completion"], old["completion"])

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
