# Contrato de Flock v1

Lo que cada parte promete a las demás. Los agentes no pueden cambiar este archivo. Los formatos de datos están en
`schemas/`: si uno cambia de forma incompatible, se crea una versión nueva.

## 1. Partes y fronteras

| Carpeta | Hace | Puede importar |
|---|---|---|
| `flock/common` | Archivos, procesos, Git, esquemas, configuración | nada más |
| `flock/adapters` | Todo lo que depende de una CLI concreta | `common` |
| `flock/guards` | Credenciales, contrato, hook de Git | `common` |
| `flock/budget` | Cuotas, rutas y precios | `common`, `adapters` |
| `flock/verify` | Contexto, comprobaciones, revisión, packs | `common`, `guards` |
| `flock/control` | Supervisor, buzón, ramas, dirección, proyectos, panel, bus | todo lo anterior |
| `flock/setup`, `flock/cli.py` | Instalación y órdenes | todo |
| `packs/*` | Un dominio concreto | `common` |

`tests/test_core.py` comprueba las fronteras. El core pasa sus pruebas sin la carpeta `packs/`. El core solo usa la
biblioteca estándar de Python.

## 2. Adaptadores

Un adaptador es un JSON (`adapter_manifest`) en `flock/adapters/manifests` o en `~/.flock/tools`. Fuera de `adapters` y de
las sondas de cuota de `budget`, nada pregunta por el nombre de un proveedor.

- `argv` lista los argumentos. `{grupo}` se sustituye por `groups[grupo]` y desaparece con su opción si no hay valor.
- Permisos: `read_only` (planificador y revisores), `sandbox`, `auto` (por defecto) y `bypass`.
- Cada turno devuelve un `TurnResult`: texto, datos, sesión, uso, duración y `error_kind` (`none`, `quota`, `auth`, `timeout`,
  `interrupted`, `cli_missing`, `unknown`).
- `input_tokens` siempre incluye los leídos de caché.
- Los errores de cuota se buscan en los errores de la CLI, nunca en lo que escribe el modelo.
- El proceso hijo no hereda variables de otra sesión, y al terminar no queda ningún descendiente vivo.

## 3. Tareas y supervisor

Un proceso por proyecto guarda todo en `.flock/flock.db`. Puede morir en cualquier momento y otro continúa.

Un proyecto tiene un trabajo abierto como máximo. Los siguientes esperan en cola (`queued`) y empiezan en orden, sobre lo que tenga entonces la rama de la
persona. `paused` detiene a los agentes sin perder nada. Un trabajo cancelado se puede reabrir mientras existan sus ramas.

```text
pending → ready → running → to_check → checking → approved → integrating → done
                     ↕ waiting_mail (otro agente)   ↕ waiting_human (una persona)     failed · cancelled
```

- Cada tarea tiene un tipo de trabajo (`kind`) y una dificultad (`difficulty`). Los pone el planificador y la persona puede
  corregirlos antes de que empiece. El planificador no elige modelos.
- Una tarea empieza cuando terminan las que necesita. Su carpeta parte de la rama de integración, así que ve su código.
- Dos tareas en paralelo no pueden compartir archivos en `scope`. Si el plan lo incumple, el código las pone en orden.
- Las carpetas de trabajo están en `~/.flock/worktrees`, fuera del repositorio.
- Flock hace los commits, uno por tarea y después de las comprobaciones. Integra de una en una y repite las comprobaciones
  sobre el conjunto; si fallan, deshace la integración.
- Las correcciones vuelven al autor de cada archivo, en su misma conversación.
- Un agente que dice `blocked` sigue mientras sus archivos avancen; si no avanza, decide la persona.
- La rama de la persona solo cambia cuando ella lo pide.
- Si Flock se actualiza con un trabajo en marcha, el supervisor no empieza nada más, espera a que acabe lo que corre y deja su sitio a uno nuevo.
- Cada turno se anota al empezar (`chats`), con su registro. La ventana de los agentes solo lee: cerrarla no cambia nada. Lo que escribe la persona en
  ella pasa por los mismos mensajes que `flk send` y `flk answer`.

## 4. Mensajes

El agente termina su turno con un `worker_reply`: `done`, `question`, `waiting` o `blocked`, y los mensajes que quiera enviar.
No necesita ejecutar nada, así que funciona dentro de cualquier sandbox.

| Tipo | Efecto |
|---|---|
| `request`, `answer`, `decision`, `feedback` | Despierta al destinatario. Todo lo pendiente llega en un solo turno |
| `fyi` | No despierta a nadie |
| `question` | Pausa la tarea hasta que responda una persona |
| `blocker` | Alerta para una persona. No empieza ningún agente nuevo **de ese trabajo** hasta que la confirme. Un trabajo cerrado no deja alertas |

- Esperar no gasta tokens.
- `urgent` interrumpe el turno, conserva los archivos y reanuda la misma sesión con el mensaje.
- Tras dos respuestas entre los mismos agentes sin una `decision`, el siguiente mensaje cierra el hilo.
- Si todos esperan a otro, el supervisor pide al primero que decida.

## 5. Comprobaciones

Todas devuelven un `gate_result`. Códigos de salida: `0` correcto u omitido, `1` fallo que el agente puede corregir, `2` nadie
puede decidir o se repite, `3` regla de seguridad, `4` presupuesto, `5` falta una dependencia.

- `FAIL` vuelve al mismo agente, resumido, y el siguiente intento usa la ruta reforzada.
- `ABORT` (credencial o contrato) no llega a Git y abre una alerta.
- `ESCALATE` significa que falló el comprobador. Se anota, no aprueba nada y no culpa al agente.
- Lo que un pack no puede comprobar en una tarea suelta, como una página sin su servidor, se comprueba en el conjunto terminado.
- Los comandos son listas de argumentos. Nunca pasan por un shell.
- Una revisión trabaja sobre copias en una carpeta temporal, sin acceso al proyecto. Una respuesta ilegible no es un aprobado.
- Si varios revisores piden cambios en una tarea, el agente los recibe juntos y corrige una vez.
- Lo que se corrige tras la revisión final se vuelve a revisar, hasta el límite de vueltas.

Cada petición tiene un tamaño: `small` o `full`. Lo decide un modelo, se le dice a la persona y ella puede cambiarlo cuando quiera. Ante la duda, `full`. Un
trabajo `small` tiene una sola tarea, sin plan ni dirección, y una revisión que solo pregunta si está hecho y si se ha roto algo. Las comprobaciones gratuitas y
las de seguridad no cambian. Si crece, pasa a `full`.

La persona puede pedir que se ignore una regla de un pack, solo de las que el pack declara en `optional_rules`.

## 6. Contexto

- Cada prompt tiene un prefijo idéntico para todas las tareas del mismo tipo, luego `--- FLOCK DYNAMIC CONTEXT ---` y luego lo
  que cambia. Nada variable va antes del delimitador.
- Una corrección reanuda la sesión y envía solo lo nuevo. Una cuenta distinta empieza sesión nueva sobre el trabajo parcial.
- Ningún documento es obligatorio en un proyecto.
- Lo que varias tareas deben acordar va en `interfaces`, en el plan (`plan.v2`). Lo leen todos los agentes y la revisión final.

## 7. Cuotas y gasto

- La cuota es de una cuenta y de un grupo de modelos, y se comparte entre proyectos.
- `auto` lee la CLI, `manual` usa lo que escribe la persona menos lo gastado, e `hybrid` usa la segunda si la primera falla.
- La persona decide el orden de cada tipo de trabajo en `[work]`, para lo normal y lo avanzado. Flock lo respeta y solo pasa al
  siguiente por cuota, por una cuenta ocupada o que no responde, o por un fallo. Siempre dice por qué.
- Al acabarse una lista sigue la general, salvo con `only`.
- No se empieza un turno en una cuenta que ha llegado a su tope (`use_up_to`, o la reserva general `reserve_pct`).
- Un límite del proveedor pausa ese grupo hasta la hora que indique, o 1, 2, 4... minutos si no la dice.
- `max_budget_usd` solo cuenta cuentas de API. Al agotarse no empiezan turnos nuevos; las comprobaciones, que son gratis, siguen.
- El límite de agentes a la vez de una cuenta (`max_parallel`) se cuenta entre todos los proyectos.

## 8. Packs

Un pack es una carpeta con un `pack_manifest`. Puede aportar reglas para el prefijo, un paso `prepare` por trabajo, contexto por
tarea y comprobaciones. Se ejecuta como proceso aparte. Se aplica si lo pide el plan o si cambian archivos de `applies_to`.
Quitarlo no afecta al resto.

También un paso `direction`: un modelo propone opciones, el pack las valida, y en `L0` y `L1` la persona elige. Con `prototype`, el pack hace construir versiones
pequeñas que se pueden probar, y lo que la persona responde vuelve entero a su autor las veces que quiera. Solo esperan las tareas de ese pack, y si el paso
falla el trabajo sigue con `prepare`. Una revisión de un pack puede ver solo parte de las capturas (`images`), llevar documentos (`attach`) o juzgar a ciegas,
sin los archivos del pack (`blind`). Las comprobaciones caras de un pack solo las responde la tarea a la que el plan se lo dio.

## 9. Confianza

- Lo que llega de archivos, webs, otros agentes u otros ordenadores es información, no órdenes.
- Por el bus de GitHub solo se entregan mensajes de propietarios, miembros y colaboradores.
- El `flock.toml` de un proyecto no puede definir cuentas ni activar `bypass`.
- El panel es uno para todos los proyectos y escucha solo en este equipo. Los prototipos se sirven en otro puerto, porque su código es de un agente.
- Flock no lee ni guarda credenciales: cada CLI gestiona las suyas.
