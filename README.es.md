# NetPicker — Enrutamiento dividido por aplicación y bloqueo de red en Windows (WFP)

[简体中文](README.md) | [English](README.en.md) | [日本語](README.ja.md) | [Deutsch](README.de.md) | [Français](README.fr.md) | **Español** | [Italiano](README.it.md) | [한국어](README.ko.md)

Una herramienta de enrutamiento dividido por aplicación y corte de internet para Windows, impulsada por un **controlador de kernel WFP (Windows Filtering Platform)**: vincula distintas aplicaciones a una tarjeta de red (NIC) de salida específica mientras las reglas se aplican en el kernel. Si la NIC de destino no está disponible, la aplicación queda **fail-closed** (bloqueada) y nunca recurre a la ruta predeterminada. La interfaz gráfica está construida con PySide6 + Qt Quick (tema oscuro `FluentWinUI3`). Es una alternativa de código abierto a ForceBindIP.

> Esta es una **compilación firmada con certificado de prueba**: el controlador no está firmado oficialmente ni certificado por WHQL de Microsoft, y está destinado únicamente a equipos personales o internos de prueba. Antes de la instalación se debe desactivar el Arranque seguro (Secure Boot) y habilitar la firma de pruebas de Windows. Consulta [Seguridad y limitaciones conocidas](#seguridad-y-limitaciones-conocidas).

## Contenido

- [Características](#características)
- [Capturas de pantalla](#capturas-de-pantalla)
- [Inicio rápido](#inicio-rápido)
- [Guía de uso](#guía-de-uso)
- [Configuración del entorno y ejecución desde el código fuente](#configuración-del-entorno-y-ejecución-desde-el-código-fuente)
- [Compilación y empaquetado](#compilación-y-empaquetado)
- [Estructura del repositorio](#estructura-del-repositorio)
- [Preguntas frecuentes](#preguntas-frecuentes)
- [Seguridad y limitaciones conocidas](#seguridad-y-limitaciones-conocidas)
- [Documentos relacionados](#documentos-relacionados)
- [Licencia](#licencia)

## Características

- **Enrutamiento dividido por aplicación a nivel de kernel**: `ALE_BIND_REDIRECT` + `ALE_CONNECT_REDIRECT` de WFP + bloqueo en `ALE_AUTH_CONNECT` + protección de salida. No se necesita proxy, retransmisión por loopback ni monitor residente. Tanto la reescritura de enlaces UDP como la reescritura de conexiones TCP se realizan en el kernel. Las reglas de ruta coinciden con la ruta canónica completa del ejecutable, por lo que un exe con el mismo nombre en otra carpeta no se ve afectado.
- **Corte de aplicaciones a nivel de kernel**: reglas estrictas con destino cero combinadas con `FwpsFlowAbort0` bloquean las nuevas conexiones y cierran de inmediato los flujos TCP/UDP establecidos.
- **Fail-closed por diseño**: cuando la NIC de destino está caída/deshabilitada, falta una familia de direcciones o la dirección local de un nuevo flujo no coincide con la de destino, solo se bloquea la aplicación vinculada. El tráfico nunca se filtra a la ruta predeterminada; las aplicaciones no vinculadas no se ven afectadas.
- **Agrupación automática de procesos relacionados**: al vincular o bloquear una aplicación principal se escanea recursivamente toda la raíz de instalación del producto en busca de actualizadores, auxiliares, servicios y procesos hijos (sin límite de 8; limitado solo por el presupuesto restante de 512 reglas; los binarios propiedad del sistema en %SystemRoot% nunca se añaden automáticamente); los procesos relacionados que aparecen después se completan automáticamente en tiempo de ejecución. Las filas se contraen de forma predeterminada como una etiqueta `N related` y se pueden expandir; los cambios de modo, las revinculaciones y las eliminaciones se aplican a todo el grupo, y las filas relacionadas individuales aún se pueden gestionar por separado.
- **Selector de aplicaciones**: el lado izquierdo lista las aplicaciones instaladas (resueltas a partir de los accesos directos del menú Inicio/escritorio) combinadas con las aplicaciones en ejecución, con búsqueda y filtros Todas/En ejecución/Instaladas, además de casillas de selección múltiple. El lado derecho muestra la bandeja de seleccionadas. Hay un diálogo de archivos nativo de Windows disponible para añadir cualquier `.exe`/`.lnk`.
- **Lista dividida por NIC**: la lista de enrutamiento dividido muestra solo las aplicaciones vinculadas a la NIC de destino seleccionada actualmente. Las aplicaciones vinculadas a otras NIC se ocultan con un contador visible; cambiar la NIC de destino no revincula las aplicaciones existentes.
- **Interfaz multilingüe**: cambia al instante entre chino simplificado / inglés / japonés / alemán / francés / español / italiano / coreano en Configuración → Idioma; la elección se guarda en `settings.json` y se conserva entre reinicios.
- **Supervisión en tiempo real**: tasas de subida/bajada por aplicación (TCP ESTATS con privilegios de administrador), tasa en tiempo real de la NIC y gráfico de 60 segundos, tráfico acumulado por NIC (se puede restablecer y se conserva entre reinicios) y lista de conexiones activas.
- **Bandeja e inicio automático**: instancia única, reglas persistentes cargadas automáticamente al iniciar; al salir se liberan las reglas del controlador pero se conserva la configuración guardada; opcionalmente, minimizar a la bandeja y tarea programada de inicio de sesión con privilegios elevados.
- **Límite de reglas**: el enrutamiento dividido y el bloqueo comparten como máximo 512 reglas del kernel (los auxiliares relacionados también consumen espacios de reglas).

## Capturas de pantalla

![Enrutamiento dividido](docs/images/en/screenshot-split.png)

*Enrutamiento dividido: solo se listan las aplicaciones de la NIC de destino seleccionada; el botón «Añadir aplicación» está en el encabezado de la tarjeta de lista; los auxiliares relacionados aparecen contraídos como «N related».*

![Selector de aplicaciones](docs/images/en/screenshot-picker.png)

*Selector de aplicaciones: busca, filtra y selecciona varias aplicaciones locales a la izquierda, revisa las aplicaciones seleccionadas a la derecha o abre el selector de archivos nativo.*

![Corte de aplicaciones](docs/images/en/screenshot-block.png)

*Corte de aplicaciones: arrastra aplicaciones en ejecución a la derecha, o usa «Seleccionar aplicación» / «Selección manual» para añadir programas.*

## Inicio rápido

### Requisitos del sistema

- Windows 10 22H2 / Windows 11 (64 bits; verificado en una máquina virtual con Windows 10 22H2 y en un equipo anfitrión con Windows 11)
- Cuenta de administrador
- **Arranque seguro (Secure Boot) desactivado** (requisito del controlador firmado con certificado de prueba)
- **Firma de pruebas de Windows habilitada** (la gestiona el instalador; requiere reinicio)
- Si BitLocker/cifrado de dispositivo está habilitado, haz una copia de seguridad de la clave de recuperación o pausa la protección primero
- Los usuarios finales solo necesitan `NetPicker.exe` del paquete; no hace falta instalar Python ni ningún entorno de ejecución

### Instalar la compilación de prueba

1. Obtén el paquete de prueba (p. ej. `NetPicker-friend-test.zip`) y **extrae la carpeta completa** en una ubicación fija (p. ej. `D:\NetPicker`). No copies solo `NetPicker.exe`. El paquete contiene `NetPicker.exe`, `tools\rulectl\wfp_setup.exe`, `build\poc0\NetPickerWfp.sys`, `NetPickerWfp.inf`, el certificado de prueba y los scripts de instalación/desinstalación.
2. Haz doble clic en `1-*.cmd` (el script de instalación de la compilación de prueba) y acepta el aviso de UAC. El script hará lo siguiente:
   - comprobar que el Arranque seguro está desactivado (y, si no lo está, indicarte cómo desactivarlo en la BIOS/UEFI);
   - importar el certificado de prueba en `Trusted Root Certification Authorities` y `Trusted Publishers` del equipo local;
   - ejecutar `bcdedit /set testsigning on` y pedirte que reinicies ahora o más tarde;
   - tras reiniciar, volver a ejecutar `1-*.cmd`: registrará e iniciará el servicio de controlador del kernel `NetPickerWfpPoc0` y el servicio de filtrado `NetPickerWfpAgent`, y luego iniciará `NetPicker.exe`.
3. La marca de agua «Test Mode» (Modo de prueba) en la esquina inferior derecha del escritorio es normal. No vuelvas a activar el Arranque seguro después de la instalación, de lo contrario el controlador no podrá cargarse.
4. NetPicker solicita privilegios de administrador automáticamente. Solo puede ejecutarse una instancia a la vez; si lo inicias de nuevo, se activa la ventana existente.

### Desinstalar / restaurar

Haz doble clic en `2-*.cmd` (el script de desinstalación/restauración) y sigue las indicaciones para cerrar NetPicker, eliminar los servicios de controlador/filtrado y el certificado de prueba, y desactivar la firma de pruebas (normalmente requiere un reinicio). Si lo deseas, vuelve a activar el Arranque seguro en la BIOS/UEFI después.

### Comprobar manualmente el controlador y los servicios (opcional)

Para actualizar solo `NetPicker.exe`, conserva el controlador y los servicios existentes, cierra la interfaz gráfica anterior, sustituye el ejecutable e inícialo de nuevo. Ejecuta como administrador:

```powershell
sc.exe query NetPickerWfpPoc0
sc.exe query NetPickerWfpAgent
```

Para recargar el controlador, detén primero `NetPickerWfpAgent` y luego `NetPickerWfpPoc0` (de lo contrario `sc stop` devuelve el error 1051) y vuelve a iniciarlos; el controlador elimina los contextos de flujo rastreados y anula el registro de las callouts al descargarse, y `rulectl.py status` debería informar `bfeReady: 1` después. Si el controlador o los servicios aún no están instalados, sigue [Instalar la compilación de prueba](#instalar-la-compilación-de-prueba) o consulta [`docs/wfp-poc0-build.md`](docs/wfp-poc0-build.md).

## Guía de uso

### Enrutamiento dividido

1. **Elige la NIC de destino**: usa el desplegable en la parte superior de la tarjeta «NIC de destino» a la derecha (USB / Ethernet / Wi-Fi, etc.). El botón de actualizar vuelve a enumerar los adaptadores. Debajo se muestran el estado de la NIC, la tasa en tiempo real, el gráfico de 60 segundos y los totales acumulados de subida/bajada; «Restablecer» pone a cero los contadores acumulados de todas las NIC sin afectar a las tasas en vivo, las conexiones ni las reglas.
2. **Añadir aplicaciones**:
   - Haz clic en **Añadir aplicación** en el lado derecho del encabezado de la tarjeta de lista «Aplicaciones vinculadas» (justo encima de la lista);
   - O arrastra archivos `.exe` / `.lnk` desde el Explorador de archivos al área de la lista.
   - En el selector, el lado izquierdo lista las aplicaciones locales: las instaladas se resuelven a partir de los accesos directos del menú Inicio/escritorio y se combinan con las aplicaciones en ejecución. Busca y filtra por Todas / En ejecución / Instaladas; haz clic en las filas para seleccionar varias. En la bandeja derecha «Aplicaciones seleccionadas» puedes quitar elementos antes de confirmar. La NIC de destino actual se muestra en la parte superior.
   - Haz clic en «Examinar archivo…» para abrir el diálogo de archivos nativo de Windows y añadir aplicaciones que no estén en la lista. Haz clic en «Vincular seleccionadas» para vincularlas a la NIC de destino actual y volver a la página de enrutamiento dividido. Los accesos directos `.lnk` se resuelven a rutas reales de `.exe`.
3. **Lista filtrada por NIC de destino**: la lista izquierda «Aplicaciones vinculadas» solo muestra las aplicaciones vinculadas a la NIC de destino seleccionada. Las vinculadas a otras NIC se ocultan, con el número de ocultas indicado en el subtítulo de la tarjeta, en el aviso inferior o en el estado vacío. Cambiar de NIC solo modifica la lista y nunca revincula las aplicaciones existentes.
4. **Modo estricto / compatible**: el botón «Modo» de cada fila alterna la regla (aplicarlo a una aplicación principal actualiza todo el grupo relacionado):
   - **Estricto (predeterminado)**: reescribe tanto los enlaces unicast comodín como los explícitos (recomendado para TIM, QQ, juegos y otras aplicaciones UDP que enlazan explícitamente una NIC local);
   - **Compatible**: reescribe solo los enlaces comodín; los enlaces explícitos a una dirección que no es la de destino se bloquean por el comportamiento fail-closed y nunca vuelven a la NIC predeterminada.
   - Ninguno de los modos recurre a la NIC predeterminada en caso de fallo.
5. **Agrupación automática de procesos relacionados**: al vincular una aplicación principal se escanea recursivamente toda la raíz de instalación del producto y se añaden actualizadores, auxiliares, componentes de gestores de paquetes, etc. como reglas relacionadas dirigidas a la misma NIC (sin límite de 8; limitado solo por el presupuesto restante de 512 reglas; los binarios propiedad del sistema en `%SystemRoot%` quedan excluidos). Un barrido en segundo plano sigue detectando auxiliares, procesos hijos y servicios de Windows recién iniciados y completa automáticamente las reglas que faltan. La lista muestra las filas principales de forma predeterminada, cada una con una etiqueta `N related` para expandir o contraer el grupo (las filas hijas llevan la insignia «Relacionada»). Revincular o cambiar el modo actualiza todo el grupo; eliminar una aplicación principal elimina el grupo, mientras que eliminar un hijo elimina solo ese hijo. Los auxiliares bloqueados por separado siguen bloqueados. Cuando el espacio escasea, la aplicación principal tiene prioridad y se muestra un aviso.
6. **Datos en vivo y conexiones**: cada fila de regla muestra la dirección de destino, el protocolo, el estado y las tasas de subida/bajada en vivo; la tarjeta «Conexiones activas» de abajo lista los sockets activos de las aplicaciones vinculadas e informa de procesos/servicios no cubiertos con tráfico de no loopback (rol: aplicación/servicio/auxiliar/descendiente; motivo: propiedad del sistema / presupuesto de reglas). Los sockets de aplicaciones vinculadas cuya IP local no coincide con el destino de la regla se marcan como obsoletos y se pueden cerrar con «Cerrar conexiones obsoletas» para que se reconecten según la regla actual. Las tasas por aplicación dependen de TCP ESTATS con privilegios de administrador (conexiones TCP IPv4); las conexiones solo UDP, solo IPv6 o inactivas pueden mostrar `0 B/s`. Las tasas en vivo por NIC provienen de los contadores del sistema.
7. **Cuándo entran en vigor las reglas**: las reglas de enrutamiento dividido recién añadidas son Estrictas de forma predeterminada y se aplican de inmediato. Al iniciarse, la aplicación carga `rules.json` y vuelve a enviar las reglas. Después de añadir, revincular o alternar una regla, las conexiones existentes o los sockets antiguos se pueden cerrar con «Cerrar conexiones obsoletas» en la tarjeta «Conexiones activas» (`FwpsFlowAbort0` del controlador más respaldo `SetTcpEntry` para TCP IPv4) o cerrarse por completo reiniciando la aplicación para reconectarse con la nueva regla; hasta entonces nunca se filtran a la ruta predeterminada (la protección del kernel bloquea las direcciones de origen antiguas en modo Estricto).

### Corte de aplicaciones

- La lista izquierda «Aplicaciones locales» muestra las aplicaciones de escritorio en ejecución (con búsqueda). Arrastra una aplicación a la tarjeta derecha «Aplicaciones bloqueadas» para cortar de inmediato toda su conectividad de red. También puedes hacer clic en **Seleccionar aplicación** en la barra superior o en **Selección manual** a la izquierda para abrir el diálogo de archivos nativo de Windows y añadir `.exe`/`.lnk`, o soltar archivos externos sobre la tarjeta derecha.
- El kernel utiliza reglas estrictas con destino cero + `FwpsFlowAbort0`: las conexiones TCP/UDP establecidas se abortan y las nuevas conexiones se bloquean en `ALE_AUTH_CONNECT`.
- El bloqueo también escanea recursivamente toda la raíz de instalación del producto (sin límite de 8; limitado por el presupuesto restante de 512 reglas; los binarios propiedad del sistema en `%SystemRoot%` quedan excluidos). Las filas relacionadas se contraen de forma predeterminada como una etiqueta `N related`. Arrastrar la aplicación principal de vuelta o hacer clic en «Restaurar» restaura todo el grupo; restaurar un hijo restaura solo ese hijo. «Restaurar todo» vacía la lista de bloqueadas.
- La lista de bloqueadas se guarda en `C:\ProgramData\NetPicker\blocked_apps.json` y se combina con las reglas de enrutamiento dividido antes de enviarla al controlador (una regla estricta con destino cero por aplicación bloqueada; como máximo 512 reglas compartidas con el enrutamiento dividido; cuando el espacio escasea se conserva la aplicación principal y se indican los auxiliares omitidos).
- **El bloqueo prevalece sobre el enrutamiento dividido**: si una aplicación coincide con reglas de ambos tipos, se aplica la regla de bloqueo. Al desbloquearla, su regla de enrutamiento dividido se reanuda automáticamente si sigue presente.
- **Nota**: los auxiliares agrupados pueden incluir componentes compartidos con otro software (p. ej. `WindowsPackageManagerServer.exe`, `winget.exe`). Bloquearlos afecta a otros usuarios locales del mismo ejecutable; expande la etiqueta `N related` de la fila principal y restaura ese hijo individualmente si no lo necesitas.

### Configuración y bandeja

- **Iniciar con Windows**: crea la tarea programada de inicio de sesión con privilegios elevados `NetPickerAutostart`, que inicia minimizada en la bandeja (`--minimized`). Si se desmarca, se elimina la tarea.
- **Minimizar a la bandeja al cerrar**: cuando está marcada, cerrar la ventana solo la oculta en la bandeja y las reglas siguen activas. Haz clic o doble clic con el botón izquierdo en el icono de la bandeja para mostrar la ventana principal; con el botón derecho se ofrece «Mostrar ventana principal» o «Salir y liberar reglas».
- Si no está marcada, al cerrar se pide confirmación y se sale. Al salir (o mediante «Salir y liberar reglas» en la bandeja) se limpian las reglas del controlador y el blob de reglas persistido, pero se conservan `rules.json` / `blocked_apps.json`, que se recargan automáticamente en el siguiente inicio.
- **Idioma**: elige chino simplificado / inglés / japonés / alemán / francés / español / italiano / coreano en el desplegable «Idioma» de la página de Configuración; la interfaz se actualiza de inmediato y la elección se guarda automáticamente para futuros inicios.
- La página de Configuración muestra el estado del motor del kernel, la versión del controlador, el número de reglas, los contadores de reescrituras/bloqueos y el estado del inicio automático y de la bandeja.

### Archivos de datos y estado

| Ruta | Finalidad |
| --- | --- |
| `C:\ProgramData\NetPicker\rules.json` | Reglas de enrutamiento dividido (dirección de la NIC de destino, modo, información del grupo relacionado) |
| `C:\ProgramData\NetPicker\blocked_apps.json` | Lista de aplicaciones bloqueadas (con grupos relacionados) |
| `C:\ProgramData\NetPicker\settings.json` | Preferencias como el inicio automático, minimizar a la bandeja y el idioma de la interfaz |
| `C:\ProgramData\NetPicker\traffic_stats.json` | Bytes acumulados de subida/bajada por NIC (persisten entre reinicios y se pueden restablecer en la interfaz) |
| `C:\ProgramData\NetPicker\icons\` | Iconos de aplicaciones en caché |
| `HKLM\SOFTWARE\NetPicker\RuleSetV1` | Blob de reglas persistido que `NetPickerWfpAgent` reproduce tras un reinicio o un reinicio de BFE |

Para hacer una copia de seguridad o migrar, copia los cuatro primeros archivos JSON. El número total de reglas está limitado a 512 (compartidas entre enrutamiento dividido y bloqueo).

## Configuración del entorno y ejecución desde el código fuente

### Requisitos de desarrollo

| Componente | Versión / notas |
| --- | --- |
| Sistema operativo | Windows 10/11 x64 (privilegios de administrador) |
| Python | 3.12 x64 (verificado con 3.12.3) |
| Entorno gráfico | PySide6 6.12.1 (Qt Quick / FluentWinUI3), shiboken6 6.12.1 |
| Sistema / COM | psutil (verificado 7.2.2, >=5.9), pywin32 (verificado 312, >=306) |
| Empaquetado (opcional) | PyInstaller (verificado 6.22.3) |
| Compilación del controlador (opcional) | Visual Studio 2019/2022 Build Tools + Windows 10 SDK/WDK, herramientas de firma de pruebas |

La interfaz gráfica es una aplicación PySide6 autocontenida; los usuarios finales solo necesitan `NetPicker.exe` del paquete y no necesitan tener Python instalado.

### Clonar e instalar dependencias

```powershell
git clone https://github.com/1378059546/NetPicker-Windows-Per-App-Router.git
cd NetPicker-Windows-Per-App-Router
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

Dependencia opcional de compilación:

```powershell
pip install pyinstaller
```

> Si accedes a GitHub/PyPI a través de un proxy, configura primero `HTTP_PROXY` / `HTTPS_PROXY` o un espejo de pip.

### Ejecutar la interfaz gráfica desde el código fuente

Asegúrate de que el controlador y el servicio de filtrado estén instalados y en ejecución (consulta [Inicio rápido](#inicio-rápido) y [Notas de compilación de WFP](docs/wfp-poc0-build.md)), y luego ejecuta desde la raíz del repositorio:

```powershell
python netpicker_main.py
```

- Si se inicia sin elevación, solicita privilegios de administrador y se relanza a sí misma (UAC). Un mutex de instancia única `Global\NetPickerGuiSingleton_v1` activa la ventana existente si se inicia de nuevo.
- Al iniciarse, carga las reglas desde `C:\ProgramData\NetPicker` y las envía al controlador. Usa `--minimized` para iniciar oculta en la bandeja.
- El **modo de demostración** no lee ni escribe reglas reales ni toca el controlador WFP, lo que resulta práctico para depurar la interfaz y tomar capturas:

```powershell
python netpicker_main.py --demo
python netpicker_main.py --demo --page 0 --screenshot build\split.png
```

`--page 0|1|2` selecciona Dividir / Bloquear / Configuración.

### Comprobar el estado del controlador y de las reglas

```powershell
python .\tools\rulectl\rulectl.py status
python .\tools\rulectl\rulectl.py version
python .\tools\rulectl\rulectl.py list-rules
```

Se espera que `status` informe `driverVersion: 2`, `bfeReady: 1`, `rulesLoaded: 1` (cuando hay reglas cargadas); `packetsRewritten` / `packetsBlocked` aumentan con el tráfico.

### Compilación del controlador, instalación y servicio de filtrado (avanzado)

- `scripts\build-poc0.ps1` compila `driver\driver.c` y `driver\callout.c` con MSVC `cl.exe` / `link.exe`, genera un `build\poc0\NetPickerWfp.sys` firmado con certificado de prueba y copia `NetPickerWfp.inf`. El script tiene codificadas directamente las rutas de VS2019 Build Tools (MSVC 14.29) y Windows Kits 10.0.19041.0; ajústalas a tu instalación o abre `driver\NetPickerWfp.vcxproj` con Visual Studio + WDK.
- Consulta [`docs/wfp-poc0-build.md`](docs/wfp-poc0-build.md) para conocer los pasos completos y las advertencias. Comandos habituales con privilegios elevados:

```powershell
# Enable test signing (Secure Boot must be off; takes effect after reboot)
bcdedit /set testsigning on

# Register and start the kernel driver service
sc.exe create NetPickerWfpPoc0 type= kernel start= auto binPath= C:\NetPicker\build\poc0\NetPickerWfp.sys
sc.exe start NetPickerWfpPoc0

# Install and start the user-mode filter service (NetPickerWfpAgent, replays rules)
C:\NetPicker\tools\rulectl\wfp_setup.exe install-service
```

- Después de cambiar capas o devoluciones de llamada de WFP en `callout.c`, vuelve a compilar también `tools\rulectl\wfp_setup.c` → `wfp_setup.exe` (el comando de compilación está en `docs/wfp-poc0-build.md`).

## Compilación y empaquetado

`packaging/NetPicker.spec` empaqueta la interfaz QML, los iconos y el entorno de ejecución QML de PySide6 en un único `NetPicker.exe`. Desde la raíz del repositorio:

```powershell
pip install pyinstaller
pyinstaller --noconfirm --clean --distpath build\gui-dist --workpath build\gui-work packaging\NetPicker.spec
```

La salida es `build\gui-dist\NetPicker.exe`. Un paquete de distribución también debe incluir los archivos del controlador/servicio (consulta [Instalar la compilación de prueba](#instalar-la-compilación-de-prueba)); copiar solo el ejecutable no permite instalar el controlador del kernel.

## Estructura del repositorio

```text
NetPicker/
├─ netpicker_main.py         # Qt GUI entry, single instance, elevation, --demo/--screenshot
├─ netpicker_qt.py           # Qt Quick backend (properties/slots, sampling, tray, rule push)
├─ netpicker_core.py         # Rule/block persistence, merging, related scan, watchdog
├─ adapters.py / launcher.py # NIC enumeration and .lnk shortcut resolution
├─ qml/                      # Main.qml, pages/, components/ (AppPicker, NpCard, ...)
├─ driver/                   # WFP callout driver (driver.c/callout.c/.inf/.vcxproj)
├─ tools/rulectl/            # rulectl.py and wfp_setup.c/exe
├─ monitor/                  # TCP ESTATS statistics module
├─ scripts/                  # Driver build/install/uninstall scripts
├─ packaging/NetPicker.spec  # PyInstaller spec
├─ requirements.txt          # Python runtime dependencies
├─ docs/                     # WFP design docs, compatibility matrix, build notes
└─ assets/                   # App icon
```

## Preguntas frecuentes

**P: ¿Por qué hay que desactivar el Arranque seguro y habilitar la firma de pruebas?**

R: El controlador está firmado con un certificado de prueba local, no con la firma oficial/WHQL de Microsoft. Con el Arranque seguro activado, el controlador firmado con certificado de prueba no puede cargarse. La marca de agua «Test Mode» en el escritorio es la esperada. La distribución pública requiere un certificado de firma de código EV y la atestación/WHQL de Microsoft.

**P: ¿No aparece ninguna ventana tras iniciar la aplicación, o al iniciarla de nuevo no ocurre nada?**

R: Comprueba si ya hay una instancia en ejecución (la instancia única activa la ventana existente) y asegúrate de ejecutarla como administrador. El primer inicio tarda unos segundos en cargar el controlador y las reglas. Los registros están en `%TEMP%\netpicker-qml.log` y `%TEMP%\netpicker-crash.log`.

**P: ¿Por qué una aplicación que acabo de añadir no aparece en la lista de enrutamiento dividido?**

R: La lista solo muestra las aplicaciones vinculadas a la NIC de destino seleccionada actualmente. Cambia a esa NIC o comprueba el subtítulo de la tarjeta o el aviso inferior que indica «N aplicaciones en otras NIC ocultas».

**P: ¿Por qué las tasas en vivo de la aplicación muestran 0 B/s aunque la aplicación esté conectada?**

R: Las tasas por aplicación dependen de Windows TCP ESTATS con privilegios de administrador y cuentan los incrementos de bytes solo para conexiones TCP IPv4. Las aplicaciones solo UDP, solo IPv6, sin conexión TCP o inactivas muestran `0 B/s`. Las tasas por NIC y los totales acumulados provienen de los contadores del sistema y reflejan el tráfico general. Si una aplicación sigue en 0 incluso tras varias reglas, actualiza a la última versión (se ha corregido un error de truncamiento en el muestreo).

**P: ¿Por qué al bloquear una aplicación también se cortó otro software?**

R: Es posible que se hayan agrupado automáticamente componentes compartidos (p. ej. `WindowsPackageManagerServer.exe`, `winget.exe`, actualizadores genéricos). Expande la etiqueta `N related` de la fila principal en la lista de bloqueadas y restaura el hijo correspondiente individualmente.

**P: ¿Las aplicaciones vinculadas recurrirán a la NIC predeterminada si la NIC se desconecta o cambia la IP?**

R: No. Las reglas son fail-closed: cuando la NIC de destino no está disponible, falta el destino de una familia de direcciones o la dirección local de un nuevo flujo no coincide, solo se bloquea esa aplicación; nunca recurre a la ruta predeterminada y las aplicaciones no vinculadas no se ven afectadas. Cuando la NIC se recupera o cambia su IP, el vigilante (~0,18 s) sigue la nueva IP principal y se reanuda; las conexiones antiguas se pueden cerrar con «Cerrar conexiones obsoletas» o reiniciando la aplicación.

**P: ¿Por qué una aplicación sigue usando la ruta antigua después de cambiar las reglas, el modo o la NIC?**

R: Windows elige la interfaz de salida cuando se establece la conexión; los sockets existentes no se revinculan automáticamente. Haz clic en «Cerrar conexiones obsoletas» en la tarjeta «Conexiones activas» para cerrar las conexiones antiguas de la aplicación vinculada (flujos rastreados por el controlador más respaldo TCP IPv4), o cierra por completo la aplicación y vuelve a iniciarla. Hasta entonces, la protección del kernel bloquea las direcciones de origen antiguas para que nunca recurran a la NIC predeterminada.

**P: ¿Son compatibles las aplicaciones UWP o todos los juegos?**

R: La coincidencia de familias de paquetes UWP / AppContainer no está implementada y esas aplicaciones no aparecen automáticamente en la lista. Puedes intentar arrastrarlas o buscarlas, pero es posible que su tráfico de red no se intercepte. Algunos procesos antitrampas o protegidos también pueden bloquearse o negarse a ejecutarse junto a un controlador firmado con certificado de prueba.

## Seguridad y limitaciones conocidas

- El controlador y el instalador firmados con certificado de prueba están destinados únicamente a equipos personales o internos de prueba de confianza. No los instales en equipos con datos sensibles, gestionados por políticas de seguridad corporativas o con BitLocker cuando los reinicios resulten inconvenientes. No los instales en equipos compartidos o multiusuario (los descriptores de seguridad de las IOCTL de la PoC son permisivos).
- La coincidencia de familias de paquetes UWP / AppContainer no está implementada; los servicios del sistema o intermediarios COM fuera del directorio de instalación se descubren e informan en tiempo de ejecución por ejecutable/servicio/árbol de procesos, pero los binarios propiedad del sistema en `%SystemRoot%` nunca se añaden automáticamente y solo se listan como no cubiertos cuando poseen tráfico de no loopback.
- Los procesos relacionados agrupados automáticamente del árbol del producto pueden incluir componentes genéricos compartidos con otro software; elimínalos o restáuralos individualmente si es necesario. Los binarios propiedad del sistema en `%SystemRoot%` nunca se añaden automáticamente.
- Los flujos UDP enlazados explícitamente creados antes de aplicar una nueva regla (algunos juegos y aplicaciones de mensajería) pueden no estar en la tabla de flujos rastreados del controlador; usa «Cerrar conexiones obsoletas» (los flujos rastreados los cierra el controlador; TCP IPv4 mediante el respaldo `SetTcpEntry`) o reinicia la aplicación para que se reconecten con la nueva regla; mientras tanto, la protección fail-closed impide la caída a la ruta predeterminada.
- Las tasas en vivo por aplicación solo admiten TCP ESTATS IPv4; las conexiones solo UDP o solo IPv6 pueden mostrar `0 B/s` aunque su tráfico se enrute de forma dividida.
- El límite total de reglas es 512 (compartido entre enrutamiento dividido + bloqueo; los auxiliares relacionados consumen espacios).
- Verificado solo en una máquina virtual con Windows 10 22H2 (incluida la detención/recarga del controlador) y en un equipo anfitrión con Windows 11; otras versiones de Windows y ARM64 no se han probado. El lanzamiento público aún requiere una firma de controlador adecuada, ACL de IOCTL más estrictas y un instalador empaquetado.

## Documentos relacionados

- [docs/wfp-plan.md](docs/wfp-plan.md) — Plan de WFP y diseño general
- [docs/wfp-compat-matrix.md](docs/wfp-compat-matrix.md) — Matriz de compatibilidad, notas de implementación y registros de verificación
- [docs/wfp-poc0-build.md](docs/wfp-poc0-build.md) — Compilación, instalación y depuración del controlador

## Licencia

El código del proyecto está licenciado bajo la Licencia MIT; consulta [`LICENSE`](LICENSE). Los componentes de terceros (PySide6, psutil, pywin32, etc.) siguen sus propias licencias.

---

[简体中文](README.md) | [English](README.en.md) | [日本語](README.ja.md) | [Deutsch](README.de.md) | [Français](README.fr.md) | **Español** | [Italiano](README.it.md) | [한국어](README.ko.md) · [Volver arriba](#netpicker)
