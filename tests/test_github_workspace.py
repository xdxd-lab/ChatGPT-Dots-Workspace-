import base64, copy, json, sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from github_workspace import GitHubError, run

NOW = "2026-12-03T06:00:00Z"
END = "2026-12-03T07:00:00Z"


class MockGitHub:
    def __init__(self):
        self.head = "init"
        self.states = {"init": {"members": ["Dot#1", "Dot#2", "Dot#3"], "tasks": {},
                                "checkins": {}, "operations": {}}}
        self.tree = self.pending = None
        self.lost = False

    def __call__(self, method, path, data=None):
        if path == "/repositories/1481690523":
            return {"id": 1481690523, "full_name": "xdxd-lab/ChatGPT-Dots-Workspace-"}
        if "/contents/work-state.json?ref=" in path:
            state = self.states[path.split("=")[-1]]
            return {"content": base64.b64encode(json.dumps(state).encode()).decode()}
        if "/git/refs/heads/" in path:
            if method == "PATCH":
                candidate, parent = self.pending
                if parent != self.head or data != {"sha": candidate, "force": False}:
                    raise GitHubError("HTTP 422")
                self.head = candidate
                if self.lost:
                    self.lost = False
                    raise GitHubError("simulated lost response")
            return {"object": {"sha": self.head}}
        if path.endswith("/git/trees"):
            self.entries = data["tree"]
            self.tree = json.loads(data["tree"][0]["content"])
            return {"sha": "one-tree"}
        if method == "POST" and path.endswith("/git/commits"):
            [parent] = data["parents"]
            c = f"c{len(self.states)}"
            self.states[c] = copy.deepcopy(self.tree)
            self.pending = (c, parent)
            return {"sha": c}
        if "/git/commits/" in path:
            return {"tree": {"sha": "base"}}
        raise AssertionError(path)


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.mock = MockGitHub()
        run({"type":"add","member":"Dot#1","op_id":"new1","task_id":"issue-1","title":"Prep"},
            self.mock, lambda: NOW)

    def test_accept_claim_and_reclaim_at_deadline(self):
        first = {"type":"claim","member":"Dot#1","op_id":"claim1","task_id":"issue-1"}
        second = dict(first, member="Dot#2", op_id="claim2")
        self.assertEqual(run(first, self.mock, lambda: NOW)["expires_at"], END)
        with self.assertRaisesRegex(ValueError, "already claimed"):
            run(second, self.mock, lambda: NOW)
        self.assertEqual(run(second, self.mock, lambda: END)["member"], "Dot#2")
        with self.assertRaisesRegex(GitHubError, "no longer active"):
            run(first, self.mock, lambda: END)

    def test_lost_response_is_idempotent(self):
        self.mock.lost = True
        op = {"type":"claim","member":"Dot#3","op_id":"once","task_id":"issue-1"}
        self.assertEqual(run(op, self.mock, lambda: NOW)["claim_id"], "once")
        self.assertEqual(len(self.mock.states), 3)


    def test_version_folder_manifest_and_late_delivery(self):
        first = {"type": "claim", "member": "Dot#3", "op_id": "first", "task_id": "issue-1"}
        second = dict(first, member="Dot#2", op_id="second")
        run(first, self.mock, lambda: NOW)
        run(second, self.mock, lambda: END)
        sha = "e" * 40
        complete = dict(second, type="complete", op_id="submit2", claim_id="second",
                        sha=sha, url="https://github.com/xdxd-lab/ChatGPT_Dots_Workspace/commit/" + sha)
        current = run(complete, self.mock, lambda: END)["delivery"]
        self.assertEqual(current["path"], "完工物件/issue-1/v001__Dot-2__20261203T070000Z")
        self.assertEqual(self.mock.entries[1]["path"], current["path"] + "/delivery.json")
        self.assertEqual(json.loads(self.mock.entries[1]["content"]), current)
        self.mock.lost = True
        late = run(dict(complete, member="Dot#3", op_id="submit3", claim_id="first"),
                   self.mock, lambda: END)["delivery"]
        self.assertEqual(late["path"], "完工物件/issue-1/v002__Dot-3__20261203T070000Z")
        self.assertTrue(late["late"])
        t = self.mock.states[self.mock.head]["tasks"]["issue-1"]
        self.assertEqual(t["completion"]["member"], "Dot#2")
        self.assertEqual(t["deliveries"], [current, late])


    def test_claim_crossing_window_aborts_without_publishing(self):
        self.mock.states[self.mock.head]["claim_windows_enabled"] = True
        values = iter(["2026-12-03T06:09:59Z", "2026-12-03T06:10:00Z"])
        head = self.mock.head
        op = {"type":"claim", "member":"Dot#1", "op_id":"cutoff", "task_id":"issue-1"}
        with self.assertRaisesRegex(GitHubError, "window ended"):
            run(op, self.mock, lambda: next(values))
        self.assertEqual(self.mock.head, head)
