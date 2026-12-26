# Problemas

Empieza siempre por aquí. Comprueba cuentas, sesiones, navegador y proyecto, y dice qué orden arregla cada cosa:

```bash
flk doctor
```

## Instalación

**No se reconoce `flk`.** Abre una terminal nueva: las que ya estaban abiertas no ven el cambio.

**Falta Python o es antiguo.** Hace falta 3.11 o posterior. En Windows: `winget install Python.Python.3.12`.

**En WSL usa programas de Windows.** Flock los ignora a propósito, porque no funcionan bien con archivos de Linux. Instala Node y
las CLIs dentro de Linux, e inicia sesión allí: no comparte cuentas con Windows.

## Cuentas

**No aparece mi cuenta.** Flock solo ve CLIs instaladas y con la sesión iniciada. Entra en `flk config cuentas`, "Añadir una
cuenta".

**"No puede trabajar" o "not logged in".** La sesión ha caducado. `flk accounts login` y el nombre de la cuenta.

**Una segunda cuenta de Antigravity pide entrar otra vez, o muestra la cuota de la primera.** Flock separa las sesiones con un ajuste
interno de `agy` que Google no documenta y que una actualización podría cambiar. Prueba `flk accounts login agy-2`; si sigue igual,
desactívala con `flk accounts disable agy-2` y avísanos.

**"No se completó el inicio de sesión".** Cerraste el navegador o pasó el tiempo de espera. La cuenta no se añade a medias: repite la
orden y termina de entrar.

**"Es la misma cuenta que...".** Has entrado con una cuenta que Flock ya usa con otro nombre, y las dos gastarían la misma cuota.
Repite `flk accounts login` y elige otra en el navegador.

**"No ofrece el modelo".** Cada cuenta tiene los modelos de su plan. Flock pasa a la siguiente de tu lista. Mira los de cada una con
`flk models` y corrige tu orden con `flk prefer`, que avisa si pides uno que no está.

**Una cuenta no se usa nunca.** Mira `flk quota` y `flk prefer`. Suele ser que ha llegado a su tope o que está al final de tu
orden. Si no aparece en ninguna lista, añádela en `flk config preferencias`.

**"Pausada por el proveedor".** Ha respondido que no hay más cuota. Vuelve sola a la hora indicada.

## Durante el trabajo

**"Espera cuota".** Ninguna de las cuentas que has elegido puede ahora. Espera, sube el tope en `flk config cuentas`, o permite
otras quitando "espera" en `flk config preferencias`.

**"El supervisor está parado".** `flk resume`. No se pierde nada.

**He cancelado un trabajo sin querer.** `flk resume` lo reabre donde estaba, mientras no hayas borrado sus ramas con `flk clean`.

**"Repite el mismo error 3 veces".** El agente no sabe seguir. Una pista concreta suele bastar:

```bash
flk logs api --checks
flk answer "la fecha llega como texto, conviértela antes de comparar"
```

**"Fuera del scope de la tarea".** Ha tocado archivos de otra tarea. Se le pide que lo deshaga; no tienes que hacer nada salvo que
insista.

**"Ha roto una regla de seguridad".** Ha escrito una credencial, o ha tocado `docs/CONTRACT.md`. No se ha guardado en Git. Al
confirmar con `flk ack`, el agente recibe el aviso y lo corrige. Si la credencial es real, cámbiala.

**Un agente va por mal camino.** `flk send` con `--urgent` para corregirlo, o `flk cancel` para dejarlo.

**Una comprobación sale "omitida".** El motivo está al lado. En interfaces suele ser que falta el navegador
(`flk pack install frontend`) o que la página aún no se puede abrir; en ese caso se revisa al final.

**No se abre la ventana de los agentes.** `flk doctor` dice por qué. En Windows hace falta Windows Terminal
(`winget install Microsoft.WindowsTerminal`) y en Linux, `tmux`. Sin ella todo funciona igual: `flk watch`, o `flk view` y el nombre de un agente.

## Navegador del pack de interfaces

**"Hace falta Node.js 20 o posterior".** Los repositorios de algunas distribuciones traen uno más antiguo. Instálalo desde
[nodejs.org](https://nodejs.org).

**"A tu sistema le faltan librerías".** Solo en Linux. El mensaje incluye la orden exacta, con `sudo`. Después repite
`flk pack install frontend`.

## Al terminar

**"Tienes cambios sin guardar en archivos que se van a fusionar".** Haz commit de los tuyos y repite `flk merge`.

**"Conflicto con cambios nuevos".** Tu rama ha cambiado desde que empezó el trabajo. No se ha tocado nada. El trabajo sigue en la
rama que indica `flk status`; fusiónala con Git cuando te convenga.

**Quedan carpetas o ramas.** `flk clean` las borra, y pregunta antes de eliminar trabajo sin fusionar. `flk clean --all` borra las carpetas de los
trabajos cerrados de todos tus proyectos y conserva las ramas.

## Pedir ayuda

Incluye la salida de `flk doctor` y, si hubo un error interno, `.flock/last-error.txt`. Revisa antes que no contengan nada
privado.
