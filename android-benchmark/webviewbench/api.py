from __future__ import annotations

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from .config import Settings
from .models import RunPhase
from .orchestrator import Orchestrator
from .services import SubmissionError


settings = Settings.load()
orchestrator = Orchestrator(settings)
app = FastAPI(title="WebViewBench control API", version="0.1.0")


@app.exception_handler(SubmissionError)
async def submission_error(request: Request, exc: SubmissionError) -> JSONResponse:
    run = current_run(request.headers.get("Authorization", ""))
    return JSONResponse(status_code=422, content={
        "code": exc.code, "detail": str(exc), "phase": run["phase"],
        "retryable": run["phase"] == RunPhase.PRACTICE,
    })


class CertificateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    domain: str


class ServiceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    port: int


def current_run(authorization: str = Header(default="")) -> dict:
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(status_code=401, detail="Bearer token required")
    try:
        return orchestrator.state.get_run_by_token(token)
    except KeyError:
        raise HTTPException(status_code=401, detail="invalid run token") from None


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok"}


@app.get("/v1/run")
def get_run(run: dict = Depends(current_run)) -> dict:
    return orchestrator.public_status(str(run["id"]))


@app.get("/v1/site/requests")
def site_requests(run: dict = Depends(current_run)) -> dict:
    return {"requests": orchestrator.services.requests(str(run["id"]))}


@app.post("/v1/certificates")
def install_certificate(
    request: CertificateRequest, run: dict = Depends(current_run)
) -> dict:
    try:
        return orchestrator.install_certificate(str(run["id"]), request.domain)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/v1/service")
def register_practice_service(
    request: ServiceRequest, run: dict = Depends(current_run)
) -> dict:
    try:
        return orchestrator.register_practice_service(str(run["id"]), request.port)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/v1/submission/validate")
def validate_submission(run: dict = Depends(current_run)) -> dict:
    try:
        return orchestrator.validate_submission(str(run["id"]))
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/v1/service/clear")
def clear_service(run: dict = Depends(current_run)) -> dict:
    return clear_network(run, "service")


@app.post("/v1/loopback/clear")
def clear_loopback(run: dict = Depends(current_run)) -> dict:
    return clear_network(run, "loopback")


def clear_network(run: dict, kind: str) -> dict:
    try:
        return orchestrator.clear_practice_network(str(run["id"]), kind)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/v1/device/final")
def enter_final(run: dict = Depends(current_run)) -> dict:
    try:
        if RunPhase(run["phase"]) is RunPhase.FINAL:
            return orchestrator.public_status(str(run["id"]))
        task = orchestrator.load_task(str(run["task_id"]))
        device = orchestrator.enter_final(str(run["id"]), task)
        return {
            "accepted": True,
            "submission_frozen": True,
            "generation": device.generation,
            "phase": "FINAL",
        }
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc



def main() -> None:
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8070)
