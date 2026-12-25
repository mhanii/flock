# Sound

## Essentials
- Few and small. A sound confirms something that the person has just done and that the eye may miss: copied, opened, closed, dropped, finished. Never on load, on scroll, on hover or by itself, and never music.
- Made in the browser with the Web Audio API, no files: create the `AudioContext` on the first press, resume it if it is suspended, and go on in silence if it does not exist.
- Between 40 and 180 ms, peak gain 0.03 to 0.07, an attack of 4 ms and an exponential fall, so that nothing clicks. Filtered sine or triangle, from the same family: one scale, one timbre, small differences.
- Meaning by direction: opening goes up a little, closing goes down, copying is two very short close notes, something that falls ends low and soft.
- The same action always sounds the same. Repeated quickly, it does not pile up: stop the previous one or skip it if less than 60 ms have passed.
- What a sound says is also seen: the button that copies shows that it has copied.

## Common failures
- Beeps, sounds longer than the action, one for each button, volume that makes somebody look for the tab.
