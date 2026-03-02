"""
Gemini vision client for TestPilot — screenshot → visual bug analysis.

Adapted from Operator's gemini_vision.py.
Instead of planning UI actions, this client:
  1. Analyzes screenshots for visual bugs (layout, images, styling, etc.)
  2. Decides next navigation action to explore the test goal
  3. Answers follow-up questions about the bug report

Uses the `google-genai` SDK (NOT deprecated google-generativeai).
Model: gemini-2.5-flash (vision capable, fast, cheap).
"""

import base64
import json
import logging
import re
from typing import Optional

from google import genai
from google.genai import types

from models import (
    Bug,
    BugCategory,
    BugReport,
    BugSeverity,
    BoundingBox,
    TestStep,
)

logger = logging.getLogger(__name__)

VISION_MODEL = "gemini-2.5-flash-preview-04-17"

# ---------------------------------------------------------------------------
# System prompts
# ---------------------------------------------------------------------------

BUG_ANALYSIS_SYSTEM_PROMPT = """You are a senior QA engineer performing visual testing on a website.

Your job: analyze a screenshot and identify ALL visual bugs, defects, and quality issues.

Look for:
1. **Layout bugs** — Elements overlapping, outside their containers, misaligned columns, broken flex/grid
2. **Image bugs** — Broken image icons (□ or placeholder), images not loading, wrong aspect ratio, missing alt
3. **Styling bugs** — Inconsistent fonts, colors outside design system, incorrect spacing, z-index problems
4. **Navigation bugs** — Buttons that look unclickable (grayed, covered, zero-size), broken links (404 text visible), missing CTAs
5. **Content bugs** — Text overflow/truncation, ellipsis where content should be visible, raw template variables ({{name}}), wrong copy
6. **Responsive bugs** — Elements too large/small for current viewport, horizontal scroll bars unexpectedly visible
7. **Accessibility bugs** — Very low contrast text, touch targets < 44px, no visible focus states

Respond with a JSON object exactly like this:
{
  "page_description": "Brief description of the current page state",
  "bugs": [
    {
      "title": "Short title",
      "description": "Detailed description — what the bug is and why it's a problem",
      "severity": "critical|high|medium|low|info",
      "category": "layout|images|styling|navigation|content|responsive|accessibility|performance|other",
      "bounding_box": {
        "x": 0.1,
        "y": 0.2,
        "width": 0.3,
        "height": 0.05
      },
      "repro_steps": ["Step 1", "Step 2"],
      "confidence": 0.9
    }
  ],
  "overall_quality": "poor|fair|good|excellent",
  "suggested_next_action": "natural language description of what to explore next for the test goal",
  "is_test_complete": false
}

IMPORTANT:
- bounding_box values MUST be normalized [0.0, 1.0] relative to screenshot dimensions
- Only report genuine defects — ignore minor pixel imperfections
- severity=critical only for total functionality blockers
- Return ONLY valid JSON, no markdown fences, no explanation outside the JSON
- If no bugs found, return an empty bugs array (still return JSON)
"""

NAVIGATION_SYSTEM_PROMPT = """You are a QA automation agent navigating a website to test it.

Given the current page state and test goal, decide the single best next action to explore the site and uncover potential bugs.

Respond with a JSON object:
{
  "action_type": "navigate|click|scroll|type|wait|complete",
  "url": "URL to navigate to (navigate only)",
  "x": 0.5,
  "y": 0.3,
  "text": "text to type (type only)",
  "direction": "up|down (scroll only)",
  "amount": 300,
  "reasoning": "why you chose this action for QA purposes",
  "action_description": "human-readable description like 'Clicking Add to Cart button'"
}

When action_type=complete, testing is done.
Use x/y (normalized 0–1) to specify where to click/interact.
Return ONLY valid JSON.
"""

FOLLOWUP_SYSTEM_PROMPT = """You are a QA expert who has just completed a visual audit of a website.
You will be asked follow-up questions about the bug report.
Answer concisely and helpfully. Reference specific bug IDs when relevant.
Format your answer in plain text (no markdown).
"""


class GeminiVisionClient:
    """Wraps Gemini vision API for TestPilot bug analysis and navigation."""

    def __init__(self, api_key: str):
        self.client = genai.Client(api_key=api_key)

    # ------------------------------------------------------------------
    # Bug analysis
    # ------------------------------------------------------------------

    async def analyze_for_bugs(
        self,
        screenshot_bytes: bytes,
        test_goal: str,
        current_url: str,
        step_index: int,
        repro_prefix: list[str],
    ) -> tuple[list[Bug], str, str, bool]:
        """
        Analyze a screenshot for visual bugs.

        Returns:
            (bugs, page_description, suggested_next_action, is_test_complete)
        """
        user_prompt = (
            f"Test goal: {test_goal}\n"
            f"Current URL: {current_url}\n"
            f"Navigation step: {step_index + 1}\n"
            f"Path taken so far: {' → '.join(repro_prefix) if repro_prefix else 'Initial page load'}\n\n"
            "Analyze this screenshot for visual bugs. Return JSON."
        )

        response_text = await self._call_vision(
            system=BUG_ANALYSIS_SYSTEM_PROMPT,
            user_text=user_prompt,
            image_bytes=screenshot_bytes,
        )

        return self._parse_bug_analysis(response_text, step_index, current_url, repro_prefix)

    # ------------------------------------------------------------------
    # Navigation decision
    # ------------------------------------------------------------------

    async def decide_next_action(
        self,
        screenshot_bytes: bytes,
        test_goal: str,
        current_url: str,
        step_history: list[str],
        bugs_found_so_far: int,
    ) -> dict:
        """
        Given the current page screenshot, decide what action to take next for QA testing.

        Returns raw dict with action_type, x, y, url, text, etc.
        """
        history_str = "\n".join(step_history[-5:]) if step_history else "None"

        user_prompt = (
            f"Test goal: {test_goal}\n"
            f"Current URL: {current_url}\n"
            f"Bugs found so far: {bugs_found_so_far}\n\n"
            f"Recent navigation history:\n{history_str}\n\n"
            "What should the QA agent do next? Return JSON."
        )

        response_text = await self._call_vision(
            system=NAVIGATION_SYSTEM_PROMPT,
            user_text=user_prompt,
            image_bytes=screenshot_bytes,
        )

        return self._parse_json(response_text)

    # ------------------------------------------------------------------
    # Follow-up Q&A
    # ------------------------------------------------------------------

    async def answer_followup(
        self,
        question: str,
        bug_report_summary: str,
        bug_id: Optional[str] = None,
    ) -> str:
        """Answer a follow-up question about the bug report."""
        context = (
            f"Bug report summary:\n{bug_report_summary}\n\n"
            f"{'Focused on bug: ' + bug_id if bug_id else ''}\n"
            f"User question: {question}"
        )
        response = self.client.models.generate_content(
            model=VISION_MODEL,
            contents=[
                types.Content(
                    role="user",
                    parts=[types.Part(text=context)],
                )
            ],
            config=types.GenerateContentConfig(
                system_instruction=FOLLOWUP_SYSTEM_PROMPT,
                temperature=0.3,
            ),
        )
        return response.text or "Unable to generate answer."

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    async def _call_vision(
        self,
        system: str,
        user_text: str,
        image_bytes: bytes,
    ) -> str:
        """Call Gemini with image + text prompt."""
        image_b64 = base64.b64encode(image_bytes).decode()

        response = self.client.models.generate_content(
            model=VISION_MODEL,
            contents=[
                types.Content(
                    role="user",
                    parts=[
                        types.Part(
                            inline_data=types.Blob(
                                mime_type="image/png",
                                data=image_b64,
                            )
                        ),
                        types.Part(text=user_text),
                    ],
                )
            ],
            config=types.GenerateContentConfig(
                system_instruction=system,
                temperature=0.1,
                response_mime_type="application/json",
            ),
        )

        return response.text or ""

    def _parse_bug_analysis(
        self,
        raw: str,
        step_index: int,
        current_url: str,
        repro_prefix: list[str],
    ) -> tuple[list[Bug], str, str, bool]:
        """Parse Gemini's bug analysis JSON into Bug objects."""
        try:
            data = self._parse_json(raw)
        except Exception as e:
            logger.error("Failed to parse bug analysis JSON: %s\nRaw: %s", e, raw[:500])
            return [], "Parse error", "retry", False

        bugs: list[Bug] = []
        raw_bugs = data.get("bugs", [])

        for i, raw_bug in enumerate(raw_bugs):
            try:
                # Parse bounding box
                bb_data = raw_bug.get("bounding_box", {})
                bb: Optional[BoundingBox] = None
                if bb_data and all(k in bb_data for k in ("x", "y", "width", "height")):
                    bb = BoundingBox(
                        x=max(0.0, min(1.0, float(bb_data["x"]))),
                        y=max(0.0, min(1.0, float(bb_data["y"]))),
                        width=max(0.01, min(1.0, float(bb_data["width"]))),
                        height=max(0.01, min(1.0, float(bb_data["height"]))),
                    )

                # Map severity/category strings to enums (with fallback)
                try:
                    severity = BugSeverity(raw_bug.get("severity", "low").lower())
                except ValueError:
                    severity = BugSeverity.LOW

                try:
                    category = BugCategory(raw_bug.get("category", "other").lower())
                except ValueError:
                    category = BugCategory.OTHER

                # Build repro steps from prefix + specific steps
                bug_steps = raw_bug.get("repro_steps", [])
                full_repro = list(repro_prefix) + bug_steps

                bug = Bug(
                    bug_id=f"bug_{step_index:02d}_{i+1:02d}",
                    title=raw_bug.get("title", f"Bug #{i+1}"),
                    description=raw_bug.get("description", ""),
                    severity=severity,
                    category=category,
                    screenshot_region=bb,
                    step_index=step_index,
                    step_url=current_url,
                    repro_steps=full_repro if full_repro else ["Navigate to the URL", "Observe the page"],
                    confidence=float(raw_bug.get("confidence", 0.8)),
                )
                bugs.append(bug)
            except Exception as e:
                logger.warning("Skipping malformed bug %d: %s", i, e)

        page_description = data.get("page_description", "")
        suggested_next = data.get("suggested_next_action", "Continue testing")
        is_complete = bool(data.get("is_test_complete", False))

        logger.info(
            "Step %d | URL=%s | Bugs found: %d | Quality: %s",
            step_index,
            current_url,
            len(bugs),
            data.get("overall_quality", "unknown"),
        )

        return bugs, page_description, suggested_next, is_complete

    @staticmethod
    def _parse_json(raw: str) -> dict:
        """Strip markdown fences and parse JSON."""
        cleaned = re.sub(r"```(?:json)?\s*", "", raw).strip()
        cleaned = cleaned.rstrip("`").strip()
        try:
            return json.loads(cleaned)
        except json.JSONDecodeError:
            match = re.search(r"\{.*\}", cleaned, re.DOTALL)
            if match:
                return json.loads(match.group())
            raise
