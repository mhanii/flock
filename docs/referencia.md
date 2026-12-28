# Referencia

Todas las órdenes y todos los ajustes. Para empezar no hace falta: lo habitual está en [Empezar](empezar.md) y en [Configurar](configurar.md).
`flk` con el nombre de una orden y `--help` muestra sus opciones.

## Órdenes

### Trabajar

| Orden | Hace |
|---|---|
| `flk run "..."` | Planifica y construye un objetivo. Si hay otro abierto, espera en cola. Con `-` lee el texto de la entrada |
| `flk spawn api "..."` | Añade un agente a mano, al trabajo abierto o a uno nuevo |
| `flk change api` | Corrige el tipo, la dificultad o el modelo de una tarea que no ha empezado |
| `flk cancel api` | Cancela una tarea |
| `flk pause`, `flk resume` | Detiene sin perder nada, y continúa. `resume` también reabre el último trabajo si lo cancelaste |
| `flk stop` | Cancela el trabajo. Las ramas se conservan |
| `flk queue` | Lo que espera. `flk queue first 1227-1030-ab12` lo pone el primero y `flk queue remove 1227-1030-ab12` lo quita |
| `flk level L2`, `flk size full` | Cambian la autonomía y el tamaño del trabajo abierto |
| `flk merge` | Lleva el resultado a tu rama |
| `flk clean` | Borra las carpetas y ramas de los trabajos cerrados. Con `--yes`, también las ramas sin fusionar, sin preguntar |

Opciones de `flk run` que no se explican en otra página:

| Opción | Hace |
|---|---|
| `--level L2` | Autonomía solo para este trabajo |
| `--budget 5` | Tope en USD. Solo cuentan las cuentas de pago por uso |
| `--single` | Una sola tarea, sin planificar. Admite `--kind`, `--advanced`, `--role`, `--pack` y `--verify`, como `flk spawn` |
| `--detach` | No se queda mirando |

En `flk spawn`, `--scope` y `--after` dicen qué puede tocar y a quién espera, y `--route` con qué modelo:

```bash
flk run "arregla el cálculo del IVA" --single --kind backend --verify "python -m unittest"
flk spawn web "la página de resultados" --scope web --after api --route codex-1/gpt-6-luna@high
```

### Mirar y responder

| Orden | Hace |
|---|---|
| `flk status` | Resumen. Con `--json`, todos los datos, para un programa |
| `flk watch`, `flk wait` | Sigue el trabajo en directo, o espera hasta que haga falta alguien |
| `flk view` | La ventana de los agentes. `flk view --run 1227-1030-ab12` enseña un trabajo anterior |
| `flk dashboard` | El panel. `--port 9000` cambia el puerto y `--no-open` no abre el navegador |
| `flk diff`, `flk logs api` | Los cambios, y el último registro de un agente |
| `flk ok` | Aprueba lo que está pendiente. Es lo mismo que `flk answer ok` |
| `flk answer "..."` | Responde a la pregunta abierta. Si hay varias, pon antes su identificador |
| `flk ack` | Confirma una alerta |
| `flk send api "..."` | Escribe a un agente. `--type` dice qué es: `feedback`, `request`, `decision` o `fyi` |
| `flk timer 30m "..."` | Un recordatorio para ti o, con `--to api`, para un agente. `flk timer list` los enseña y `flk timer cancel all` los quita |

### Cuentas y equipo

| Orden | Hace |
|---|---|
| `flk config`, `flk setup` | El menú. Las dos hacen lo mismo |
| `flk accounts` | Las cuentas. `flk accounts add trabajo --tool codex --api` añade una de pago por uso |
| `flk quota` | Lo que queda en cada una. `--refresh` vuelve a preguntar ya y `--json` da los datos |
| `flk models` | Los modelos de cada cuenta |
| `flk prefer` | Quién hace cada cosa. `--any` deshace `--only` |
| `flk pack` | Los packs. `flk pack enable frontend --variant light` elige la variante |
| `flk doctor` | Comprueba que todo funciona |
| `flk init` | Prepara la carpeta actual: crea el repositorio Git si falta y la añade al panel. No hace falta antes de `flk run` |
| `flk guard` | Revisa lo que está preparado en Git y falla si hay una credencial. Con `flk init --hook` se ejecuta solo antes de cada commit tuyo |
| `flk skill claude` | Enseña a Claude Code, a Codex (`flk skill codex`) o a Cursor (`flk skill cursor`) a dirigir el equipo desde su conversación |
| `flk bus maria "..."` | Escribe al Flock de otro equipo por GitHub. Ver [El bus](#el-bus-entre-equipos) |
| `flk supervise` | Interna: es el programa que coordina. La usa Flock |

Sin menú, por ejemplo en un script, `flk config --yes` admite `--accounts`, `--level`, `--permissions` y `--pack`:

```bash
flk config --yes --accounts codex,claude --level L2 --permissions sandbox --pack frontend=light
```

Para una cuenta que no informa de su cuota, `flk quota set` admite además `--mode`, `--hours` (lo que dura el límite), `--limit-tokens` (cuántos tokens
caben) y `--pool` (si el plan separa familias de modelos):

```bash
flk quota set claude --window 5h --hours 5 --limit-tokens 2000000 --mode manual
```

## Ajustes

Van en `~/.flock/config.toml`, para todo, o en el `flock.toml` de un proyecto. Estos son los que no salen en [Configurar](configurar.md#el-archivo), con su
valor por defecto:

```toml
[quota]
reserve_pct = 10            # lo que no se gasta de cada límite, en las cuentas sin use_up_to
warn_pct = 90               # avisa en la actividad cuando un límite llega aquí
refresh_s = 300             # cada cuánto se pregunta la cuota, en segundos
strategy = "priority"       # priority: tu orden; balance: primero la cuenta que más cuota tenga

[limits]
max_attempts = 4            # intentos de una tarea antes de preguntarte
max_identical_errors = 3    # veces que puede repetir el mismo error
task_timeout_m = 30         # minutos de un turno de un agente
max_run_m = 0               # minutos de un trabajo entero; al pasarse, te pregunta. 0: sin límite
max_echo = 2                # idas y vueltas entre dos agentes antes de cortar el hilo

[verify]
runner = "host"             # host: en tu equipo; docker: cada comprobación en un contenedor sin red
image = ""                  # la imagen de Docker, obligatoria con docker
timeout_s = 300             # segundos de cada comprobación

[context]
repo_map_chars = 6000       # tamaño del mapa del proyecto que recibe cada agente
log_lines = 60              # líneas que se le enseñan de una comprobación que falla
log_chars = 4000            # y caracteres

[github]
enabled = false             # el bus entre equipos
poll_s = 45                 # cada cuánto mira si hay mensajes, en segundos. Mínimo, 15
device = ""                 # el nombre de este equipo. Vacío: el del sistema
```

Si un modelo no está en la tabla de precios de Flock, o el precio ha cambiado, ponlo tú. Son USD por millón de tokens:

```toml
[pricing."mi-modelo"]
input_per_1m = 2.0
cached_per_1m = 0.2
output_per_1m = 8.0
```

## El bus entre equipos

Sirve para que dos personas con Flock en ordenadores distintos se escriban con issues de un repositorio de GitHub. Está apagado y necesita `gh` con la sesión
iniciada. Úsalo solo en un repositorio privado: lo que escribes queda en una issue.

```toml
[github]
enabled = true
device = "portatil-ana"
```

```bash
flk bus maria "¿qué formato tiene la respuesta de /reservas?"
flk bus maria "la API está lista" --type fyi --task api
flk bus maria "sí, en euros" --type answer --issue 12
```

`--task` sube también la rama de esa tarea, `--issue` responde en una que ya existe y `--urgent` interrumpe a quien lo reciba. `--type` puede ser `request`,
`answer`, `decision`, `fyi` o `blocker`, que abre una alerta en el otro equipo. Los mensajes se reciben mientras hay un trabajo en marcha, y solo cuentan los
de colaboradores del repositorio.
