import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]
TOKEN = "unittest-local-token"


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class WorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.port = free_port()
        cls.base_url = "http://127.0.0.1:{}".format(cls.port)
        env = os.environ.copy()
        env.update({
            "MUSE_BUS_DB": str(Path(cls.temp_dir.name) / "tasks.sqlite3"),
            "MUSE_BUS_TOKEN": TOKEN,
            "MUSE_BUS_PORT": str(cls.port),
            "MUSE_BUS_HOST": "127.0.0.1",
        })
        cls.log = open(Path(cls.temp_dir.name) / "server.log", "w+")
        cls.server = subprocess.Popen(
            [sys.executable, str(ROOT / "muse_bus.py")],
            cwd=str(ROOT),
            env=env,
            stdout=cls.log,
            stderr=subprocess.STDOUT,
        )

        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if cls.server.poll() is not None:
                cls.log.flush()
                cls.log.seek(0)
                raise RuntimeError("muse_bus.py exited during startup:\n{}".format(cls.log.read()))
            try:
                with urlopen(cls.base_url + "/health", timeout=0.2) as response:
                    if response.status == 200:
                        return
            except (OSError, URLError):
                time.sleep(0.05)
        cls.server.terminate()
        cls.server.wait(timeout=5)
        cls.log.flush()
        cls.log.seek(0)
        raise RuntimeError("muse_bus.py did not start:\n{}".format(cls.log.read()))

    @classmethod
    def tearDownClass(cls):
        if cls.server.poll() is None:
            cls.server.terminate()
            cls.server.wait(timeout=5)
        cls.log.close()
        cls.temp_dir.cleanup()

    def request(self, path, method="GET", data=None, token=TOKEN):
        headers = {}
        if token is not None:
            headers["Authorization"] = "Bearer " + token
        body = None
        if data is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(data).encode("utf-8")
        request = Request(self.base_url + path, data=body, headers=headers, method=method)
        try:
            with urlopen(request, timeout=2) as response:
                status, raw = response.status, response.read()
        except HTTPError as error:
            status, raw = error.code, error.read()
        return status, json.loads(raw.decode("utf-8")) if raw else None

    def create_task(self, worker, priority=0):
        status, task = self.request(
            "/tasks",
            method="POST",
            data={"title": "Task for " + worker, "body": "Process this task", "worker": worker, "priority": priority},
        )
        self.assertEqual(status, 201)
        return task

    def test_return_requeue_clears_result_and_can_be_claimed_again(self):
        task = self.create_task("requeue-worker")
        task_id = task["id"]

        status, claimed = self.request("/tasks/{}/claim".format(task_id), method="POST", data={})
        self.assertEqual(status, 200)
        self.assertEqual(claimed["status"], "claimed")

        status, delivered = self.request(
            "/tasks/{}/deliver".format(task_id),
            method="POST",
            data={"result": "first attempt", "files": ["output.txt"]},
        )
        self.assertEqual(status, 200)
        self.assertEqual(delivered["status"], "delivered")

        status, returned = self.request(
            "/tasks/{}/review".format(task_id),
            method="POST",
            data={"verdict": "return", "note": "Please revise"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(returned["status"], "returned")

        status, requeued = self.request("/tasks/{}/requeue".format(task_id), method="POST", data={})
        self.assertEqual(status, 200)
        self.assertEqual(requeued["status"], "pending")
        self.assertIsNone(requeued["result"])
        self.assertIsNone(requeued["claimed_at"])
        self.assertIsNone(requeued["delivered_at"])
        self.assertIsNone(requeued["review_note"])
        self.assertEqual(requeued["files"], [])

        status, next_task = self.request("/tasks/next?worker=requeue-worker")
        self.assertEqual(status, 200)
        self.assertEqual(next_task["id"], task_id)
        status, claimed_again = self.request("/tasks/{}/claim".format(task_id), method="POST", data={})
        self.assertEqual(status, 200)
        self.assertEqual(claimed_again["status"], "claimed")

    def test_invalid_transitions_return_conflict(self):
        deliver_task = self.create_task("deliver-before-claim")
        status, _ = self.request(
            "/tasks/{}/deliver".format(deliver_task["id"]),
            method="POST",
            data={"result": "too soon", "files": []},
        )
        self.assertEqual(status, 409)

        review_task = self.create_task("review-before-deliver")
        status, _ = self.request("/tasks/{}/claim".format(review_task["id"]), method="POST", data={})
        self.assertEqual(status, 200)
        status, _ = self.request(
            "/tasks/{}/review".format(review_task["id"]),
            method="POST",
            data={"verdict": "pass"},
        )
        self.assertEqual(status, 409)

        claim_task = self.create_task("claim-twice")
        status, _ = self.request("/tasks/{}/claim".format(claim_task["id"]), method="POST", data={})
        self.assertEqual(status, 200)
        status, _ = self.request("/tasks/{}/claim".format(claim_task["id"]), method="POST", data={})
        self.assertEqual(status, 409)

    def test_next_orders_by_id_not_priority_and_ties_are_fifo(self):
        lower_priority_first = self.create_task("priority-worker", priority=-10)
        self.create_task("priority-worker", priority=100)
        status, next_task = self.request("/tasks/next?worker=priority-worker")
        self.assertEqual(status, 200)
        self.assertEqual(next_task["id"], lower_priority_first["id"])

        first_tie = self.create_task("tie-worker", priority=5)
        self.create_task("tie-worker", priority=5)
        status, next_task = self.request("/tasks/next?worker=tie-worker")
        self.assertEqual(status, 200)
        self.assertEqual(next_task["id"], first_tie["id"])

    def test_missing_and_wrong_tokens_return_unauthorized(self):
        self.assertEqual(self.request("/status", token=None)[0], 401)
        self.assertEqual(self.request("/status", token="wrong-token")[0], 401)

    def test_missing_title_returns_bad_request(self):
        status, _ = self.request(
            "/tasks",
            method="POST",
            data={"body": "Missing title", "worker": "missing-title-worker"},
        )
        self.assertEqual(status, 400)


if __name__ == "__main__":
    unittest.main()
