# BTicino MyHomeServer1

## Prima attivazione da HACS

Dopo aver scaricato MyHome da HACS, riavvia Home Assistant e torna su questa pagina. Se hai già configurato MyHome, aprilo dalla barra laterale.

[![Attiva MyHome](https://img.shields.io/badge/Attiva%20MyHome-0369A1?style=for-the-badge&logo=homeassistant&logoColor=white)](https://my.home-assistant.io/redirect/config_flow_start/?domain=myhomeserver1)

Conferma l’attivazione e apri **MyHome** dalla barra laterale. Alla prima configurazione il pannello cerca automaticamente MyHomeServer1 tramite mDNS e verifica la risposta OpenWebNet senza inviare credenziali. Seleziona il gateway, inserisci la password OpenWebNet e premi **Salva**.

Il modello mostrato prima dell’accesso deriva dal nome annunciato in rete. Controlla l’indirizzo IP prima di inserire la password. Se mDNS non trova il gateway, la ricerca prosegue con SSDP e una scansione locale sulle reti supportate. **Cerca gateway** ripete la ricerca completa. Puoi anche inserire l’indirizzo manualmente.

Se il collegamento non si apre, vai in **Impostazioni → Dispositivi e servizi → Aggiungi integrazione** e cerca **BTicino MyHomeServer1**.

L’integrazione, inclusa `mhs1lib`, è distribuita con [GNU GPL versione 3](LICENSE) (`GPL-3.0-only`).

Integrazione personalizzata Home Assistant per un gateway BTicino MyHomeServer1 tramite OpenWebNet. La versione **0.11.2** è stata provata con Home Assistant **2026.12.3**.

## Lingua del pannello

MyHome segue la lingua del profilo Home Assistant di ciascun utente. Il pannello supporta italiano, inglese, francese, tedesco e spagnolo. Per le altre lingue usa l’inglese. Per cambiare lingua basta aggiornare il profilo, senza riavviare Home Assistant.

I nomi dei dispositivi e delle aree rimangono quelli scelti dagli utenti. I telegrammi OpenWebNet e i dati dei file di esportazione mantengono il formato originale.

## Prima di iniziare

Servono un'installazione Home Assistant accessibile, un gateway raggiungibile e le sue credenziali. È necessario poter copiare file nella cartella di configurazione di Home Assistant e riavviare il sistema. Creare un backup nativo di Home Assistant prima di installare o aggiornare; se si usa già MyHome, esportare anche la configurazione JSON dal pannello e conservarla fuori dalla cartella dell'integrazione.

## Installazione manuale da ZIP

1. Scaricare il pacchetto ZIP della versione desiderata e aprirlo sul proprio computer.
2. Copiare la cartella `custom_components/myhomeserver1` del pacchetto nella cartella di configurazione di Home Assistant, ottenendo `<config>/custom_components/myhomeserver1/manifest.json`.
3. Riavviare Home Assistant.
4. Seguire le istruzioni di prima attivazione in cima alla pagina.
5. Apri **Scoperti** o importa un JSON, quindi verifica i dispositivi prima di aggiungerli. La scheda aggiorna automaticamente lo stato del gateway e i rilevamenti all’apertura e ogni tre secondi. **Cerca dispositivi** avvia una ricerca attiva sul BUS.

## Passaggio dalla 0.7.0

Il dominio è cambiato. Prima di sostituire la versione precedente, crea un backup completo ed esporta i dispositivi dal pannello MyHome. Disabilita la configurazione precedente per evitare due connessioni allo stesso gateway. Gli ID delle vecchie entità restano occupati finché la configurazione è presente.

Per partire con gli ID liberi, rimuovi la configurazione precedente dopo aver verificato il backup e l'esportazione. La rimozione elimina le personalizzazioni associate alle entità. Installa la nuova versione come indicato sopra, configura il gateway e importa il JSON dal pannello. Verifica gli ID usati da automazioni e dashboard.

## Dispositivi per stanza

Cerca per nome, stanza o indirizzo. Tocca una riga per selezionarla o il titolo della stanza per selezionare i dispositivi visibili in quella stanza. La selezione resta attiva cambiando filtro. Con **Assegna stanza** controlla il riepilogo, scegli la destinazione e conferma. **Ripristina** recupera le stanze precedenti dopo l'assegnazione. Per cambiare un singolo dispositivo usa **Modifica**.

## Uso

Su mobile, il pulsante menu accanto al titolo MyHome nella barra superiore apre la navigazione di Home Assistant anche durante lo scorrimento. La selezione dei dispositivi aggiorna soltanto le righe e la barra delle azioni multiple, senza ridisegnare la pagina.

Il pannello MyHome permette di gestire dispositivi e aree, importare ed esportare JSON, cercare indirizzi in **Scoperti**, consultare diagnostica e monitor e modificare le impostazioni del gateway. I candidati scoperti o importati richiedono verifica e conferma prima di essere aggiunti. Una ricerca senza risposta non prova che un dispositivo sia assente. Dopo un comando, verificare lo stato effettivo tramite gli aggiornamenti del BUS o una successiva lettura.

## Ripristino e rimozione

Per tornare alla situazione precedente dopo un aggiornamento, ripristinare il backup nativo creato prima dell'intervento seguendo la procedura di Home Assistant. Conservare separatamente anche l'export JSON per il recupero dei dispositivi; verificare configurazione ed entità dopo il ripristino.

Per disinstallare, esportare prima i dati da conservare. In **Impostazioni → Dispositivi e servizi**, rimuovere esplicitamente la configurazione; la rimozione elimina i dati associati all'istanza. Gli export conservati separatamente restano disponibili. Eliminare poi `custom_components/myhomeserver1` e riavviare Home Assistant.

## Marketplace

Il [repository MyHome](https://github.com/deiacovo/myhome-ha) distribuisce le versioni pubblicate.
