"""
TestPilot agent loop — drives browser navigation and collects bug reports.

Flow per step:
  1. Take screenshot
  2. Send to Gemini → get bugs + suggested next action
  3. Annotate screenshot with bug overlays
  4. Execute next navigation action
  5. Repeat until max_steps or is_test_complete

Adapted from Operator's agent.py pattern.
"""

import asyncio
import base64
import logging
from datetime import datetime, timezone
from typing import Callable, Optional

from browser import BrowserController
from bug_detector import annotate_screenshot, sort_bugs_by_severity, count_by_severity
from gemini_vision import GeminiVisionClient
from models import (
    Bug,
    BugReport,
    NavigationAction,
    TestRun,
    TestStatus,
    TestStep,
)

logger = logging.getLogger(__name__)

# Max steps we'll allow even if Gemini says keep going
HARD_MAX_STEPS = 30


class TestAgent:
    """
    Orchestrates browser navigation + Gemini vision bug analysis for a TestRun.

    Usage:
        agent = TestAgent(run, gemini, browser, on_step=callback)
        await agent.run()
        report = agent.generate_report()
    """

    def __init__(
        self,
        run: TestRun,
        gemini: GeminiVisionClient,
        browser: BrowserController,
        on_step: Optional[Callable] = None,
    ):
        self.run = run
        self.gemini = gemini
        self.browser = browser
        self.on_step = on_step   # callback(TestStep) for SSE streaming
        self._all_bugs: list[Bug] = []
        self._step_history: list[str] = []   # human-readable action history

    # ------------------------------------------------------------------
    # Main loop
    # ------------------------------------------------------------------

    async def run(self):
        """Execute the full test run."""
        self.run.status = TestStatus.RUNNING
        logger.info("TestAgent starting: %s | goal=%s", self.run.url, self.run.goal)

        try:
            # Navigate to the target URL
            actual_url = await self.browser.navigate(self.run.url)
            self._step_history.append(f"Navigate to {actual_url}")

            for step_index in range(min(self.run.max_steps, HARD_MAX_STEPS)):
                self.run.current_step = step_index
                step = await self._execute_step(step_index)
                self.run.steps.append(step.model_dump())

                # Fire callback for SSE streaming
                if self.on_step:
                    try:
                        self.on_step(step)
                    except Exception as e:
                        logger.warning("on_step callback error: %s", e)

                # Check completion
                if step.action_taken == NavigationAction.COMPLETE:
                    logger.info("Test marked complete at step %d", step_index)
                    break

                # Small pause between steps (be polite to the target site)
                await asyncio.sleep(0.5)

            self.run.status = TestStatus.COMPLETE
            self.run.bugs = sort_bugs_by_severity(self._all_bugs)
            self.run.summary = self._generate_summary()
            logger.info(
                "TestAgent complete | steps=%d | bugs=%d",
                self.run.current_step + 1,
                len(self._all_bugs),
            )

        except asyncio.CancelledError:
            logger.warning("TestAgent cancelled")
            self.run.status = TestStatus.FAILED
            self.run.error = "Test was cancelled"
        except Exception as e:
            logger.exception("TestAgent error: %s", e)
            self.run.status = TestStatus.FAILED
            self.run.error = str(e)

    # ------------------------------------------------------------------
    # Single step
    # ------------------------------------------------------------------

    async def _execute_step(self, step_index: int) -> TestStep:
        """Run one observe→analyze→act cycle."""
        timestamp = datetime.now(timezone.utc).isoformat()
        current_url = await self.browser.current_url()
        page_title = await self.browser.page_title()

        # 1. Screenshot
        try:
            screenshot_bytes = await self.browser.screenshot()
            screenshot_b64 = base64.b64encode(screenshot_bytes).decode()
        except Exception as e:
            logger.error("Screenshot failed at step %d: %s", step_index, e)
            return TestStep(
                step_index=step_index,
                url=current_url,
                page_title=page_title,
                action_taken=NavigationAction.WAIT,
                action_description=f"Screenshot error: {e}",
                timestamp=timestamp,
            )

        # 2. Bug analysis via Gemini
        repro_prefix = list(self._step_history)
        try:
            bugs, page_description, suggested_next, is_complete = \
                await self.gemini.analyze_for_bugs(
                    screenshot_bytes=screenshot_bytes,
                    test_goal=self.run.goal,
                    current_url=current_url,
                    step_index=step_index,
                    repro_prefix=repro_prefix,
                )
        except Exception as e:
            logger.error("Gemini bug analysis failed at step %d: %s", step_index, e)
            bugs, page_description, suggested_next, is_complete = [], "", "retry", False

        self._all_bugs.extend(bugs)

        # 3. Annotate screenshot with bug overlays
        annotated_bytes = annotate_screenshot(screenshot_bytes, bugs)
        annotated_b64 = base64.b64encode(annotated_bytes).decode()

        # 4. Decide next action
        action_taken = NavigationAction.COMPLETE if is_complete else NavigationAction.WAIT
        action_description = "Test complete" if is_complete else ""
        next_url = current_url

        if not is_complete:
            try:
                nav = await self.gemini.decide_next_action(
                    screenshot_bytes=screenshot_bytes,
                    test_goal=self.run.goal,
                    current_url=current_url,
                    step_history=self._step_history,
                    bugs_found_so_far=len(self._all_bugs),
                )
                action_taken, action_description, next_url = await self._execute_nav_action(nav)
            except Exception as e:
                logger.error("Nav decision failed at step %d: %s", step_index, e)

        self._step_history.append(f"Step {step_index+1}: {action_description}")

        return TestStep(
            step_index=step_index,
            url=current_url,
            page_title=page_title,
            action_taken=action_taken,
            action_description=action_description,
            screenshot_b64=screenshot_b64,
            annotated_screenshot_b64=annotated_b64,
            bugs_found=bugs,
            timestamp=timestamp,
        )

    # ------------------------------------------------------------------
    # Navigation execution
    # ------------------------------------------------------------------

    async def _execute_nav_action(
        self, nav: dict
    ) -> tuple[NavigationAction, str, str]:
        """Execute the navigation action decided by Gemini."""
        action_type_str = nav.get("action_type", "wait").lower()
        reasoning = nav.get("reasoning", "")
        action_description = nav.get("action_description", action_type_str)

        current_url = await self.browser.current_url()

        try:
            if action_type_str == "navigate":
                url = nav.get("url", "")
                if url:
                    await self.browser.navigate(url)
                    return NavigationAction.NAVIGATE, action_description, url

            elif action_type_str == "click":
                x = float(nav.get("x", 0.5))
                y = float(nav.get("y", 0.5))
                await self.browser.click_normalized(x, y)
                await asyncio.sleep(0.8)
                return NavigationAction.CLICK, action_description, await self.browser.current_url()

            elif action_type_str == "scroll":
                direction = nav.get("direction", "down")
                amount = int(nav.get("amount", 400))
                await self.browser.scroll(direction, amount)
                return NavigationAction.SCROLL, action_description, current_url

            elif action_type_str == "type":
                text = nav.get("text", "")
                if text:
                    await self.browser.type_text(text)
                return NavigationAction.TYPE, action_description, current_url

            elif action_type_str == "wait":
                await self.browser.wait(1500)
                return NavigationAction.WAIT, "Waiting for page to settle", current_url

            elif action_type_str == "complete":
                return NavigationAction.COMPLETE, "Testing complete", current_url

        except Exception as e:
            logger.warning("Action %s failed: %s", action_type_str, e)

        return NavigationAction.WAIT, f"Action failed: {reasoning[:80]}", current_url

    # ------------------------------------------------------------------
    # Report generation
    # ------------------------------------------------------------------

    def generate_report(self) -> BugReport:
        """Produce the final BugReport from the completed test run."""
        sorted_bugs = sort_bugs_by_severity(self._all_bugs)
        counts = count_by_severity(sorted_bugs)

        return BugReport(
            test_id=self.run.test_id,
            url=self.run.url,
            goal=self.run.goal,
            total_steps=self.run.current_step + 1,
            total_bugs=len(sorted_bugs),
            critical_count=counts.get("critical", 0),
            high_count=counts.get("high", 0),
            medium_count=counts.get("medium", 0),
            low_count=counts.get("low", 0),
            info_count=counts.get("info", 0),
            bugs=sorted_bugs,
            summary=self.run.summary or self._generate_summary(),
            steps=self.run.steps,
            generated_at=datetime.now(timezone.utc).isoformat(),
        )

    def _generate_summary(self) -> str:
        counts = count_by_severity(self._all_bugs)
        total = len(self._all_bugs)
        critical = counts.get("critical", 0)
        high = counts.get("high", 0)
        steps = self.run.current_step + 1

        if total == 0:
            return (
                f"TestPilot completed {steps} navigation steps on {self.run.url} "
                f"with goal: '{self.run.goal}'. No visual bugs were detected. "
                f"The page appears to be in good visual health."
            )

        severity_str = []
        if critical > 0:
            severity_str.append(f"{critical} critical")
        if high > 0:
            severity_str.append(f"{high} high")
        medium = counts.get("medium", 0)
        if medium > 0:
            severity_str.append(f"{medium} medium")

        top_cats: dict[str, int] = {}
        for bug in self._all_bugs:
            top_cats[bug.category.value] = top_cats.get(bug.category.value, 0) + 1
        top_cat = max(top_cats, key=top_cats.get) if top_cats else "layout"

        return (
            f"TestPilot completed {steps} navigation steps on {self.run.url} "
            f"with goal: '{self.run.goal}'. Found {total} visual bug(s) "
            + (f"({', '.join(severity_str)} severity issues). " if severity_str else ". ")
            + f"The most common issue category is '{top_cat}'. "
            + ("⚠️ Critical issues require immediate attention." if critical > 0 else "")
        )
