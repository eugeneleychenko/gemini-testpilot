"""
Pydantic models for TestPilot — Visual QA Testing Agent.

Covers:
  - Bug report models (BugReport, Bug, BugSeverity, BugCategory)
  - Navigation step models (TestStep)
  - API request/response models
  - Shared bounding-box models (reused from Operator)
"""

from enum import Enum
from typing import Any, Optional
from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# Shared geometry models (identical to Operator)
# ---------------------------------------------------------------------------

class BoundingBox(BaseModel):
    """Normalized bounding box [0-1] as returned by Gemini vision."""
    x: float = Field(..., ge=0.0, le=1.0, description="Left edge (0–1)")
    y: float = Field(..., ge=0.0, le=1.0, description="Top edge (0–1)")
    width: float = Field(..., ge=0.0, le=1.0, description="Width (0–1)")
    height: float = Field(..., ge=0.0, le=1.0, description="Height (0–1)")

    @property
    def center_x(self) -> float:
        return self.x + self.width / 2

    @property
    def center_y(self) -> float:
        return self.y + self.height / 2

    def to_pixel(self, viewport_width: int, viewport_height: int) -> "PixelBox":
        return PixelBox(
            x=int(self.x * viewport_width),
            y=int(self.y * viewport_height),
            width=int(self.width * viewport_width),
            height=int(self.height * viewport_height),
        )


class PixelBox(BaseModel):
    """Absolute pixel bounding box."""
    x: int
    y: int
    width: int
    height: int

    @property
    def center_x(self) -> int:
        return self.x + self.width // 2

    @property
    def center_y(self) -> int:
        return self.y + self.height // 2


# ---------------------------------------------------------------------------
# Bug taxonomy
# ---------------------------------------------------------------------------

class BugSeverity(str, Enum):
    CRITICAL = "critical"   # Blocks functionality (blank page, crash, broken nav)
    HIGH     = "high"       # Major visual defect affecting usability
    MEDIUM   = "medium"     # Noticeable but doesn't block core flow
    LOW      = "low"        # Minor cosmetic / polish issue
    INFO     = "info"       # Observation / suggestion, not strictly a bug


class BugCategory(str, Enum):
    LAYOUT       = "layout"        # Broken layout, overlapping elements
    IMAGES       = "images"        # Missing / broken images, icons
    STYLING      = "styling"       # Inconsistent fonts, colors, spacing
    NAVIGATION   = "navigation"    # Dead links, broken buttons, wrong routes
    CONTENT      = "content"       # Truncated text, wrong copy, overflow
    PERFORMANCE  = "performance"   # Very slow load, spinner stuck
    RESPONSIVE   = "responsive"    # Elements too small / too large for viewport
    ACCESSIBILITY = "accessibility" # Contrast, focus, hit target size
    OTHER        = "other"


# ---------------------------------------------------------------------------
# Core bug model
# ---------------------------------------------------------------------------

class Bug(BaseModel):
    """A single visual bug detected by TestPilot."""
    bug_id: str = Field(..., description="Unique ID like 'bug_001'")
    title: str = Field(..., description="Short one-line title")
    description: str = Field(..., description="Detailed description of the bug")
    severity: BugSeverity
    category: BugCategory
    # Where on the page the bug is located (normalized 0–1)
    screenshot_region: Optional[BoundingBox] = None
    # Which step in the navigation this bug was found
    step_index: int = Field(0, description="Zero-based index into TestRun.steps")
    step_url: str = Field("", description="URL where bug was found")
    # How to reproduce it
    repro_steps: list[str] = Field(default_factory=list)
    # Confidence of the detection
    confidence: float = Field(1.0, ge=0.0, le=1.0)


# ---------------------------------------------------------------------------
# Navigation step model
# ---------------------------------------------------------------------------

class NavigationAction(str, Enum):
    NAVIGATE  = "navigate"
    CLICK     = "click"
    SCROLL    = "scroll"
    TYPE      = "type"
    WAIT      = "wait"
    COMPLETE  = "complete"


class TestStep(BaseModel):
    """One step in TestPilot's navigation through the target site."""
    step_index: int
    url: str = ""
    page_title: str = ""
    action_taken: NavigationAction = NavigationAction.WAIT
    action_description: str = ""
    screenshot_b64: Optional[str] = None   # base64 PNG
    # Annotated screenshot with bug highlights overlaid
    annotated_screenshot_b64: Optional[str] = None
    # Bugs found specifically in this step
    bugs_found: list[Bug] = Field(default_factory=list)
    timestamp: str = ""


# ---------------------------------------------------------------------------
# Test run (session) model
# ---------------------------------------------------------------------------

class TestStatus(str, Enum):
    PENDING  = "pending"
    RUNNING  = "running"
    COMPLETE = "complete"
    FAILED   = "failed"


class TestRun(BaseModel):
    """A full TestPilot session."""
    test_id: str
    url: str = Field(..., description="Starting URL")
    goal: str = Field(..., description="Test goal / scenario")
    status: TestStatus = TestStatus.PENDING
    max_steps: int = Field(15, ge=1, le=50)
    current_step: int = 0
    steps: list[TestStep] = Field(default_factory=list)
    # Aggregated bug report
    bugs: list[Bug] = Field(default_factory=list)
    summary: str = ""
    error: Optional[str] = None


# ---------------------------------------------------------------------------
# Bug report (final output)
# ---------------------------------------------------------------------------

class BugReport(BaseModel):
    """Complete visual QA bug report output by TestPilot."""
    test_id: str
    url: str
    goal: str
    total_steps: int
    total_bugs: int
    critical_count: int
    high_count: int
    medium_count: int
    low_count: int
    info_count: int
    bugs: list[Bug]
    summary: str
    steps: list[TestStep]
    generated_at: str


# ---------------------------------------------------------------------------
# API request/response models
# ---------------------------------------------------------------------------

class CreateTestRequest(BaseModel):
    url: str = Field(..., description="URL to test (must be a valid http/https URL)")
    goal: str = Field(
        ...,
        description="What to test, e.g. 'test the checkout flow' or 'find broken UI elements'",
    )
    max_steps: int = Field(12, ge=1, le=30, description="Maximum navigation steps")


class FollowupRequest(BaseModel):
    question: str = Field(..., description="Follow-up question about the bug report")
    bug_id: Optional[str] = None   # If focused on a specific bug


class FollowupResponse(BaseModel):
    answer: str
    referenced_bugs: list[str] = Field(default_factory=list)


class TestRunResponse(BaseModel):
    test_id: str
    status: TestStatus
    url: str
    goal: str
    current_step: int
    total_bugs: int
    summary: str
    error: Optional[str] = None
    # Lightweight step list (no full screenshots in listing)
    steps: list[dict[str, Any]] = Field(default_factory=list)
    bugs: list[Bug] = Field(default_factory=list)
