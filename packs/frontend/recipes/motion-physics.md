# Motion

## Essentials
- Controls answer in under 300ms with an ease-out curve; the feedback starts at once and settles calmly.
- Animate only `transform`, `opacity` and `clip-path`. Never `width`, `height`, `top`, `left`, `margin` or `padding`.
- Press feedback is `:active { transform: scale(0.97) }`. Cards do not grow on hover: change the border or the surface instead.
- Popovers and menus grow from their trigger: set `transform-origin` to the edge they come from.
- Every animation explains a state change or gives life to a character. No loops on interface elements, no pings or breathing glows.
- Users can interrupt anything: prefer transitions over keyframes on interactive elements.
- `prefers-reduced-motion: reduce` removes movement and leaves the final state visible.

## Curves and durations
```css
--ease-out: cubic-bezier(0.22, 1, 0.36, 1);       /* controls, 150-220ms */
--ease-tactile: cubic-bezier(0.22, 0.9, 0.26, 1); /* press, chip, drawer */
--ease-settle: cubic-bezier(0.35, 0, 0.15, 1);    /* view changes, 500-800ms */
```

## Gestures
- While dragging, the element follows the pointer 1:1, with no easing or duration.
- On release, a damped spring starts from the speed of the finger. If it feels floaty, raise the damping.

## State patterns
- Changing label: cross-fade with `filter: blur(2px)` to `blur(0)`, 200ms.
- Changing number: vertical slide inside `overflow: hidden`, with `tabular-nums`.
- Dropdown: `opacity: 0; transform: scale(0.96) translateY(-4px)` to rest.
- Error: horizontal shift of 4px at most, 280ms, once.
- Success: draw the check with `stroke-dashoffset`, 260ms.
- Expanding region: `grid-template-rows: 0fr` to `1fr` with the content clipped.

## View transitions, only for expressive pages
- Stack: the outgoing view scales to 0.88 while the next one rises from `translateY(120%) rotate(5deg)`, 720ms.
- Shutter: a polygon `clip-path` crosses the stage over still typography, 660ms.
- Iris: `clip-path: circle(0% at X Y)` to `circle(130% at X Y)` from the point of the action, 780ms.
