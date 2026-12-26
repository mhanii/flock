# Avisos de terceros

Flock incluye o adapta código de estos proyectos.

## teamwork

https://github.com/mhanii/teamwork. Semántica del buzón y de los mensajes urgentes, temporizadores, lectura de los
flujos de cada CLI, sondas de cuota, patrones del hook `pre-commit` y bus de GitHub.

```text
MIT License

Copyright (c) 2026 M Hani

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## autonomous-agent

https://github.com/AdamBourbahh/autonomous-agent. Compresión de logs, mapa del repositorio, crítico aislado, cortacircuitos
de cuota, telemetría y motor de diseño del pack de frontend.

## ui-ux-pro-max-skill

https://github.com/nextlevelbuilder/ui-ux-pro-max-skill. Datos de `packs/frontend/db`.

```text
MIT License

Copyright (c) 2024 Next Level Builder

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Skills del pack de frontend

`packs/frontend/skills` incluye, sin cambiar ni una letra, skills de estos proyectos. Cada carpeta lleva su licencia, y
`packs/frontend/skills/sources.json` la versión exacta de cada una.

| Carpeta | Proyecto | Licencia |
|---|---|---|
| `emil` | https://github.com/emilkowalski/skills, de Emil Kowalski (10 de sus skills) | MIT |
| `impeccable` | https://github.com/pbakaus/impeccable, de Paul Bakaus. Lleva también su `NOTICE.md`; faltan sus herramientas interactivas, que Flock no usa | Apache-2.0 |
| `gsap` | https://github.com/greensock/gsap-skills, las oficiales de GSAP | MIT |
| `vercel` | https://github.com/vercel-labs/web-interface-guidelines, de Vercel Labs | MIT |
| `three` | https://github.com/CloudAI-X/threejs-skills (6 de sus skills) | MIT |

## Packs de código

`packs/lean/RULES.md` adapta [Ponytail](https://github.com/DietrichGebert/ponytail), de Dietrich Gebert, y `packs/debug/RULES.md` la skill `diagnosing-bugs`
de [Matt Pocock](https://github.com/mattpocock/skills). Los dos son MIT y su licencia va en cada carpeta.

## Lo que se descarga y no se distribuye

**Taste Skill**, de Leon Lin (https://github.com/Leonxlnx/taste-skill, MIT). `flk pack install frontend` descarga una versión fija, unos 100 MB, y comprueba cada
archivo. Sus fotografías son de Unsplash, CC0 o dominio público, y sus fuentes, OFL.

**El detector de Impeccable** es un programa aparte. `flk pack install frontend` lo descarga de su página oficial y comprueba su huella; no
se distribuye con Flock. GSAP, la librería, tampoco: es gratuita, pero con su propia [licencia](https://gsap.com/standard-license), que
no permite usarla para hacer constructores visuales de animaciones. La instala el agente en tu proyecto si tu diseño la necesita.

## Inspiración del pack de frontend

Algunas reglas y recetas propias se inspiran en estos trabajos, sin copiar su texto. Sus licencias están sin comprobar: revísalas antes de publicar.

heydamir/unslop, VoltAgent/awesome-design-md, anthropics/skills (frontend-design), google-gemini/demolab
(gemini-frontend-design), design.mhanii.com, Kobra, img2threejs y HorizonX.

`packs/frontend/catalog.json` solo dice cómo encontrar piezas de affectUI, Evil Charts, BoardUI, beUI, Libraries.dev, Transitions.dev y Paper Shaders.
Flock no incluye su código: el agente toma de cada proyecto lo que necesita, con la licencia que ahí se indica.

`packs/frontend/references.json` enlaza webs de terceros para estudiarlas. Flock no distribuye capturas ni contenido suyo: cada usuario
las visita desde su equipo. Los nombres y marcas son de sus dueños.

Las fuentes del panel, Schibsted Grotesk y JetBrains Mono, incluyen su licencia en `dashboard/fonts`.
