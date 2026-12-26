# Propuesta de cambios al contrato

`docs/CONTRACT.md` solo lo edita una persona, con el acuerdo de Adán y mhanii. Este es el texto propuesto. Cuando esté decidido, se copia y se borra este archivo.

**Sección 3, después de "Un proceso por proyecto guarda todo en `.flock/flock.db`".**
> Un proyecto tiene un trabajo abierto como máximo. Los siguientes esperan en cola (`queued`) y empiezan en orden, sobre lo que tenga entonces la rama de la
> persona. `paused` detiene a los agentes sin perder nada. Un trabajo cancelado se puede reabrir mientras existan sus ramas.

**Sección 4, en la fila `blocker`.**
> Alerta para una persona. No empieza ningún agente nuevo **de ese trabajo** hasta que la confirme. Un trabajo cerrado no deja alertas.

**Sección 5.**
> Si varios revisores piden cambios en una tarea, el agente los recibe juntos y corrige una vez.

**Sección 5, al final.**
> Cada petición tiene un tamaño: `small` o `full`. Lo decide un modelo, se le dice a la persona y ella puede cambiarlo cuando quiera. Ante la duda, `full`. Un
> trabajo `small` tiene una sola tarea, sin plan ni dirección, y una revisión que solo pregunta si está hecho y si se ha roto algo. Las comprobaciones gratuitas y
> las de seguridad no cambian. Si crece, pasa a `full`.
> La persona puede pedir que se ignore una regla de un pack, solo de las que el pack declara en `optional_rules`.

**Sección 3, al final.**
> Si Flock se actualiza con un trabajo en marcha, el supervisor no empieza nada más, espera a que acabe lo que corre y deja su sitio a uno nuevo.

**Sección 7.**
> El límite de agentes a la vez de una cuenta (`max_parallel`) se cuenta entre todos los proyectos.

**Sección 8.**
> También un paso `direction`: un modelo propone opciones, el pack las valida, y en `L0` y `L1` la persona elige. Con `prototype`, el pack hace construir versiones
> pequeñas que se pueden probar, y lo que la persona responde vuelve entero a su autor las veces que quiera. Solo esperan las tareas de ese pack, y si el paso
> falla el trabajo sigue con `prepare`. Una revisión de un pack puede ver solo parte de las capturas (`images`), llevar documentos (`attach`) o juzgar a ciegas,
> sin los archivos del pack (`blind`). Las comprobaciones caras de un pack solo las responde la tarea a la que el plan se lo dio.

**Sección 1, tabla.** `flock/control`: "Supervisor, buzón, ramas, dirección, proyectos, panel, bus".

**Sección 3, al final.**
> Cada turno se anota al empezar (`chats`), con su registro. La ventana de los agentes solo lee: cerrarla no cambia nada. Lo que escribe la persona en
> ella pasa por los mismos mensajes que `flk send` y `flk answer`.

**Sección 6.**
> Lo que varias tareas deben acordar va en `interfaces`, en el plan (`plan.v2`). Lo leen todos los agentes y la revisión final.

**Sección 5.**
> Lo que se corrige tras la revisión final se vuelve a revisar, hasta el límite de vueltas.

**Panel.** Uno para todos los proyectos. Escucha solo en este equipo. Los prototipos se sirven en otro puerto, porque su código es de un agente.
