# Plots and simulations

Choose one relationship the reader can vary. Start with a large legible scene. For a wave, show a fixed time window, faint horizontal grid, a smooth curve, directly labeled axes and a bracket spanning one period when it fits. Cycles = Hz × seconds. Avoid counting peaks as cycles. For a trajectory, draw a ghost of the initial path or label the apex. Highlight the specific change.

Use a responsive SVG with a viewBox or a canvas styled width:100% with a definite drawing height. Set canvas pixel dimensions to CSS size times devicePixelRatio, then setTransform. Redraw on resize and input. Use a ResizeObserver on the plot wrapper. Leave enough space inside the plot for the longest labels. In SVG, use text-anchor and adjust label sizes on narrow screens. Distinguish the main curve with a 2.5–3px stroke and use --line for subtle grid lines.

Example controls below the drawing
```html
<div class="controls"><label for="f">Frequency</label>
<input id="f" type="range" min=".5" max="4" value="1" step=".25">
<output for="f">1 Hz</output></div>
```
Keep the current value next to its slider. On change update the diagram and one short physical interpretation. Validate the plot against its caption at both extremes. If time advances continuously, start paused and stop the animation when paused.
