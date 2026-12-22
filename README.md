# BTicino MyHomeServer1 DEV

Integrazione personalizzata Home Assistant per un gateway BTicino MyHomeServer1 tramite OpenWebNet. La versione presente è la **0.7.0**; la verifica di riferimento usa Home Assistant **2026.12.3**. Non sono dichiarate compatibilità con versioni precedenti.

## Prima di iniziare

Servono un'installazione Home Assistant accessibile, un gateway raggiungibile e le sue credenziali. È necessario poter copiare file nella cartella di configurazione di Home Assistant e riavviare il sistema. Creare un backup nativo di Home Assistant prima di installare o aggiornare; se si usa già DEV, esportare anche la configurazione JSON dal pannello e conservarla fuori dalla cartella dell'integrazione.

## Installazione manuale da ZIP

1. Scaricare `mhs1_dev-0.7.0.zip` e aprirlo sul proprio computer.
2. Copiare la cartella `custom_components/mhs1_dev` del pacchetto nella cartella di configurazione di Home Assistant, ottenendo `<config>/custom_components/mhs1_dev/manifest.json`.
3. Riavviare Home Assistant.
4. In **Impostazioni → Dispositivi e servizi**, aggiungere e configurare **BTicino MyHomeServer1 (OpenWebNet) DEV** con i dati del gateway. Aprire quindi **MyHome DEV**.
5. Una nuova configurazione non include un inventario di dispositivi: usare la ricerca in **Scoperti** o importare un JSON, quindi verificare i dispositivi prima di aggiungerli.

## Aggiornamento dalla 0.6.2

1. Creare un backup nativo e conservare un export JSON della configurazione DEV.
2. Sostituire i file di `custom_components/mhs1_dev` con quelli della 0.7.0. Conservare la cartella `.storage` di Home Assistant e il suo contenuto.
3. Riavviare Home Assistant e aprire MyHome DEV. Controllare gateway, dispositivi, entità e automazioni.

L'aggiornamento mantiene il dominio `mhs1_dev`, la stessa configurazione e gli identificativi esistenti: non rimuovere la configurazione precedente e non crearne una nuova per aggiornare.

## Uso

Il pannello MyHome DEV permette di gestire dispositivi e aree, importare ed esportare JSON, cercare indirizzi in **Scoperti**, consultare diagnostica e monitor e modificare le impostazioni del gateway. I candidati scoperti o importati richiedono verifica e conferma prima di essere aggiunti. Una ricerca senza risposta non prova che un dispositivo sia assente. Dopo un comando, verificare lo stato effettivo tramite gli aggiornamenti del BUS o una successiva lettura.

## Ripristino e rimozione

Per tornare alla situazione precedente dopo un aggiornamento, ripristinare il backup nativo creato prima dell'intervento seguendo la procedura di Home Assistant. Conservare separatamente anche l'export JSON per il recupero dei dispositivi; verificare configurazione ed entità dopo il ripristino.

Per disinstallare, esportare prima i dati da conservare. In **Impostazioni → Dispositivi e servizi**, rimuovere esplicitamente la configurazione DEV; la rimozione elimina i dati associati all'istanza. Gli export conservati separatamente restano disponibili. Eliminare poi `custom_components/mhs1_dev` e riavviare Home Assistant.

## Marketplace

Da Home Assistant 2026.11 Marketplace integra HACS. Il repository di distribuzione previsto è [deiacovo/myhome-ha](https://github.com/deiacovo/myhome-ha). Dopo la pubblicazione, usare **Impostazioni → Marketplace → Aggiungi da link**, inserire `https://github.com/deiacovo/myhome-ha` e seguire il flusso di installazione. Per aggiornare un'installazione esistente preservare la config entry e riavviare Home Assistant. La copia locale non attesta la pubblicazione del repository. Per dettagli e requisiti consultare la [documentazione ufficiale di Marketplace](https://www.home-assistant.io/integrations/marketplace/) e le [note di Home Assistant 2026.11](https://www.home-assistant.io/blog/2026/11/04/release-202611/).
