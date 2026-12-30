=====================================================================================================
 PantaSat DAB  -  DAB+ & MPE radio via satellite for Enigma2
 README  (Italiano / English / Deutsch)
 (c) PantaSat - open source: you may modify it, please keep the credits.
=====================================================================================================


-----------------------------------------------------------------------------------------------------
 ITALIANO
-----------------------------------------------------------------------------------------------------

COS'E'
  Plugin per decoder Enigma2 che riceve le radio DAB+ / DAB trasmesse via satellite (EDI e ETI dentro
  il flusso DVB) e le radio IP in MPE. Mostra il testo della canzone e le immagini (slideshow).
  Funziona anche su immagini senza DAB di serie (es. OpenATV 7.6).
  Provato su Octagon SF8008 con OpenATV 7.4, 7.6 e 8.1.

INSTALLAZIONE
  1. Copiare la cartella "PantaSatDAB" in /usr/lib/enigma2/python/Plugins/Extensions/
  2. Riavviare la grafica (Menu > Standby / Riavvio > Riavvio grafica).
  3. Il plugin compare nell'elenco plugin come "PantaSat DAB".
  Alla prima apertura il plugin crea da solo nella lista canali i transponder che mancano
  (frequenze di transponder_dab.txt). Non serve fare la ricerca canali.

USO
  - Dal plugin: Satellite > Ensemble > Radio, OK = ascolto.
  - Frequenze con "not scanned: OK = tune and scan": OK = il plugin sintonizza e trova le radio da solo.
  - Radio MPE: tasto BLU > "Install MPE radios" (le prende da radio_ip.txt).
  - Lista canali di Enigma2: tasto BLU > "Update DAB+ bouquet" = bouquet "DAB+" con una cartella per
    satellite. Scegliendo una radio parte l'ascolto con la cornice radio (nome, testo, immagini).

TASTI DEL PLUGIN
  OK      entra nel satellite / ensemble, ascolta la radio, sintonizza e scansiona una frequenza
  EXIT    torna indietro, dal primo livello esce
  ROSSO   ferma l'ascolto
  VERDE   scansione del transponder sintonizzato (Auto oppure Manual PID)
  GIALLO  cancella il satellite / l'ensemble / la radio sotto il cursore (con conferma)
  BLU     Update DAB+ bouquet / Install MPE radios / Remove stations

FILE MODIFICABILI (non serve riavviare)
  transponder_dab.txt  frequenze che il plugin sintonizza e scansiona
  radio_ip.txt         radio MPE (IP)
  pid_noti.txt         PID DAB che le tabelle del canale non dichiarano
  Spiegazioni dentro ogni file. Gli elenchi delle radio stanno nella cartella "elenchi".

NOTE
  - Una frequenza che differisce di +-4 MHz e' considerata la stessa (scarti di aggancio, LNB).
  - Non si ricevono: GSE / BBframe (es. 23.5E 12641 V, NRK 0.8W) e transponder ACM/VCM.
  - Log in caso di errori: /tmp/pantasat_engine.log, pantasat_gst.log, pantasat_events.log,
    pantasat_scan.log
  - Codice aperto: si puo' modificare liberamente, si chiede solo di non cambiare i crediti.


-----------------------------------------------------------------------------------------------------
 ENGLISH
-----------------------------------------------------------------------------------------------------

WHAT IT IS
  Enigma2 plugin that receives DAB+ / DAB radio sent via satellite (EDI and ETI inside the DVB stream)
  and IP radio in MPE. It shows the song text and the pictures (slideshow).
  It also works on images without built-in DAB support (e.g. OpenATV 7.6).
  Tested on Octagon SF8008 with OpenATV 7.4, 7.6 and 8.1.

INSTALLATION
  1. Copy the folder "PantaSatDAB" to /usr/lib/enigma2/python/Plugins/Extensions/
  2. Restart the GUI (Menu > Standby / Restart > Restart GUI).
  3. The plugin appears in the plugin list as "PantaSat DAB".
  When opened for the first time, the plugin adds the missing transponders to the channel list
  (frequencies of transponder_dab.txt). No channel scan is needed.

USAGE
  - From the plugin: Satellite > Ensemble > Station, OK = listen.
  - Frequencies marked "not scanned: OK = tune and scan": OK = the plugin tunes and finds the stations.
  - MPE radios: BLUE button > "Install MPE radios" (taken from radio_ip.txt).
  - Enigma2 channel list: BLUE button > "Update DAB+ bouquet" = bouquet "DAB+" with one folder per
    satellite. Selecting a station starts playback with the radio frame (name, text, pictures).

PLUGIN BUTTONS
  OK      open the satellite / ensemble, listen to the station, tune and scan a frequency
  EXIT    go back, exits from the first level
  RED     stop playback
  GREEN   scan the tuned transponder (Auto or Manual PID)
  YELLOW  delete the satellite / ensemble / station under the cursor (asks first)
  BLUE    Update DAB+ bouquet / Install MPE radios / Remove stations

EDITABLE FILES (no restart needed)
  transponder_dab.txt  frequencies the plugin tunes and scans
  radio_ip.txt         MPE (IP) radios
  pid_noti.txt         DAB PIDs that the channel tables do not declare
  Instructions are inside each file. The station lists are in the folder "elenchi".

NOTES
  - A frequency up to +-4 MHz away counts as the same one (tuning offsets, LNB drift).
  - Not supported: GSE / BBframe (e.g. 23.5E 12641 V, NRK 0.8W) and ACM/VCM transponders.
  - Logs in case of errors: /tmp/pantasat_engine.log, pantasat_gst.log, pantasat_events.log,
    pantasat_scan.log
  - Open source: you may modify it freely, please just keep the credits.


-----------------------------------------------------------------------------------------------------
 DEUTSCH
-----------------------------------------------------------------------------------------------------

WAS ES IST
  Enigma2-Plugin fuer DAB+ / DAB-Radio ueber Satellit (EDI und ETI im DVB-Datenstrom) und fuer
  IP-Radio in MPE. Es zeigt den Titeltext und die Bilder (Slideshow).
  Es funktioniert auch auf Images ohne eingebaute DAB-Unterstuetzung (z. B. OpenATV 7.6).
  Getestet auf Octagon SF8008 mit OpenATV 7.4, 7.6 und 8.1.

INSTALLATION
  1. Den Ordner "PantaSatDAB" nach /usr/lib/enigma2/python/Plugins/Extensions/ kopieren.
  2. Die GUI neu starten (Menue > Standby / Neustart > GUI neu starten).
  3. Das Plugin erscheint in der Plugin-Liste als "PantaSat DAB".
  Beim ersten Oeffnen legt das Plugin die fehlenden Transponder in der Kanalliste an
  (Frequenzen aus transponder_dab.txt). Ein Sendersuchlauf ist nicht noetig.

BEDIENUNG
  - Im Plugin: Satellit > Ensemble > Sender, OK = hoeren.
  - Frequenzen mit "not scanned: OK = tune and scan": OK = das Plugin stellt ein und findet die Sender.
  - MPE-Radios: BLAUE Taste > "Install MPE radios" (aus radio_ip.txt).
  - Enigma2-Kanalliste: BLAUE Taste > "Update DAB+ bouquet" = Bouquet "DAB+" mit einem Ordner pro
    Satellit. Bei Auswahl eines Senders startet die Wiedergabe mit dem Radio-Rahmen (Name, Text, Bilder).

TASTEN IM PLUGIN
  OK      Satellit / Ensemble oeffnen, Sender hoeren, Frequenz einstellen und absuchen
  EXIT    zurueck, auf der ersten Ebene beenden
  ROT     Wiedergabe stoppen
  GRUEN   eingestellten Transponder absuchen (Auto oder Manual PID)
  GELB    Satellit / Ensemble / Sender unter dem Cursor loeschen (mit Rueckfrage)
  BLAU    Update DAB+ bouquet / Install MPE radios / Remove stations

AENDERBARE DATEIEN (kein Neustart noetig)
  transponder_dab.txt  Frequenzen, die das Plugin einstellt und absucht
  radio_ip.txt         MPE-(IP-)Radios
  pid_noti.txt         DAB-PIDs, die in den Kanaltabellen nicht angegeben sind
  Erklaerungen stehen in jeder Datei. Die Senderlisten liegen im Ordner "elenchi".

HINWEISE
  - Eine Frequenz mit bis zu +-4 MHz Abweichung gilt als dieselbe (Abstimmversatz, LNB-Drift).
  - Nicht unterstuetzt: GSE / BBframe (z. B. 23.5E 12641 V, NRK 0.8W) und ACM/VCM-Transponder.
  - Logs bei Fehlern: /tmp/pantasat_engine.log, pantasat_gst.log, pantasat_events.log,
    pantasat_scan.log
  - Offener Quellcode: darf frei veraendert werden, bitte nur die Credits nicht aendern.
