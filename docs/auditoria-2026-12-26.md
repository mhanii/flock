# Auditoría del 26-12-2026

Rama `adam/auditoria`, sobre `adam/base-auditoria`. Cada arreglo va en su commit, con una prueba que antes fallaba (`tests/test_robustness.py`).

## Fallos arreglados

| Fallo | Qué pasaba |
|---|---|
| «Try again in 584ms» se leía como 584 minutos | La cuenta quedaba parada seis horas |
| Dos supervisores tras suspender el equipo | Dos agentes a la vez en la misma carpeta |
| Un trabajo nuevo se guardaba por partes | Un supervisor que seguía vivo podía verlo sin tareas y cerrarlo como fallido |
| Un error al leer la salida de un agente | El agente se quedaba colgado hasta su límite de tiempo, 30 minutos |
| Lo corregido tras la revisión final no se volvía a mirar | Un arreglo mal hecho llegaba a la fusión |
| Un servicio que fallaba dos veces al planificar | Se cancelaba el trabajo sin probar otra cuenta |
| `flk timer` sin trabajo abierto | No avisaba nunca |
| Una credencial en una línea que empieza por `++ ` | El control no la veía |
| Mapa de un repo de 20.000 archivos | 15 segundos por agente. Ahora, menos de uno |
| Git con correo y sin nombre | Los commits de Flock fallaban en algunos equipos |
| Una opción como «24 horas antes» | Salía sin su número |
| Responder en una terminal algo ya respondido en otra | `flk run` terminaba con error |

## Novedades

- **Ventana de los agentes.** Un recuadro por agente, con su rol, y se le puede escribir. `flk view`, `--no-gui`.
- **Roles activos por defecto.** El planificador sabe cuáles no tocan archivos.
- **Acuerdos en el plan** (`interfaces`, `plan.v2`). Lo que varias tareas comparten va aparte, lo leen todos y lo comprueba la revisión final.
- **Relevo entre cuentas.** Quien sigue el trabajo de otro recibe lo último que hizo.
- `flk run` sin texto pregunta qué quieres.

## Comparado con otros sistemas

| Idea | Dónde está | Flock |
|---|---|---|
| Comprobar ejecutando | MetaGPT | Ya estaba |
| Roles, e interfaces en un documento propio | MetaGPT | Añadido |
| Un recuadro por agente | Claude Code (`tmux` o iTerm2) | Añadido, también en Windows sin WSL |
| No perder el hilo al cambiar de agente | Fallo típico según [MAST](https://arxiv.org/abs/2503.13657) | Añadido un resumen |
| Cambiar el plan a mitad | Crítica reciente a MetaGPT | Falta. [#4](https://github.com/mhanii/flock/issues/4) |
| Recordar lecciones entre trabajos | Sistemas con memoria de experiencia | Falta. [#3](https://github.com/mhanii/flock/issues/3) |

## Propuestas, para decidir entre personas

Cada una tiene su issue, para que no se olvide: [aprender de lo que corrige la persona](https://github.com/mhanii/flock/issues/3),
[rehacer el plan a mitad](https://github.com/mhanii/flock/issues/4), [partir `engine.py`](https://github.com/mhanii/flock/issues/5) y
[decir cuánto suele tardar un trabajo](https://github.com/mhanii/flock/issues/6).

## Qué se ha probado

- Windows 11: todas las pruebas, incluidas las del navegador (201 y 43).
- Ubuntu 24.04 en WSL2: las 201 que no usan navegador. La ventana, con un `tmux` real.
- Un trabajo de verdad con Gemini en dos cuentas de Antigravity: planificar, dos agentes a la vez, revisión, dos correcciones y segunda revisión.
  Cinco minutos y ocho turnos.

**Sin probar:** la ventana con Codex y Claude Code de verdad, `test_real_cli` (faltan esas CLIs en este equipo), macOS y el `tmux` abierto desde un
escritorio Linux.
