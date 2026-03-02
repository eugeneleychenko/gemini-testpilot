"""
FastAPI backend for TestPilot — Visual QA Testing Agent.

Endpoints:
  POST /test                       — start a new test run
  GET  /test/{id}                  — get test status + bug report
  GET  /test/{id}/stream           — SSE stream of live navigation steps
  POST /test/{id}/followup         — ask a follow-up question about the bugs
  GET  /test/{id}/report.html      — download the full HTML bug report
  DELETE /test/{id}                — cancel a running test
  GET  /health                     — health check

The agent loop runs in a background asyncio task.
"""

import asyncio
import json
import logging
import os
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from browser import BrowserController
from bug_detector import generate_html_report
from gemini_vision import GeminiVisionClient
from models import (
    BugReport,
    CreateTestRequest,
    FollowupRequest,
    FollowupResponse,
    TestRun,
    TestRunResponse,
    TestStatus,
)
from test_agent import TestAgent

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# App setup
# ---------------------------------------------------------------------------
app = FastAPI(
    title="TestPilot",
    description="Visual QA Testing Agent powered by Gemini 2.5 Flash vision",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ---------------------------------------------------------------------------
# In-memory state (use Firestore for production scale)
# ---------------------------------------------------------------------------
_runs:    dict[str, TestRun]   = {}   # test_id → TestRun
_agents:  dict[str, TestAgent] = {}   # test_id → TestAgent
_reports: dict[str, BugReport] = {}   # test_id → final BugReport
_queues:  dict[str, asyncio.Queue] = {}  # test_id → SSE queue
_runners: dict[str, asyncio.Task] = {}   # test_id → asyncio.Task

# ---------------------------------------------------------------------------
# Gemini client (lazy singleton per request)
# ---------------------------------------------------------------------------

def _get_gemini() -> GeminiVisionClient:
    api_key = os.environ.get("GEMINI_API_KEY", "")
    if not api_key:
        raise HTTPException(status_code=500, detail="GEMINI_API_KEY not configured")
    return GeminiVisionClient(api_key=api_key)


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.get("/health")
async def health():
    return {
        "status": "ok",
        "active_tests": len([r for r in _runs.values() if r.status == TestStatus.RUNNING]),
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


@app.post("/test", response_model=TestRunResponse)
async def create_test(req: CreateTestRequest, background_tasks: BackgroundTasks):
    """Start a new visual QA test run."""
    test_id = str(uuid.uuid4())
    run = TestRun(
        test_id=test_id,
        url=req.url,
        goal=req.goal,
        max_steps=req.max_steps,
        status=TestStatus.PENDING,
    )
    _runs[test_id] = run
    _queues[test_id] = asyncio.Queue(maxsize=200)

    background_tasks.add_task(_run_test, test_id, req)

    logger.info("Test created: %s | url=%s | goal=%s", test_id, req.url, req.goal)
    return _to_response(run)


@app.get("/test/{test_id}", response_model=TestRunResponse)
async def get_test(test_id: str):
    """Get current status, step log, and bug report for a test run."""
    run = _runs.get(test_id)
    if not run:
        raise HTTPException(status_code=404, detail="Test not found")
    return _to_response(run)


@app.get("/test/{test_id}/stream")
async def stream_test(test_id: str):
    """
    Server-Sent Events stream — receive real-time step updates while the agent runs.
    Each event is a JSON object with {type, step_index, url, bugs_found, screenshot, ...}.
    """
    if test_id not in _runs:
        raise HTTPException(status_code=404, detail="Test not found")

    queue = _queues.get(test_id)
    if not queue:
        raise HTTPException(status_code=404, detail="Event queue not found")

    async def generator():
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), timeout=30)
                if event is None:
                    yield 'data: {"type":"done"}\n\n'
                    break
                yield f"data: {json.dumps(event)}\n\n"
            except asyncio.TimeoutError:
                yield ": ping\n\n"

    return StreamingResponse(
        generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/test/{test_id}/followup", response_model=FollowupResponse)
async def followup(test_id: str, req: FollowupRequest):
    """Ask a follow-up question about the bug report."""
    run = _runs.get(test_id)
    if not run:
        raise HTTPException(status_code=404, detail="Test not found")
    if run.status == TestStatus.RUNNING:
        raise HTTPException(status_code=409, detail="Test is still running, please wait")

    # Build a compact bug report summary for Gemini context
    report = _reports.get(test_id)
    if report:
        summary = report.summary + "\n\nBugs:\n" + "\n".join(
            f"- [{b.bug_id}] {b.severity.value.upper()} | {b.category.value} | {b.title}: {b.description[:120]}"
            for b in report.bugs
        )
    else:
        summary = f"Test on {run.url} with goal '{run.goal}'. Status: {run.status.value}."

    gemini = _get_gemini()
    answer = await gemini.answer_followup(
        question=req.question,
        bug_report_summary=summary,
        bug_id=req.bug_id,
    )

    # Extract referenced bug IDs mentioned in the answer
    import re
    referenced = re.findall(r"bug_\d+_\d+", answer)

    return FollowupResponse(answer=answer, referenced_bugs=list(set(referenced)))


@app.get("/test/{test_id}/report.html", response_class=HTMLResponse)
async def download_report(test_id: str):
    """Download the full self-contained HTML bug report."""
    report = _reports.get(test_id)
    if not report:
        run = _runs.get(test_id)
        if not run:
            raise HTTPException(status_code=404, detail="Test not found")
        if run.status == TestStatus.RUNNING:
            raise HTTPException(status_code=409, detail="Test still running")
        raise HTTPException(status_code=404, detail="Report not yet available")

    html = generate_html_report(report)
    return HTMLResponse(
        content=html,
        headers={"Content-Disposition": f'attachment; filename="testpilot-{test_id[:8]}.html"'},
    )


@app.delete("/test/{test_id}")
async def cancel_test(test_id: str):
    """Cancel a running test."""
    runner = _runners.get(test_id)
    if runner and not runner.done():
        runner.cancel()
    run = _runs.get(test_id)
    if run:
        run.status = TestStatus.FAILED
        run.error = "Cancelled by user"
    # Send sentinel to close SSE
    q = _queues.get(test_id)
    if q:
        await q.put(None)
    return {"cancelled": True}


# ---------------------------------------------------------------------------
# Serve frontend
# ---------------------------------------------------------------------------
_frontend_dir = os.path.join(os.path.dirname(__file__), "..", "frontend")
if os.path.isdir(_frontend_dir):
    app.mount("/static", StaticFiles(directory=_frontend_dir), name="static")

    @app.get("/", response_class=HTMLResponse)
    async def root():
        with open(os.path.join(_frontend_dir, "index.html")) as f:
            return HTMLResponse(content=f.read())
else:
    @app.get("/")
    async def root():
        return {"message": "TestPilot API", "docs": "/docs"}


# ---------------------------------------------------------------------------
# Background test runner
# ---------------------------------------------------------------------------

async def _run_test(test_id: str, req: CreateTestRequest):
    """Background coroutine: drives BrowserController + TestAgent."""
    run = _runs[test_id]
    queue = _queues[test_id]
    gemini = _get_gemini()

    async with BrowserController(headless=True) as browser:
        def on_step(step):
            try:
                event = {
                    "type":           "step",
                    "test_id":        test_id,
                    "step_index":     step.step_index,
                    "url":            step.url,
                    "page_title":     step.page_title,
                    "action":         step.action_taken.value,
                    "action_desc":    step.action_description,
                    "bugs_found":     len(step.bugs_found),
                    "screenshot":     step.screenshot_b64,
                    "annotated":      step.annotated_screenshot_b64,
                    "bugs":           [b.model_dump() for b in step.bugs_found],
                    "timestamp":      step.timestamp,
                    "total_bugs_so_far": len([b for s in run.steps for b in s.get("bugs_found", [])]),
                }
                queue.put_nowait(event)
            except asyncio.QueueFull:
                logger.warning("SSE queue full for %s", test_id)

        agent = TestAgent(run=run, gemini=gemini, browser=browser, on_step=on_step)
        _agents[test_id] = agent

        runner = asyncio.current_task()
        _runners[test_id] = runner

        await agent.run()

        # Store the final report
        _reports[test_id] = agent.generate_report()

    # Close the SSE stream
    await queue.put(None)
    logger.info("Test %s finished | status=%s | bugs=%d", test_id, run.status, len(run.bugs))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _to_response(run: TestRun) -> TestRunResponse:
    report = _reports.get(run.test_id)
    total_bugs = len(report.bugs) if report else sum(
        len(s.get("bugs_found", [])) for s in run.steps
    )
    return TestRunResponse(
        test_id=run.test_id,
        status=run.status,
        url=run.url,
        goal=run.goal,
        current_step=run.current_step,
        total_bugs=total_bugs,
        summary=run.summary,
        error=run.error,
        steps=[
            {k: v for k, v in s.items() if k not in ("screenshot_b64", "annotated_screenshot_b64")}
            for s in run.steps
        ],
        bugs=run.bugs,
    )


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("PORT", 8080))
    uvicorn.run(
        "server:app",
        host="0.0.0.0",
        port=port,
        log_level="info",
        workers=1,  # single worker — we use in-process shared state
    )
