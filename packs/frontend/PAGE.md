# The files of the page

- `index.html` opens with a double click, from `file://`: no build, no server, no `type="module"` and no `fetch` of its own files. A library or a font may come from a CDN at a fixed version that still has a classic script: for Three.js, `three@0.160.1/build/three.min.js`.
- Four files, so that nobody has to read everything to change one thing: `index.html` (content only), `page.css`, `scene.js` (what is drawn, if anything is) and `page.js` (the rest). Classic scripts with `defer`; what one offers to another hangs from one object, `window.App`. If one passes 1500 lines, split it by what it does.
- If the page has versions that are chosen by its address (a theme, a language, a state), put them in `preview.routes` of your answer, four at most, the main one first: `["/", "/?theme=light"]`. Each one is opened and judged. A version that nobody asked for is not left inside.
