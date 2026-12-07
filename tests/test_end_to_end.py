"""End-to-end tests covering full 7-module pipeline, CLI, config_hash propagation, and HTTP API."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from water_plant_rag.cli import WaterPlantRagPipeline
from water_plant_rag.plant_zone_acl_filter import AclConfigHashMismatchError
from water_plant_rag.server import create_server


class TestWaterPlantRagEndToEnd(unittest.TestCase):
    """End-to-end integration tests across M1..M7, CLI, and live ThreadingHTTPServer."""

    def test_multi_turn_workflow_and_deprecated_sop_masking(self) -> None:
        """Full M1..M7 flow handles full-width/subscript offsets and masks expired CHL-01."""
        with tempfile.TemporaryDirectory() as tmpdir:
            pipe = WaterPlantRagPipeline(db_path=Path(tmpdir) / "e2e.db")
            r1 = pipe.ask(
                role_id="CHEMIST_NORTH_CHL",
                plant_id="WP-NORTH",
                raw_query="北郊加氯消毒间测出 Ｃｌ₂ 降到 ０．３６ ｍｇ／Ｌ，浊度 ０．３４ ＮＴＵ。",
                query_ts="2026-07-15T08:30:00Z",
                session_id="S-E2E-1",
            )
            self.assertEqual(r1["status"], "DISPOSAL_ISSUED")
            self.assertEqual(r1["turn_resolution"]["inferred_zone_id"], "Z-CHL")
            self.assertIn("SOP-WP-NORTH-CHL-02", r1["timeline_summary"]["effective_sop_ids"])
            self.assertNotIn("SOP-WP-NORTH-CHL-01", r1["timeline_summary"]["effective_sop_ids"])

            r2 = pipe.ask(
                role_id="CHEMIST_NORTH_CHL",
                plant_id="WP-NORTH",
                raw_query="那 ＮａＣｌＯ 泵怎么阶梯上调，要测氨氮 ＮＨ₃－Ｎ 吗？",
                query_ts="2026-07-15T08:35:00Z",
                session_id="S-E2E-1",
            )
            self.assertEqual(r2["turn_resolution"]["turn_index"], 2)
            self.assertIn("Cl2", r2["turn_resolution"]["chemicals"])
            self.assertTrue(r2["disposal_sheet"]["audit_passed"])

    def test_version_publish_propagates_config_hash_across_modules_and_blocks_stale(self) -> None:
        """Publishing SOP propagates config_hash to ACL, timeline, and evidence and rejects stale hash."""
        with tempfile.TemporaryDirectory() as tmpdir:
            pipe = WaterPlantRagPipeline(db_path=Path(tmpdir) / "prop.db")
            old_hash = pipe.registry.get_snapshot().config_hash
            pub = pipe.publish_sop(
                sop_id="SOP-WP-NORTH-CHL-02",
                expected_revision=1,
                operator_id="CHIEF_AUDITOR",
                change_summary="微调后加氯控制上限",
            )
            new_hash = pub["new_config_hash"]
            self.assertNotEqual(new_hash, old_hash)
            self.assertEqual(pipe.acl_filter.bound_config_hash, new_hash)
            self.assertEqual(pipe.timeline_filter.bound_config_hash, new_hash)
            self.assertEqual(pipe.evidence_journal.bound_config_hash, new_hash)

            with self.assertRaises(AclConfigHashMismatchError):
                pipe.ask(
                    role_id="CHEMIST_NORTH_CHL",
                    plant_id="WP-NORTH",
                    raw_query="余氯 Cl2 低于 0.40 mg/L",
                    query_ts="2026-07-15T09:00:00Z",
                    expected_config_hash=old_hash,
                )

    def test_cli_demo_outputs_valid_json(self) -> None:
        """CLI `demo` command exits 0 and emits structured JSON with synced config_hash."""
        root = Path(__file__).resolve().parents[1]
        proc = subprocess.run(
            [sys.executable, "-m", "water_plant_rag.cli", "demo"],
            cwd=str(root),
            env={"PYTHONPATH": str(root / "src"), "PATH": "/usr/bin:/bin:/usr/local/bin"},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["mode"], "demo")
        self.assertEqual(payload["journal_mode"], "wal")
        hashes = payload["synced_hashes"]
        self.assertEqual(hashes["acl"], hashes["timeline"])
        self.assertEqual(hashes["timeline"], hashes["evidence"])

    def test_cli_degraded_outputs_valid_json(self) -> None:
        """CLI `degraded` command exits 0 and reports boundary expiry, ACL, OOD, and lock conflict."""
        root = Path(__file__).resolve().parents[1]
        proc = subprocess.run(
            [sys.executable, "-m", "water_plant_rag.cli", "degraded"],
            cwd=str(root),
            env={"PYTHONPATH": str(root / "src"), "PATH": "/usr/bin:/bin:/usr/local/bin"},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["mode"], "degraded")
        self.assertEqual(payload["case_count"], 4)
        self.assertIn("Optimistic lock conflict", payload["optimistic_lock_test"])

    def test_live_http_server_ask_publish_rollback_and_evidence(self) -> None:
        """Live ThreadingHTTPServer on port 0 serves /healthz, /routes, ask, publish, rollback, and evidence."""
        with tempfile.TemporaryDirectory() as tmpdir:
            httpd, _ = create_server(host="127.0.0.1", port=0, db_path=str(Path(tmpdir) / "http.db"))
            port = httpd.server_address[1]
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{port}"
            try:
                with urllib.request.urlopen(f"{base}/healthz", timeout=3) as resp:
                    self.assertEqual(resp.status, 200)
                    health = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(health["journal_mode"], "wal")
                    initial_hash = health["config_hash"]

                with urllib.request.urlopen(f"{base}/routes", timeout=3) as resp:
                    routes = json.loads(resp.read().decode("utf-8"))["routes"]
                    paths = {r["path"] for r in routes}
                    self.assertIn("/api/v1/water-rag/ask", paths)

                ask_req = urllib.request.Request(
                    f"{base}/api/v1/water-rag/ask",
                    data=json.dumps({
                        "role_id": "CHEMIST_NORTH_CHL",
                        "plant_id": "WP-NORTH",
                        "query": "滤后水 Ｃｌ₂ 低于 0.40 mg/L 怎么调 ＮａＣｌＯ？",
                        "query_ts": "2026-07-15T10:00:00Z",
                        "expected_config_hash": initial_hash,
                    }).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(ask_req, timeout=3) as resp:
                    ask_data = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(ask_data["status"], "DISPOSAL_ISSUED")

                pub_req = urllib.request.Request(
                    f"{base}/api/v1/water-rag/sop/publish",
                    data=json.dumps({
                        "sop_id": "SOP-WP-NORTH-CHL-02",
                        "expected_revision": 1,
                        "operator_id": "CHIEF_AUDITOR",
                        "change_summary": "HTTP 发布版本 2",
                    }).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(pub_req, timeout=3) as resp:
                    pub_data = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(pub_data["new_revision"], 2)
                    self.assertNotEqual(pub_data["new_config_hash"], initial_hash)

                rb_req = urllib.request.Request(
                    f"{base}/api/v1/water-rag/sop/rollback",
                    data=json.dumps({
                        "sop_id": "SOP-WP-NORTH-CHL-02",
                        "target_revision": 1,
                        "expected_revision": 2,
                        "operator_id": "CHIEF_AUDITOR",
                    }).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(rb_req, timeout=3) as resp:
                    rb_data = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(rb_data["new_revision"], 3)

                with urllib.request.urlopen(f"{base}/api/v1/water-rag/evidence/recent?limit=5", timeout=3) as resp:
                    evd = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(len(evd["receipts"]), 1)
                    self.assertGreaterEqual(len(evd["broadcasts"]), 3)
            finally:
                httpd.shutdown()
                httpd.server_close()
                thread.join(timeout=2)

    def test_http_server_returns_409_on_stale_hash_and_403_on_unauthorized_publish(self) -> None:
        """HTTP API returns 409 for stale expected_config_hash and 403 for operator publish attempt."""
        with tempfile.TemporaryDirectory() as tmpdir:
            httpd, _ = create_server(host="127.0.0.1", port=0, db_path=str(Path(tmpdir) / "err.db"))
            port = httpd.server_address[1]
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{port}"
            try:
                stale_req = urllib.request.Request(
                    f"{base}/api/v1/water-rag/ask",
                    data=json.dumps({
                        "role_id": "CHEMIST_NORTH_CHL",
                        "plant_id": "WP-NORTH",
                        "query": "余氯 Cl2 低了怎么调",
                        "query_ts": "2026-07-15T10:00:00Z",
                        "expected_config_hash": "stale-hash-000",
                    }).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(stale_req, timeout=3)
                self.assertEqual(ctx.exception.code, 409)

                forbid_req = urllib.request.Request(
                    f"{base}/api/v1/water-rag/sop/publish",
                    data=json.dumps({
                        "sop_id": "SOP-WP-NORTH-CHL-02",
                        "expected_revision": 1,
                        "operator_id": "CHEMIST_NORTH_CHL",
                        "change_summary": "越权发布",
                    }).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx2:
                    urllib.request.urlopen(forbid_req, timeout=3)
                self.assertEqual(ctx2.exception.code, 403)
            finally:
                httpd.shutdown()
                httpd.server_close()
                thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
