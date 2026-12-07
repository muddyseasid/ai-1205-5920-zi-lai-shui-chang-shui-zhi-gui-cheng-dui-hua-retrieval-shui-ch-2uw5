"""Stdlib ThreadingHTTPServer API for water_plant_rag."""

from __future__ import annotations

import argparse
import json
import os
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from .cli import WaterPlantRagPipeline
from .core import OptimisticLockError
from .plant_zone_acl_filter import AclConfigHashMismatchError
from .sop_effective_timeline import (
    InvalidTimelineWindowError,
    TimelineConfigHashMismatchError,
    TimelineOverlapError,
)
from .water_rag_evidence import EvidenceConfigHashMismatchError
from .water_sop_registry_db import SopNotFoundError

ROUTE_CATALOG: tuple[dict[str, str], ...] = (
    {"method": "GET", "path": "/healthz", "summary": "Liveness and WAL/config_hash health probe"},
    {"method": "GET", "path": "/routes", "summary": "Discover available API endpoints"},
    {"method": "POST", "path": "/api/v1/water-rag/ask", "summary": "Conversational SOP retrieval with ACL & timeline audit"},
    {"method": "POST", "path": "/api/v1/water-rag/readings/correct", "summary": "Correct a lab reading, invalidate old advice, and recompute"},
    {"method": "GET", "path": "/api/v1/water-rag/readings", "summary": "List active and historical lab readings for a session"},
    {"method": "POST", "path": "/api/v1/water-rag/sop/publish", "summary": "Optimistic-lock SOP revision publish and config_hash broadcast"},
    {"method": "POST", "path": "/api/v1/water-rag/sop/rollback", "summary": "Rollback SOP revision and broadcast config_hash"},
    {"method": "GET", "path": "/api/v1/water-rag/evidence/recent", "summary": "Fetch recent disposal evidence vouchers"},
)


def make_handler(pipeline: WaterPlantRagPipeline, lock: threading.Lock) -> type[BaseHTTPRequestHandler]:
    """Bind a WaterPlantRagPipeline instance to a BaseHTTPRequestHandler subclass."""

    class WaterRagHttpHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            # Suppress noisy stdout access logs during automated tests
            return

        def _send_json(self, status: HTTPStatus, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(int(status))
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json_body(self) -> dict[str, Any]:
            raw_len = self.headers.get("Content-Length", "0")
            try:
                content_len = int(raw_len)
            except ValueError as exc:
                raise ValueError("Invalid Content-Length header") from exc
            if content_len <= 0:
                return {}
            raw = self.rfile.read(content_len)
            try:
                data = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError("Request body must be valid UTF-8 JSON") from exc
            if not isinstance(data, dict):
                raise ValueError("JSON payload must be an object")
            return data

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path

            if path == "/healthz":
                snap = pipeline.registry.get_snapshot()
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "status": "ok",
                        "service": "water-plant-rag",
                        "journal_mode": pipeline.db.get_journal_mode(),
                        "config_hash": snap.config_hash,
                        "version_seq": snap.version_seq,
                        "sop_count": snap.sop_count,
                    },
                )
                return

            if path == "/routes":
                self._send_json(HTTPStatus.OK, {"routes": list(ROUTE_CATALOG)})
                return

            if path == "/api/v1/water-rag/evidence/recent":
                qs = parse_qs(parsed.query)
                try:
                    limit = int(qs.get("limit", ["20"])[0])
                except ValueError:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "limit must be an integer"})
                    return
                with lock:
                    receipts = pipeline.evidence_journal.list_recent(limit=limit)
                    broadcasts = pipeline.evidence_journal.list_broadcast_events()
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "config_hash": pipeline.evidence_journal.bound_config_hash,
                        "version_seq": pipeline.evidence_journal.version_seq,
                        "receipts": receipts,
                        "broadcasts": broadcasts,
                    },
                )
                return

            if path == "/api/v1/water-rag/readings":
                qs = parse_qs(parsed.query)
                session_id = qs.get("session_id", [""])[0]
                plant_id = qs.get("plant_id", [""])[0]
                if not session_id or not plant_id:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": "session_id and plant_id query parameters are required"},
                    )
                    return
                with lock:
                    active = pipeline.reading_ledger.list_active_readings(session_id, plant_id)
                    history = pipeline.reading_ledger.list_history(session_id, plant_id)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "session_id": session_id,
                        "plant_id": plant_id,
                        "active_readings": [r.to_dict() for r in active],
                        "history": [r.to_dict() for r in history],
                    },
                )
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Route not found: {path}"})

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            try:
                body = self._read_json_body()
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            if path == "/api/v1/water-rag/ask":
                for field in ("role_id", "plant_id", "query", "query_ts"):
                    if not body.get(field):
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Missing required field: {field}"})
                        return
                try:
                    with lock:
                        res = pipeline.ask(
                            role_id=str(body["role_id"]),
                            plant_id=str(body["plant_id"]),
                            raw_query=str(body["query"]),
                            query_ts=str(body["query_ts"]),
                            session_id=str(body.get("session_id", "HTTP-SESSION")),
                            expected_config_hash=body.get("expected_config_hash"),
                            explicit_readings=body.get("readings"),
                        )
                    self._send_json(HTTPStatus.OK, res)
                except (
                    AclConfigHashMismatchError,
                    TimelineConfigHashMismatchError,
                    EvidenceConfigHashMismatchError,
                ) as exc:
                    self._send_json(HTTPStatus.CONFLICT, {"error_code": "CONFIG_HASH_MISMATCH", "error": str(exc)})
                except (InvalidTimelineWindowError, ValueError) as exc:
                    self._send_json(HTTPStatus.UNPROCESSABLE_ENTITY, {"error": str(exc)})
                return

            if path == "/api/v1/water-rag/readings/correct":
                for field in ("role_id", "plant_id", "session_id", "query_ts", "readings"):
                    if not body.get(field):
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Missing required field: {field}"})
                        return
                try:
                    with lock:
                        res = pipeline.correct_reading(
                            role_id=str(body["role_id"]),
                            plant_id=str(body["plant_id"]),
                            session_id=str(body["session_id"]),
                            query_ts=str(body["query_ts"]),
                            corrected_readings=list(body["readings"]),
                            raw_query=body.get("query"),
                            expected_config_hash=body.get("expected_config_hash"),
                        )
                    self._send_json(HTTPStatus.OK, res)
                except (
                    AclConfigHashMismatchError,
                    TimelineConfigHashMismatchError,
                    EvidenceConfigHashMismatchError,
                ) as exc:
                    self._send_json(HTTPStatus.CONFLICT, {"error_code": "CONFIG_HASH_MISMATCH", "error": str(exc)})
                except (InvalidTimelineWindowError, ValueError) as exc:
                    self._send_json(HTTPStatus.UNPROCESSABLE_ENTITY, {"error": str(exc)})
                return

            if path == "/api/v1/water-rag/sop/publish":
                for field in ("sop_id", "expected_revision", "operator_id", "change_summary"):
                    if field not in body or body[field] in (None, ""):
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Missing required field: {field}"})
                        return
                try:
                    with lock:
                        res = pipeline.publish_sop(
                            sop_id=str(body["sop_id"]),
                            expected_revision=int(body["expected_revision"]),
                            operator_id=str(body["operator_id"]),
                            change_summary=str(body["change_summary"]),
                            new_passages=body.get("new_passages"),
                            new_valid_from=body.get("new_valid_from"),
                            new_valid_to=body.get("new_valid_to"),
                            status=str(body.get("status", "ACTIVE")),
                        )
                    self._send_json(HTTPStatus.OK, res)
                except PermissionError as exc:
                    self._send_json(HTTPStatus.FORBIDDEN, {"error": str(exc)})
                except SopNotFoundError as exc:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                except (OptimisticLockError, TimelineOverlapError) as exc:
                    self._send_json(HTTPStatus.CONFLICT, {"error": str(exc)})
                except (InvalidTimelineWindowError, ValueError) as exc:
                    self._send_json(HTTPStatus.UNPROCESSABLE_ENTITY, {"error": str(exc)})
                return

            if path == "/api/v1/water-rag/sop/rollback":
                for field in ("sop_id", "target_revision", "expected_revision", "operator_id"):
                    if field not in body or body[field] in (None, ""):
                        self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Missing required field: {field}"})
                        return
                try:
                    with lock:
                        res = pipeline.rollback_sop(
                            sop_id=str(body["sop_id"]),
                            target_revision=int(body["target_revision"]),
                            expected_revision=int(body["expected_revision"]),
                            operator_id=str(body["operator_id"]),
                            reason=str(body.get("reason", "回滚至历史稳定工艺版本")),
                        )
                    self._send_json(HTTPStatus.OK, res)
                except PermissionError as exc:
                    self._send_json(HTTPStatus.FORBIDDEN, {"error": str(exc)})
                except SopNotFoundError as exc:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                except (OptimisticLockError, TimelineOverlapError) as exc:
                    self._send_json(HTTPStatus.CONFLICT, {"error": str(exc)})
                except (InvalidTimelineWindowError, ValueError) as exc:
                    self._send_json(HTTPStatus.UNPROCESSABLE_ENTITY, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Route not found: {path}"})

    return WaterRagHttpHandler


def create_server(
    host: str = "127.0.0.1",
    port: int = 8000,
    db_path: str | None = None,
) -> tuple[ThreadingHTTPServer, WaterPlantRagPipeline]:
    """Instantiate ThreadingHTTPServer bound to a WaterPlantRagPipeline."""
    pipeline = WaterPlantRagPipeline(db_path=db_path)
    lock = threading.Lock()
    handler_cls = make_handler(pipeline, lock)
    httpd = ThreadingHTTPServer((host, port), handler_cls)
    return httpd, pipeline


def main(argv: list[str] | None = None) -> int:
    """Launch HTTP server until interrupted."""
    parser = argparse.ArgumentParser(prog="water_plant_rag.server")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=int(os.environ.get("WATER_RAG_PORT", "8000")))
    parser.add_argument("--db-path", default=os.environ.get("WATER_RAG_DB_PATH"))
    args = parser.parse_args(argv)

    httpd, _ = create_server(host=args.host, port=args.port, db_path=args.db_path)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
