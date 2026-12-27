# A background that is alive

## Essentials
- It is the subject of the page, not a decoration: one fixed canvas behind everything, the size of the window, never inside a box, a card or a figure with a caption.
- It answers the visitor. Within 100 ms of moving the pointer something near it has changed, and it goes back slowly. Scrolling carries it from one state to the next and stops where the scroll stops.
- A stranger recognizes the subject without reading a word. An abstract pattern is only a pattern, whatever it was computed from. Before drawing, list the images that people outside the trade already link to this subject, the ones of its textbooks, its tools and its news, and draw those, each one recognizable by its shape alone. Use a different one in each section. It is tested: people see each section without its text and say what it is about.
- All sections are one drawing that transforms, never one thing laid over another. The same points and lines become the next idea, and the previous one is gone.
- What it draws is true. If it shows a function, the code evaluates that function: lines, points and forces come from the same formula, and the pointer enters the formula as one more term.
- The author's first version is always too timid. It must be seen at arm's length on a laptop: big shapes that cross the whole screen, a clear main line, points of several sizes.
- Words win where there are words: lower the drawing under the text column with a mask that moves with the layout, not with a dark box. Elsewhere it is bright.

## How to build it
- Pure maths in its own module, without DOM: `value(x, y, state)` and `gradient(x, y, state)`. Test the gradient against finite differences.
- One state object with targets: section position, pointer, energy. Each frame moves the current values toward the targets with a critically damped spring that uses the real time between frames, `1 - Math.exp(-dt / tau)`: pointer tau 80-140 ms, section tau 220-350 ms.
- To change from one function to another interpolate the fields, `mix(fA, fB, smoothstep(s))`, with `s` from the scroll. Never cross-fade two pictures and never swap at a threshold. Points keep their identity: they travel from their place in A to their place in B.
- Draw the field in one fragment shader on one triangle: contour lines with `fwidth` so that they keep their width, the main level thicker. Points in the same context with `gl.POINTS`. No 3D library, unless `Technique` names `three`.
- 200 to 500 points moved on the processor in typed arrays is nothing. Allocate nothing per frame, read no layout per frame.
- Quality adapts all the time, not once. Compute the field in a buffer of between a quarter and the whole of the screen and scale it up; every half second lower the fraction if frames pass 18 ms and raise it if there is room. With hardware acceleration off the processor draws, and a full-size shader runs at 12 frames per second: it is measured on 1920 px without a GPU. Only the soft field goes there: lines, points and words are drawn apart, always at the resolution of the screen. If it is still slow, draw less, not blurrier.
- One loop, ever. Keep its handle, stop when `document.hidden`, and cancel before starting again: the browser keeps the frame that was pending, so a second loop is easy to create.
- If something waits for the pointer, do not count the first event: the browser sends it on load when the pointer was already there. Let the scene be seen for about a second, then ask for real travel. Touch: the finger is the pointer, without stopping the scroll.
- Several pages share it: keep the canvas mounted across navigations (`transition:persist` in Astro, a layout in a router) and move `s` to the section of the new page.
- Put `data-motion` with the beat ids on the canvas. The check runs a fixed clock and compares the picture with and without the pointer.
- Reduced motion does not mean dead. Many people have it on without knowing, because Windows turns it on with "animation effects" off. Remove what moves by itself (drift, breathing, long entrances) and keep what the visitor causes: the field still answers the pointer and still changes with the scroll, so the loop keeps running. Add a discreet button that turns everything on and remember it. It is measured.
- Without WebGL leave a drawn SVG of the first state.

## Common failures
- Dots that drift the same whether or not someone is there. A pointer that only drags a glow behind it. Lines so faint that nobody notices. A loop of `sin` that is not a function of anything.
