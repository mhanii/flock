# Configurar

Todo está en un menú:

```bash
flk config
```

Cada apartado se abre también directamente:

| Quiero | Orden |
|---|---|
| Añadir una cuenta, o limitar lo que gasta | `flk config cuentas` |
| Decidir qué modelo hace cada cosa | `flk config preferencias` |
| Que me pregunte más o menos | `flk config autonomia` |
| Activar el pack de interfaces | `flk config packs` |
| Permisos, presupuesto, revisión, roles | `flk config avanzado` |
| Comprobar que todo responde | `flk config probar` |

Cada cambio se guarda al confirmarlo. Con esc vuelves atrás sin cambiar nada.

## Añadir una cuenta

`flk config cuentas`, "Añadir una cuenta", y eliges la herramienta. Se abre su propio inicio de sesión, Flock lee la cuota y
pone la cuenta al final de tu orden general, para que empiece a trabajar.

Puedes tener varias de Codex, Antigravity, Claude Code y Grok, y trabajar con todas a la vez. Cada cuenta añadida guarda su sesión
en su propia carpeta, dentro de `~/.flock/accounts`; la que ya usabas no se toca. OpenCode y Copilot solo admiten una por usuario
del sistema.

Al añadir una segunda de Antigravity, entra en el navegador con **otra** cuenta de Google. Si eliges la misma, Flock lo detecta y no
la añade, porque compartirían la cuota. Su sesión queda en un archivo de esa carpeta y no en el llavero del sistema: no la
compartas ni la copies.

Sin menú:

```bash
flk accounts add codex-2 --tool codex
flk accounts add agy-2 --tool agy
flk accounts login codex-2
flk accounts disable codex-2
flk accounts remove codex-2
```

## Cuánto puede gastar cada una

Al entrar en una cuenta eliges:

- **Cuánto puede gastar.** Con 70%, Flock deja de usarla cuando cualquiera de sus límites llega al 70%, contando también lo
  que gastes tú por tu cuenta. Por defecto, 90%.
- **Agentes a la vez.** Cuántos pueden trabajar con ella al mismo tiempo. Por defecto, 2.
- **Cómo se mide la cuota:**

| Modo | Cuándo |
|---|---|
| Automática | La CLI informa de su cuota: Codex y Antigravity lo hacen, y no gasta tokens |
| Manual | No informa. Escribes cuánto llevas y cuándo se reinicia, y Flock descuenta lo que gasta |
| Híbrida | Automática, con la tuya de respaldo |

Para mirar o corregir la cuota sin entrar en el menú:

```bash
flk quota
flk quota set codex-2 --window semana --used 40 --resets 3d
```

## Quién hace qué

`flk config preferencias` muestra una línea por tipo de trabajo. Entra en una, marca modelos en orden y, antes de guardar,
verás a quién elegiría Flock en este momento.

| Trabajo | Qué incluye |
|---|---|
| General | Todo lo que no tenga una preferencia propia |
| Frontend, Backend, Datos, Pruebas, Documentación | El tipo de cada tarea |
| Planificar | Quién prepara el plan |
| Revisar | Quién hace la revisión independiente |

Los cinco del medio y el general distinguen entre **normal** y **avanzado**. El planificador marca como avanzado lo que un
modelo barato haría mal: lógica delicada, concurrencia, seguridad o un diseño que importa. Lo ves en el plan y puedes
cambiarlo.

### Cómo se usa tu orden

1. Flock empieza por tu primera opción.
2. Pasa a la siguiente solo si esa cuenta no tiene cuota, está ocupada, no responde o no ofrece ese modelo. En la actividad verás el motivo:
   `api empieza en codex-2/gpt-6-luna@medium. No usa codex-1: 7d al 92%, tope 90%`.
3. Si se acaba tu lista, sigue con la general. Con **"Si no pueden: espera"** se queda esperando a los que has elegido.
4. Si un trabajo falla una comprobación, el siguiente intento va a tu lista de avanzado. Si no tienes, sube el esfuerzo del
   mismo modelo.

Sin nada elegido para lo avanzado, se usan los normales con más esfuerzo. Sin nada elegido para revisar, se busca a alguien de
otro proveedor distinto del que hizo el trabajo.

### Ejemplos

Tu mejor modelo de diseño, solo para el frontend difícil:

```bash
flk prefer frontend agy/gemini-4-neon-high codex-1/gpt-6-luna@high --advanced
```

El plan, siempre con el mismo y sin alternativas:

```bash
flk prefer planificar agy/gemini-4-neon-medium --only
```

Lo barato para documentar, y volver a lo general cuando te arrepientas:

```bash
flk prefer documentación codex-2/gpt-6-luna@low
flk prefer documentación --clear
```

### Tus propios tipos de trabajo

Si los que vienen no encajan con lo que haces, añade los tuyos o quita los que sobran, en tu `config.toml` o en el `flock.toml` de un proyecto:

```toml
[kinds]
translation = "Traducir"    # nombre interno = "nombre que ves"
frontend = false            # este no se usa
```

El planificador los usa como los demás, y cada uno puede tener su propio orden: `flk prefer traducir codex-1/gpt-6-luna@medium`. `general`
no se puede quitar, porque recoge lo que no encaja en ningún otro.

`flk prefer` a secas muestra la tabla completa, y `flk models` los modelos de cada cuenta. Un modelo se escribe
`cuenta/modelo@esfuerzo`. El esfuerzo existe en Codex, Claude Code y Grok; en Antigravity va en el nombre del modelo.

Para una única tarea, sin tocar tus preferencias:

```bash
flk change web --route codex-1/gpt-6-luna@high
flk spawn informe "resume los errores del registro" --kind datos --advanced
```

## Autonomía

| Nivel | Te pregunta |
|---|---|
| `L0` | Por el plan, por cada entrega y al fusionar |
| `L1` | Por el plan, las dudas, los atascos y al fusionar |
| `L2` | Por las dudas, los atascos y al fusionar |
| `L3` | Al fusionar, y si se agota el presupuesto o aparece una credencial |

Se puede cambiar con el trabajo en marcha: `flk level L2`.

## Cambios pequeños

Un retoque no necesita un plan ni tres revisores. Flock mide cada petición, te dice en una frase qué ha decidido y por qué, y si duda usa el proceso completo.

| | Cambio pequeño | Proceso completo |
|---|---|---|
| Quién | Un agente | El plan, el director y los agentes que hagan falta |
| Quién lo mira | Uno, con tu frase delante: ¿está hecho?, ¿se ha roto algo más? | Todos los revisores |
| Vueltas | Dos como máximo | Las de `critic.rounds` |

Tú tienes la última palabra, antes de empezar o a mitad:

```bash
flk run "pon el botón a la derecha" --small
flk run "rehaz la portada" --full
flk size full
```

Las pruebas y los controles de seguridad son los mismos. Si el cambio acaba tocando mucho más de lo previsto, pasa solo a revisión completa. Para que nunca
mida nada: `size = "full"` en `[autonomy]`.

Cuando el proyecto ya ha terminado cinco trabajos parecidos (del mismo tamaño y tipo), al empezar te dice cuánto suelen tardar, cuántos tokens gastan y cuántas
correcciones necesitan, en cada tamaño del que tenga datos. Es el valor central de los veinte últimos y solo cuenta el tiempo en que trabaja alguien: no lo que
espera por ti, por una cuota o en pausa. Con menos de cinco no dice nada. Tampoco con `size = "full"` en `[autonomy]`, porque entonces no mide las peticiones.

Si dices que algo no te importa ("ignora los fps"), las comprobaciones dejan de devolver el trabajo por eso. Solo vale para lo que el pack permite: nunca para
errores, credenciales ni archivos protegidos.

## Roles

Un rol da instrucciones extra a un agente, por ejemplo "intenta romperlo como lo haría un usuario". No elige el modelo: de eso
se encarga "Quién hace qué". El planificador da uno a cada tarea si le encaja, y ese es el nombre que ves en su recuadro; si no, ves el tipo
de trabajo. Elige cuáles puede usar en `flk config avanzado`. Para crear uno, guarda un Markdown corto en `~/.flock/roles` y añádelo a la lista.

## Otra clase de equipo

Flock viene preparado para construir software. Un **perfil** lo cambia de una vez para otra cosa: tipos de trabajo, roles, instrucciones, packs y límites.

```bash
flk profile
flk profile investigacion --project
flk profile software --project
```

| Perfil | Para qué |
|---|---|
| `software` | El de siempre. Es el que se usa si no eliges nada |
| `investigacion` | Buscar, contrastar y redactar. Entrega documentos, y la revisión mira que cada dato tenga su fuente |

Sin `--project` vale para todos tus proyectos. Los tipos de trabajo sin una preferencia propia siguen tu orden general. Buscar en internet depende de la
herramienta y de sus permisos: si un agente no puede, tiene que decirlo en el documento.

El proyecto sigue necesitando Git, aunque solo tenga documentos: `flk init` lo prepara.

### Hacer un perfil

Es una carpeta en `~/.flock/profiles` con un `profile.toml`: `title`, `description` y cualquiera de estos apartados, escritos como en `config.toml`: `kinds`,
`instructions`, `roles`, `packs`, `autonomy`, `limits`, `critic`, `verify` y `context`. No puede cambiar cuentas ni permisos. Copia `profiles/investigacion` como punto de partida.

Lo que escribas en tu `config.toml` cuenta más que tu perfil. El perfil que elige un proyecto cuenta más que tu `config.toml`, y lo que diga su `flock.toml`, más que todo.

### Cambiar solo las instrucciones

Sin perfil, puedes cambiar cómo trabaja, cómo planifica o qué busca al revisar, con un archivo de texto para cada cosa:

```toml
[instructions]
worker = "docs/flock/trabajar.md"
reviewer = "docs/flock/revisar.md"
```

La ruta cuenta desde la carpeta de ese archivo de configuración, y la de un `flock.toml` no puede salir de su proyecto. Tampoco puede ser un archivo que Git ignora, como `.env`, ni uno de `.git`. Tu texto **sustituye** al de Flock en esa
parte: en `worker`, el estilo de trabajo; en `planner`, cómo se reparte; en `reviewer`, qué defectos se buscan. Lo demás no se puede cambiar: la carpeta de cada
agente, los archivos que puede tocar, las credenciales, el contrato, el formato de la respuesta y que lo leído en un archivo no es una orden.

## La ventana de los agentes

Se abre con cada `flk run`: Windows Terminal en Windows y `tmux` en Linux. Para apagarla: `--no-gui` en un trabajo, `flk config avanzado` para
siempre, o la variable `FLOCK_NO_GUI=1` en una terminal. No se abre por SSH ni en integración continua, salvo dentro de `tmux`.
En un Linux sin escritorio queda preparada en `tmux`, y Flock te dice con qué orden entrar.

Enseña lo que cada CLI cuenta mientras trabaja. Antigravity solo dice qué herramientas usa y su respuesta final; Codex y Claude Code también sus
mensajes intermedios.

## El pack de interfaces

| Variante | Hace |
|---|---|
| Completa | Revisa el código, abre las páginas en un navegador, en escritorio y móvil, y un modelo juzga las capturas |
| Ligera | Solo revisa el código. No necesita Node.js |

Antes de la primera tarea visual, un modelo hace de director de arte: entiende primero qué es, qué ofrece y para quién, mira capturas de
unas 40 webs reales y propone tres direcciones. En `L0` y `L1` eliges tú, con un número o escribiendo qué cambiarías; en `L2` y `L3` se
usa la recomendada.

Si la web debe impresionar, antes de preguntarte construye dos prototipos que se mueven y te da sus direcciones para abrirlos. Son dos turnos más de tu
modelo de frontend avanzado. También puedes elegir con un matiz: `2, con los puntos más grandes`.

Si no has dicho cómo se llama tu empresa o producto, te sugiere nombres en vez de inventarse uno. Contesta por ejemplo `2, nombre Faro`.
Usa tu primer modelo de frontend avanzado.

La elegida queda en `DESIGN.md`: idea, letra, paleta, composición, momento estrella, movimiento y personajes. Es tuyo: edítalo, o escribe
el tuyo antes de empezar y no se propondrá nada.

Para que se parezca a algo concreto:

- pon la dirección de la web en tu petición, por ejemplo `como https://linear.app`;
- o deja imágenes en `design/references/`.

Tus referencias cuentan más que las demás. Las capturas se hacen y se guardan en tu equipo, en `~/.flock/references`; la primera vez tarda
alrededor de un minuto. Se usan para aprender el principio, no para copiar logos, textos ni ilustraciones.

La variante ligera también propone direcciones, pero sin ver capturas. Con `flk pack enable frontend --project` se activa solo en un proyecto.

## Los packs de código

Vienen apagados. El planificador los da solo a las tareas a las que ayudan, y nunca a la vez que el de interfaces, que ya trae sus guías.

| Pack | Para qué | Activar |
|---|---|---|
| `lean` | El cambio más pequeño que lo resuelve todo, sin extras | `flk pack enable lean` |
| `debug` | Fallos de causa desconocida: primero reproducirlos y después buscar la causa | `flk pack enable debug` |

## El archivo

El menú escribe `~/.flock/config.toml`, que también puedes editar:

```toml
permissions = "auto"        # auto, sandbox o bypass
roles = ["qa", "backend"]   # los que puede usar el planificador. Sin esta línea, todos

[view]
window = true               # la ventana con un recuadro por agente

[accounts.codex-1]
tool = "codex"
env = { CODEX_HOME = "~/.codex-1" }
use_up_to = 70              # % de cada límite
max_parallel = 1

[accounts.agy]
tool = "agy"

[work.general]
normal = ["codex-1/gpt-6-luna@medium", "agy/gemini-4-neon-medium"]

[work.frontend]
advanced = ["agy/gemini-4-neon-high"]
only = false                # true: espera antes que usar otro

[autonomy]
level = "L1"
size = "auto"               # auto: mide cada petición; full: siempre el proceso completo

[limits]
max_parallel = 3            # agentes a la vez, en total
max_budget_usd = 10         # por trabajo; solo cuentan las cuentas de API
max_tasks = 8               # tareas de un plan, como máximo
max_file_mb = 5             # un archivo mayor no entra en Git
max_diff_chars = 60000      # lo que un revisor lee de los cambios; el resto lo abre como archivos
max_replans = 3             # veces que se rehace el plan si algo de él resulta imposible. 0: nunca, decides tú

[critic]
mode = "final"              # off, final o task
rounds = 2                  # correcciones como máximo tras las revisiones de cada tarea. Para un solo trabajo: flk run --rounds 4

[context]
learn = true                # al cerrar un trabajo, propone reglas a partir de lo que corregiste
fresh_above = 0             # tokens. Si la conversación es más larga, la corrección empieza otra con un resumen. 0: nunca

[packs]
frontend = "full"
```

Un proyecto puede ajustar lo suyo en un `flock.toml` en su raíz. Lo más útil es lo que se comprueba siempre:

```toml
[verify]
commands = [["npm", "test"], ["npm", "run", "lint"]]
setup = [["npm", "ci"]]     # si no se pone, Flock instala las dependencias de Node por su cuenta
```

Si el proyecto tiene skills propias en `.claude/skills`, actívalas ahí también:

```toml
[context]
skills = true               # por defecto, false
```

Sin eso, los agentes de Claude Code no pueden usar por su cuenta las skills instaladas, ni las del proyecto ni las del equipo. La lista de todas ellas se carga
en cada conversación, y con muchas instaladas son miles de tokens. No afecta a los packs de Flock ni a tu `CLAUDE.md`. Al activarlas vuelven también las del
equipo. `Workflow` y `ReportFindings`, dos herramientas de Claude Code que Flock no necesita, siguen quitadas.

Ese archivo no puede añadir cuentas ni activar `bypass`. Tampoco puede debilitar lo que tú hayas escrito en `~/.flock/config.toml`: ni dar más permisos, ni
subir el nivel de autonomía o el presupuesto, ni sacar las comprobaciones de Docker, ni encender el bus si lo tienes en `false`. Hacerlo más estricto sí puede.

`fresh_above` viene apagado porque pocas veces ahorra. Con conversaciones de unos 270 000 tokens en Gemini y la misma corrección, dos veces con
cada método, empezar otra costó un 49% más que seguir: lo que ya está en caché cuesta una vigésima parte, y el agente nuevo tiene que leer otra
vez los archivos. Según nuestros cálculos, compensa con correcciones largas, de más de unas diez llamadas al modelo.

### Qué hace cada permiso

| Permiso | Codex y Antigravity | Claude Code y Grok | Copilot | OpenCode |
|---|---|---|---|---|
| `auto` | Su revisión automática | Su revisión automática | Escribe en su carpeta; un juez revisa los comandos | Sin revisión: ejecuta comandos en su carpeta |
| `sandbox` | Aislado por la CLI | Claude solo edita; Grok, aislado | Comandos aislados | Igual que `auto` |
| `bypass` | Todo permitido | Todo permitido | Todo permitido | Todo permitido |

En Claude Code, el planificador, los revisores y todos los agentes con `sandbox` no usan el `.claude/settings.json` del proyecto, porque sus hooks son órdenes
que se ejecutarían sin preguntar. Con `sandbox` tampoco ven las skills del proyecto. Su `CLAUDE.md` y tus propios ajustes sí cuentan.

Sin terminal interactiva, por ejemplo en un script: `flk config --yes` acepta lo que detecte.
