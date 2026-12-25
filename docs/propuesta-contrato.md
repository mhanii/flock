# Propuesta de cambios al contrato

`docs/CONTRACT.md` solo lo edita una persona, con el acuerdo de Adán y mhanii. Este es el texto propuesto. Cuando esté decidido, se copia y se borra este archivo.

**Sección 3, después de "Un proceso por proyecto guarda todo en `.flock/flock.db`".**
> Un proyecto tiene un trabajo abierto como máximo. Los siguientes esperan en cola (`queued`) y empiezan en orden, sobre lo que tenga entonces la rama de la
> persona. `paused` detiene a los agentes sin perder nada. Un trabajo cancelado se puede reabrir mientras existan sus ramas.

**Sección 4, en la fila `blocker`.**
> Alerta para una persona. No empieza ningún agente nuevo **de ese trabajo** hasta que la confirme. Un trabajo cerrado no deja alertas.

**Sección 5.**
> Si varios revisores piden cambios en una tarea, el agente los recibe juntos y corrige una vez.

**Sección 7.**
> El límite de agentes a la vez de una cuenta (`max_parallel`) se cuenta entre todos los proyectos.

**Sección 8.**
> También un paso `direction`: un modelo propone opciones, el pack las valida, y en `L0` y `L1` la persona elige. Con `prototype`, el pack hace construir versiones
> pequeñas que se pueden probar, y lo que la persona responde vuelve entero a su autor las veces que quiera. Solo esperan las tareas de ese pack, y si el paso
> falla el trabajo sigue con `prepare`. Una revisión de un pack puede ver solo parte de las capturas (`images`), llevar documentos (`attach`) o juzgar a ciegas,
> sin los archivos del pack (`blind`). Las comprobaciones caras de un pack solo las responde la tarea a la que el plan se lo dio.

**Sección 1, tabla.** `flock/control`: "Supervisor, buzón, ramas, dirección, proyectos, panel, bus".

**Panel.** Uno para todos los proyectos. Escucha solo en este equipo. Los prototipos se sirven en otro puerto, porque su código es de un agente.
