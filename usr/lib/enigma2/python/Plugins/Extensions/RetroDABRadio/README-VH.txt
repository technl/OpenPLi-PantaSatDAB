van HUNEN DAB Radio 2.5.4-r0 Universal — TESTVERSIE
=========================================
Gebaseerd op RetroDABRadio 1.3; ontwerp/model 2 standaard.
De oorspronkelijke radiofoto, model 1 en zwarte schermfunctie zijn behouden.

OpenATV: de app gebruikt de aanwezige native DABScan en Enigma2-radiozenders.
             GROEN = DAB+ zoeken met de ingebouwde scanner.
             GEEL = volgende pakket; BLAUW = vernieuwen; 0 = ander model.
             Satelietpositie wordt gelezen uit de echte servicereferentie.
             Bij een onbekende bron staat expliciet 'Satelliet onbekend'.

OpenPLi: de app schakelt automatisch naar de meegeleverde draagbare DAB-engine.
          Open de app, kies een beschikbare satelliet, DAB-pakket en zender.
          GROEN = transponder zoeken; kies frequentie en bevestig.
          GEEL = terug naar pakketten/satellieten; BLAUW = Zenderlijst (opbouwen/bijwerken of herladen).
          ROOD = zwart scherm; EXIT = terug / afsluiten.
          De meegeleverde 17 frequentielijsten zijn een startpunt; opnieuw zoeken is mogelijk.
          DAB-zenders worden na een geslaagde scan of via BLAUW in een apart
          RADIO-bouquet 'van HUNEN DAB+ Satelliet' gezet; gegroepeerd per
          satelliet en pakket. Bekende opgeslagen pakketten inclusief de
          meegeleverde lijsten worden meegenomen op geconfigureerde satellieten.
          Als de tunerconfiguratie niet kan worden gelezen, worden alle
          beschikbare opgeslagen pakketten gebruikt. De portable speler
          start bij selectie in de gewone radiolijst en stopt bij een ander
          type zender. Het retro-scherm wordt alleen bewust geopend via de app.
          Bij OpenATV met native DAB blijft het ingebouwde bouquet en de
          native DAB-weergave in gebruik. Het achtergrondzappen is getest
          met gesimuleerde navigatie, nog niet op echte receiverhardware.
          Testversie: audio en het afstemmen van DAB-radioverwijzingen op
          OpenPLi 10 moeten nog in de praktijk worden bevestigd.
          Oude gebruikerslijsten worden niet verwijderd. De backend maakt zo nodig
          eigen afstemservices in lamedb met een aparte provider en backup .BAK_vhretrodab.
          Audio: DAB+ softwaredecodering gevolgd door MP2 of AAC-LC (ADTS)
          via de DVB-audiodecoder;
          klassieke DAB (MP2) gebruikt de bestaande interne audio-uitvoer.
          Geen rechtstreekse ALSA-weergave en geen losse PantaSat-plugin nodig.
          Ondersteuning vereist wel de standaard Enigma2/GStreamer DVB-audiosink
          en een beschikbare MP2-encoder (GStreamer of FFmpeg), of de bestaande
          FFmpeg AAC-encoder met ADTS-muxer. Op OpenPLi 10 wordt de AAC-LC-route
          gekozen als de MP2-route ontbreekt. De native AAC-LATM-decoder levert
          rechtstreeks fltp-audio aan de AAC-encoder, zonder WAV, aresample,
          kanaal- of samplerateconversie. Als LOAS-demux ontbreekt, verpakt de
          meegeleverde Python-helper de LATM-data in MPEG-TS. Als AAC-LATM
          decodering ontbreekt, is Matroska met native AAC-decodering een
          alternatief. Beide bewaren de AudioSpecificConfig en de originele
          AAC-data inclusief 960-sample configuratie. Geen losse encoderinstallatie nodig
          als deze standaardcomponenten aanwezig zijn; anders verschijnt een foutmelding.
          GSE/BBframe niet ondersteund; bijvoorbeeld de NRK-feed op 0.8°W.
          Hardware, tunerconfiguratie en DAB+-audiodecodering moeten nog op de
          GigaBlue UHD Quad 4K Pro met OpenPLi 10 worden getest.
          Logs: /tmp/vhretrodab_engine.log, /tmp/vhretrodab_gst.log,
          /tmp/vhretrodab_scan.log, /tmp/vhretrodab_events.log.

Credits: PantaSat, originele portable DAB/EDI/ETI/MPE ontvangst- en scan-engine
van 20261209-r2. Zie portable/README.txt voor de originele auteurscredits en
open-source toelichting. van HUNEN: Retro-radio-interface, satellietlabels,
integratie, audio-routing en portable scanbediening.

1.9: automatische online DAB-frequenties bij openen van de app.
Bron: https://raw.githubusercontent.com/openatv/enigma2/master/data/dab.xml
HTTPS, maximaal 1 MiB, formaat en tunerparameters gecontroleerd. Cache:
 /etc/enigma2/vhretrodab-online/dab.xml
OpenPLi: actuele transponderparameters plus lokale/MPE-frequenties; nieuwe
frequenties kunnen daarna via de tuner gescand worden. Bestaande radio-JSON's
blijven behouden. Wanneer al afgestemd wordt, wordt de update bij de volgende
opening gebruikt. OpenATV: bestaande handmatige dab.xml nooit overschreven;
alleen een strikt nieuwere lijst dan de ingebouwde wordt als beheerde override
geplaatst. Bij internetproblemen blijft de vorige lijst werken.
Geen online zendernamen: de echte services komen uit de ontvangen DAB-ensembles.
PantaSat 20261209-r2 vergeleken: de gedeelde decoders en PID-logica zijn al
aanwezig; de van HUNen tuner- en audioaanpassingen zijn behouden.

2.0: OpenPLi handmatige DAB-zoeker in de retro-radio (GROEN).
  Bekende frequentie opnieuw zoeken (auto PID), handmatig satelliet/frequentie,
  of zoeken op de momenteel afgestemde DVB-transponder met een gekozen PID.
  Handmatig: MHz of kHz (bijvoorbeeld 12168 / 12168000), symbolrate in kS/s,
  polarisatie H/V/L/R, DVB-S/S2, QPSK/8PSK, FEC, MIS stream-ID, PLS-code/mode,
  PID 0 = automatisch, andere waarde = decimaal.
  Eigen transponders worden bewaard in
  /etc/enigma2/vhretrodab-online/manual-transponders.json.
  Behoud gewone DVB-services; eigen scan-service aangemaakt, lamedb-back-up.
  Als het image actieve demux-ID aanbiedt wordt deze gebruikt; anders demux0.
  Softwarematige tests: parametercontrole, bewaren en laden, MIS stream-ID 0,
  aanmaken van afstemservices met behoud van normale zenders.
  De echte tunerlock/ontvangst en het Enigma2-scherm moeten op hardware worden getest.
  KingOfSat in CiefpKingSat is alleen onderzocht, niet ingebouwd als tweede bron.

2.1: radiobouquet VanHUNENdab met directe submenu's per satelliet/frequentie.
  OpenPLi: eerste opening bouwt het bouquet indien afwezig of nog plat.
  BLAUW > Zenderlijst opbouwen / bijwerken of een geslaagde scan actualiseert
  het bouquet. Het menu toont bijvoorbeeld Astra 3, 23,5° Oost, 12168 MHz V.
  Multistream-ID's worden afzonderlijk weergegeven. Alleen beschikbare opgeslagen
  radioverwijzingen staan in het bouquet; nieuwe transponders eerst scannen.
  Opnemen blokkeert het automatisch/handmatig opbouwen. Met verwijderen wordt
  automatisch opbouwen uitgezet tot BLAUW > Zenderlijst opbouwen wordt gekozen.
  OpenATV: bij openen / BLAUW / na native DAB-scan wordt de boom opgebouwd
  uit bestaande native satelliet-DAB-verwijzingen. Bronbouquets blijven intact;
  XML koppelt de echte frequenties, onbekende frequenties worden zo aangegeven.
  Test: 263 bestaande stations bij 19.2E/23.5E/28.2E/5W/0.8W, 9 subbouquets.
  Herhaald opbouwen, zender-ID-stabiliteit, verwijdering van oude subbouquets,
  behoud van normale zenders en native serviceverwijzingen softwarematig getest.
  Niet op echte GigaBlue/OpenPLi/OpenATV ontvangers getest.

2.2: frequentie/polarisatie en eventuele IS-ID zichtbaar op het radiofront,
  zowel bij selecteren als bij luisteren, op OpenATV en OpenPLi.
  OpenATV koppelt de actuele native service-identiteit aan dab.xml; onbekende
  gegevens worden niet gegokt. WDR NRW: 11603,7 MHz V (XML gecontroleerd).
  GROEN op OpenATV toont twee keuzes: native automatisch zoeken of handmatig.
  Handmatig gebruikt de eigen portable scanner met het gekozen pakket als
  voorinstelling indien beschikbaar. De native radiozenders blijven behouden.
  Handmatige resultaten op OpenATV blijven in de portable scanner/speler;
  ze worden nog niet omgezet naar native DAB-servicereferenties.
  Getest: XML-identiteit WDR NRW, correcte frequentieweergave en Python-syntax.
  De dialoog, tuner en audio blijven praktijktests op de ontvanger.


2.3 (26-12-2026): bruikbare wijzigingen uit Hans 1.13, op basis van 2.2.
  Hot Bird 13.0E: 11727,3 MHz V / SR 29900 (RFI REGIONS / Paris, ETI-NI).
  Hans vermeldt 13132 / 13134 als PID; beide vallen buiten 1–8190.
  Alleen als notitie bewaard; gebruik automatische PID-detectie.
  Frequentie overgenomen uit Hans; ontvangst en actuele beschikbaarheid niet getest.
  Portable speler: ontbreekt de afstemreferentie in de opgeslagen DAB-lijst
  (bijvoorbeeld WDR op 19.2E 11604 V), dan wordt de best passende afstemservice
  gezocht in de frequentiecache. Zelfde satelliet, polarisatie en IS-ID verplicht;
  geen willekeurige keuze bij een gelijke afstand met verschillende services.
  Wacht bij nieuw afstemmen op de juiste servicereferentie en, indien de driver
  deze rapporteert, tunerlock; maximaal circa 18 s, EXIT annuleert.
  GROEN > Bekende frequentie opnieuw zoeken: keuze automatische PID-detectie
  of handmatige decimale PID-invoer, met bevestiging. De bestaande volledige
  handmatige transponderinvoer en tunerlockprocedure blijven behouden.
  Online-lijsten, frequentieweergave, VanHUNENdab subbouquets, demuxselectie
  voor FBC en ISI 0 blijven behouden; audio-engine is ongewijzigd.
  Dank aan Hans voor de verbeteringen in zijn IPK 1.13.
  Softwaretest: selectie, foutafhandeling, PID-invoer en herpoging gesimuleerd.
  Nog niet getest op de echte ontvanger. Geen bewezen audiofix voor OpenPLi 10.


2.4 (26-12-2026): gerichte 5° West-upgrade; de basis is 2.3.
  De vier 5° West-definities waren al aanwezig. Bijgewerkt:
  - 11460,8 H, SR 5780, DVB-S2 QPSK 3/4, PID 301: Metropolitain 1 + 2 (EDI).
  - 12564 V, SR 35294, DVB-S2 8PSK 2/3, PLS Gold 131070:
    IS11 PID 1000 RAI, IS12 PID 1001 RAI Test, IS21 PID 1002 MEDIADAB (ETI-NA).
  GROEN > 5° West – Franse en Italiaanse DAB-pakketten.
  Kies één pakket; de handmatige scanner toont alle instellingen plus de juiste PID.
  PID 0 blijft automatisch; velden blijven aanpasbaar. Op OpenATV start dit de
  portable scanner; de native DABScan-optie en bestaande native bouquets blijven behouden.
  Bij bekende 5° West-frequenties is ook een directe PID-keuze beschikbaar.
  Tunerselectie en opnameblokkade behouden; echte scans worden bewaard bij installatie.
  De vier al meegeleverde ensemble-JSON-bestanden worden niet vervangen door
  onbevestigde zenderinformatie; opnieuw zoeken leest de echte DAB-diensten.
  Bron: https://en.kingofsat.info/freqs.php?aff=list&dab=1&filtre=no&ordre=nom_ch&pos=5W&standard=All
  Hotbird: SID 13132/13134, audio-PID 1603/1607; ETI/EDI niet bewezen.
  Thor 0,8W NRK: 10716,4 V, SR 5400, DVB-S2 8PSK 3/4, IS171, PLS Root 0.
  Generic Stream/BBFrame/GSE; PID 270 in de betreffende pseudo-TS-uitvoer.
  De dab_bbframe-decoder is al aanwezig, maar de GigaBlue-driver moet deze
  ruwe stroom als compatibele pseudo-TS aanbieden. Nog niet bevestigd.
  NRK wordt NIET als werkende frequentie geactiveerd; een aparte ontvangertest
  is nodig. De gewone EDI/ETI-audio-engine en FBC-demuxselectie zijn onveranderd.
  Alleen softwaretests uitgevoerd; echte ontvangst en OpenPLi 10-audio niet bevestigd.

2.5 International (27-12-2026)
  Nederlands, Engels, Duits, Frans, Spaans, Italiaans, Tsjechisch en Pools.
  Standaard volgt de interface de Enigma2-taal (cs_CZ = Tsjechisch, pl_PL = Pools).
  Via pluginbrowser > van HUNEN DAB Radio - Taal / Language kan de taal
  handmatig worden ingesteld; open DAB Radio daarna opnieuw. De keuze wordt
  bewaard in /etc/enigma2/vhretrodab-online/language. Bij andere systeemtaal
  wordt Engels gebruikt. De eigen bediening, scanner, satellietlabels en
  gebruikelijke statusmeldingen worden vertaald; zender- en pakketnamen,
  systeemdialogen van OpenATV/OpenPLi en onbewerkte technische logs blijven
  hun oorspronkelijke taal behouden. Geen netwerkverbinding nodig voor taal.
  Astra 2E 28,2° Oost: 11426,50 H, DVB-S QPSK, SR 27500, FEC 2/3.
  Bevestigde feeds: BBC National 1061, D1 National 1062,
  SDL National 1063, D1 Scotland 1065 (TS/NA, ts2na12).
  OpenPLi: GROEN > 28,2° Oost – Britse DAB-pakketten > alle vier / individuele
  PID. De optie is ook beschikbaar vanuit een bekende frequentiescan.
  PIDs worden in de echte transportstream onderzocht; nieuwe zendernamen
  worden pas uit een geslaagde scan gelezen. Een geselecteerde PID-scan
  behoudt overige opgeslagen pakketten. Geen onbevestigde 28,2°-frequenties
  en geen gewone DVB-TV-transponders toegevoegd. Bestaande JSON's behouden.
  OpenATV: de ingebouwde DABScan gebruikt de native dab.xml; de app blijft
  deze met de bestaande beveiligde online-frequentielijst actualiseren.
  Bronnen (27-12-2026):
  https://nl.kingofsat.net/freqs.php?aff=list&b=288&dab=1&filtre=no&ordre=sid&pos=28.2E&standard=All
  https://github.com/openatv/enigma2/blob/master/data/dab.xml
  Testversie: softwarecontrole van taal, scanopties en verpakking;
  werkelijke ontvangst, audio en GUI op hardware nog te bevestigen.

2.5.1 test: language choice opens radio directly; lightweight plugin startup.
OpenPLi: GREEN > Scan all scans known frequencies on configured satellites sequentially. EXIT cancels. No blind scan. The bouquet player is activated when the radio is opened after boot.

2.5.2 (28-12-2026)
- OpenPLi 10 package: faad2 and python3-pygobject are opkg dependencies.
- Portable DAB+: FAAD2 PCM with GStreamer appsrc timestamps, 1.2 s start
  buffer, 5 s queue limit, native DVB audio output; no lossy re-encoding.
  If the required components are missing, the previous audio selection is used.
- OpenPLi portable receiver: raise net.core.rmem_max to at least 8 MiB
  at engine startup, never lower it; effective until reboot.
- DAB error counters in /tmp/vhretrodab_engine.log.
- A single main menu entry. Language is stored in
  /etc/enigma2/vhretrodab-online/language. Change via blue menu (portable)
  or green menu (native); reopen the radio screen once to refresh labels.
- Portable album artwork displayed when matching artist and title are
  available from DL Plus or DLS. Online metadata/JPEG lookup (iTunes);
  no audio is downloaded. Existing DAB slideshow remains independent.
- Existing all-known-frequency scan on configured satellites retained.
- OpenATV native audio unchanged.
- Source and package validated on PC; final hardware test still required.

2.5.3 Universal (28-12-2026)
- One IPK, automatic image identification from standard identity files
  and opkg feed configuration. No manual image selection.
- OpenPLi 10 uses the portable FAAD2 / Timed PCM path, if supported.
  Native OpenATV DAB audio remains unchanged.
- opkg Depends: faad2; Recommends: python3-pygobject. Normal opkg
  installations automatically install recommendations from the image feed.
  This avoids blocking native OpenATV if its feed lacks the optional binding.
  If recommendations are explicitly disabled, install python3-pygobject
  on OpenPLi and restart Enigma2. Existing settings and scans preserved.
- Neither postinst nor preinst starts a nested opkg transaction.
- No native engine changes; both image paths require final receiver testing.

2.5.4 (28-12-2026)
- OpenPLi screen startup: use bound methods for album and manual scanner timers.
- Queue startup error notifications; avoid a second modal dialog failure.
- No changes to audio, package dependencies, tuning or station data.
