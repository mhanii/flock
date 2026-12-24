# Flock

Convierte un objetivo en software probado usando las suscripciones que ya tienes. Flock reparte el trabajo entre agentes
de distintos proveedores (Codex, Antigravity, Claude Code, Grok, OpenCode, Copilot), los coordina y comprueba el resultado
con código antes de enseñártelo.

- **Tus cuentas, con sus límites.** Lee la cuota de cada suscripción sin gastar tokens, o la escribes tú. Cuando una se
  agota, el trabajo sigue en otra.
- **Trabajo en paralelo que encaja.** Cada agente tiene su rama y su carpeta. Lo que pasa las comprobaciones se integra y
  se vuelve a probar junto. Solo tú fusionas en tu rama.
- **Coordinación sin gastar.** El modelo planifica una vez. El orden, los reintentos, las comprobaciones y las esperas los
  lleva un programa, no otro agente.
- **Tú decides cuánto intervienes**, de aprobar cada entrega a no enterarte hasta el final, y puedes cambiarlo en marcha.
- **Interfaces con identidad.** Un pack opcional elige una dirección visual para cada proyecto y rechaza el aspecto de
  plantilla.

![Panel de Flock: una pregunta pendiente, los carriles de cuatro agentes y la cuota de cada cuenta](docs/panel.png)

## Instalar

Necesitas Git, Python 3.11 o posterior y al menos una de las CLIs con la sesión iniciada.

```powershell
.\install.ps1      # Windows
```
```bash
./install.sh       # Linux y macOS
```

Al terminar se abre `flk setup`: eliges cuentas, cómo se controla su cuota, modelos, roles, autonomía y packs. Repítelo
cuando quieras, o usa `flk setup --yes` para aceptar lo que detecte. `flk doctor` comprueba que todo funciona.

Para verlo sin gastar nada: `python examples/demo.py` abre el panel con agentes simulados.

## Usar

```bash
flk run "una API de reservas con pruebas"   # planifica, te enseña el plan y construye
flk dashboard                               # panel en el navegador
flk send api "usa SQLite"                   # habla con un agente; --urgent lo interrumpe sin perder lo hecho
flk answer "en mayúsculas"                  # responde a lo que esté pendiente, o pide cambios al final
flk merge                                   # lleva el resultado a tu rama
```

`flk run` puede cerrarse sin parar el trabajo: `flk watch` vuelve a mostrarlo. También puedes:

| Quiero | Orden |
|---|---|
| Una sola tarea, sin planificar | `flk run "..." --single --verify "npm test"` |
| Repartir yo el trabajo | `flk spawn api "..." --scope src/api --verify "npm test"` |
| Usar un plan mío | `flk run --plan plan.json` |
| Dirigirlo desde Claude, Codex o Cursor | `flk skill claude` |
| Un aviso dentro de un rato | `flk timer 30m "revisa el alcance"` |
| Ver o parar | `flk status`, `flk diff`, `flk logs api`, `flk stop` |

### Autonomía

| Nivel | Te pregunta |
|---|---|
| `L0` | Por el plan, por cada entrega y al fusionar |
| `L1` (por defecto) | Por el plan y al fusionar, además de las dudas y los atascos |
| `L2` | Solo por dudas, atascos y al fusionar |
| `L3` | Solo al fusionar, si se agota el presupuesto o si aparece una credencial |

Se cambia en marcha con `flk level L2`.

## Cuentas, cuotas y modelos

```bash
flk accounts add codex-2 --tool codex                      # otra suscripción; el inicio de sesión lo hace la propia CLI
flk quota                                                  # lo que queda en cada una
flk quota set codex-2 --window semana --used 40 --resets 3d # a mano, para las que no informan
flk routes default codex-1/gpt-6-luna@medium agy/gemini-4-neon-medium
flk routes role:frontend agy/gemini-4-neon-high
```

Las rutas se prueban en orden. Una cuenta se salta cuando no le queda cuota, cuando su proveedor la pausa o cuando ya tiene
demasiados agentes. Con `quota.strategy = "balance"` se usa antes la que más tiene. Los planes que separan sus límites por
familia de modelos, como Antigravity, se cuentan por separado.

La configuración vive en `~/.flock/config.toml`. Un proyecto puede ajustar lo suyo en `flock.toml`:

```toml
[autonomy]
level = "L2"

[limits]
max_parallel = 3        # agentes a la vez
max_budget_usd = 10     # solo cuenta el gasto de cuentas de API

[quota]
reserve_pct = 10        # no gastar el último 10% de cada suscripción

[verify]
commands = [["npm", "test"]]   # se ejecuta siempre, además de lo que declare cada tarea

[critic]
mode = "final"          # off, final (una revisión del conjunto) o task (una por tarea)

[packs]
frontend = "full"       # full, light u off
```

Un `flock.toml` no puede añadir cuentas ni quitar los permisos: así, clonar un repositorio ajeno no le da acceso a nada.

### Roles

Son opcionales. Sin ellos, cada agente resuelve su tarea completa. Si activas algunos en `flk setup`, el planificador los
asigna cuando ayudan, y cada uno puede tener su modelo: `architect`, `backend`, `frontend`, `qa`, `security` y `research`.
Añade los tuyos como un Markdown corto en `roles/` o en `~/.flock/roles/`.

### Pack de interfaces

`flk pack install frontend` lo activa. La variante `full` abre las páginas en un navegador, en escritorio y móvil, y un
modelo revisa las capturas; `light` solo revisa el código. La primera tarea visual crea `DESIGN.md` con la paleta, la
tipografía y el ritmo del proyecto. Es tuyo: edítalo, o escribe uno antes de empezar y Flock lo respetará.

## Qué comprueba

De lo más barato a lo más caro, y para al primer fallo:

1. Credenciales, datos personales, acentos rotos, archivos enormes, `docs/CONTRACT.md` y archivos fuera del alcance de la tarea.
2. Los comandos de verificación, con la salida resumida antes de que la lea un modelo.
3. Los packs activos.
4. La integración con el trabajo terminado de los demás.
5. Una revisión independiente, de otro proveedor si lo hay.

Un fallo vuelve al mismo agente con un modelo más fuerte. Si repite el mismo error tres veces, Flock para y te pregunta.

## Seguridad

- Los agentes ejecutan comandos en tu equipo con tu usuario. Por defecto usan la revisión automática de cada CLI
  (`permissions = "auto"`). `sandbox` es más estricto y `bypass` quita los límites.
- Los comandos de verificación también se ejecutan en tu equipo. Con `verify.runner = "docker"` y una imagen, cada uno corre
  en un contenedor sin red. Esto no aísla a los agentes, solo las comprobaciones.
- Un agente no puede aprobar planes, responder por ti ni fusionar.
- El panel solo escucha en tu equipo.

## Estado

Versión 0.1. Codex y Antigravity están probados de verdad en Windows 11. Claude Code, Grok, OpenCode y Copilot son
experimentales: siguen el formato documentado de cada CLI, pero solo se han probado con salidas grabadas. Linux y macOS
tienen pruebas en la CI, pendientes de su primera ejecución.

El bus entre ordenadores por GitHub Issues existe, está apagado (`github.enabled`) y necesita `gh`. Úsalo solo con un
repositorio privado.

## Desarrollo

```bash
python -m unittest discover -s tests -t .   # sin dependencias y sin tokens
```

El diseño y sus reglas están en [docs/CONTRACT.md](docs/CONTRACT.md). Los avisos de terceros, en [NOTICE.md](NOTICE.md).
