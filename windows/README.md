# Spyhop para Windows · Codex

Kanban para sesiones de Codex en este equipo. El tablero usa títulos nativos y muestra si Codex está trabajando, necesita una respuesta o ha terminado un turno. La ventana se abre en un perfil de Edge propio y el icono de la bandeja muestra las solicitudes de intervención.

## Abrir el tablero

Necesitas Windows 10 u 11 y Python 3.9 o posterior. Desde la raíz del fork:

```powershell
.\windows\spyhop.cmd
```

- `windows\spyhop.cmd install` añade accesos directos al escritorio y a Inicio.
- `windows\spyhop.cmd doctor` muestra el recuento local de sesiones recientes.
- `windows\spyhop.cmd uninstall` quita los accesos directos y desactiva el inicio automático.
- El menú de la bandeja permite abrir el panel compacto, volver al tablero, activar el inicio con Windows y salir de Spyhop.

Al actualizar desde el port anterior, cierra su monitor y su icono de bandeja antes de abrir esta versión. El tablero actual usa `http://127.0.0.1:47614/`.

## Títulos y estados

Spyhop lee en modo de solo lectura el índice y los registros de `%USERPROFILE%\.codex`. Si tienes configurado `CODEX_HOME`, lee ese directorio. En el tablero, las sesiones en vivo se combinan con el historial local de las últimas 12 horas. Las sesiones archivadas y los subagentes identificados quedan fuera de las tarjetas principales.

- **Necesitan respuesta** y **En marcha** usan los estados en vivo del App Server existente. El CLI `codex` debe estar en `PATH` y la sesión debe estar cargada en el daemon local compartido. Spyhop se conecta mediante `codex app-server proxy` y consulta únicamente metadatos de los hilos.
- **Turno terminado** e **Interrumpida** usan los registros explícitos del último turno. «Turno terminado» indica que acabó esa respuesta.
- **Sin verificar** indica que el registro no permite conocer el estado actual. Si Codex Desktop o una CLI usa un App Server independiente, sus conversaciones siguen apareciendo a partir del historial local y sus solicitudes en vivo se atienden desde el cliente original.

## Privacidad

Spyhop conserva en memoria los metadatos usados por el tablero. El servidor escucha exclusivamente en la interfaz de loopback y su API es de lectura. Los títulos salen de Codex y la aplicación usa solo los eventos de ciclo de vida de los turnos para interpretar el historial. Los mensajes, respuestas y argumentos de las herramientas quedan fuera de la API. El tablero funciona sin claves de modelos ni resúmenes externos.

## Pruebas

```powershell
cd windows\tests
python -X utf8 -m unittest test_codex_kanban test_app_sessions test_windows
```
