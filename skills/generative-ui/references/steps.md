# Discrete steps

Represent the defining operation. A queue needs a head and tail, recursion needs a stack, a search needs a shrinking range. Give objects persistent identities and show where they move. Precompute independent frames. Distinguish current, completed and untouched states with shape and text as well as color. Keep the picture stable across frames. For a row of numbers choose 6–8 items unless the user provides data. Size SVG coordinates from stage.clientWidth, using a 600px fallback before layout. Use 14–18px numerals and labels of at least 11px after scaling at 340px. A fixed 700-unit viewBox can halve type size on narrow screens.

Studio 2 provides Hermes.player(container, frames, draw). The container is an empty element. Each frame has a caption and your own data. draw(stage, frame, index) updates only the stage, which persists. The player provides the caption, scrubber, Back, Play, Next, speed and Reset, starts paused and automatically stops at the end. Use it instead of building a toolbar. Example wiring
```html
<main id="demo"></main><script>
const frames = [{count:1,caption:"One item arrives."},{count:2,caption:"A second item joins."}];
Hermes.player(document.querySelector('#demo'),frames,(stage,frame)=>{
  stage.textContent='● '.repeat(frame.count);
});
</script>
```
Replace the dots with your own SVG or diagram. Keep the stage a consistent height, typically 210–290px. Use short captions explaining why the visible change happens. Verify the last state and Back after Reset.
