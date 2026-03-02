# 🧪 TestPilot — Visual QA Testing Agent

> **AI-powered visual QA tester** | Gemini 2.5 Flash Vision · Playwright · FastAPI · Cloud Run

TestPilot navigates any website like a human QA engineer, screenshots each step, and uses Gemini's vision to detect visual bugs — broken layouts, dead buttons, missing images, text overflow, and more.

Built for the **Gemini Live Agent Challenge** (UI Navigator track).

---

## Architecture

```
┌─────────────────────────────────────────────────────────────────────────┐
│                        TestPilot — System Architecture                  │
└─────────────────────────────────────────────────────────────────────────┘

User Browser
    │
    │  POST /test { url, goal, max_steps }
    ▼
┌───────────────────────────────────────────────────────────┐
│                   FastAPI Server (server.py)               │
│                                                           │
│  POST /test       → creates TestRun, spawns background    │
│  GET  /test/{id}  → return status + bug report            │
│  GET  /test/{id}/stream → SSE live step updates           │
│  POST /test/{id}/followup → Q&A about bugs                │
│  GET  /test/{id}/report.html → full HTML export           │
└──────────────────────────────┬────────────────────────────┘
                               │ asyncio background task
                               ▼
┌───────────────────────────────────────────────────────────┐
│                    TestAgent (test_agent.py)               │
│                                                           │
│  Observe → Analyze → Annotate → Navigate → Repeat         │
│                                                           │
│  ┌─────────────────┐     ┌──────────────────────────────┐│
│  │  BrowserController│   │   GeminiVisionClient         ││
│  │  (browser.py)    │   │   (gemini_vision.py)          ││
│  │                  │   │                              ││
│  │  Playwright +    │──▶│  analyze_for_bugs()          ││
│  │  Chromium        │   │  decide_next_action()        ││
│  │  screenshot()    │   │  answer_followup()           ││
│  │  click/type/     │   │                              ││
│  │  scroll/navigate │◀──│  → Bugs, next action         ││
│  └─────────────────┘   └──────────────────────────────┘│
│                                                           │
│  ┌──────────────────────────────────────────────────────┐│
│  │              BugDetector (bug_detector.py)           ││
│  │                                                      ││
│  │  annotate_screenshot()  → PIL overlay per bug        ││
│  │  sort_bugs_by_severity() → critical → info           ││
│  │  generate_html_report()  → self-contained HTML       ││
│  └──────────────────────────────────────────────────────┘│
└───────────────────────────────────────────────────────────┘
                               │
                               ▼
                    GCS / Cloud Run Storage
                    (screenshots + reports)

Deployment: Google Cloud Run (via Terraform)
```

---

## Features

| Feature | Description |
|---|---|
| 🤖 **AI Navigation** | Gemini 2.5 Flash decides what to click/scroll/type next |
| 🐛 **Visual Bug Detection** | 8 bug categories: layout, images, styling, navigation, content, responsive, accessibility, performance |
| 📸 **Annotated Screenshots** | Colored bounding boxes highlight each bug on the screenshot |
| 📊 **Structured Bug Report** | Severity-sorted list with repro steps, confidence scores, and URLs |
| 📡 **Live SSE Stream** | Watch navigation happen in real time |
| 💬 **Follow-up Q&A** | Ask Gemini questions about the detected bugs |
| 📥 **HTML Export** | Download a self-contained, shareable bug report |

---

## Quick Start

### Prerequisites
- Python 3.12+
- A [Google AI Studio](https://aistudio.google.com/) API key (Gemini 2.5 Flash access)

### Local Development

```bash
# Clone and install
git clone https://github.com/your-org/gemini-testpilot
cd gemini-testpilot
pip install -r requirements.txt
playwright install chromium

# Set your API key
export GEMINI_API_KEY=your-api-key-here

# Start the server
python src/server.py
```

Open http://localhost:8080

### Docker

```bash
docker build -t testpilot .
docker run -p 8080:8080 -e GEMINI_API_KEY=your-key testpilot
```

---

## Deploy to Cloud Run

### 1. Build and push the Docker image

```bash
# Configure Docker for Artifact Registry
gcloud auth configure-docker us-central1-docker.pkg.dev

# Build
docker build -t us-central1-docker.pkg.dev/YOUR_PROJECT/gemini-testpilot/testpilot:latest .

# Push
docker push us-central1-docker.pkg.dev/YOUR_PROJECT/gemini-testpilot/testpilot:latest
```

### 2. Deploy with Terraform

```bash
cd terraform
terraform init
terraform apply \
  -var="project_id=YOUR_GCP_PROJECT" \
  -var="gemini_api_key=YOUR_GEMINI_KEY"
```

Terraform provisions:
- **Artifact Registry** repository for Docker images
- **Secret Manager** secret for the Gemini API key
- **Cloud Run** service with `min-instances=1` (no cold starts during demos)
- **IAM** policy for public access

The service URL is printed as a Terraform output.

---

## API Reference

### `POST /test`
Start a new visual QA test run.

```json
{
  "url": "https://example.com",
  "goal": "Find all broken UI elements and layout issues",
  "max_steps": 10
}
```

Returns:
```json
{
  "test_id": "uuid-here",
  "status": "running",
  "url": "https://example.com",
  "goal": "...",
  "current_step": 0,
  "total_bugs": 0,
  "summary": ""
}
```

### `GET /test/{id}`
Get full test status, step log, and bug report.

### `GET /test/{id}/stream`
Server-Sent Events stream. Each event:
```json
{
  "type": "step",
  "step_index": 2,
  "url": "https://example.com/about",
  "action": "click",
  "action_desc": "Clicking 'About Us' link",
  "bugs_found": 1,
  "screenshot": "<base64-png>",
  "annotated": "<base64-png-with-overlays>",
  "bugs": [...]
}
```

### `POST /test/{id}/followup`
Ask Gemini a follow-up question about the bug report.

```json
{
  "question": "Which bugs should I fix first?",
  "bug_id": "bug_02_01"
}
```

### `GET /test/{id}/report.html`
Download the self-contained HTML bug report.

### `DELETE /test/{id}`
Cancel a running test.

---

## Project Structure

```
gemini-testpilot/
├── src/
│   ├── server.py          # FastAPI endpoints + SSE streaming
│   ├── test_agent.py      # Main observe→analyze→act agent loop
│   ├── gemini_vision.py   # Gemini 2.5 Flash vision client (bug analysis + navigation)
│   ├── bug_detector.py    # Screenshot annotation + HTML report generation
│   ├── browser.py         # Playwright browser controller (shared with Operator)
│   └── models.py          # Pydantic models (BugReport, Bug, TestRun, etc.)
├── frontend/
│   ├── index.html         # QA tool UI
│   ├── styles.css         # Dark mode QA aesthetic
│   └── app.js             # SSE client + bug report renderer
├── terraform/
│   └── main.tf            # Cloud Run + Secret Manager + Artifact Registry
├── Dockerfile
├── requirements.txt
└── README.md
```

---

## Bug Categories

| Category | What TestPilot Looks For |
|---|---|
| `layout` | Overlapping elements, broken flex/grid, misaligned columns |
| `images` | Broken image icons, wrong aspect ratio, missing images |
| `styling` | Inconsistent fonts/colors, incorrect spacing, z-index issues |
| `navigation` | Dead buttons, broken links (404 text visible), missing CTAs |
| `content` | Text overflow, truncation, raw template variables |
| `responsive` | Elements too large/small for viewport, unexpected scroll bars |
| `accessibility` | Low contrast text, tiny touch targets, no focus states |
| `performance` | Stuck spinners, very slow loads |

## Severity Levels

| Severity | Color | Meaning |
|---|---|---|
| 🔴 `critical` | Red | Blocks functionality entirely |
| 🟠 `high` | Orange | Major defect affecting usability |
| 🟡 `medium` | Amber | Noticeable but doesn't block core flow |
| 🔵 `low` | Blue | Minor cosmetic issue |
| ⚪ `info` | Gray | Observation / suggestion |

---

## Technology Stack

| Component | Technology |
|---|---|
| Vision AI | Gemini 2.5 Flash (`gemini-2.5-flash-preview-04-17`) |
| SDK | `google-genai` (not deprecated `google-generativeai`) |
| Browser automation | Playwright + Chromium |
| Screenshot annotation | Pillow (PIL) |
| Backend API | FastAPI + uvicorn |
| Frontend | Vanilla JS + CSS (no framework) |
| Container | Docker on Python 3.12-slim |
| Hosting | Google Cloud Run |
| IaC | Terraform |

---

## Part of the Gemini UI Navigator Suite

| Project | Description |
|---|---|
| 🤖 [Operator](../gemini-operator) | Universal web task agent |
| ♿ [A11yLens](../gemini-a11ylens) | Visual accessibility auditor |
| 🧪 **TestPilot** | Visual QA testing agent ← you are here |
