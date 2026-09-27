from __future__ import annotations

import hmac
import json
import threading
import uuid
from contextlib import AbstractContextManager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .run_names import resource_id
from .models import RunPhase, TaskManifest
from .services import SubmissionError


class RunControlServer(AbstractContextManager["RunControlServer"]):
    """Run-scoped HTTP control plane exposed only on that run's Docker gateway."""

    def __init__(
        self,
        orchestrator: Any,
        run_id: str,
        token: str,
        task: TaskManifest,
        listen_host: str,
        listen_port: int = 8070,
    ) -> None:
        self.orchestrator = orchestrator
        self.run_id = run_id
        self.token = token
        self.task = task
        self.listen_host = listen_host
        self.listen_port = listen_port
        self._audit_lock = threading.Lock()
        self._audit_path = (
            orchestrator.settings.state_root / "runs" / run_id / "logs" / "control-api.jsonl"
        )
        self._audit_path.parent.mkdir(parents=True, exist_ok=True)
        self._server = ThreadingHTTPServer((listen_host, listen_port), self._handler_type())
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name=f"wvb-control-{resource_id(run_id, 8)}",
            daemon=True,
        )

    @property
    def url(self) -> str:
        return f"http://{self.listen_host}:{self._server.server_address[1]}"

    def start(self) -> "RunControlServer":
        self._thread.start()
        self._audit(
            "control.started",
            {"listen_host": self.listen_host, "listen_port": self._server.server_address[1]},
        )
        return self

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)
        self._audit("control.stopped", {})

    def __enter__(self) -> "RunControlServer":
        return self.start()

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.close()

    def _audit(self, kind: str, payload: dict[str, Any]) -> None:
        entry = {"kind": kind, **payload}
        with self._audit_lock, self._audit_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, sort_keys=True, default=str) + "\n")

    def _handler_type(self) -> type[BaseHTTPRequestHandler]:
        owner = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "WebViewBenchControl/0.2"

            def log_message(self, format: str, *args: Any) -> None:
                return

            def do_GET(self) -> None:
                if not self._authorize():
                    return
                if self.path == "/v1/site/requests":
                    owner._audit("api.requests", {})
                    self._json(200, {"requests": owner.orchestrator.services.requests(owner.run_id)})
                    return
                if self.path != "/v1/run":
                    self._json(404, {"detail": "not found"})
                    return
                owner._audit("api.get_run", {})
                self._json(200, owner.orchestrator.public_status(owner.run_id))

            def do_POST(self) -> None:
                if not self._authorize():
                    return
                try:
                    if self.path == "/v1/agent/start":
                        run = owner.orchestrator.state.start_agent_clock(owner.run_id, owner.task.timeout_seconds)
                        payload = {"agent_started_at": run["agent_started_at"], "deadline": run["deadline"]}
                        kind = "api.agent_start"
                    elif self.path == "/v1/certificates":
                        body = self._body()
                        if set(body) != {"domain"} or not isinstance(body["domain"], str):
                            raise ValueError("request body must contain only a string domain")
                        payload = owner.orchestrator.install_certificate(owner.run_id, body["domain"])
                        kind = "api.certificate"
                    elif self.path == "/v1/service":
                        body = self._body()
                        if set(body) != {"port"} or not isinstance(body["port"], int):
                            raise ValueError("request body must contain only an integer port")
                        payload = owner.orchestrator.register_practice_service(owner.run_id, body["port"])
                        kind = "api.service"
                    elif self.path == "/v1/loopback":
                        body = self._body()
                        if set(body) != {"device_port", "service_port"} or not all(
                            isinstance(body[name], int)
                            for name in ("device_port", "service_port")
                        ):
                            raise ValueError(
                                "request body must contain integer device_port and service_port"
                            )
                        payload = owner.orchestrator.register_practice_loopback(
                            owner.run_id, body["device_port"], body["service_port"]
                        )
                        kind = "api.loopback"
                    elif self.path == "/v1/submission/validate":
                        payload = owner.orchestrator.validate_submission(owner.run_id)
                        kind = "api.validate"
                    elif self.path in {"/v1/service/clear", "/v1/loopback/clear"}:
                        network_kind = self.path.split("/")[2]
                        payload = owner.orchestrator.clear_practice_network(owner.run_id, network_kind)
                        kind = f"api.{network_kind}_clear"
                    elif self.path == "/v1/device/final":
                        run = owner.orchestrator.state.get_run(owner.run_id)
                        if RunPhase(run["phase"]) is RunPhase.FINAL:
                            payload = owner.orchestrator.public_status(owner.run_id)
                        else:
                            device = owner.orchestrator.enter_final(owner.run_id, owner.task)
                            payload = {
                                "phase": RunPhase.FINAL,
                                "accepted": True,
                                "submission_frozen": True,
                                "generation": device.generation,
                            }
                        kind = "api.final"
                    else:
                        self._json(404, {"detail": "not found"})
                        return
                    owner._audit(kind, payload)
                    self._json(200, payload)
                except SubmissionError as exc:
                    phase = owner.orchestrator.state.get_run(owner.run_id)["phase"]
                    payload = {"code": exc.code, "detail": str(exc),
                               "retryable": phase == RunPhase.PRACTICE, "phase": phase}
                    owner._audit("api.validation_error", {"path": self.path, **payload})
                    self._json(422, payload)
                except (KeyError, ValueError) as exc:
                    owner._audit("api.conflict", {"path": self.path, "detail": str(exc)})
                    self._json(409, {"detail": str(exc)})
                except Exception as exc:
                    event_id = uuid.uuid4().hex
                    owner._audit("api.error", {"path": self.path, "detail": str(exc), "event_id": event_id})
                    self._json(500, {"detail": "control operation failed", "event_id": event_id})

            def _authorize(self) -> bool:
                scheme, _, supplied = self.headers.get("Authorization", "").partition(" ")
                allowed = scheme.lower() == "bearer" and hmac.compare_digest(supplied, owner.token)
                if not allowed:
                    owner._audit("api.unauthorized", {"path": self.path})
                    self._json(401, {"detail": "valid run Bearer token required"})
                return allowed

            def _json(self, status: int, payload: dict[str, Any]) -> None:
                body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _body(self) -> dict[str, Any]:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 65536:
                    raise ValueError("a small JSON request body is required")
                value = json.loads(self.rfile.read(length))
                if not isinstance(value, dict):
                    raise ValueError("JSON body must be an object")
                return value

        return Handler
