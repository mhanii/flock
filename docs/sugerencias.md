# Sugerencias pendientes de decidir

Salen del repaso del 26-12-2026, hecho mientras Flock construía una web de verdad. Nada de esto está hecho: son decisiones vuestras.

| Sugerencia | Por qué | Coste |
|---|---|---|
| Partir `flock/control/engine.py` | Tiene más de 1.200 líneas: planifica, reparte, comprueba, integra y cierra. Es lo más difícil de cambiar sin romper algo | Medio. Toca código de los dos |
| Que el agente que corrige pueda seguir una vuelta a medias tras una actualización | Hoy el supervisor espera a que acabe toda la vuelta, que puede durar una hora | Medio |
| Guardar los minutos y las vueltas de cada tipo de trabajo, y enseñarlos antes de empezar | «Un cambio así suele tardar 12 minutos» ayuda a decidir el tamaño | Bajo |
| Revisar con un modelo de otra empresa cuando haya cuenta | Quien escribe y quien revisa son hoy el mismo modelo, y comparten puntos ciegos | Solo configuración: `flk prefer revisar` |
| Probar en Linux y macOS lo añadido desde `jani/motion-v3` | Todo se ha comprobado en Windows 11 | Bajo |
| Medir si repartir un prototipo en varios archivos lo hace más rápido | En la primera vuelta no se notó. Hacen falta más para saberlo | Bajo |
| Decidir el texto de [la propuesta de contrato](propuesta-contrato.md) | Cola, pausa, tamaños y reglas que se pueden ignorar aún no están en el contrato | Una conversación |
