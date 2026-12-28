# Cómo funciona

La idea de Flock cabe en una frase: **los modelos escriben código y un programa los coordina**. Pedirle a un modelo que decida
quién va después, si algo pasó las pruebas o cuándo reintentar cuesta dinero y a veces sale mal. Un programa lo hace gratis y
siempre igual.

```mermaid
flowchart TD
    Goal["Tu objetivo"] --> Plan["Plan: una llamada a un modelo"]
    Plan --> You{"Lo apruebas"}
    You -->|cambios| Plan
    You --> Sup["Supervisor: reparte y vigila"]
    Sup --> A["Agente A en su carpeta"]
    Sup --> B["Agente B en su carpeta"]
    A <-->|mensajes| Mail["Buzón"]
    B <-->|mensajes| Mail
    A --> Checks["Comprobaciones"]
    B --> Checks
    Checks -->|falla| Sup
    Checks -->|pasa| Join["Rama común, probada en conjunto"]
    Join --> Review["Revisión de otro modelo"]
    Review -->|hallazgos| Sup
    Review --> Merge["Fusionas tú"]
```

## 1. El plan

Un modelo recibe tu objetivo, un mapa del proyecto (archivos y funciones principales) y qué herramientas hay instaladas.
Solo puede leer. Responde con tareas, y cada una dice:

- qué hay que hacer;
- qué archivos puede tocar;
- de qué tareas depende;
- con qué comando se demuestra;
- de qué tipo es, si es avanzada y qué rol le va.

Aparte van los acuerdos: los nombres, rutas y formatos que comparten varias tareas, y quién hace cada uno. Los apruebas con el plan, los leen
todos los agentes y la revisión final comprueba que se cumplen.

El código lo revisa antes de enseñártelo. Rechaza dependencias en círculo y comandos imposibles, y si dos tareas en paralelo
tocarían el mismo archivo, pone una detrás de la otra.

**Si un acuerdo resulta imposible**, el agente que lo descubre se lo dice al planificador, en vez de arreglarlo cada uno a su manera. Los demás
paran, lo que ya estaba terminado se comprueba y se une, y el planificador rehace solo lo que queda. Quien estaba a medias conserva sus archivos
y su conversación. En los niveles en los que apruebas el plan, apruebas también el cambio: ves por qué se rehace, qué se conserva y qué cambia.
Se rehace tres veces como mucho por trabajo (`max_replans`). Después decides tú, o en `L3` esa tarea se da por fallida.

**Por qué así.** Planificar bien una vez evita que los agentes se pregunten cosas. Si el formato de la API está en el plan, quien
hace la web y quien hace el servidor pueden trabajar a la vez.

## 2. El supervisor

Es un programa en segundo plano, uno por proyecto. Mira qué tareas pueden empezar, lanza a los agentes y decide el paso
siguiente. Todo lo que sabe está en `.flock/flock.db`, dentro del proyecto.

Si se cierra, por un reinicio o un corte de luz, sus agentes se cierran con él. `flk resume` abre otro que lee la base de datos,
recupera las conversaciones y sigue. Lo que ya estaba escrito en las carpetas no se pierde.

Puedes tener varios Flocks a la vez, cada uno en su proyecto. Comparten tus cuentas: el límite de agentes de cada una vale para todos juntos. Dentro de un
mismo proyecto los trabajos van de uno en uno, y los siguientes esperan en cola y empiezan solos sobre el resultado del anterior.

## 3. Elegir quién trabaja

```mermaid
flowchart LR
    Task["Tarea: frontend avanzado"] --> List["Tu lista para ese trabajo"]
    List --> Q{"¿Cuota, hueco y sesión?"}
    Q -->|sí| Go["Trabaja"]
    Q -->|no| Next["Siguiente de la lista"]
    Next --> Q
    Next -->|se acaba| General["Lista general"]
    General --> Q
```

- La **cuota** se pregunta a cada CLI cada cinco minutos, sin gastar tokens. Algunos planes separan sus límites por familia de
  modelos, y Flock los cuenta por separado.
- Si un proveedor responde "límite alcanzado", esa cuenta se pausa hasta la hora que indique y la tarea pasa a otra, sobre el
  trabajo a medias.
- Mientras un agente corrige su propio trabajo se queda en la misma cuenta, porque su conversación ya conoce el código. Cambia
  si tú elegiste a otro para lo avanzado.

Cómo elegir el orden: [Configurar](configurar.md#quién-hace-qué).

## 4. Cada agente en su carpeta

Flock usa `git worktree`: cada agente tiene una copia del proyecto en `~/.flock/worktrees` y su propia rama. No se pisan, y tu
carpeta no cambia mientras trabajan. Cuando una tarea depende de otra, su copia ya incluye ese trabajo terminado.

El agente no hace commits. Los hace Flock, uno por tarea, cuando el trabajo ha pasado las comprobaciones. Así una contraseña que
se cuele en un archivo nunca llega al historial.

## 5. Hablar entre agentes

Un agente no llama a otro. Termina su turno con una respuesta en un formato fijo:

| Estado | Significa |
|---|---|
| `done` | He terminado, compruébalo |
| `waiting` | Necesito la respuesta de otro agente |
| `question` | Esto lo tiene que decidir una persona |
| `blocked` | Algo externo lo hace imposible |

Junto al estado van los mensajes para otros. El supervisor los guarda y los entrega todos juntos en el siguiente turno del
destinatario. Un ejemplo real, de la prueba de la biblioteca:

```text
web → datos:  ¿Qué nombre exacto tiene el campo que indica los días de retraso de un préstamo?
datos → web:  El campo exacto es `dias_retraso` en ambos objetos.
```

- **Esperar no gasta nada.** El agente que espera no está abierto: su conversación se reanuda cuando llega la respuesta.
- **Un mensaje urgente tuyo** corta el turno y reanuda la misma conversación con tu indicación.
- **No se quedan charlando.** A la segunda ida y vuelta sin decisión, Flock cierra el hilo. Si todos esperan a otro, pide a uno
  que decida.
- **Un "no puedo" se comprueba.** Los modelos baratos a veces paran antes de acabar. Mientras los archivos avancen, Flock les
  pide que sigan; si no avanzan, te pregunta.

## 6. Comprobar

De lo más barato a lo más caro. Al primer fallo se para.

| Paso | Mira | Tokens |
|---|---|---|
| Guardas | Credenciales, datos personales, acentos rotos, archivos enormes o fuera de su zona | 0 |
| Verificación | Los comandos de la tarea y los que exija el proyecto | 0 |
| Pack | En interfaces: código con aspecto de plantilla, errores en el navegador, contraste, móvil | 0 |
| Integración | Que siga funcionando junto con lo demás | 0 |
| Revisión visual | Un modelo mira las capturas | pocos |
| Revisión final | Otro modelo lee todos los cambios | pocos |

Las comprobaciones las ejecuta Flock, no el agente, así que decir "funciona" no basta. Si una página no se puede abrir hasta
que otra tarea haga el servidor, se revisa al final, con todo junto.

La **revisión final** trabaja sobre copias en una carpeta temporal y no puede cambiar nada. Mejor si es de otro proveedor: no
comparte los mismos puntos ciegos. Si falla o responde algo ilegible, no cuenta como aprobado.

### Interfaces: decidir, construir y mirar

Con el pack de interfaces, lo que pides manda sobre cualquier regla de estilo. El camino es este:

```mermaid
flowchart LR
    Ask["Tu petición"] --> Dir["Director: 3 direcciones"]
    Refs["Webs reales y tus referencias"] --> Dir
    Taste["Taste: composiciones acabadas"] --> Dir
    Dir --> Proto["2 prototipos vivos"]
    Proto --> You{"Los pruebas y eliges"}
    You -->|cambios| Dir
    You --> Design["DESIGN.md y el prototipo"]
    Design --> Build["El agente construye y mira su página"]
    Build --> Check["Navegador: errores, móvil y animación"]
    Check --> Review["Revisores: aspecto, movimiento y ojos nuevos"]
    Review -->|cambios| Build
```

- El director decide también la **ambición**. Una herramienta interna busca claridad; una presentación lleva un momento estrella y una
  historia contada con movimiento.
- **Eliges probando, no leyendo.** Si la web debe impresionar, dos agentes construyen a la vez la primera pantalla y el paso a otras secciones, cada uno con
  una dirección. Los abres en el navegador, y el elegido es el código del que parte la web. En `L2` y `L3` no hay nadie que elija, así que no se hacen.
- **Tus palabras llegan enteras** al director, al agente y a los revisores, y mandan sobre el resumen del planificador.
- El código corrige el contraste, comprueba que las fuentes existen y rechaza tres opciones parecidas o repetidas de tus últimos proyectos.
- Cada animación de `DESIGN.md` tiene nombre, disparador y duración. Se fotografía en ocho momentos, en escritorio y móvil, y se mide: si no
  existe, tapa un texto al terminar o se rompe con dos clics seguidos, no pasa. Lo que debe responder al ratón se compara con y sin ratón: si la imagen es la
  misma, no pasa. Si se mueve tanto por sí misma que no se puede saber, lo dice en vez de inventar un fallo.
- Las capturas se hacen con la animación en marcha, también en una pantalla de 1920 px. En una web que debe impresionar no pasan los enlaces repetidos en la
  misma pantalla ni una columna estrecha entre dos márgenes vacíos.
- **Construye una sola voz.** El director pone la idea, las palabras y la paleta. Taste compone las páginas que presentan algo, Impeccable las pantallas de
  trabajo, Emil Kowalski dice cómo se mueven las cosas, y GSAP y Three.js cómo se usan. Son las skills originales, sin cambios.
- **Lideran tres skills como mucho.** Con más a la vez, un agente sigue la que no toca. El código elige cuáles según tu diseño; las demás quedan a mano.
- **Revisan varias.** El navegador mide, el detector de Impeccable busca marcas de plantilla, un modelo juzga el aspecto y otro solo el movimiento. Si debe
  impresionar, un tercero mira con **ojos nuevos**: no recibe `DESIGN.md`, solo lo que pediste, y compara con webs que la gente admira. El agente
  recibe todos los hallazgos juntos y corrige una vez.
- En proyectos React puede tomar piezas sueltas de bibliotecas gratuitas, tres como mucho según lo que hagas, y vestirlas con tu diseño.
- Cada tarea visual recibe como mucho unos 9.700 caracteres del pack, y 14.400 si debe impresionar, más tus palabras. Las skills van en archivos: el agente lee al
  empezar tres como mucho y abre las demás solo si las necesita.

## 7. Corregir

Un fallo vuelve a quien lo hizo, resumido: el error y las líneas útiles, no todo el registro. Reanuda su conversación, y el
intento usa tu modelo para lo avanzado o más esfuerzo.

Si el mismo error se repite tres veces, o se agotan cuatro intentos, Flock para esa tarea y te pregunta. Puedes darle una pista,
saltarla o parar. En un prototipo no te pregunta: si una comprobación repite lo mismo después de corregirlo, puede equivocarse ella, así que deja de bloquear y
te lo cuenta. Se enseña la mejor versión, no la última. Los hallazgos de la revisión final se reparten: cada uno a quien escribió ese archivo. Lo corregido se vuelve a revisar, hasta el límite de
vueltas; si aún queda algo, te lo dice antes de fusionar.

Si una cuenta se queda sin cuota a medias, otra sigue en la misma carpeta y recibe un resumen de lo último que hizo la anterior.

Una credencial o un cambio en `docs/CONTRACT.md` son distintos: abren una alerta, no llegan a Git y no empieza ningún agente nuevo
hasta que la confirmes con `flk ack`.

## 8. Terminar

Todo se reúne en una rama aparte, donde se ha probado en conjunto. `flk merge` la lleva a la tuya. Si tienes cambios sin guardar
en los mismos archivos, o si hay un conflicto, no toca nada y te lo dice.

## 9. Aprender de lo que corriges

Al cerrar un trabajo, Flock reúne lo que dijiste para cambiar el resultado y lo que retocaste a mano en los archivos del trabajo anterior. Si no hubo
correcciones, no gasta nada. Si las hubo, un modelo propone una regla con su motivo, dos como mucho, y tú decides: `guardar`, `no guardar` o escribirla con
tus palabras. Sin tu sí no se guarda ninguna.

- **Mejor una comprobación que una frase.** Si el fallo se ve en una línea de un archivo, la regla lleva un patrón que comprueba el código, sin gastar tokens.
  Antes de proponértelo se prueba: debe encontrar lo que rechazaste y dejar pasar lo que aceptaste. Si no, la regla se queda en frase.
- **Las reciben todos:** quien planifica, quien propone el diseño, los agentes y la revisión final.
- **Tu petición manda.** Si un agente insiste tras dos avisos, quizá porque esta vez has pedido otra cosa, la regla deja de bloquear y te lo dice antes de fusionar.
- **Son diez como máximo.** Una lista larga empeora a los agentes. Se guardan en `.flock`, dentro del proyecto y fuera de Git.

```bash
flk learn             # las reglas y las propuestas que esperan
flk learn now         # mira ya el último trabajo, con lo que has cambiado a mano desde que lo fusionaste
flk learn remove 2
```

Para apagarlo: `learn = false` en `[context]`.

## Dónde se ahorra

| Mecanismo | Por qué ahorra |
|---|---|
| Coordina un programa | Ordenar, esperar, reintentar e integrar no usan modelos |
| Reanudar conversaciones | Una corrección envía solo lo nuevo; casi toda la entrada sale de la caché del proveedor |
| Instrucciones siempre iguales al principio | Los proveedores cobran menos por lo que ya tienen en caché |
| Contexto justo | El mapa del proyecto da prioridad a los archivos de la tarea, y los registros se resumen |
| Empezar por lo normal | El modelo caro entra en lo que marcas como avanzado o cuando algo falla |
| Comprobaciones gratis primero | Un modelo no revisa nada que un programa ya sabe que está mal |

La prueba de la biblioteca, con tres tareas, una revisión y varias interrupciones provocadas, duró 20 minutos. Usó 5,1 millones
de tokens de entrada, el 90% en caché, y 121 000 de salida. Ese número crece con cada acción del agente, porque vuelve a leer su
conversación, así que lo que importa es la parte que no está en caché.

En un portfolio hecho con Gemini, 1291 llamadas al modelo, el gasto fue: 48% lo que escribe y piensa, 28% lo que lee sin caché y 24% lo que
vuelve a leer. Las cuentas de Antigravity gastan cuota en esa misma proporción: se midió con tres mezclas distintas y siempre coincidió con el precio de la API.

## Qué no hace

- **No aísla a los agentes del todo.** Trabajan en tu equipo con tu usuario, con los límites de su propia CLI. Docker, si lo
  activas, solo aísla las comprobaciones.
- **No garantiza que el código sea correcto.** Garantiza que pasó lo que se comprobó. Lee los cambios importantes.
- **No fusiona solo.** Ni siquiera en `L3`.

Las reglas exactas entre las partes del programa están en el [contrato](CONTRACT.md).
