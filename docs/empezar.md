# Empezar

De no tener nada a tu primer proyecto. Si algo no sale como aquí, mira [Problemas](problemas.md).

## 1. Ten al menos un agente con la sesión iniciada

Flock no trae modelos: usa las CLIs de los que ya pagas.

| Herramienta | Instalar | Iniciar sesión |
|---|---|---|
| Codex | `npm install -g @openai/codex`, o la aplicación de escritorio en Windows | `codex login` |
| Antigravity | desde su web oficial | `agy login` |
| Claude Code | `npm install -g @anthropic-ai/claude-code` | `claude auth login` |
| Grok (experimental) | `npm install -g @xai-official/grok` | `grok login` |
| OpenCode (experimental) | `npm install -g @opencode/cli` (versión 2 o posterior) | `opencode auth login`, o sus modelos gratuitos |
| GitHub Copilot (experimental) | `npm install -g @github/copilot` | `copilot login` |

Con uno basta. Con dos de proveedores distintos, uno puede revisar lo que hace el otro.

## 2. Instala Flock

Necesitas Git y Python 3.11 o posterior.

```powershell
.\install.ps1
```

```bash
./install.sh
```

El primero es para Windows y el segundo para Linux o WSL. Ninguno pide permisos de administrador. Al terminar abren la
configuración. Cuando acabes, abre una terminal nueva: la que has usado para instalar puede no conocer todavía la orden `flk`.

## 3. Responde a cuatro preguntas

1. **Tus cuentas.** Flock muestra las que encuentra y cuánto llevas gastado. Marca las que puede usar.
2. **Quién hace el trabajo.** Ordena tus modelos con la barra espaciadora: el número que aparece es la prioridad. Después
   puedes elegir a alguien concreto para un tipo de trabajo, como tu mejor modelo de diseño para el frontend avanzado.
3. **Autonomía.** Cuánto quieres intervenir. Si dudas, deja la recomendada.
4. **Packs.** El de interfaces, si vas a hacer webs.

| Tecla | Hace |
|---|---|
| ↑ ↓ | mover |
| espacio | marcar, o añadir a la lista en orden |
| intro | elegir o continuar |
| esc | volver sin guardar |

Puedes aceptar todo con intro. Para cambiar algo más adelante: `flk config`.

## 4. Construye algo

En una carpeta nueva o en un proyecto que ya tengas:

```bash
flk run "una web para apuntar los gastos del piso compartido, con quién debe a quién"
```

Flock prepara un plan y te lo enseña:

```text
1. calculo: Reparto de gastos y saldos
   datos → codex-2/gpt-6-luna@medium
   archivos: gastos/calculo.py, tests/test_calculo.py
   verifica: python -m unittest tests.test_calculo
2. web: Página de gastos y deudas · pack frontend
   frontend avanzado → agy/gemini-4-neon-high
   archivos: gastos/static
```

Para cada tarea ves de qué tipo es, quién la haría ahora, qué puede tocar y cómo se demuestra que funciona. Puedes:

- aprobarlo;
- escribir qué cambiarías: "que la web y el cálculo vayan a la vez";
- corregir una tarea sin rehacer el plan: `flk change web --difficulty avanzado`.

## 5. Mira cómo va, o vete a otra cosa

Con el trabajo se abre una ventana con un recuadro por agente. Cada uno lleva su rol y enseña en directo lo que dice, los archivos que
toca y las comprobaciones que pasa:

![La ventana de los agentes: a la izquierda el equipo, a la derecha el planificador y tres agentes trabajando](ventana.png)

- **A la izquierda, el equipo.** Ahí respondes a las preguntas. Para escribir a un agente: `@web usa euros`.
- **En el recuadro de un agente**, lo que escribas le llega en su próximo turno. Con `!` delante, le interrumpes.
- **Ciérrala cuando quieras.** Es solo una vista: el trabajo sigue. `flk view` la abre otra vez, y `flk view web` sigue a un agente en esta
  terminal.

¿No la quieres? `flk run --no-gui "..."` para un trabajo, o apágala siempre en `flk config avanzado`.

Hay más formas de mirar:

```bash
flk dashboard   # panel en el navegador, con el proyecto de esta carpeta
flk status      # resumen en la terminal
flk watch       # en directo
```

En el panel también puedes empezar o poner en cola otro trabajo, pausar, continuar, ver los resultados y los trabajos anteriores, y cambiar de proyecto.

La dirección que abre `flk dashboard` sirve una vez y para un navegador, que se queda con el permiso hasta que cierres el panel. Así otra persona con cuenta en
tu ordenador no puede dar órdenes a tus agentes. Si la página te pide permiso, ejecuta `flk dashboard` otra vez.

Cerrar la terminal no para el trabajo. Si Flock te necesita, la pregunta te espera sin gastar nada.

Para hablar con un agente mientras trabaja:

```bash
flk send web "la moneda siempre en euros"
flk send web "para, usa una sola página" --urgent
```

El primero lo leerá en su próximo turno. El segundo lo interrumpe en el momento y conserva lo que llevaba hecho.

Y para llevar el ritmo:

```bash
flk pause       # nadie gasta más y nada se pierde
flk resume      # sigue donde estaba, o reabre el último trabajo si lo cancelaste
flk stop        # cancela
flk queue       # lo que espera a que termine el trabajo abierto
```

Un `flk run` con otro trabajo abierto en el mismo proyecto se pone en cola solo.

## 6. Quédate el resultado

Al final ves qué ha hecho cada agente. Tu rama sigue intacta hasta que digas:

```bash
flk diff        # todos los cambios
flk merge       # llévalos a tu rama
```

Si algo no te convence, dilo antes de fusionar. Vuelve a quien lo hizo:

```bash
flk answer "web: los números más grandes en el móvil"
```

## Siguiente

- [Configurar](configurar.md): cuentas, cantidades y quién hace qué.
- [Cómo funciona](como-funciona.md): qué pasa por dentro y por qué.
