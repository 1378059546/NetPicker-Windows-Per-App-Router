# NetPicker — Windows-Split-Routing pro Anwendung & Netzwerksperre (WFP)

[简体中文](README.md) | [English](README.en.md) | [日本語](README.ja.md) | **Deutsch** | [Français](README.fr.md) | [Español](README.es.md) | [Italiano](README.it.md) | [한국어](README.ko.md)

Ein Windows-Tool für Split-Routing pro Anwendung und Internet-Abschaltung, angetrieben von einem **WFP-Kerneltreiber (Windows Filtering Platform)**: Es bindet verschiedene Anwendungen an eine bestimmte ausgehende NIC, während die Regeln im Kernel durchgesetzt werden. Ist die Ziel-NIC nicht verfügbar, ist die Anwendung **fail-closed** (blockiert) und fällt niemals auf die Standardroute zurück. Die GUI basiert auf PySide6 + Qt Quick (dunkles Design `FluentWinUI3`). Es ist eine Open-Source-Alternative zu ForceBindIP.

> Dies ist ein **test-signierter Build**: Der Treiber ist nicht offiziell von Microsoft signiert/WHQL-zertifiziert und ausschließlich für persönliche oder interne Testmaschinen bestimmt. Vor der Installation muss Secure Boot deaktiviert und die Windows-Testsignierung aktiviert werden. Siehe [Sicherheit & bekannte Einschränkungen](#sicherheit--bekannte-einschränkungen).

## Inhalt

- [Funktionen](#funktionen)
- [Screenshots](#screenshots)
- [Schnellstart](#schnellstart)
- [Bedienungsanleitung](#bedienungsanleitung)
- [Umgebung einrichten & aus dem Quellcode ausführen](#umgebung-einrichten--aus-dem-quellcode-ausführen)
- [Build & Paketierung](#build--paketierung)
- [Repository-Struktur](#repository-struktur)
- [FAQ](#faq)
- [Sicherheit & bekannte Einschränkungen](#sicherheit--bekannte-einschränkungen)
- [Verwandte Dokumente](#verwandte-dokumente)
- [Lizenz](#lizenz)

## Funktionen

- **Split-Routing pro App auf Kernel-Ebene**: WFP `ALE_BIND_REDIRECT` + `ALE_CONNECT_REDIRECT` + `ALE_AUTH_CONNECT`-Blockierung + Outbound-Guard. Weder ein Proxy noch eine Loopback-Weiterleitung noch ein residenter Monitor werden benötigt. Sowohl UDP-Bind-Rewriting als auch TCP-Connect-Rewriting finden im Kernel statt. Pfadregeln gleichen den vollständigen kanonischen Pfad der ausführbaren Datei ab, sodass eine gleichnamige EXE in einem anderen Ordner nicht betroffen ist.
- **App-Abschaltung auf Kernel-Ebene**: Zero-Target-Strict-Regeln in Kombination mit `FwpsFlowAbort0` blockieren neue Verbindungen und bauen bestehende TCP/UDP-Flows sofort ab.
- **Fail-closed per Design**: Wenn die Ziel-NIC ausgefallen/deaktiviert ist, eine Adressfamilie fehlt oder die lokale Adresse eines neuen Flows nicht zum Ziel passt, wird nur die gebundene App blockiert. Datenverkehr gelangt niemals auf die Standardroute; nicht gebundene Apps sind nicht betroffen.
- **Automatisches Bündeln verwandter Prozesse**: Beim Binden oder Blockieren einer Haupt-App wird das gesamte Installationsstammverzeichnis des Produkts rekursiv nach Updatern, Helfern, Diensten und Kindprozessen durchsucht (keine 8er-Grenze; begrenzt nur durch das verbleibende Budget von 512 Regeln; systemeigene Binärdateien unter %SystemRoot% werden nie automatisch hinzugefügt); neu auftauchende verwandte Prozesse werden zur Laufzeit automatisch nachgetragen. Zeilen werden standardmäßig als `N related`-Pill eingeklappt und können aufgeklappt werden; Modusänderungen/Neubindungen/Entfernungen gelten für die gesamte Gruppe, und einzelne verwandte Zeilen können weiterhin separat verwaltet werden.
- **App-Auswahl**: Die linke Seite listet installierte Apps auf (aufgelöst aus Startmenü-/Desktop-Verknüpfungen), zusammengeführt mit laufenden Apps, mit Suche und den Filtern Alle/Laufend/Installiert sowie Kontrollkästchen für die Mehrfachauswahl. Die rechte Seite zeigt die Auswahlablage. Über einen nativen Windows-Dateidialog können beliebige `.exe`- und `.lnk`-Dateien hinzugefügt werden.
- **Split-Liste pro NIC**: Die Split-Liste zeigt nur Apps, die an die aktuell ausgewählte Ziel-NIC gebunden sind. Apps, die an andere NICs gebunden sind, werden ausgeblendet, wobei die Anzahl der ausgeblendeten Apps sichtbar bleibt; ein Wechsel der Ziel-NIC bindet vorhandene Apps nicht neu.
- **Mehrsprachige UI**: Wechseln Sie in Einstellungen → Sprache sofort zwischen folgenden Sprachen: Vereinfachtes Chinesisch / Englisch / Japanisch / Deutsch / Französisch / Spanisch / Italienisch / Koreanisch; die Auswahl wird in `settings.json` gespeichert und bleibt über Neustarts hinweg erhalten.
- **Live-Überwachung**: Upload-/Download-Raten pro App (TCP ESTATS unter Administratorrechten), Echtzeitrate der NIC und 60-Sekunden-Diagramm, kumulierter Datenverkehr pro NIC (zurücksetzbar, über Neustarts hinweg gespeichert) und Liste aktiver Verbindungen.
- **Tray & Autostart**: Einzelinstanz, dauerhaft gespeicherte Regeln werden beim Start automatisch geladen; beim Beenden werden Treiberregeln freigegeben, die gespeicherte Konfiguration bleibt jedoch erhalten; optionales Minimieren in den Tray und eine geplante Autostart-Aufgabe mit erhöhten Rechten bei der Anmeldung.
- **Regelbudget**: Split und Block teilen sich höchstens 512 Kernelregeln (verwandte Helfer verbrauchen ebenfalls Regelplätze).

## Screenshots

![Split-Routing](docs/images/en/screenshot-split.png)

*Split-Routing: Es werden nur Apps für die ausgewählte Ziel-NIC aufgelistet; die Schaltfläche „App hinzufügen“ befindet sich im Kopf der Listenkarte; verwandte Helfer sind als „N related“ eingeklappt.*

![App-Auswahl](docs/images/en/screenshot-picker.png)

*App-Auswahl: Lokale Apps auf der linken Seite suchen, filtern und mehrfach auswählen, rechts die ausgewählten Apps prüfen oder den nativen Dateidialog öffnen.*

![App-Abschaltung](docs/images/en/screenshot-block.png)

*App-Abschaltung: Laufende Apps nach rechts ziehen oder über „App auswählen“ / „Manuelle Auswahl“ Programme hinzufügen.*

## Schnellstart

### Systemanforderungen

- Windows 10 22H2 / Windows 11 (64-Bit; verifiziert auf einer VM mit Windows 10 22H2 und einem Host mit Windows 11)
- Administratorkonto
- **Secure Boot deaktiviert** (vom test-signierten Treiber erforderlich)
- **Windows-Testsignierung aktiviert** (wird vom Installationsprogramm übernommen; Neustart erforderlich)
- Wenn BitLocker/Geräteverschlüsselung aktiviert ist, zuerst den Wiederherstellungsschlüssel sichern oder den Schutz pausieren
- Endbenutzer benötigen nur `NetPicker.exe` aus dem Paket; eine Installation von Python oder einer Runtime ist nicht erforderlich

### Test-Build installieren

1. Testpaket beziehen (z. B. `NetPicker-friend-test.zip`) und **den gesamten Ordner** an einen festen Ort entpacken (z. B. `D:\NetPicker`). Nicht nur `NetPicker.exe` kopieren. Das Paket enthält `NetPicker.exe`, `tools\rulectl\wfp_setup.exe`, `build\poc0\NetPickerWfp.sys`, `NetPickerWfp.inf`, das Testzertifikat sowie Skripte für Installation/Deinstallation.
2. Doppelklicken Sie auf `1-*.cmd` (das Skript zur Installation des Test-Builds) und bestätigen Sie die UAC-Aufforderung. Das Skript wird:
   - prüfen, ob Secure Boot deaktiviert ist (und Sie andernfalls auffordern, es im BIOS/UEFI zu deaktivieren);
   - das Testzertifikat in `Trusted Root Certification Authorities` und `Trusted Publishers` des lokalen Computers importieren;
   - `bcdedit /set testsigning on` ausführen und Sie fragen, ob Sie jetzt oder später neu starten möchten;
   - nach dem Neustart `1-*.cmd` erneut ausführen: Es registriert und startet den Kerneltreiberdienst `NetPickerWfpPoc0` und den Filterdienst `NetPickerWfpAgent` und startet anschließend `NetPicker.exe`.
3. Das „Testmodus“-Wasserzeichen in der unteren rechten Ecke des Desktops ist normal. Aktivieren Sie Secure Boot nach der Installation nicht wieder, da der Treiber sonst nicht geladen werden kann.
4. NetPicker fordert automatisch Administratorrechte an. Es darf jeweils nur eine Instanz laufen; ein erneuter Start aktiviert das vorhandene Fenster.

### Deinstallieren / Wiederherstellen

Doppelklicken Sie auf `2-*.cmd` (das Deinstallations-/Wiederherstellungsskript) und folgen Sie den Anweisungen, um NetPicker zu schließen, die Treiber-/Filterdienste sowie das Testzertifikat zu entfernen und die Testsignierung auszuschalten (in der Regel ist ein Neustart erforderlich). Aktivieren Sie danach Secure Boot im BIOS/UEFI bei Bedarf wieder.

### Treiber/Dienste manuell prüfen (optional)

Um nur `NetPicker.exe` zu aktualisieren, behalten Sie die vorhandenen Treiber/Dienste bei, beenden Sie die alte GUI, ersetzen Sie die Exe und starten Sie sie erneut. Führen Sie als Administrator aus:

```powershell
sc.exe query NetPickerWfpPoc0
sc.exe query NetPickerWfpAgent
```

Zum Neuladen des Treibers zuerst `NetPickerWfpAgent` und dann `NetPickerWfpPoc0` beenden (andernfalls liefert `sc stop` Fehler 1051) und anschließend wieder starten; der Treiber entfernt beim Entladen alle verfolgten Flow-Kontexte und meldet Callouts ab, danach sollte `rulectl.py status` `bfeReady: 1` melden. Wenn Treiber/Dienste noch nicht installiert sind, folgen Sie der Anleitung [Test-Build installieren](#test-build-installieren) oder lesen Sie [`docs/wfp-poc0-build.md`](docs/wfp-poc0-build.md).

## Bedienungsanleitung

### Split-Routing

1. **Ziel-NIC auswählen**: Verwenden Sie das Dropdown-Menü oben in der Karte „Ziel-NIC“ rechts (USB / Ethernet / WLAN usw.). Die Schaltfläche zum Aktualisieren zählt die Adapter neu auf. Darunter befinden sich NIC-Status, Echtzeitrate, 60-Sekunden-Diagramm und kumulierte Upload-/Download-Summen; „Zurücksetzen“ löscht die kumulierten Zähler aller NICs, ohne Live-Raten, Verbindungen oder Regeln zu beeinflussen.
2. **Apps hinzufügen**:
   - Klicken Sie rechts im Kopf der Karte „Gebundene Apps“ (direkt über der Liste) auf **App hinzufügen**;
   - Oder ziehen Sie `.exe`-/`.lnk`-Dateien aus dem Explorer in den Listenbereich.
   - In der App-Auswahl listet die linke Seite lokale Apps auf: Installierte Apps werden aus Startmenü-/Desktop-Verknüpfungen aufgelöst und mit aktuell laufenden Apps zusammengeführt. Nutzen Sie die Suche und die Filter Alle / Laufend / Installiert; klicken Sie auf Zeilen, um mehrere auszuwählen. In der rechten Auswahlablage „Ausgewählte Apps“ können Sie Einträge vor dem Bestätigen entfernen. Die aktuelle Ziel-NIC wird oben angezeigt.
   - Klicken Sie auf „Datei durchsuchen…“, um den nativen Windows-Dateidialog für Apps zu öffnen, die nicht in der Liste enthalten sind. Klicken Sie auf „Ausgewählte binden“, um sie an die aktuelle Ziel-NIC zu binden und zur Split-Seite zurückzukehren. `.lnk`-Verknüpfungen werden zu echten `.exe`-Pfaden aufgelöst.
3. **Nach Ziel-NIC gefilterte Liste**: Die linke Liste „Gebundene Apps“ zeigt nur Apps, die an die ausgewählte Ziel-NIC gebunden sind. Apps, die an andere NICs gebunden sind, werden ausgeblendet, wobei die Anzahl der ausgeblendeten Apps im Kartenuntertitel, im Hinweis am unteren Rand oder im Leerzustand angezeigt wird. Ein Wechsel der NIC ändert nur die Liste und bindet vorhandene Apps niemals neu.
4. **Strict-/Compat-Modus**: Die Schaltfläche „Modus“ in jeder Zeile schaltet die Regel um (bei Anwendung auf eine Haupt-App wird die gesamte verwandte Gruppe aktualisiert):
   - **Strict (Standard)**: Schreibt sowohl Wildcard- als auch explizite Unicast-Bindungen um (empfohlen für TIM, QQ, Spiele und andere UDP-Apps, die explizit eine lokale NIC binden);
   - **Compat**: Schreibt nur Wildcard-Bindungen um; explizite Bindungen an eine Adresse, die nicht das Ziel ist, werden durch Fail-closed blockiert und fallen niemals auf die Standard-NIC zurück.
   - Kein Modus fällt bei einem Fehler auf die Standard-NIC zurück.
5. **Automatisches Bündeln verwandter Prozesse**: Beim Binden einer Haupt-App wird das gesamte Installationsstammverzeichnis des Produkts rekursiv durchsucht und Updater, Helfer, Paketmanager-Komponenten usw. werden als verwandte Regeln für dieselbe NIC hinzugefügt (keine 8er-Grenze; begrenzt nur durch das verbleibende Budget von 512 Regeln; systemeigene Binärdateien unter `%SystemRoot%` sind ausgeschlossen). Eine Hintergrundprüfung erkennt laufend neu gestartete Helfer, Kindprozesse und Windows-Dienste und trägt fehlende Regeln automatisch nach. Die Liste zeigt standardmäßig die Hauptzeilen an, jede mit einer `N related`-Pill zum Auf- und Einklappen der Gruppe (untergeordnete Zeilen tragen ein „Verwandt“-Badge). Erneutes Binden oder eine Modusänderung aktualisiert die gesamte Gruppe; das Entfernen einer Haupt-App entfernt die Gruppe, während das Entfernen eines untergeordneten Elements nur dieses entfernt. Helfer, die separat blockiert sind, bleiben blockiert. Bei Platzmangel hat die Haupt-App Vorrang und es wird ein Hinweis angezeigt.
6. **Live-Daten und Verbindungen**: Jede Regelzeile zeigt Zieladresse, Protokoll, Status und Live-Upload-/Download-Raten; die Karte „Live-Verbindungen“ darunter listet aktive Sockets gebundener Apps auf und meldet nicht abgedeckte Prozesse/Dienste mit Nicht-Loopback-Datenverkehr (Rolle: App/Dienst/Helfer/Kindprozess; Grund: systemeigen / Regelbudget). Sockets gebundener Apps, deren lokale IP nicht dem Regelziel entspricht, werden als veraltet markiert und können über „Veraltete Verbindungen trennen“ beendet werden, damit sie sich nach der aktuellen Regel neu verbinden. Raten pro App basieren auf TCP ESTATS unter Administratorrechten (IPv4-TCP-Verbindungen); reine UDP-, reine IPv6- oder inaktive Verbindungen können `0 B/s` anzeigen. Live-Raten auf NIC-Ebene stammen aus Systemzählern.
7. **Wann Regeln wirksam werden**: Neu hinzugefügte Split-Regeln sind standardmäßig auf Strict gesetzt und werden sofort angewendet. Beim Start lädt die App `rules.json` und überträgt die Regeln erneut an den Treiber. Nach dem Hinzufügen/Neubinden/Umschalten einer Regel können bestehende Verbindungen/alte Sockets über „Veraltete Verbindungen trennen“ in der Karte „Live-Verbindungen“ beendet werden (Treiber-`FwpsFlowAbort0` plus IPv4-TCP-`SetTcpEntry`-Fallback) oder durch einen Neustart der App vollständig geschlossen werden, damit sie sich unter der neuen Regel neu verbinden; bis dahin gelangt ihr Datenverkehr niemals auf die Standardroute (der Kernel-Guard blockiert alte Quelladressen im Strict-Modus).

### App-Abschaltung

- Die linke Liste „Lokale Apps“ zeigt laufende Desktop-Apps an (durchsuchbar). Ziehen Sie eine App in die rechte Karte „Blockierte Apps“, um ihren gesamten Netzwerkverkehr sofort zu unterbinden. Sie können auch oben in der Leiste auf **App auswählen** oder links auf **Manuelle Auswahl** klicken, um den nativen Windows-Dateidialog zu öffnen und `.exe`/`.lnk` hinzuzufügen, oder externe Dateien auf die rechte Karte ziehen.
- Der Kernel verwendet Zero-Target-Strict-Regeln + `FwpsFlowAbort0`: Bestehende TCP/UDP-Verbindungen werden abgebrochen und neue Verbindungen bei `ALE_AUTH_CONNECT` blockiert.
- Beim Blockieren wird das gesamte Installationsstammverzeichnis des Produkts rekursiv durchsucht (keine 8er-Grenze; begrenzt durch das verbleibende Budget von 512 Regeln; systemeigene Binärdateien unter `%SystemRoot%` sind ausgeschlossen). Verwandte Zeilen sind standardmäßig als `N related`-Pill eingeklappt. Wenn Sie die Haupt-App zurückziehen oder auf „Wiederherstellen“ klicken, wird die gesamte Gruppe wiederhergestellt; beim Wiederherstellen eines untergeordneten Elements wird nur dieses wiederhergestellt. „Alle wiederherstellen“ leert die Liste der blockierten Apps.
- Die Sperrliste wird in `C:\ProgramData\NetPicker\blocked_apps.json` gespeichert und vor dem Übertragen an den Treiber mit den Split-Regeln zusammengeführt (eine Zero-Target-Strict-Regel pro blockierter App; höchstens 512 Regeln, gemeinsam mit Split genutzt; bei Platzmangel wird die Haupt-App beibehalten und ausgelassene Helfer werden vermerkt).
- **Blockieren hat Vorrang vor Split**: Wenn eine App sowohl mit Split- als auch mit Blockregeln übereinstimmt, gilt die Blockregel. Nach dem Entsperren wird ihre Split-Regel automatisch wieder aktiv, falls sie noch vorhanden ist.
- **Hinweis**: Die automatisch mit gebündelten Helfer können Komponenten enthalten, die auch von anderer Software gemeinsam genutzt werden (z. B. `WindowsPackageManagerServer.exe`, `winget.exe`). Durch das Blockieren dieser Komponenten werden auch andere lokale Aufrufer derselben ausführbaren Datei beeinträchtigt; klappen Sie die `N related`-Pill der Hauptzeile auf und stellen Sie dieses untergeordnete Element einzeln wieder her, falls es nicht benötigt wird.

### Einstellungen & Tray

- **Mit Windows starten**: Erstellt die geplante Anmeldeaufgabe `NetPickerAutostart` mit erhöhten Rechten, die minimiert im Tray startet (`--minimized`). Wenn Sie das Kontrollkästchen deaktivieren, wird die Aufgabe entfernt.
- **Beim Schließen in den Tray minimieren**: Wenn aktiviert, wird das Fenster beim Schließen nur in den Tray ausgeblendet und die Regeln bleiben aktiv. Ein Linksklick/Doppelklick auf das Tray-Symbol zeigt das Hauptfenster; ein Rechtsklick bietet „Hauptfenster anzeigen“ oder „Beenden und Regeln freigeben“.
- Wenn die Option nicht aktiviert ist, fragt die Anwendung beim Schließen nach einer Bestätigung und beendet sich. Beim Beenden (oder über „Beenden und Regeln freigeben“ im Tray) werden die Treiberregeln und der gespeicherte Regel-Blob gelöscht, `rules.json` / `blocked_apps.json` bleiben jedoch erhalten und werden beim nächsten Start automatisch neu geladen.
- **Sprache**: Wählen Sie im Dropdown-Menü „Sprache“ auf der Einstellungsseite eine der folgenden Sprachen: Vereinfachtes Chinesisch / Englisch / Japanisch / Deutsch / Französisch / Spanisch / Italienisch / Koreanisch; die UI wird sofort aktualisiert und die Auswahl wird automatisch für zukünftige Starts gespeichert.
- Die Einstellungsseite zeigt den Status der Kernel-Engine, die Treiberversion, Regelanzahl, Rewrite-/Block-Zähler sowie Autostart- und Tray-Status.

### Daten und Zustandsdateien

| Pfad | Zweck |
| --- | --- |
| `C:\ProgramData\NetPicker\rules.json` | Split-Regeln (Adresse der Ziel-NIC, Modus, Informationen zur verwandten Gruppe) |
| `C:\ProgramData\NetPicker\blocked_apps.json` | Liste blockierter Apps (mit verwandten Gruppen) |
| `C:\ProgramData\NetPicker\settings.json` | Einstellungen wie Autostart, Minimieren in den Tray und UI-Sprache |
| `C:\ProgramData\NetPicker\traffic_stats.json` | Kumulierte Upload-/Download-Bytes pro NIC (über Neustarts hinweg gespeichert, in der UI zurücksetzbar) |
| `C:\ProgramData\NetPicker\icons\` | Zwischengespeicherte App-Symbole |
| `HKLM\SOFTWARE\NetPicker\RuleSetV1` | Gespeicherter Regel-Blob, der nach einem Neustart oder BFE-Neustart von `NetPickerWfpAgent` erneut abgespielt wird |

Zum Sichern oder Migrieren kopieren Sie die ersten vier JSON-Dateien. Die Gesamtzahl der Regeln ist auf 512 begrenzt (gemeinsam von Split und Block genutzt).

## Umgebung einrichten & aus dem Quellcode ausführen

### Entwicklungsanforderungen

| Komponente | Version / Hinweise |
| --- | --- |
| Betriebssystem | Windows 10/11 x64 (Administratorrechte) |
| Python | 3.12 x64 (verifiziert mit 3.12.3) |
| GUI-Laufzeit | PySide6 6.12.1 (Qt Quick / FluentWinUI3), shiboken6 6.12.1 |
| System / COM | psutil (verifiziert 7.2.2, >=5.9), pywin32 (verifiziert 312, >=306) |
| Paketierung (optional) | PyInstaller (verifiziert 6.22.3) |
| Treiber-Build (optional) | Visual Studio 2019/2022 Build Tools + Windows 10 SDK/WDK, Werkzeuge zum Testsignieren |

Die GUI ist eine eigenständige PySide6-App; Endbenutzer benötigen nur `NetPicker.exe` aus dem Paket und müssen Python nicht installiert haben.

### Klonen und Abhängigkeiten installieren

```powershell
git clone https://github.com/1378059546/NetPicker-Windows-Per-App-Router.git
cd NetPicker-Windows-Per-App-Router
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

Optionale Build-Abhängigkeit:

```powershell
pip install pyinstaller
```

> Wenn Sie über einen Proxy auf GitHub/PyPI zugreifen, konfigurieren Sie zuerst `HTTP_PROXY` / `HTTPS_PROXY` oder einen pip-Mirror.

### GUI aus dem Quellcode starten

Stellen Sie sicher, dass Treiber und Filterdienst installiert sind und laufen (siehe [Schnellstart](#schnellstart) und [WFP-Build-Hinweise](docs/wfp-poc0-build.md)), und führen Sie dann im Repository-Stammverzeichnis aus:

```powershell
python netpicker_main.py
```

- Beim Start ohne erhöhte Rechte werden Administratorrechte angefordert und die Anwendung startet sich selbst neu (UAC). Ein Einzelinstanz-Mutex `Global\NetPickerGuiSingleton_v1` aktiviert bei einem doppelten Start das vorhandene Fenster.
- Beim Start werden Regeln aus `C:\ProgramData\NetPicker` geladen und an den Treiber übermittelt. Verwenden Sie `--minimized`, um ausgeblendet im Tray zu starten.
- **Demo-Modus** liest/schreibt keine echten Regeln und greift nicht auf den WFP-Treiber zu, was für UI-Debugging und Screenshots praktisch ist:

```powershell
python netpicker_main.py --demo
python netpicker_main.py --demo --page 0 --screenshot build\split.png
```

`--page 0|1|2` wählt Split / Block / Einstellungen aus.

### Treiber- und Regelstatus prüfen

```powershell
python .\tools\rulectl\rulectl.py status
python .\tools\rulectl\rulectl.py version
python .\tools\rulectl\rulectl.py list-rules
```

`status` sollte `driverVersion: 2`, `bfeReady: 1`, `rulesLoaded: 1` melden (wenn Regeln geladen sind); `packetsRewritten` / `packetsBlocked` steigen mit dem Datenverkehr.

### Treiber-Build, Installation und Filterdienst (fortgeschritten)

- `scripts\build-poc0.ps1` kompiliert `driver\driver.c` und `driver\callout.c` mit MSVC `cl.exe` / `link.exe`, erzeugt eine test-signierte `build\poc0\NetPickerWfp.sys` und kopiert `NetPickerWfp.inf`. Das Skript verwendet fest vorgegebene Pfade für VS2019 Build Tools (MSVC 14.29) und Windows Kits 10.0.19041.0; passen Sie sie an Ihre Installation an oder öffnen Sie `driver\NetPickerWfp.vcxproj` mit Visual Studio + WDK.
- Siehe [`docs/wfp-poc0-build.md`](docs/wfp-poc0-build.md) für vollständige Schritte und Hinweise. Häufige Befehle mit erhöhten Rechten:

```powershell
# Enable test signing (Secure Boot must be off; takes effect after reboot)
bcdedit /set testsigning on

# Register and start the kernel driver service
sc.exe create NetPickerWfpPoc0 type= kernel start= auto binPath= C:\NetPicker\build\poc0\NetPickerWfp.sys
sc.exe start NetPickerWfpPoc0

# Install and start the user-mode filter service (NetPickerWfpAgent, replays rules)
C:\NetPicker\tools\rulectl\wfp_setup.exe install-service
```

- Nach dem Ändern von WFP-Ebenen/Callbacks in `callout.c` muss auch `tools\rulectl\wfp_setup.c` → `wfp_setup.exe` neu gebaut werden (Kompilierbefehl in `docs/wfp-poc0-build.md`).

## Build & Paketierung

`packaging/NetPicker.spec` bündelt die QML-UI, Symbole und die PySide6-QML-Laufzeit in einer einzigen `NetPicker.exe`. Im Repository-Stammverzeichnis:

```powershell
pip install pyinstaller
pyinstaller --noconfirm --clean --distpath build\gui-dist --workpath build\gui-work packaging\NetPicker.spec
```

Die Ausgabe ist `build\gui-dist\NetPicker.exe`. Ein Distributionspaket muss außerdem die Treiber-/Dienstdateien enthalten (siehe [Test-Build installieren](#test-build-installieren)); das bloße Kopieren der Exe reicht nicht aus, um den Kerneltreiber zu installieren.

## Repository-Struktur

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

## FAQ

**F: Warum müssen Secure Boot deaktiviert und die Testsignierung aktiviert sein?**

A: Der Treiber ist mit einem lokalen Testzertifikat signiert, nicht mit der offiziellen/WHQL-Signatur von Microsoft. Bei aktiviertem Secure Boot kann der test-signierte Treiber nicht geladen werden. Das „Testmodus“-Wasserzeichen auf dem Desktop ist zu erwarten. Für eine öffentliche Verteilung sind ein EV-Code-Signing-Zertifikat und eine Microsoft-Attestierung/WHQL erforderlich.

**F: Kein Fenster nach dem Start oder ein erneuter Start bewirkt nichts?**

A: Prüfen Sie, ob bereits eine Instanz läuft (die Einzelinstanz aktiviert das vorhandene Fenster), und stellen Sie sicher, dass Sie die Anwendung als Administrator ausführen. Beim ersten Start dauert das Laden von Treiber und Regeln einige Sekunden. Protokolle befinden sich unter `%TEMP%\netpicker-qml.log` und `%TEMP%\netpicker-crash.log`.

**F: Warum erscheint eine gerade hinzugefügte App nicht in der Split-Liste?**

A: Die Liste zeigt nur Apps, die an die aktuell ausgewählte Ziel-NIC gebunden sind. Wechseln Sie zu dieser NIC oder prüfen Sie den Kartenuntertitel bzw. den Hinweis am unteren Rand mit der Angabe „N Apps auf anderen NICs ausgeblendet“.

**F: Warum zeigen Live-Raten von Apps 0 B/s an, obwohl die App online ist?**

A: Raten pro App hängen von Windows-TCP-ESTATS unter Administratorrechten ab und zählen Byte-Differenzen nur für IPv4-TCP-Verbindungen. Reine UDP-Apps, reine IPv6-Apps, Apps ohne TCP-Verbindung oder inaktive Apps zeigen `0 B/s`. Raten auf NIC-Ebene und kumulierte Summen stammen aus Systemzählern und spiegeln den gesamten Datenverkehr wider. Wenn eine App auch nach mehreren Regeln bei 0 bleibt, aktualisieren Sie auf die neueste Version (ein Fehler beim Kürzen der Sampling-Daten wurde behoben).

**F: Warum wurde durch das Blockieren einer App auch andere Software abgeschaltet?**

A: Gemeinsam genutzte Komponenten (z. B. `WindowsPackageManagerServer.exe`, `winget.exe`, generische Updater) wurden möglicherweise automatisch mit gebündelt. Klappen Sie die `N related`-Pill der Hauptzeile in der Liste der blockierten Apps auf und stellen Sie das betreffende untergeordnete Element einzeln wieder her.

**F: Fallen gebundene Apps auf die Standard-NIC zurück, wenn die NIC getrennt wird oder sich die IP ändert?**

A: Nein. Regeln sind fail-closed: Wenn die Ziel-NIC nicht verfügbar ist, das Ziel für eine Adressfamilie fehlt oder die lokale Adresse eines neuen Flows nicht übereinstimmt, wird nur diese App blockiert; sie fällt niemals auf die Standardroute zurück, und nicht gebundene Apps sind nicht betroffen. Wenn sich die NIC erholt oder ihre IP ändert, folgt der Watchdog (ca. 0,18 s) der neuen primären IP und nimmt die Regeldurchsetzung wieder auf; alte Verbindungen können über „Veraltete Verbindungen trennen“ beendet oder die App neu gestartet werden.

**F: Warum verwendet eine App nach dem Ändern von Regeln, Modus oder NIC noch immer die alte Route?**

A: Windows wählt die Ausgangsschnittstelle beim Aufbau einer Verbindung; bestehende Sockets werden nicht automatisch neu gebunden. Klicken Sie in der Karte „Live-Verbindungen“ auf „Veraltete Verbindungen trennen“, um die alten Verbindungen der gebundenen App zu beenden (vom Treiber verfolgte Flows plus IPv4-TCP-Fallback), oder beenden und starten Sie die App vollständig neu. Bis dahin blockiert der Kernel-Guard alte Quelladressen, sodass sie niemals auf die Standard-NIC zurückfallen.

**F: Werden UWP-Apps oder alle Spiele unterstützt?**

A: Die Zuordnung von UWP-/AppContainer-Paketfamilien ist nicht implementiert und solche Apps werden nicht automatisch aufgelistet. Sie können versuchen, sie per Drag-and-drop oder über die Dateiauswahl hinzuzufügen, aber ihr Netzwerkverkehr wird möglicherweise nicht abgefangen. Einige Anti-Cheat- oder geschützte Prozesse können ebenfalls blockieren oder die Ausführung neben einem test-signierten Treiber verweigern.

## Sicherheit & bekannte Einschränkungen

- Der test-signierte Treiber und das Installationsprogramm sind ausschließlich für vertrauenswürdige persönliche/interne Testmaschinen bestimmt. Nicht auf Maschinen installieren, die sensible Daten enthalten, von Unternehmenssicherheitsrichtlinien verwaltet werden oder BitLocker einsetzen, wenn Neustarts unpraktisch sind. Nicht auf gemeinsam genutzten/Mehrbenutzer-Maschinen installieren (die Sicherheitsdeskriptoren der PoC-IOCTLs sind zu permissiv).
- Die Zuordnung von UWP-/AppContainer-Paketfamilien ist nicht implementiert; Systemdienste oder COM-Broker außerhalb des Installationsverzeichnisses werden zur Laufzeit anhand von Executable/Dienst/Prozessbaum erkannt und gemeldet, aber systemeigene Binärdateien unter `%SystemRoot%` werden nie automatisch hinzugefügt und nur dann als nicht abgedeckt aufgeführt, wenn sie Nicht-Loopback-Datenverkehr besitzen.
- Automatisch gebündelte verwandte Prozesse aus dem Produktbaum können generische Komponenten enthalten, die auch von anderer Software genutzt werden; entfernen oder stellen Sie sie bei Bedarf einzeln wieder her. Systemeigene Binärdateien unter `%SystemRoot%` werden nie automatisch hinzugefügt.
- Explizit gebundene UDP-Flows, die vor dem Anwenden einer neuen Regel erstellt wurden (einige Spiele/IM-Apps), sind möglicherweise nicht in der verfolgten Flow-Tabelle des Treibers; nutzen Sie „Veraltete Verbindungen trennen“ (verfolgte Flows werden vom Treiber abgebrochen, IPv4-TCP über `SetTcpEntry`-Fallback) oder starten Sie die App neu, damit sie sich unter der neuen Regel neu verbinden; bis dahin verhindert der Fail-closed-Guard einen Rückfall auf die Standard-NIC.
- Live-Raten pro App unterstützen ausschließlich IPv4-TCP-ESTATS; reine UDP- oder reine IPv6-Verbindungen können `0 B/s` anzeigen, obwohl ihr Datenverkehr per Split-Routing geleitet wird.
- Das Gesamtlimit für Regeln beträgt 512 (gemeinsam von Split + Block genutzt; verwandte Helfer verbrauchen Plätze).
- Nur auf einer VM mit Windows 10 22H2 (einschließlich Treiber-Stopp/Neuladen) und einem Host mit Windows 11 verifiziert; andere Windows-Versionen und ARM64 sind nicht getestet. Für eine öffentliche Veröffentlichung sind weiterhin eine ordnungsgemäße Treibersignierung, strengere IOCTL-ACLs und ein vollständiges Installationspaket erforderlich.

## Verwandte Dokumente

- [docs/wfp-plan.md](docs/wfp-plan.md) — WFP-Plan und Gesamtdesign
- [docs/wfp-compat-matrix.md](docs/wfp-compat-matrix.md) — Kompatibilitätsmatrix, Implementierungshinweise und Verifizierungsprotokolle
- [docs/wfp-poc0-build.md](docs/wfp-poc0-build.md) — Treiber-Build, Installation und Debugging

## Lizenz

Der Projektcode steht unter der MIT-Lizenz; siehe [`LICENSE`](LICENSE). Komponenten von Drittanbietern (PySide6, psutil, pywin32 usw.) unterliegen ihren eigenen Lizenzen.

---

[简体中文](README.md) | [English](README.en.md) | [日本語](README.ja.md) | **Deutsch** | [Français](README.fr.md) | [Español](README.es.md) | [Italiano](README.it.md) | [한국어](README.ko.md) · [Zurück nach oben](#netpicker)
