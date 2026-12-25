# NetPicker — Instradamento split per app e blocco di rete su Windows (WFP)

[简体中文](README.md) | [English](README.en.md) | [日本語](README.ja.md) | [Deutsch](README.de.md) | [Français](README.fr.md) | [Español](README.es.md) | **Italiano** | [한국어](README.ko.md)

Uno strumento Windows di instradamento split per app e di disconnessione da Internet basato su un **driver kernel WFP (Windows Filtering Platform)**: associa applicazioni diverse a una specifica NIC in uscita, mentre le regole vengono applicate nel kernel. Se la NIC di destinazione non è disponibile, l’applicazione adotta un comportamento **fail-closed** (bloccata) e non ricade mai sulla rotta predefinita. L’interfaccia grafica è realizzata con PySide6 + Qt Quick (tema scuro `FluentWinUI3`). È un’alternativa open source a ForceBindIP.

> Questa è una **build con firma di test**: il driver non è firmato ufficialmente né certificato WHQL da Microsoft ed è destinato solo a macchine di test personali o interne. Prima dell’installazione, Secure Boot deve essere disattivato e la firma di test di Windows abilitata. Vedere [Sicurezza e limiti noti](#sicurezza-e-limiti-noti).

## Contenuti

- [Funzionalità](#funzionalità)
- [Screenshot](#screenshot)
- [Avvio rapido](#avvio-rapido)
- [Guida all’uso](#guida-alluso)
- [Configurazione dell’ambiente ed esecuzione dal codice sorgente](#configurazione-dellambiente-ed-esecuzione-dal-codice-sorgente)
- [Compilazione e pacchettizzazione](#compilazione-e-pacchettizzazione)
- [Struttura del repository](#struttura-del-repository)
- [FAQ](#faq)
- [Sicurezza e limiti noti](#sicurezza-e-limiti-noti)
- [Documenti correlati](#documenti-correlati)
- [Licenza](#licenza)

## Funzionalità

- **Instradamento split per app a livello di kernel**: WFP `ALE_BIND_REDIRECT` + `ALE_CONNECT_REDIRECT` + blocco `ALE_AUTH_CONNECT` + guardia in uscita. Non sono necessari proxy, relay su loopback o monitor residenti. Sia la riscrittura del bind UDP sia quella della connessione TCP avvengono nel kernel. Le regole di percorso corrispondono al percorso canonico completo dell’eseguibile, quindi un exe con lo stesso nome in un’altra cartella non viene interessato.
- **Blocco delle app a livello di kernel**: regole strict a destinazione zero combinate con `FwpsFlowAbort0` bloccano le nuove connessioni e chiudono immediatamente i flussi TCP/UDP già stabiliti.
- **Fail-closed per progettazione**: quando la NIC di destinazione è inattiva/disabilitata, manca una famiglia di indirizzi o l’indirizzo locale di un nuovo flusso non corrisponde alla destinazione, viene bloccata solo l’app associata. Il traffico non ricade mai sulla rotta predefinita; le app non associate non sono interessate.
- **Raggruppamento automatico dei processi correlati**: quando si associa o si blocca un’app principale, viene analizzata ricorsivamente l’intera radice di installazione del prodotto alla ricerca di aggiornatori, helper, servizi e processi figli (nessun limite di 8; limitato solo dal budget residuo di 512 regole; i binari di proprietà del sistema in %SystemRoot% non vengono mai aggiunti automaticamente); i processi correlati comparsi in seguito vengono completati automaticamente a runtime. Le righe sono compresse per impostazione predefinita in una pillola `N associati` e possono essere espanse; modifiche alla modalità, riassociazioni e rimozioni si applicano all’intero gruppo, ma le singole righe correlate possono comunque essere gestite separatamente.
- **Selettore app**: a sinistra sono elencate le app installate (ricavate dai collegamenti del menu Start/desktop) unite a quelle in esecuzione, con ricerca, filtri Tutte/In esecuzione/Installate e caselle di selezione multipla. A destra viene mostrato il riquadro «App selezionate». È disponibile una finestra di dialogo nativa di Windows per aggiungere qualsiasi file `.exe`/`.lnk`.
- **Elenco split per NIC**: l’elenco dello split mostra solo le app associate alla NIC di destinazione attualmente selezionata. Le app associate ad altre NIC sono nascoste, con un conteggio visibile delle stesse; cambiare la NIC di destinazione non riassocia le app esistenti.
- **Interfaccia multilingue**: consente di passare immediatamente tra cinese semplificato / inglese / giapponese / tedesco / francese / spagnolo / italiano / coreano in Impostazioni → Lingua; la scelta viene salvata in `settings.json` e persiste tra i riavvii.
- **Monitoraggio in tempo reale**: velocità di upload/download per app (TCP ESTATS con privilegi di amministratore), velocità in tempo reale della NIC e grafico degli ultimi 60 secondi, traffico cumulativo per NIC (reimpostabile e persistente tra i riavvii) ed elenco delle connessioni attive.
- **Area di notifica e avvio automatico**: istanza singola, regole persistenti caricate automaticamente all’avvio; all’uscita le regole del driver vengono rilasciate ma la configurazione salvata viene conservata; riduzione facoltativa nell’area di notifica e attività di avvio automatico con elevazione all’accesso.
- **Limite di regole**: split e blocco condividono al massimo 512 regole kernel (anche gli helper correlati occupano slot).

## Screenshot

![Instradamento split](docs/images/en/screenshot-split.png)

*Instradamento split: sono elencate solo le app associate alla NIC di destinazione selezionata; il pulsante «Aggiungi app» si trova nell’intestazione della scheda dell’elenco; gli helper correlati sono compressi come «N associati».*

![Selettore app](docs/images/en/screenshot-picker.png)

*Selettore app: cerca, filtra e seleziona più app locali a sinistra, controlla le app selezionate a destra o apri la finestra di dialogo nativa di selezione file.*

![Blocco app](docs/images/en/screenshot-block.png)

*Blocco app: trascina le app in esecuzione a destra oppure usa «Seleziona app» / «Selezione manuale» per aggiungere programmi.*

## Avvio rapido

### Requisiti di sistema

- Windows 10 22H2 / Windows 11 (64 bit; verificato su una VM Windows 10 22H2 e un host Windows 11)
- Account amministratore
- **Secure Boot disattivato** (richiesto dal driver con firma di test)
- **Firma di test di Windows abilitata** (gestita dal programma di installazione; riavvio necessario)
- Se BitLocker/crittografia del dispositivo è abilitato, eseguire il backup della chiave di recupero o sospendere prima la protezione
- Gli utenti finali hanno bisogno solo di `NetPicker.exe` dal pacchetto; non è richiesta l’installazione di Python o di altri runtime

### Installazione della build di test

1. Ottenere il pacchetto di test (ad es. `NetPicker-friend-test.zip`) ed **estrarre l’intera cartella** in una posizione fissa (ad es. `D:\NetPicker`). Non copiare solo `NetPicker.exe`. Il pacchetto contiene `NetPicker.exe`, `tools\rulectl\wfp_setup.exe`, `build\poc0\NetPickerWfp.sys`, `NetPickerWfp.inf`, il certificato di test e gli script di installazione/disinstallazione.
2. Fare doppio clic su `1-*.cmd` (lo script di installazione della build di test) e accettare la richiesta UAC. Lo script:
   - verifica che Secure Boot sia disattivato (e, in caso contrario, indica come disattivarlo nel BIOS/UEFI);
   - importa il certificato di test in `Trusted Root Certification Authorities` e `Trusted Publishers` di Local Machine;
   - esegue `bcdedit /set testsigning on` e chiede di riavviare subito o più tardi;
   - dopo il riavvio, eseguire di nuovo `1-*.cmd`: registra e avvia il servizio driver kernel `NetPickerWfpPoc0` e il servizio di filtro `NetPickerWfpAgent`, quindi avvia `NetPicker.exe`.
3. La filigrana "Test Mode" nell’angolo inferiore destro del desktop è normale. Non riattivare Secure Boot dopo l’installazione, altrimenti il driver non può essere caricato.
4. NetPicker richiede automaticamente i privilegi di amministratore. Può essere eseguita solo un’istanza alla volta; un nuovo avvio attiva la finestra esistente.

### Disinstallazione / ripristino

Fare doppio clic su `2-*.cmd` (lo script di disinstallazione/ripristino) e seguire le istruzioni per chiudere NetPicker, rimuovere i servizi driver/filtro e il certificato di test e disattivare la firma di test (di solito è necessario un riavvio). Se lo si desidera, riattivare successivamente Secure Boot nel BIOS/UEFI.

### Verifica manuale di driver/servizi (facoltativa)

Per aggiornare solo `NetPicker.exe` mantenendo i driver/servizi esistenti, chiudere la vecchia GUI, sostituire l’exe e avviarlo di nuovo. Eseguire come amministratore:

```powershell
sc.exe query NetPickerWfpPoc0
sc.exe query NetPickerWfpAgent
```

Per ricaricare il driver, arrestare prima `NetPickerWfpAgent` e poi `NetPickerWfpPoc0` (altrimenti `sc stop` restituisce l’errore 1051), quindi riavviarli; il driver rimuove i contesti dei flussi tracciati e annulla la registrazione delle callout allo scaricamento, e `rulectl.py status` dovrebbe poi riportare `bfeReady: 1`. Se i driver/servizi non sono ancora installati, seguire [Installazione della build di test](#installazione-della-build-di-test) o consultare [`docs/wfp-poc0-build.md`](docs/wfp-poc0-build.md).

## Guida all’uso

### Instradamento split

1. **Scegliere la NIC di destinazione**: usare il menu a discesa in alto nella scheda «NIC di destinazione» a destra (USB / Ethernet / Wi-Fi ecc.). Il pulsante di aggiornamento enumera nuovamente gli adattatori. Sotto sono mostrati lo stato della NIC, la velocità in tempo reale, il grafico degli ultimi 60 secondi e i totali cumulativi di upload/download; «Reimposta» azzera i contatori cumulativi di tutte le NIC senza influire su velocità in tempo reale, connessioni o regole.
2. **Aggiungere app**:
   - Fare clic su **Aggiungi app** a destra nell’intestazione della scheda elenco «App associate» (subito sopra l’elenco);
   - oppure trascinare file `.exe` / `.lnk` da Esplora file nell’area dell’elenco.
   - nel selettore, a sinistra sono elencate le app locali: le app installate vengono ricavate dai collegamenti del menu Start/desktop e unite alle app attualmente in esecuzione. Cercare e filtrare per Tutte / In esecuzione / Installate; fare clic sulle righe per selezionare più app. Il riquadro «App selezionate» a destra consente di rimuovere elementi prima della conferma. In alto è mostrata la NIC di destinazione corrente.
   - Fare clic su «Sfoglia…» per aprire la finestra di dialogo nativa di Windows e aggiungere app non presenti nell’elenco. Fare clic su «Associa selezionate» per associarle alla NIC di destinazione corrente e tornare alla pagina di instradamento split. I collegamenti `.lnk` vengono risolti nei percorsi `.exe` reali.
3. **Elenco filtrato per NIC di destinazione**: l’elenco a sinistra «App associate» mostra solo le app associate alla NIC di destinazione selezionata. Le app associate ad altre NIC sono nascoste, con il conteggio indicato nel sottotitolo della scheda, nell’avviso in basso o nello stato vuoto. Cambiare NIC modifica solo l’elenco e non riassocia mai le app esistenti.
4. **Modalità Strict / Compat**: il pulsante «Modalità» di ogni riga alterna la regola (se applicato a un’app principale, aggiorna l’intero gruppo correlato):
   - **Strict (predefinita)**: riscrive sia i bind unicast con wildcard sia quelli espliciti (consigliata per TIM, QQ, giochi e altre app UDP che associano esplicitamente una NIC locale);
   - **Compat**: riscrive solo i bind con wildcard; i bind espliciti verso un indirizzo diverso da quello di destinazione vengono bloccati dal comportamento fail-closed e non ricadono mai sulla NIC predefinita.
   - Nessuna delle due modalità ricade sulla NIC predefinita in caso di errore.
5. **Raggruppamento automatico dei processi correlati**: quando si associa un’app principale, viene analizzata ricorsivamente l’intera radice di installazione del prodotto e vengono aggiunti aggiornatori, helper, componenti del gestore pacchetti ecc. come regole correlate destinate alla stessa NIC (nessun limite di 8; limitato solo dal budget residuo di 512 regole; i binari di proprietà del sistema in `%SystemRoot%` sono esclusi). Una scansione in background rileva continuamente nuovi helper, processi figli e servizi Windows e completa automaticamente le regole mancanti. L’elenco mostra per impostazione predefinita le righe principali, ciascuna con una pillola `N associati` per espandere/comprimere il gruppo (le righe figlio riportano il badge «Associato»). Riassociare o cambiare modalità aggiorna l’intero gruppo; rimuovere un’app principale rimuove il gruppo, mentre rimuovere un figlio elimina solo quel figlio. Gli helper bloccati separatamente restano bloccati. In caso di spazio insufficiente, l’app principale ha priorità e viene mostrato un avviso.
6. **Dati e connessioni in tempo reale**: ogni riga di regola mostra indirizzo di destinazione, protocollo, stato e velocità live di upload/download; la scheda «Connessioni live» sotto elenca i socket attivi delle app associate e segnala processi/servizi non coperti con traffico non loopback (ruolo: app/servizio/helper/discendente; motivo: proprietà del sistema / budget regole). I socket delle app associate il cui IP locale non corrisponde alla destinazione della regola vengono contrassegnati come obsoleti e possono essere chiusi con «Chiudi connessioni obsolete» per riconnettersi secondo la regola corrente. Le velocità per app si basano su TCP ESTATS con privilegi di amministratore (connessioni TCP IPv4); connessioni solo UDP, solo IPv6 o inattive possono mostrare `0 B/s`. Le velocità live a livello di NIC provengono dai contatori di sistema.
7. **Quando le regole diventano effettive**: le regole split appena aggiunte usano Strict per impostazione predefinita e vengono applicate immediatamente. All’avvio l’app carica `rules.json` e invia nuovamente le regole. Dopo l’aggiunta/riassociazione/cambio di modalità di una regola, le connessioni esistenti e i vecchi socket possono essere chiusi con «Chiudi connessioni obsolete» nella scheda «Connessioni live» (`FwpsFlowAbort0` del driver più fallback `SetTcpEntry` per TCP IPv4) o chiusi completamente riavviando l’app affinché si riconnettano con la nuova regola; fino ad allora non ricadono mai sulla rotta predefinita (in modalità Strict la guardia kernel blocca i vecchi indirizzi di origine).

### Blocco app

- L’elenco «App locali» a sinistra mostra le app desktop in esecuzione (con ricerca). Trascinare un’app nella scheda «App bloccate» a destra per interrompere immediatamente tutta la sua connettività di rete. È anche possibile fare clic su **Seleziona app** nella barra superiore o su **Selezione manuale** a sinistra per aprire la finestra di dialogo nativa di Windows e aggiungere file `.exe`/`.lnk`, oppure rilasciare file esterni sulla scheda di destra.
- Il kernel usa regole strict a destinazione zero + `FwpsFlowAbort0`: le connessioni TCP/UDP stabilite vengono interrotte e le nuove connessioni vengono bloccate a livello di `ALE_AUTH_CONNECT`.
- Il blocco analizza anche ricorsivamente l’intera radice di installazione del prodotto (nessun limite di 8; limitato dal budget residuo di 512 regole; i binari di proprietà del sistema in `%SystemRoot%` sono esclusi). Per impostazione predefinita le righe correlate sono compresse in una pillola `N associati`. Trascinando indietro l’app principale o facendo clic su «Ripristina» si ripristina l’intero gruppo; il ripristino di un singolo figlio ripristina solo quello. «Ripristina tutte» svuota l’elenco dei blocchi.
- L’elenco dei blocchi è memorizzato in `C:\ProgramData\NetPicker\blocked_apps.json` e viene unito alle regole split prima dell’invio al driver (una regola strict a destinazione zero per ogni app bloccata; al massimo 512 regole condivise con lo split; in caso di spazio insufficiente, l’app principale viene mantenuta e gli helper omessi vengono segnalati).
- **Il blocco ha priorità sullo split**: se un’app corrisponde sia a regole split sia a regole di blocco, si applica la regola di blocco. Dopo lo sblocco, la sua regola split riprende automaticamente se ancora presente.
- **Nota**: gli helper raggruppati possono includere componenti condivisi con altri software (ad es. `WindowsPackageManagerServer.exe`, `winget.exe`). Bloccarli influisce sugli altri chiamanti locali dello stesso eseguibile; espandere la pillola `N associati` della riga principale e ripristinare individualmente quel figlio se non necessario.

### Impostazioni e area di notifica

- **Avvia con Windows**: crea l’attività pianificata `NetPickerAutostart` eseguita all’accesso con privilegi elevati, che avvia il programma ridotto nell’area di notifica (`--minimized`). Deselezionando l’opzione, l’attività viene rimossa.
- **Riduci nell’area di notifica alla chiusura**: se selezionata, la chiusura della finestra la nasconde soltanto nell’area di notifica e le regole restano attive. Fare clic con il pulsante sinistro o doppio clic sull’icona nell’area di notifica per mostrare la finestra principale; il clic destro offre «Mostra finestra principale» o «Esci e rilascia regole».
- Se non selezionata, alla chiusura viene chiesta conferma e il programma si chiude. L’uscita (o «Esci e rilascia regole» dall’area di notifica) cancella le regole del driver e il blob persistente delle regole, ma conserva `rules.json` / `blocked_apps.json`, che vengono ricaricati automaticamente al successivo avvio.
- **Lingua**: scegliere cinese semplificato / inglese / giapponese / tedesco / francese / spagnolo / italiano / coreano dal menu a discesa «Lingua» nella pagina Impostazioni; l’interfaccia si aggiorna immediatamente e la scelta viene salvata automaticamente per gli avvii futuri.
- La pagina Impostazioni mostra lo stato del motore kernel, la versione del driver, il numero di regole, i contatori di riscritture/blocchi e lo stato dell’avvio automatico e dell’area di notifica.

### File di dati e stato

| Percorso | Funzione |
| --- | --- |
| `C:\ProgramData\NetPicker\rules.json` | Regole split (indirizzo della NIC di destinazione, modalità, informazioni sul gruppo correlato) |
| `C:\ProgramData\NetPicker\blocked_apps.json` | Elenco delle app bloccate (con i gruppi correlati) |
| `C:\ProgramData\NetPicker\settings.json` | Preferenze come avvio automatico, riduzione nell’area di notifica alla chiusura e lingua dell’interfaccia |
| `C:\ProgramData\NetPicker\traffic_stats.json` | Byte cumulativi di upload/download per NIC (persistenti tra i riavvii, reimpostabili dall’interfaccia) |
| `C:\ProgramData\NetPicker\icons\` | Icone delle app memorizzate nella cache |
| `HKLM\SOFTWARE\NetPicker\RuleSetV1` | Blob persistente delle regole riapplicato da `NetPickerWfpAgent` dopo il riavvio o il riavvio di BFE |

Per eseguire il backup o la migrazione, copiare i primi quattro file JSON. Il numero totale di regole è limitato a 512 (condivise tra split e blocco).

## Configurazione dell’ambiente ed esecuzione dal codice sorgente

### Requisiti di sviluppo

| Componente | Versione / note |
| --- | --- |
| Sistema operativo | Windows 10/11 x64 (privilegi di amministratore) |
| Python | 3.12 x64 (verificato con 3.12.3) |
| Runtime GUI | PySide6 6.12.1 (Qt Quick / FluentWinUI3), shiboken6 6.12.1 |
| Sistema / COM | psutil (verificato 7.2.2, >=5.9), pywin32 (verificato 312, >=306) |
| Pacchettizzazione (facoltativa) | PyInstaller (verificato 6.22.3) |
| Compilazione del driver (facoltativa) | Visual Studio 2019/2022 Build Tools + Windows 10 SDK/WDK, strumenti per la firma di test |

L’interfaccia grafica è un’app PySide6 autonoma; gli utenti finali hanno bisogno solo di `NetPicker.exe` dal pacchetto e non hanno bisogno di Python installato.

### Clonazione e installazione delle dipendenze

```powershell
git clone https://github.com/1378059546/NetPicker-Windows-Per-App-Router.git
cd NetPicker-Windows-Per-App-Router
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

Dipendenze facoltative per la build:

```powershell
pip install pyinstaller
```

> Se si accede a GitHub/PyPI tramite un proxy, configurare prima `HTTP_PROXY` / `HTTPS_PROXY` o un mirror pip.

### Avvio della GUI dal codice sorgente

Assicurarsi che il driver e il servizio di filtro siano installati e in esecuzione (vedere [Avvio rapido](#avvio-rapido) e [Note di compilazione WFP](docs/wfp-poc0-build.md)), quindi eseguire dalla radice del repository:

```powershell
python netpicker_main.py
```

- Se avviata senza privilegi elevati, richiede i privilegi di amministratore e si riavvia (UAC). Un mutex per istanza singola `Global\NetPickerGuiSingleton_v1` attiva la finestra esistente in caso di avvio duplicato.
- All’avvio carica le regole da `C:\ProgramData\NetPicker` e le invia al driver. Usare `--minimized` per avviare nascosto nell’area di notifica.
- La **modalità demo** non legge/scrive le regole reali né tocca il driver WFP, il che è comodo per il debug dell’interfaccia e per gli screenshot:

```powershell
python netpicker_main.py --demo
python netpicker_main.py --demo --page 0 --screenshot build\split.png
```

`--page 0|1|2` seleziona Routing diviso / Blocco app / Impostazioni.

### Verifica dello stato del driver e delle regole

```powershell
python .\tools\rulectl\rulectl.py status
python .\tools\rulectl\rulectl.py version
python .\tools\rulectl\rulectl.py list-rules
```

`status` dovrebbe riportare `driverVersion: 2`, `bfeReady: 1`, `rulesLoaded: 1` (quando le regole sono caricate); `packetsRewritten` / `packetsBlocked` aumentano con il traffico.

### Compilazione del driver, installazione e servizio di filtro (avanzato)

- `scripts\build-poc0.ps1` compila `driver\driver.c` e `driver\callout.c` con `cl.exe` / `link.exe` di MSVC, produce un `build\poc0\NetPickerWfp.sys` con firma di test e copia `NetPickerWfp.inf`. Lo script contiene percorsi codificati per VS2019 Build Tools (MSVC 14.29) e Windows Kits 10.0.19041.0; adattarli alla propria installazione oppure aprire `driver\NetPickerWfp.vcxproj` con Visual Studio + WDK.
- Per passaggi completi e avvertenze, vedere [`docs/wfp-poc0-build.md`](docs/wfp-poc0-build.md). Comandi comuni con privilegi elevati:

```powershell
# Enable test signing (Secure Boot must be off; takes effect after reboot)
bcdedit /set testsigning on

# Register and start the kernel driver service
sc.exe create NetPickerWfpPoc0 type= kernel start= auto binPath= C:\NetPicker\build\poc0\NetPickerWfp.sys
sc.exe start NetPickerWfpPoc0

# Install and start the user-mode filter service (NetPickerWfpAgent, replays rules)
C:\NetPicker\tools\rulectl\wfp_setup.exe install-service
```

- Dopo aver modificato livelli/callback WFP in `callout.c`, ricompilare anche `tools\rulectl\wfp_setup.c` → `wfp_setup.exe` (comando di compilazione in `docs/wfp-poc0-build.md`).

## Compilazione e pacchettizzazione

`packaging/NetPicker.spec` raggruppa l’interfaccia QML, le icone e il runtime QML di PySide6 in un unico `NetPicker.exe`. Dalla radice del repository:

```powershell
pip install pyinstaller
pyinstaller --noconfirm --clean --distpath build\gui-dist --workpath build\gui-work packaging\NetPicker.spec
```

L’output è `build\gui-dist\NetPicker.exe`. Un pacchetto di distribuzione deve includere anche i file del driver e del servizio (vedere [Installazione della build di test](#installazione-della-build-di-test)); copiare solo l’exe non consente di installare il driver kernel.

## Struttura del repository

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

**D: Perché Secure Boot deve essere disattivato e la firma di test abilitata?**

R: Il driver è firmato con un certificato di test locale, non con la firma ufficiale/WHQL di Microsoft. Con Secure Boot attivo, il driver con firma di test non può essere caricato. La filigrana "Test Mode" sul desktop è prevista. La distribuzione pubblica richiede un certificato di firma del codice EV e l’attestazione/WHQL di Microsoft.

**D: Nessuna finestra dopo l’avvio, oppure un nuovo avvio non fa nulla?**

R: Verificare se è già in esecuzione un’istanza (l’istanza singola attiva la finestra esistente) e assicurarsi di eseguire il programma come amministratore. Il primo avvio richiede alcuni secondi per caricare il driver e le regole. I log si trovano in `%TEMP%\netpicker-qml.log` e `%TEMP%\netpicker-crash.log`.

**D: Perché un’app appena aggiunta non compare nell’elenco dello split?**

R: L’elenco mostra solo le app associate alla NIC di destinazione attualmente selezionata. Passare a quella NIC oppure controllare il sottotitolo/avviso in basso della scheda che indica «N app associate ad altre NIC sono nascoste».

**D: Perché le velocità live delle app mostrano 0 B/s anche se l’app è online?**

R: Le velocità per app dipendono da Windows TCP ESTATS con privilegi di amministratore e contano le variazioni di byte solo per le connessioni TCP IPv4. Le app solo UDP, solo IPv6, senza connessioni TCP o inattive mostrano `0 B/s`. Le velocità a livello di NIC e i totali cumulativi provengono dai contatori di sistema e riflettono il traffico complessivo. Se un’app resta a 0 anche dopo diverse regole, aggiornare all’ultima versione (è stato corretto un bug di troncamento del campionamento).

**D: Perché bloccando un’app è stata interrotta anche la rete di altro software?**

R: Potrebbero essere stati raggruppati automaticamente componenti condivisi (ad es. `WindowsPackageManagerServer.exe`, `winget.exe`, aggiornatori generici). Espandere la pillola `N associati` della riga principale nell’elenco dei blocchi e ripristinare individualmente il figlio interessato.

**D: Le app associate ricadranno sulla NIC predefinita quando la NIC si disconnette o l’IP cambia?**

R: No. Le regole sono fail-closed: quando la NIC di destinazione non è disponibile, manca una destinazione per la famiglia di indirizzi o l’indirizzo locale di un nuovo flusso non corrisponde, viene bloccata solo quell’app; non ricade mai sulla rotta predefinita e le app non associate non sono interessate. Quando la NIC si ripristina o il suo IP cambia, il watchdog (~0.18 s) segue il nuovo IP primario e riprende; le vecchie connessioni possono essere chiuse con «Chiudi connessioni obsolete» o riavviando l’app.

**D: Perché un’app usa ancora la vecchia rotta dopo aver cambiato regole, modalità o NIC?**

R: Windows sceglie l’interfaccia di uscita quando viene stabilita una connessione; i socket esistenti non vengono riassociati automaticamente. Fare clic su «Chiudi connessioni obsolete» nella scheda «Connessioni live» per chiudere le vecchie connessioni dell’app associata (flussi tracciati dal driver più fallback TCP IPv4), oppure chiudere completamente l’app e riavviarla. Fino ad allora la guardia kernel blocca i vecchi indirizzi di origine, che non ricadono mai sulla NIC predefinita.

**D: Le app UWP o tutti i giochi sono supportati?**

R: La corrispondenza per famiglia di pacchetti UWP / AppContainer non è implementata e tali app non vengono elencate automaticamente. È possibile provare a trascinarle o sfogliarle, ma la loro rete potrebbe non essere intercettata. Alcuni processi anticheat/protetti potrebbero inoltre bloccare il programma o rifiutarsi di essere eseguiti in presenza di un driver con firma di test.

## Sicurezza e limiti noti

- Il driver con firma di test e il programma di installazione sono destinati esclusivamente a macchine di test personali o interne affidabili. Non installarli su macchine che contengono dati sensibili, gestite da politiche di sicurezza aziendali o con BitLocker attivo laddove i riavvii siano scomodi. Non installarli su macchine condivise o multiutente (i descrittori di sicurezza IOCTL della PoC sono permissivi).
- La corrispondenza per famiglia di pacchetti UWP / AppContainer non è implementata; i servizi di sistema o i broker COM esterni alla directory di installazione vengono rilevati/segnalati a runtime tramite eseguibile/servizio/albero dei processi, ma i binari di proprietà del sistema in `%SystemRoot%` non vengono mai aggiunti automaticamente e sono elencati come non coperti solo se possiedono traffico non loopback.
- I processi correlati raggruppati automaticamente dall’albero del prodotto possono includere componenti generici condivisi con altri software; rimuoverli o ripristinarli individualmente se necessario. I binari di proprietà del sistema in `%SystemRoot%` non vengono mai aggiunti automaticamente.
- I flussi UDP con bind esplicito creati prima di applicare una nuova regola (alcuni giochi/app di messaggistica istantanea) potrebbero non essere nella tabella dei flussi tracciati dal driver; usare «Chiudi connessioni obsolete» (i flussi tracciati vengono chiusi dal driver, TCP IPv4 tramite fallback `SetTcpEntry`) o riavviare l’app affinché si riconnettano con la nuova regola; nel frattempo la guardia fail-closed impedisce la ricaduta sulla NIC predefinita.
- Le velocità live per app supportano solo TCP ESTATS IPv4; le connessioni solo UDP o solo IPv6 possono mostrare `0 B/s` anche se il loro traffico viene instradato correttamente.
- Il limite totale è di 512 regole (condivise tra split + blocco; gli helper correlati occupano slot).
- Verificato solo su una VM Windows 10 22H2 (incluso arresto/ricaricamento del driver) e un host Windows 11; altre versioni di Windows e ARM64 non sono state testate. Il rilascio pubblico richiede ancora una firma corretta del driver, ACL IOCTL più restrittive e un programma di installazione pacchettizzato.

## Documenti correlati

- [docs/wfp-plan.md](docs/wfp-plan.md) — piano WFP e progettazione complessiva
- [docs/wfp-compat-matrix.md](docs/wfp-compat-matrix.md) — matrice di compatibilità, note di implementazione e registrazioni di verifica
- [docs/wfp-poc0-build.md](docs/wfp-poc0-build.md) — compilazione, installazione e debug del driver

## Licenza

Il codice del progetto è distribuito con licenza MIT; vedere [`LICENSE`](LICENSE). I componenti di terze parti (PySide6, psutil, pywin32 ecc.) seguono le rispettive licenze.

---

[简体中文](README.md) | [English](README.en.md) | [日本語](README.ja.md) | [Deutsch](README.de.md) | [Français](README.fr.md) | [Español](README.es.md) | **Italiano** | [한국어](README.ko.md) · [Torna su](#netpicker)
