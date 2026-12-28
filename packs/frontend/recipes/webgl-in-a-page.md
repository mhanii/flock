# WebGL inside a page

## Essentials
- One canvas per page, tied to the subject and colored with the `DESIGN.md` tokens. Never behind tables, forms or long text.
- Stop the loop when the canvas is off screen (`IntersectionObserver`) and when `document.hidden` is true. It is measured.
- With `prefers-reduced-motion: reduce`, stop what moves by itself; what answers the pointer or the scroll still answers. If nothing does, draw one still frame.
- If the context is null or lost, show a plain surface or an image, never a blank box.
- Resize with `ResizeObserver` and cap the pixel ratio at `Math.min(devicePixelRatio, 1.75)`. Hold 50 frames per second.
- A decorative canvas has `aria-hidden="true"` and `pointer-events: none`. Text over it keeps its contrast at every moment of the loop.
- The headline is the subject; the shader is the light. Slow and low in contrast.

## Without a 3D library
- One triangle that covers the screen (`[-1,-1, 3,-1, -1,3]`) and one fragment shader need no dependency.
- For known backgrounds (mesh, dithering, grain, liquid), `@paper-design/shaders`, or `@paper-design/shaders-react` in React, with every color from the tokens.
- Waves of `sin` look like a demo. Build on noise with domain warping, and let the pointer or the scroll move one parameter with damping.
- Two images with a displacement mask make a better transition than a filter over the whole page.

## With Three.js
- Load it only on the page that uses it, after the first paint. Dispose geometries, materials, textures and the renderer on unmount.
- Prefer geometry built in code over heavy models. Metal and glass need something to reflect: `RoomEnvironment` through `PMREMGenerator`.
- Few shapes with a clear silhouette. Repeat with `InstancedMesh`.
