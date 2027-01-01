# Spyhop para Windows · Codex

Kanban para sesiones locales y de Codex Cloud. El tablero usa títulos nativos y muestra si Codex está trabajando, necesita una respuesta o ha terminado un turno. La ventana se abre en un perfil de Edge propio y el icono de la bandeja muestra las solicitudes de intervención.

## Ejecutable portátil

Descarga el artefacto **Spyhop-Windows-x64** del flujo **Windows preview**, extrae `Spyhop.exe` y ábrelo con doble clic. El ejecutable incluye Python y el conector de Codex Cloud. Usa el runtime WebView2 de Windows para dibujar el Kanban en su propia ventana. La interfaz consulta los estados mediante un puente interno.

Activa **Mostrar Codex Cloud** en la ventana para incluir las sesiones de la cuenta seleccionada en Codex CLI. El archivo `Spyhop.exe.sha256` permite comprobar la descarga con `Get-FileHash .\Spyhop.exe`.

Haz clic en una tarjeta local para abrir el chat en Codex Desktop. Windows usa la aplicación asociada a los enlaces `codex://`. Las tarjetas de Cloud permiten abrir el chat si Spyhop encuentra el mismo hilo en el historial local. El enlace de escritorio documentado se aplica a chats locales. [Enlaces directos de Codex](https://developers.openai.com/codex/app/commands/#chats)

Para compilarlo en Windows:

```powershell
python -m pip install -r windows\requirements-portable.txt
.\windows\build-portable.ps1
```

El ejecutable queda en `dist\Spyhop.exe`.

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

- **Necesitan respuesta** y **En marcha** usan los estados en vivo del App Server existente cuando están disponibles. El CLI `codex` debe estar en `PATH` y la sesión debe estar cargada en el daemon local compartido. Spyhop se conecta mediante `codex app-server proxy` y consulta únicamente metadatos de los hilos.
- **Turno abierto · proceso activo** aparece en **En marcha** si hay un turno abierto en el historial y un proceso de Codex de Windows que ya existía cuando empezó el turno sigue teniendo el registro abierto. Las solicitudes de aprobación o respuesta se detectan a través del App Server.
- **Turno terminado** e **Interrumpida** usan los registros explícitos del último turno. «Turno terminado» indica que acabó esa respuesta.
- **Inactivas** recoge las sesiones que Codex identifica como inactivas. **Sin verificar** muestra los chats para los que Spyhop no dispone de un estado confirmado y explica qué señal falta en cada tarjeta. Si Codex Desktop o una CLI usa un App Server independiente, sus solicitudes en vivo se atienden desde el cliente original.
- **Sin título** aparece cuando Codex no proporciona un nombre descriptivo. Si el mismo chat de Cloud tiene un nombre en el historial local, Spyhop lo usa.
- Cada tarjeta muestra el modelo y el esfuerzo de razonamiento que Codex comunica o guarda en el historial. El rayo identifica un ajuste rápido confirmado por el registro del hilo. El listado de Codex Cloud proporciona modelo y esfuerzo cuando están disponibles.

## Codex Cloud

1. Instala el componente de Cloud con `py -3 -m pip install -r windows\requirements-cloud.txt` desde la raíz del fork.
2. Usa una sesión de Codex CLI iniciada con ChatGPT que tenga una cuenta seleccionada y el archivo de credenciales local de Codex en el directorio configurado.
3. En el menú de la bandeja, activa **Mostrar sesiones de Codex Cloud**.

Spyhop enumera las sesiones de la cuenta autenticada y muestra las remotas con la etiqueta **Nube**. La consulta incluye las sesiones activas y los turnos recientes. El encabezado indica cuándo el listado es parcial y distingue los problemas de inicio de sesión, permisos, red, tiempo de espera y compatibilidad del servicio. Con `windows\spyhop.cmd doctor cloud` puedes comprobar la conexión sin abrir el tablero ni mostrar los títulos.

La integración de Cloud es experimental y usa el servicio de lectura que implementa el cliente de [Codex Cloud](https://github.com/openai/codex/blob/main/codex-rs/cloud-client/src/discovery.rs). La versión actual admite el inicio de sesión de Codex respaldado por su propio archivo local. La renovación de la sesión corresponde a Codex CLI.

## Privacidad

Spyhop conserva en memoria los metadatos usados por el tablero. El servidor escucha exclusivamente en la interfaz de loopback y su API es de lectura. Con Cloud activado, Spyhop presenta la sesión de Codex únicamente al servicio de Codex Cloud por TLS y consulta el listado y el estado de los turnos. Las vistas previas recibidas se descartan. El tablero funciona sin claves de modelos ni resúmenes externos.

## Pruebas

```powershell
cd windows\tests
python -X utf8 -m unittest test_codex_cloud test_codex_kanban test_app_sessions test_windows
```
