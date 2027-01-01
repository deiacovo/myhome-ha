# BTicino MyHomeServer1 per Home Assistant

**MyHome 1.0** collega Home Assistant al gateway BTicino MyHomeServer1 tramite OpenWebNet sulla rete locale. Dal pannello **MyHome** puoi cercare i dispositivi, assegnarli alle stanze e gestire i gruppi del bus. Le entità che aggiungi sono disponibili nelle dashboard e nelle automazioni di Home Assistant.

[![HACS Action](https://github.com/deiacovo/myhome-ha/actions/workflows/hacs.yml/badge.svg)](https://github.com/deiacovo/myhome-ha/actions/workflows/hacs.yml)
[![Hassfest](https://github.com/deiacovo/myhome-ha/actions/workflows/hassfest.yml/badge.svg)](https://github.com/deiacovo/myhome-ha/actions/workflows/hassfest.yml)

## Prima di iniziare

- Home Assistant **2026.12.3** o successivo, con un account amministratore per la configurazione.
- Un **MyHomeServer1** raggiungibile da Home Assistant sulla rete locale.
- La **password OpenWebNet** del gateway. La porta predefinita è `20000`.

Prima di installare l’integrazione, crea un backup di Home Assistant.

## Installazione

### Da HACS

1. Apri **HACS** e cerca **BTicino MyHomeServer1**.
2. Se non compare, apri **⋮ → Repository personalizzati**. Inserisci `https://github.com/deiacovo/myhome-ha`, scegli **Integrazione** e premi **Aggiungi**.
3. Apri la scheda dell’integrazione, premi **Scarica** e riavvia Home Assistant.

<details>
<summary>Installazione manuale da ZIP</summary>

Scarica il pacchetto <code>myhomeserver1-1.0.0.zip</code> dalla <a href="https://github.com/deiacovo/myhome-ha/releases/tag/v1.0.0">pagina della release</a>. Estrai la cartella <code>custom_components/myhomeserver1</code> nella directory di configurazione di Home Assistant. Verifica che il file <code>&lt;config&gt;/custom_components/myhomeserver1/manifest.json</code> esista e riavvia Home Assistant.

</details>

## Prima configurazione

[![Attiva MyHome](https://img.shields.io/badge/Attiva%20MyHome-0369A1?style=for-the-badge&logo=homeassistant&logoColor=white)](https://my.home-assistant.io/redirect/config_flow_start/?domain=myhomeserver1)

1. Premi **Attiva MyHome** oppure vai in **Impostazioni → Dispositivi e servizi → Aggiungi integrazione** e cerca **BTicino MyHomeServer1**.
2. Conferma l’attivazione e apri **MyHome** dalla barra laterale. Il pannello cerca il gateway sulla rete locale. Controlla l’indirizzo IP, inserisci la password OpenWebNet e premi **Salva**. Se il gateway non compare, inserisci manualmente IP e porta.
3. Apri **Scoperti**. Puoi attendere gli eventi dei pulsanti fisici oppure premere **Cerca dispositivi** per leggere gli stati sul bus.
4. Seleziona i dispositivi, assegna nome, tipo e area, poi verifica e conferma. In **Dispositivi** puoi modificare la configurazione o aggiungere un punto manualmente usando il suo indirizzo OpenWebNet (`WHERE`).

Le ricerche leggono lo stato senza azionare i carichi. Nessun dispositivo o gruppo viene aggiunto senza conferma.

## Dispositivi supportati

| Tipo nel pannello | Funzioni in Home Assistant |
| --- | --- |
| Luce | Accensione, spegnimento e aggiornamenti dal bus |
| Interruttore | Comando di prese e relè sul circuito luci |
| Gruppo luce | Comando collettivo, stato aggregato e conteggio dei membri |
| Dimmer classico · sperimentale | Luminosità dal 20% al 100% a passi del 10%. Lo zero spegne la luce |
| Tapparella · sperimentale | Salita, discesa e arresto. Da ferma la posizione rimane sconosciuta |
| Tapparella evoluta · sperimentale | Posizione assoluta da 0% (chiusa) a 100% (aperta), se l’attuatore comunica la quota |

La ricerca automatica riguarda il circuito luci. Scegli manualmente il tipo **Dimmer** per gli attuatori regolabili. Aggiungi le tapparelle da **Dispositivi**. Ogni indirizzo individuale può essere registrato una sola volta per gateway, anche tra famiglie diverse.

Dimmer e tapparelle sono stati provati in simulazione. Per le tapparelle evolute il cursore mostra l’ultima posizione comunicata dall’attuatore, che può differire dalla quota richiesta durante il movimento.

## Gruppi MyHome

In **Scoperti → Gruppi scoperti**, premi **Cerca gruppi**. La ricerca rapida si ferma dopo cinque indirizzi vuoti consecutivi, raggiungendo almeno l’ultimo gruppo già confermato o configurato. Se la numerazione presenta intervalli ampi, usa **Ricerca completa** per controllare tutti i 255 indirizzi. Puoi interromperla e conservare i risultati già acquisiti.

Il pannello confronta due letture prima di proporre i membri verificati. Apri **Membri** per controllare l’elenco, poi scegli **Aggiungi** e conferma l’anteprima. Una mancata risposta può rendere incompleto l’elenco.

| Destinazione | Esempio | Significato |
| --- | --- | --- |
| Gruppo nativo | `#2` | Attuatori assegnati al gruppo 2 nell’impianto |
| Ambiente MyHome | `2` | Punti con indirizzo di ambiente 2, anche in stanze diverse |
| Generale | `0` | Intera famiglia di attuatori sul bus |

**Mostra ambienti e generale** è disattivato per impostazione predefinita. L’ambiente `00` è distinto dal generale `0`. Le aree di Home Assistant servono a organizzare le entità e non modificano gli indirizzi del bus.

Un gruppo luce risulta acceso se almeno un membro è acceso. Risulta spento quando tutti i membri noti sono spenti. Se mancano dati e nessun membro risulta acceso, il gruppo è indisponibile.

> **Attenzione** — Un comando collettivo raggiunge tutti gli attuatori associati sul bus, anche quelli assenti da Home Assistant. Il circuito luci può includere prese, pompe e altri relè.

## Automazioni

In **Dispositivi → Comandi collettivi** puoi inviare un comando dopo aver controllato il riepilogo. Nelle automazioni le azioni vengono eseguite senza la conferma del pannello.

- **`myhomeserver1.scan_groups`** avvia una ricerca di sola lettura. Seleziona il gateway e attiva `full` per la ricerca completa.
- **`myhomeserver1.bus_command`** invia un comando nativo. Scegli `group` (1–255), `area` (1–9) oppure `general` senza numero. I comandi disponibili sono `lights_on`, `lights_off`, `shutters_open`, `shutters_close` e `shutters_stop`.

Esempio per spegnere il gruppo luce 7. Sostituisci l’identificativo della configurazione e verifica il numero del gruppo prima dell’uso.

```yaml
action: myhomeserver1.bus_command
data:
  config_entry_id: "ID_DELLA_CONFIGURAZIONE_MYHOME"
  scope: group
  number: 7
  command: lights_off
```

## Gestione e assistenza

- **Backup e importazione** — In **Dispositivi** e **Gruppi** trovi **Importa / esporta**. I due elenchi usano file JSON separati. Puoi scaricarli o salvarli nella cartella di esportazione di Home Assistant. L’importazione presenta un’anteprima e conserva le configurazioni esistenti. Per includere gli ambienti e il generale, abilita la relativa casella.
- **Diagnostica** — Se un punto non risponde, controlla il collegamento al gateway, il tipo di dispositivo e l’indirizzo, inclusi gli zeri iniziali. In **Diagnostica** puoi consultare gli eventi del bus.
- **Lingua** — Il pannello segue il profilo Home Assistant e supporta italiano, inglese, francese, tedesco e spagnolo.
- **Rimozione** — Esporta i dati da conservare prima di rimuovere l’integrazione da **Dispositivi e servizi**. La rimozione elimina i dati associati alla configurazione.
- **Segnalazioni** — [Apri una segnalazione su GitHub](https://github.com/deiacovo/myhome-ha/issues). Indica modello e firmware del gateway, versione di Home Assistant, comportamento atteso e risultato osservato. Rimuovi credenziali e dati personali dai log.

Licenza [GNU GPL v3](https://github.com/deiacovo/myhome-ha/blob/main/LICENSE) · `GPL-3.0-only`.
