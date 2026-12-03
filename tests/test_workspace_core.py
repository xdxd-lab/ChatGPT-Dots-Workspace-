import copy
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))
from workspace_core import OperationError, apply, claim_window_open, utc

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
        self.assertEqual(late["result"]["status"], "parallel")
        self.assertEqual(late["result"]["delivery"]["path"],
                         "完工物件/foo/v001__Dot-1__20261203T010000Z")
        self.assertTrue(late["result"]["delivery"]["late"])
        self.assertNotIn("completion", late["state"]["tasks"]["foo"])
        renewed_by_b = run(late["state"], "claim", "claim-b", member=B, now=END)
        self.assertEqual(renewed_by_b["result"]["expires_at"], "2026-12-03T02:00:00Z")
        while_active = run(renewed_by_b["state"], "complete", "late-active", now=END, claim_id="claim-a", **ART)
        self.assertEqual(while_active["result"]["status"], "parallel")
        self.assertEqual(while_active["state"]["tasks"]["foo"]["parallel_claims"][B]["claim_id"], "claim-b")
        with self.assertRaises(OperationError):
            run(while_active["state"], "checkpoint", "stale", now=END, claim_id="claim-a", **ART)
        done = run(while_active["state"], "complete", "normal-b", member=B, now=END,
                   claim_id="claim-b", **ART)
        self.assertEqual(done["result"]["delivery"]["version"], "v003")
        self.assertEqual(done["result"]["status"], "parallel")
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

    def test_parallel_two_members_keep_isolated_claims_and_resource_reservation(self):
        with self.assertRaisesRegex(OperationError, "already claimed"):
            run(self.claimed, "claim", "b-early", member=B, now=ALMOST)
        with self.assertRaisesRegex(OperationError, "already claimed"):
            run(self.claimed, "claim", "c-early", member=C, now=ALMOST)
        p = run(self.claimed, "claim", "b", member=B, now=END)
        self.assertEqual(p["result"]["mode"], "parallel")
        self.assertEqual(p["result"]["work_branch"], "work/foo/b")
        q = run(p["state"], "claim", "c", member=C, now=END)
        self.assertEqual(q["result"]["work_branch"], "work/foo/c")
        self.assertEqual(set(q["state"]["tasks"]["foo"]["parallel_claims"]), {B, C})
        with self.assertRaisesRegex(OperationError, "already has an active claim"):
            run(q["state"], "claim", "b-again", member=B, now=END)
        with self.assertRaisesRegex(OperationError, "attempt"):
            run(q["state"], "claim", "a-again", member=A, now=END)
        x = run(q["state"], "add", "other-same", task="bar", title="Same file", resource_key="assets/model.blend")["state"]
        with self.assertRaisesRegex(OperationError, "resource"):
            run(x, "claim", "other-same-claim", member=A, task="bar", now=END)
        y = run(x, "add", "other-file", task="baz", title="Other file")["state"]
        with self.assertRaisesRegex(OperationError, "member"):
            run(y, "claim", "other-file-claim", member=B, task="baz", now=END)
        b = run(y, "complete", "b-delivery", member=B, now=END, claim_id="b", **ART)
        board = b["state"]["tasks"]["foo"]
        self.assertEqual(board["status"], "open")
        self.assertEqual(set(board["parallel_claims"]), {C})
        self.assertTrue(run(b["state"], "claim", "other-file-okay", member=B, task="baz", now=END)["changed"])

    def test_unenrolled_dot_can_enroll_after_first_parallel_delivery(self):
        p = run(self.claimed, "claim", "b", member=B, now=END)["state"]
        b = run(p, "complete", "b-delivery", member=B, now=END, claim_id="b", **ART)
        self.assertEqual(b["result"]["status"], "parallel")
        with self.assertRaisesRegex(OperationError, "matching"):
            run(b["state"], "complete", "c-no-claim", member=C, now=END, **ART)
        correction = run(b["state"], "complete", "b-correction", member=B, now=END, claim_id="b", **ART)
        self.assertFalse(correction["result"]["delivery"]["late"])
        c = run(correction["state"], "claim", "c", member=C, now=END)
        outcome = run(c["state"], "complete", "c-delivery", member=C, now=END, claim_id="c", **ART)
        self.assertEqual(outcome["result"]["status"], "parallel")
        self.assertEqual(outcome["result"]["delivery"]["version"], "v003")
        self.assertEqual(outcome["state"]["tasks"]["foo"]["completion"]["member"], B)
        with self.assertRaisesRegex(OperationError, "attempt"):
            run(outcome["state"], "claim", "b-after", member=B, now=END)

    def test_legacy_successor_completion_reopens_but_early_completion_does_not(self):
        p = run(self.claimed, "claim", "b", member=B, now=END)["state"]
        x = run(p, "complete", "b-delivery", member=B, now=END, claim_id="b", **ART)["state"]
        t = x["tasks"]["foo"]
        del t["mode"], t["original_claim"], t["parallel_claims"]
        t["status"] = "complete"
        self.assertEqual(run(x, "scan", member=C, now=END)["result"][0]["status"], "parallel")
        self.assertTrue(run(x, "claim", "c", member=C, now=END)["changed"])
        early = run(self.claimed, "complete", "a-early", claim_id="claim-a", **ART)["state"]
        self.assertEqual(run(early, "scan", member=C, now=END)["result"][0]["status"], "complete")
        with self.assertRaisesRegex(OperationError, "closed"):
            run(early, "claim", "c", member=C, now=END)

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

    def test_taipei_claim_windows_and_non_claim_work(self):
        state = dict(self.ready, claim_windows_enabled=True)
        # UTC 16h is the next Taipei day's midnight; check half-open boundaries.
        expected = {0: A, 9: A, 10: B, 19: B, 20: C, 29: C,
                    30: A, 39: A, 40: B, 49: B, 50: C, 59: C}
        for minute, eligible in expected.items():
            when = "2026-12-03T16:%02d:00Z" % minute
            for member in (A, B, C):
                with self.subTest(minute=minute, member=member):
                    self.assertEqual(claim_window_open(state, member, utc(when)), member == eligible)
                    row = run(state, "scan", member=member, now=when)["result"][0]
                    self.assertEqual(row["claimable"], member == eligible)
                    self.assertEqual(row["claim_window_open"], member == eligible)
        before = "2026-12-03T16:09:59.999999Z"
        after = "2026-12-03T16:10:00Z"
        c = run(state, "claim", "a-slot", now=before)["state"]
        with self.assertRaisesRegex(OperationError, "Taipei claim window"):
            run(state, "claim", "a-after", now=after)
        replay = run(c, "claim", "a-slot", now=after)
        self.assertFalse(replay["changed"])
        self.assertEqual(replay["result"]["claim_id"], "a-slot")
        self.assertTrue(run(c, "checkin", "off-slot-note", now=after, note="Working")["changed"])
        done = run(c, "complete", "off-slot-done", now=after, claim_id="a-slot", **ART)
        self.assertEqual(done["result"]["status"], "complete")

    def test_invalid_artifact(self):
        with self.assertRaisesRegex(OperationError, "matching full SHA"):
            run(self.claimed, "complete", "invalid", claim_id="claim-a", sha=SHA,
                url="https://example.com/" + SHA)


if __name__ == "__main__":
    unittest.main()
