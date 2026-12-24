# 3D and shaders

## Essentials
- Use WebGL only when `DESIGN.md` has `variance` of 7 or more, or the task asks for it. Never behind tables, forms or long text.
- One canvas per page, tied to the subject of the site, colored with the `DESIGN.md` tokens.
- Prefer geometry built in code over heavy model files. Keep the subject in one pure function that returns a `THREE.Group`.
- With `prefers-reduced-motion: reduce`, draw one still frame and stop the loop.
- If `getContext('webgl')` returns null, show a plain surface or an image. Never a blank box.
- A decorative canvas has `aria-hidden="true"` and `pointer-events: none`. Text over it keeps a 4.5:1 contrast.

## Performance
- Resize with `ResizeObserver` and cap the pixel ratio at `Math.min(devicePixelRatio, 1.75)`.
- Pause the loop when `document.hidden` is true or the canvas is off screen.
- Dispose geometries, materials, textures and the renderer on unmount.
- Load three.js only on the page that uses it, after the first paint.

## Materials and light
- Metal: `MeshPhysicalMaterial({ metalness: 0.94, roughness: 0.14, clearcoat: 0.8 })` needs something to reflect: a room environment through `PMREMGenerator` or a warm key, a cool rim and a soft fill.
- Few shapes, clear silhouette. Repeat with `InstancedMesh`.

## Shader backgrounds
- A single triangle that covers the screen (`[-1,-1, 3,-1, -1,3]`) and one fragment shader need no library.
- In React, `@paper-design/shaders-react` works if every color comes from the tokens.
- Slow and low contrast: the headline is the subject, the shader is the light.
