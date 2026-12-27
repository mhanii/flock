# Flock

Convierte un objetivo en software probado usando las suscripciones que ya tienes. Flock reparte el trabajo entre agentes de
distintos proveedores, los coordina y comprueba el resultado con código antes de enseñártelo.

![Panel de Flock: la lista de proyectos, una pregunta pendiente, los carriles de cuatro agentes y la cuota de cada cuenta](docs/panel.png)

- **Tú eliges quién hace qué.** Tu mejor modelo de diseño para el frontend difícil, uno barato para las pruebas. Flock respeta tu
  orden y solo lo cambia cuando falta cuota o algo falla, y dice por qué.
- **Tus cuentas, con sus límites.** Lee la cuota de cada suscripción sin gastar tokens y no empieza trabajo en una que haya
  llegado al tope que pongas.
- **Trabajo en paralelo que encaja.** Cada agente tiene su carpeta y su rama. Lo que pasa las comprobaciones se integra y se
  prueba junto. Solo tú fusionas.
- **Ves a cada agente trabajar.** Una ventana con un recuadro por agente, con su rol, donde también puedes escribirle.
- **Coordinación sin gastar.** Un programa lleva el orden, los reintentos y las esperas, no otro agente.
- **Interfaces con identidad.** Un pack opcional da una dirección visual propia a cada proyecto y rechaza el aspecto de plantilla.

## Empezar

Necesitas Git, Python 3.11 o posterior y al menos una CLI de agentes con la sesión iniciada.

```powershell
.\install.ps1      # Windows
```

```bash
./install.sh       # Linux o WSL
```

Cuatro preguntas después:

```bash
flk run "una API de reservas con pruebas"
flk dashboard
flk merge
```

Y para cambiar cualquier cosa, `flk config`. Si quieres verlo antes sin gastar nada: `python examples/demo.py`.

## Documentación

| Página | Para |
|---|---|
| [Empezar](docs/empezar.md) | Instalar y hacer tu primer proyecto, paso a paso |
| [Configurar](docs/configurar.md) | Cuentas, cuánto gasta cada una y qué modelo hace cada cosa |
| [Referencia](docs/referencia.md) | Todas las órdenes y todos los ajustes, con su valor por defecto |
| [Cómo funciona](docs/como-funciona.md) | Todos los mecanismos, con diagramas, y por qué son así |
| [Problemas](docs/problemas.md) | Qué significa cada aviso y cómo se arregla |
| [Contrato](docs/CONTRACT.md) | Las reglas entre las partes, para quien quiera tocar el código |

## Un resultado

"Biblioteca de barrio", hecha por Codex y Antigravity a la vez: servidor, base de datos, web y pruebas en 20 minutos. La revisión
de las capturas encontró un error que rompía el catálogo y que las pruebas no veían.

![Mostrador de la biblioteca, con un préstamo atrasado destacado](docs/ejemplo-biblioteca.png)

## Estado

Versión 0.1. Codex y Antigravity están probados de verdad en Windows 11, y Claude Code en Fedora 43. En Ubuntu 24.04 sobre WSL2 están probados la
instalación, el menú, el navegador y toda la suite, pero todavía no con agentes reales. macOS no está soportado.

Grok, OpenCode y Copilot son experimentales. Sus programas auténticos pasan las pruebas en Windows y Ubuntu con un
modelo de imitación: escriben, reanudan la conversación, respetan el modo de solo lectura e informan del uso. Falta verlos con un
modelo de verdad.

El bus entre ordenadores por GitHub Issues existe, está apagado (`github.enabled`) y necesita `gh`. Úsalo solo con un
repositorio privado.

Los agentes ejecutan comandos en tu equipo con tu usuario. Lee [qué no hace](docs/como-funciona.md#qué-no-hace) antes de
usarlo con algo importante.

## Desarrollo

```bash
python -m unittest discover -s tests -t .   # sin dependencias y sin tokens
```

`scripts/`, `.claude/` y `AGENTS.md` son de [teamwork](https://github.com/mhanii/teamwork), que usamos para coordinarnos entre
equipos mientras desarrollamos. Flock no los necesita.

Avisos de terceros en [NOTICE.md](NOTICE.md). Licencia MIT.
