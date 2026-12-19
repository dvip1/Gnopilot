---
name: generative-ui
description: Interactive illustrations, diagrams and simulations for explicit visual explanations in Hermes Launcher with hermes-ui support. Skip definitions, plain comparisons, simple bar charts and code-only answers.
---

Check the current turn for the launcher capability hint. Without it, reply normally. Give one short introduction, one complete HTML document in a four-tilde hermes-ui fence, then the key takeaway. No files, tools to execute code, imports, requests, external resources, storage or host calls. Give the document a brief descriptive title. The launcher already shows it. Don't repeat the heading, controls, legend or trace in prose. Keep simple tables native when requested.

## When the hint advertises Studio 2

Always open the document with <!doctype html><html data-studio>. The sandbox supplies the visual theme, controls and players below. Use them directly. For ordinary merge sort or bubble sort illustrations use this complete document, changing the title and algorithm as needed. Keep the exact sample 5,3,8,4,2 unless the user gives different values. For inputs outside the supported range use a custom diagram instead. Supported algorithms are merge and bubble. No other markup or JS is needed for these two. The player has editable input (2–10 integers from -99 through 99), playback, comparisons and stable ordering. Merge recursively splits at floor(length/2), then merges sorted runs into a separate output. Bubble scans left to right with early exit. Never describe a bottom-up pass for recursive merge sort.

~~~~hermes-ui
<!doctype html><html data-studio><head><title>Merge sort</title></head><body>
<hermes-sort algorithm="merge" values="5,3,8,4,2"></hermes-sort>
</body></html>
~~~~

For other topics, compose an original visual around what the reader should see change. Read the relevant reference with skill_view(name="generative-ui", file_path="references/plots.md") for graphs or simulations, "references/steps.md" for algorithms, and "references/diagrams.md" for relationships and flows. Keep the document self-contained apart from the built-in styling and helpers. Use inline scripts after markup.

- Center the actual phenomenon first. Show a meaningful example on the initial paused frame. Use the full width. Give the diagram most of the space, one caption below, then a compact control row. Put general explanation outside. Avoid dashboard cards, repeated headings, instructions, status lists and decorative borders.
- The frame measures natural height. Use normal flow with no body padding, fixed heights on body, vh units or internal scrollers. Aim for 280–420px total, responsive at 340–860px. SVG viewBox or high DPI Canvas. Keep labels readable, avoid collisions, match line colors with nearby values. Include units, test fractional and endpoint examples mentally.
- Inherit type and colors. Built-in variables --fg, --bg, --muted, --line, --surface, --accent, --left, --right, --good, --warm adapt to light and dark. Do not redefine. Use two purposeful hues. For Canvas read computed colors and repaint on resize. Buttons, text and range inputs, output, select, .controls (flex wrap), .caption, .primary and .plot are styled. Use keyboard-accessible controls, labeled inputs and non-color cues. Respect reduced motion.

## Older launchers without Studio 2

Supply the whole visualization yourself with inline CSS and JS, no custom elements or helpers. Fit a 400px viewport. For merge sort always distinguish both inputs from the output. For steppers store independent snapshots and render by index. Include play, back, next and reset. Use var(--fg, #202124), var(--bg, #fff) and var(--accent, #245ac8).
