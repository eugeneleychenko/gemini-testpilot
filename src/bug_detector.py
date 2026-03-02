"""
Bug detector and screenshot annotator for TestPilot.

Responsibilities:
1. Annotate screenshots with colored bounding boxes and labels for each bug
2. Categorize and sort bugs by severity
3. Generate an HTML export of the full bug report
"""

import base64
import io
import logging
from typing import Optional

from PIL import Image, ImageDraw, ImageFont

from models import Bug, BugReport, BugSeverity, TestStep

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Color palette per severity (RGBA)
# ---------------------------------------------------------------------------
SEVERITY_COLORS: dict[BugSeverity, tuple[int, int, int, int]] = {
    BugSeverity.CRITICAL: (220, 38,  38,  200),   # Red
    BugSeverity.HIGH:     (234, 88,  12,  200),   # Orange
    BugSeverity.MEDIUM:   (202, 138, 4,   200),   # Amber
    BugSeverity.LOW:      (37,  99,  235, 200),   # Blue
    BugSeverity.INFO:     (107, 114, 128, 180),   # Gray
}

SEVERITY_ORDER = [
    BugSeverity.CRITICAL,
    BugSeverity.HIGH,
    BugSeverity.MEDIUM,
    BugSeverity.LOW,
    BugSeverity.INFO,
]

VIEWPORT_WIDTH  = 1280
VIEWPORT_HEIGHT = 900


# ---------------------------------------------------------------------------
# Annotation
# ---------------------------------------------------------------------------

def annotate_screenshot(
    screenshot_bytes: bytes,
    bugs: list[Bug],
) -> bytes:
    """
    Draw colored bounding boxes + labels on a screenshot for each bug.

    Args:
        screenshot_bytes: Raw PNG bytes from Playwright.
        bugs: List of Bug objects (only bugs with screenshot_region are drawn).

    Returns:
        PNG bytes of the annotated screenshot.
    """
    if not bugs:
        return screenshot_bytes

    try:
        img = Image.open(io.BytesIO(screenshot_bytes)).convert("RGBA")
        img_width, img_height = img.size

        # Overlay layer for semi-transparent fills
        overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
        draw_overlay = ImageDraw.Draw(overlay)
        draw_main = ImageDraw.Draw(img)

        # Try to load a font; fall back to default if unavailable
        try:
            font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 13)
            small_font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 11)
        except Exception:
            font = ImageFont.load_default()
            small_font = font

        for i, bug in enumerate(bugs):
            if bug.screenshot_region is None:
                continue

            color_rgba = SEVERITY_COLORS.get(bug.severity, (128, 128, 128, 180))
            color_rgb  = color_rgba[:3]
            alpha      = color_rgba[3]

            bb = bug.screenshot_region
            # Convert normalized coords to pixel coords
            x1 = int(bb.x * img_width)
            y1 = int(bb.y * img_height)
            x2 = int((bb.x + bb.width) * img_width)
            y2 = int((bb.y + bb.height) * img_height)

            # Clamp to image bounds
            x1, y1 = max(0, x1), max(0, y1)
            x2, y2 = min(img_width - 1, x2), min(img_height - 1, y2)

            if x2 <= x1 or y2 <= y1:
                continue

            # Semi-transparent fill
            draw_overlay.rectangle(
                [x1, y1, x2, y2],
                fill=(*color_rgb, 60),
            )

            # Solid border (3px)
            for offset in range(3):
                draw_main.rectangle(
                    [x1 + offset, y1 + offset, x2 - offset, y2 - offset],
                    outline=(*color_rgb, 255),
                )

            # Label badge (top-left of bounding box)
            label = f"#{i+1} {bug.severity.value.upper()}: {bug.title[:35]}"
            label_bbox = draw_main.textbbox((0, 0), label, font=font)
            label_w = label_bbox[2] - label_bbox[0] + 8
            label_h = label_bbox[3] - label_bbox[1] + 4

            # Position badge above the box if possible
            badge_y = max(0, y1 - label_h - 2)
            badge_x = max(0, min(x1, img_width - label_w))

            draw_main.rectangle(
                [badge_x, badge_y, badge_x + label_w, badge_y + label_h],
                fill=(*color_rgb, 230),
            )
            draw_main.text(
                (badge_x + 4, badge_y + 2),
                label,
                fill="white",
                font=font,
            )

        # Composite overlay
        img = Image.alpha_composite(img, overlay)
        img_rgb = img.convert("RGB")

        out = io.BytesIO()
        img_rgb.save(out, format="PNG", optimize=True)
        return out.getvalue()

    except Exception as e:
        logger.error("Failed to annotate screenshot: %s", e)
        return screenshot_bytes


# ---------------------------------------------------------------------------
# Severity sorting + stats
# ---------------------------------------------------------------------------

def sort_bugs_by_severity(bugs: list[Bug]) -> list[Bug]:
    """Return bugs sorted critical → info, then by confidence desc."""
    order = {sev: i for i, sev in enumerate(SEVERITY_ORDER)}
    return sorted(bugs, key=lambda b: (order.get(b.severity, 99), -b.confidence))


def count_by_severity(bugs: list[Bug]) -> dict[str, int]:
    counts = {sev.value: 0 for sev in BugSeverity}
    for bug in bugs:
        counts[bug.severity.value] += 1
    return counts


# ---------------------------------------------------------------------------
# HTML report exporter
# ---------------------------------------------------------------------------

def generate_html_report(report: BugReport) -> str:
    """Generate a self-contained HTML bug report."""

    severity_badge_css = {
        "critical": "background:#dc2626;color:#fff",
        "high":     "background:#ea580c;color:#fff",
        "medium":   "background:#ca8a04;color:#fff",
        "low":      "background:#2563eb;color:#fff",
        "info":     "background:#6b7280;color:#fff",
    }

    category_icon = {
        "layout":       "📐",
        "images":       "🖼️",
        "styling":      "🎨",
        "navigation":   "🧭",
        "content":      "📝",
        "performance":  "⚡",
        "responsive":   "📱",
        "accessibility":"♿",
        "other":        "🔍",
    }

    # Build bug cards
    bug_cards_html = ""
    for bug in report.bugs:
        badge_style = severity_badge_css.get(bug.severity.value, "background:#6b7280;color:#fff")
        icon = category_icon.get(bug.category.value, "🔍")

        # Find the annotated screenshot for this step
        annotated_img_html = ""
        for step in report.steps:
            if step.get("step_index") == bug.step_index and step.get("annotated_screenshot_b64"):
                annotated_img_html = (
                    f'<img src="data:image/png;base64,{step["annotated_screenshot_b64"]}" '
                    f'style="max-width:100%;border-radius:6px;margin-top:10px;" />'
                )
                break

        repro_items = "".join(f"<li>{r}</li>" for r in bug.repro_steps)

        bug_cards_html += f"""
        <div class="bug-card" data-severity="{bug.severity.value}">
          <div class="bug-header">
            <span class="icon">{icon}</span>
            <span class="bug-id">{bug.bug_id}</span>
            <span class="severity-badge" style="{badge_style}">{bug.severity.value.upper()}</span>
            <span class="bug-title">{bug.title}</span>
          </div>
          <div class="bug-body">
            <p class="description">{bug.description}</p>
            <div class="meta">
              <span>📂 {bug.category.value}</span>
              <span>🔗 <a href="{bug.step_url}" target="_blank">{bug.step_url[:60]}{"…" if len(bug.step_url)>60 else ""}</a></span>
              <span>📊 Confidence: {int(bug.confidence*100)}%</span>
            </div>
            <details>
              <summary>🔁 Reproduction Steps</summary>
              <ol>{repro_items}</ol>
            </details>
            {annotated_img_html}
          </div>
        </div>
        """

    # Stats bar
    stats_html = f"""
    <div class="stats-bar">
      <div class="stat critical"><span>{report.critical_count}</span> Critical</div>
      <div class="stat high"><span>{report.high_count}</span> High</div>
      <div class="stat medium"><span>{report.medium_count}</span> Medium</div>
      <div class="stat low"><span>{report.low_count}</span> Low</div>
      <div class="stat info"><span>{report.info_count}</span> Info</div>
    </div>
    """

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>TestPilot Bug Report — {report.url}</title>
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; background: #0f172a; color: #e2e8f0; }}
  .container {{ max-width: 960px; margin: 0 auto; padding: 24px; }}
  header {{ border-bottom: 1px solid #1e293b; padding-bottom: 20px; margin-bottom: 24px; }}
  h1 {{ font-size: 1.6rem; font-weight: 700; color: #f1f5f9; }}
  .subtitle {{ color: #94a3b8; font-size: 0.9rem; margin-top: 4px; }}
  .meta-row {{ display: flex; gap: 20px; margin-top: 12px; flex-wrap: wrap; }}
  .meta-item {{ color: #64748b; font-size: 0.85rem; }}
  .summary {{ background: #1e293b; border-radius: 10px; padding: 16px; margin-bottom: 24px; color: #cbd5e1; line-height: 1.6; }}
  .stats-bar {{ display: flex; gap: 12px; margin-bottom: 24px; flex-wrap: wrap; }}
  .stat {{ flex: 1; min-width: 80px; background: #1e293b; border-radius: 8px; padding: 12px; text-align: center; }}
  .stat span {{ display: block; font-size: 1.8rem; font-weight: 700; }}
  .stat.critical span {{ color: #ef4444; }}
  .stat.high span {{ color: #f97316; }}
  .stat.medium span {{ color: #eab308; }}
  .stat.low span {{ color: #3b82f6; }}
  .stat.info span {{ color: #9ca3af; }}
  .filter-bar {{ display: flex; gap: 8px; margin-bottom: 16px; flex-wrap: wrap; }}
  .filter-btn {{ padding: 6px 14px; border-radius: 20px; border: 1px solid #334155; background: transparent; color: #94a3b8; cursor: pointer; font-size: 0.85rem; transition: all 0.15s; }}
  .filter-btn:hover, .filter-btn.active {{ background: #334155; color: #f1f5f9; }}
  .bug-card {{ background: #1e293b; border-radius: 10px; padding: 16px; margin-bottom: 12px; border-left: 4px solid; }}
  .bug-card[data-severity="critical"] {{ border-color: #ef4444; }}
  .bug-card[data-severity="high"] {{ border-color: #f97316; }}
  .bug-card[data-severity="medium"] {{ border-color: #eab308; }}
  .bug-card[data-severity="low"] {{ border-color: #3b82f6; }}
  .bug-card[data-severity="info"] {{ border-color: #6b7280; }}
  .bug-header {{ display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }}
  .icon {{ font-size: 1.1rem; }}
  .bug-id {{ font-family: monospace; color: #64748b; font-size: 0.8rem; }}
  .severity-badge {{ padding: 2px 8px; border-radius: 4px; font-size: 0.75rem; font-weight: 700; }}
  .bug-title {{ font-weight: 600; color: #f1f5f9; }}
  .bug-body {{ margin-top: 12px; }}
  .description {{ color: #94a3b8; line-height: 1.6; margin-bottom: 10px; }}
  .meta {{ display: flex; gap: 16px; flex-wrap: wrap; margin-bottom: 10px; font-size: 0.82rem; color: #64748b; }}
  .meta a {{ color: #60a5fa; text-decoration: none; }}
  details summary {{ cursor: pointer; color: #60a5fa; font-size: 0.85rem; padding: 6px 0; }}
  details ol {{ padding-left: 20px; color: #94a3b8; font-size: 0.85rem; line-height: 1.8; margin-top: 6px; }}
  footer {{ border-top: 1px solid #1e293b; padding-top: 20px; margin-top: 40px; text-align: center; color: #475569; font-size: 0.8rem; }}
</style>
</head>
<body>
<div class="container">
  <header>
    <h1>🧪 TestPilot Bug Report</h1>
    <div class="subtitle">Visual QA Audit powered by Gemini 2.5 Flash</div>
    <div class="meta-row">
      <div class="meta-item">🔗 <strong>{report.url}</strong></div>
      <div class="meta-item">🎯 Goal: {report.goal}</div>
      <div class="meta-item">📅 {report.generated_at}</div>
      <div class="meta-item">👣 {report.total_steps} steps</div>
      <div class="meta-item">🐛 {report.total_bugs} bugs</div>
    </div>
  </header>

  <div class="summary">{report.summary}</div>

  {stats_html}

  <div class="filter-bar">
    <button class="filter-btn active" onclick="filterBugs('all')">All ({report.total_bugs})</button>
    <button class="filter-btn" onclick="filterBugs('critical')">Critical ({report.critical_count})</button>
    <button class="filter-btn" onclick="filterBugs('high')">High ({report.high_count})</button>
    <button class="filter-btn" onclick="filterBugs('medium')">Medium ({report.medium_count})</button>
    <button class="filter-btn" onclick="filterBugs('low')">Low ({report.low_count})</button>
    <button class="filter-btn" onclick="filterBugs('info')">Info ({report.info_count})</button>
  </div>

  <div id="bug-list">
    {bug_cards_html}
  </div>

  <footer>Generated by TestPilot · {report.generated_at} · Test ID: {report.test_id}</footer>
</div>
<script>
function filterBugs(severity) {{
  document.querySelectorAll('.filter-btn').forEach(b => b.classList.remove('active'));
  event.target.classList.add('active');
  document.querySelectorAll('.bug-card').forEach(card => {{
    if (severity === 'all' || card.dataset.severity === severity) {{
      card.style.display = '';
    }} else {{
      card.style.display = 'none';
    }}
  }});
}}
</script>
</body>
</html>"""
