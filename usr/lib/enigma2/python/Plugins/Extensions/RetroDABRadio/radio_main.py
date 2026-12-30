# -*- coding: utf-8 -*-
from .i18n import tr, language_menu
from Plugins.Plugin import PluginDescriptor
from Screens.Screen import Screen
from Components.ActionMap import ActionMap
from Components.Label import Label
from Components.MenuList import MenuList
from enigma import gFont
from Components.Pixmap import Pixmap
from enigma import eServiceCenter, eServiceReference, eTimer, iServiceInformation
import re
import os
import json
import threading
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from enigma import ePicLoad
from .satellites import ref_satellite
from . import online_lists, bouquet_tree, native_bouquets
from .layout import scaled, xy

class RadioBlackScreen(Screen):
    # Zwarte overlay: audio blijft spelen. OK, rood of EXIT sluit deze overlay.
    skin = """<screen name="RadioBlackScreen" position="0,0" size="1920,1080" flags="wfNoBorder" backgroundColor="#000000">
    <widget name="black" position="0,0" size="1920,1080" backgroundColor="#000000" />
    </screen>"""
    def __init__(self, session):
        self.skin = scaled(type(self).skin)
        Screen.__init__(self, session)
        self['black'] = Label('')
        self['actions'] = ActionMap(['OkCancelActions', 'ColorActions'],
            {'ok': self.close, 'cancel': self.close, 'red': self.close}, -1)

class RetroDABRadio(Screen):
    skin = """<screen name="RetroDABRadio" position="0,0" size="1920,1080" title="van HUNEN DAB Radio" flags="wfNoBorder" backgroundColor="#090909">
    <widget name="background" position="0,0" size="1920,1080" zPosition="-1" />
    <widget name="header" position="1180,160" size="620,60" font="Regular;38" foregroundColor="#f6d495" backgroundColor="#14262d" transparent="1" />
    <widget name="satellite" position="1220,232" size="565,52" font="Regular;32" foregroundColor="#f6d495" backgroundColor="#14262d" transparent="1" />
    <widget name="frequency" position="1220,283" size="565,44" font="Regular;30" foregroundColor="#f6d495" backgroundColor="#14262d" transparent="1" />
    <widget name="package" position="1220,285" size="565,48" font="Regular;30" foregroundColor="#e4f8e7" backgroundColor="#14262d" transparent="1" />
    <widget name="station" position="1180,245" size="620,90" font="Regular;46" foregroundColor="#e4f8e7" backgroundColor="#14262d" transparent="1" />
    <widget name="info" position="1410,350" size="390,100" font="Regular;30" foregroundColor="#e4c67f" backgroundColor="#14262d" transparent="1" />
    <widget name="list" position="1130,465" size="660,415" scrollbarMode="showOnDemand" font="Regular;36" itemHeight="54" backgroundColor="#14262d" foregroundColor="#f7e7c3" />
    <widget name="art" position="1180,330" size="190,190" zPosition="2" alphatest="on" />
    <widget name="redlabel" position="25,18" size="390,65" font="Regular;37" foregroundColor="#ff7777" backgroundColor="#000000" transparent="1" />
    <widget name="greenlabel" position="420,18" size="280,65" font="Regular;37" foregroundColor="#65ec76" backgroundColor="#000000" transparent="1" />
    <widget name="yellowlabel" position="710,18" size="330,65" font="Regular;37" foregroundColor="#ffe45c" backgroundColor="#000000" transparent="1" />
    <widget name="bluelabel" position="1060,18" size="840,65" font="Regular;37" foregroundColor="#71bfff" backgroundColor="#000000" transparent="1" />
    </screen>"""
    def __init__(self, session):
        self.skin = scaled(type(self).skin)
        Screen.__init__(self, session)
        self.session=session
        self.old_service=session.nav.getCurrentlyPlayingServiceReference()
        self['background']=Pixmap()
        self['header']=Label('van HUNEN DAB RADIO')
        self['satellite']=Label(tr('Satelliet: onbekend'))
        self['frequency']=Label(tr('Frequentie onbekend'))
        self.frequency_keys={}
        self.scanner_open=False
        self['package']=Label('')
        self['station']=Label(tr('Kies een DAB-zender'))
        self['info']=Label(tr('DAB-zenders laden...'))
        self['art']=Pixmap()
        self['redlabel']=Label(tr('● Scherm zwart'))
        self['greenlabel']=Label(tr('● Zoeken'))
        self['yellowlabel']=Label(tr('● Pakketten'))
        self['bluelabel']=Label(tr('● Vernieuwen  |  0: Model'))
        self['list']=MenuList([])
        if hasattr(self['list'], 'onSelectionChanged'):
            self['list'].onSelectionChanged.append(self.selectionSatellite)
        self['actions']=ActionMap(['OkCancelActions','ColorActions','NumberActions'],{'0':self.toggleModel,'ok':self.play,'cancel':self.closeRadio,'blue':self.refresh,'yellow':self.nextBouquet,'green':self.scanDAB,'red':self.blackScreen},-1)
        self.radio_model = 1
        self.art_size = 285
        self.bouquet_index = -1
        self.bouquet_data = []
        self.playing_name = ''
        self.art_query = None
        self.art_result = None
        self.art_lock = threading.Lock()
        self.art_timer = eTimer()
        self.art_timer.callback.append(self.checkArtwork)
        self.picload = ePicLoad()
        self.picload.PictureData.get().append(self.artDecoded)
        self.idle_timer = eTimer()
        self.idle_timer.callback.append(self.blackScreen)
        self.onShown.append(self.resetIdle)
        self.metadata_timer = eTimer()
        self.metadata_timer.callback.append(self.updateMetadata)
        self.onClose.append(self.stopTimer)
        self.onLayoutFinish.append(self.start)
    def start(self):
        from Tools.Directories import resolveFilename, SCOPE_PLUGINS
        from enigma import loadPNG
        self.setRadioBackground()
        self.refresh()
        self.art_timer.start(1000, True)
        self["bluelabel"].setText(tr("● Vernieuwen | DAB-lijst controleren..."))
        online_lists.start(self, self.online_finished, native=True)

    def online_finished(self, ok, changed, status):
        print("[RetroDABRadio] " + status)
        self["bluelabel"].setText(tr("● Vernieuwen | ") + status)
        if changed and not self.playing_name and not self.scanner_open:
            self.refresh()

    def setRadioBackground(self):
        from Tools.Directories import resolveFilename, SCOPE_PLUGINS
        from enigma import loadPNG
        image = ('radio_bg_full.png', 'radio_bg_photo.png')[self.radio_model]
        path = resolveFilename(SCOPE_PLUGINS, 'Extensions/RetroDABRadio/' + image)
        try: self['background'].instance.setScale(1)
        except Exception: pass
        self['background'].instance.setPixmap(loadPNG(path))
        self.arrangeModel()

    def arrangeModel(self):
        from enigma import ePoint, eSize
        if self.radio_model:
            coords = {
                'header': (1220, 164, 565, 46),
                'satellite': (1220, 232, 565, 50),
                'frequency': (1220, 283, 565, 44),
                'package': (1220, 328, 565, 44),
                'station': (1220, 374, 565, 76),
                'info': (1410, 450, 375, 143),
                'art': (1220, 450, 140, 140),
                'list': (1220, 610, 565, 344),
            }
        else:
            coords = {
                'header': (125, 145, 920, 55),
                'satellite': (135, 205, 920, 48),
                'frequency': (135, 252, 920, 42),
                'package': (135, 297, 920, 42),
                'station': (135, 342, 850, 82),
                'info': (140, 500, 500, 170),
                'art': (680, 430, 285, 285),
                'list': (1190, 235, 585, 640),
            }
        for key, (x, y, w, h) in coords.items():
            self[key].instance.move(ePoint(*xy(x, y)))
            self[key].instance.resize(eSize(*xy(w, h)))
        self.art_size = xy(140 if self.radio_model else 285,0)[0]

    def toggleModel(self):
        self.resetIdle()
        self.radio_model = 1 - self.radio_model
        self.setRadioBackground()

    def resetIdle(self):
        # Scherm na vijf minuten zonder toetsen automatisch zwart.
        self.idle_timer.stop()
        self.idle_timer.start(300000, True)

    def blackScreen(self):
        self.idle_timer.stop()
        self.session.openWithCallback(self.blackClosed, RadioBlackScreen)

    def blackClosed(self, *args):
        self.resetIdle()

    def artDecoded(self, *args):
        try:
            ptr = self.picload.getData()
            if ptr is not None:
                self['art'].instance.setPixmap(ptr)
                self['art'].show()
        except Exception as error:
            print('[RetroDAB] afbeelding:', error)

    def checkArtwork(self):
        with self.art_lock:
            result = self.art_result
            self.art_result = None
        if result is not None:
            query, path = result
            if query == self.art_query and path and os.path.isfile(path):
                try:
                    self.picload.setPara((self.art_size, self.art_size, 1, 1, False, 1, '#00000000'))
                    self.picload.startDecode(path)
                except Exception as error:
                    print('[RetroDAB] decode:', error)
        self.art_timer.start(1000, True)

    def artworkWorker(self, query, artist, title, station):
        path = None
        try:
            # iTunes geeft een bijpassende albumhoes, als die bestaat.
            if artist and title:
                url = 'https://itunes.apple.com/search?' + urlencode({
                    'term': artist + ' ' + title, 'entity': 'song', 'limit': 8})
                req = Request(url, headers={'User-Agent': 'RetroDABRadio/0.7'})
                with urlopen(req, timeout=7) as response:
                    data = json.loads(response.read(160000).decode('utf-8'))
                for item in data.get('results', []):
                    if artist.lower().strip() in item.get('artistName','').lower() and title.lower().strip() in item.get('trackName','').lower():
                        art_url = item.get('artworkUrl100','').replace('100x100bb', '300x300bb')
                        if art_url.startswith('https://'):
                            path = self.fetchArtwork(art_url)
                            break
            # Als geen passende albumhoes is gevonden, geen onjuist plaatje tonen.
        except Exception as error:
            print('[RetroDAB] album zoeken:', error)
        with self.art_lock:
            self.art_result = (query, path)

    def fetchArtwork(self, url):
        try:
            req = Request(url, headers={'User-Agent':'RetroDABRadio/0.7'})
            with urlopen(req, timeout=7) as response:
                data = response.read(400000)
            if data[:3] != b'\xff\xd8\xff':
                return None
            path = '/tmp/retrodab_album.jpg'
            # Schrijf atomair; afbeelding wordt pas daarna geladen.
            temp = path + '.tmp'
            with open(temp, 'wb') as f:
                f.write(data)
            os.rename(temp, path)
            return path
        except Exception:
            return None

    def updateArtwork(self, artist, title):
        query = (self.playing_name, artist, title)
        if query == self.art_query:
            return
        self.art_query = query
        self['art'].hide()
        if artist and title:
            threading.Thread(target=self.artworkWorker, args=(query, artist, title, self.playing_name), daemon=True).start()

    def refresh(self):
        self.resetIdle()
        previous = None
        if self.bouquet_data and 0 <= self.bouquet_index < len(self.bouquet_data):
            previous = self.bouquet_data[self.bouquet_index][0]
        self.bouquet_data = []
        native_sources = []
        self.frequency_keys = {}
        feed_index = native_bouquets.feed_index()
        center = eServiceCenter.getInstance()
        root = eServiceReference('1:7:2:0:0:0:0:0:0:0:FROM BOUQUET "bouquets.radio" ORDER BY bouquet')
        bouquets = center.list(root)
        if bouquets:
            while True:
                bouquet = bouquets.getNext()
                if not bouquet.valid(): break
                if not (bouquet.flags & eServiceReference.isDirectory): continue
                info = center.info(bouquet)
                name = (info.getName(bouquet) if info else '') or ''
                # Ook DAB-bouquets met namen zoals 'BBC National' herkennen.
                # De bestandsnaam is afkomstig uit de Enigma2-bouquetreferentie.
                reference = bouquet.toString()
                match = re.search(r'FROM BOUQUET\s+"([^"]+)"', reference, re.I)
                filename = match.group(1).lower() if match else ''
                if filename == bouquet_tree.FILENAME: continue
                if 'dab' not in name.lower() and not filename.startswith('userbouquet.dab'): continue
                services = center.list(bouquet)
                if not services: continue
                stations = []
                seen = set()
                while True:
                    ref = services.getNext()
                    if not ref.valid(): break
                    if ref.flags & (eServiceReference.isDirectory | eServiceReference.isMarker): continue
                    key = ref.toString()
                    if key in seen: continue
                    seen.add(key)
                    sinfo = center.info(ref)
                    sname = (sinfo.getName(ref) if sinfo else '') or key
                    stations.append((sname, ref, ref_satellite(ref)))
                    self.frequency_keys[key]=native_bouquets.key_for(ref,filename,feed_index)
                self.bouquet_data.append((name, stations))
                native_sources.append((filename,name,stations))
        self.bouquet_index = 0
        if previous:
            for index, (name, _) in enumerate(self.bouquet_data):
                if name == previous:
                    self.bouquet_index = index
                    break
        self.showBouquet()
        # Copy native service references into the new folders; original bouquets remain untouched.
        try:
            if not self.session.nav.getRecordings():
                groups=native_bouquets.groups_from(native_sources)
                if groups:
                    bouquet_tree.write("/etc/enigma2",groups)
                    from enigma import eDVBDB
                    eDVBDB.getInstance().reloadBouquets()
        except Exception as error:
            print("[RetroDABRadio] VanHUNENdab: %s" % error)

    def selectionSatellite(self):
        try:
            item = self['list'].getCurrent()
            if item and len(item)>2:
                self['satellite'].setText(item[2])
                self['frequency'].setText(native_bouquets.frequency_text(self.frequency_keys.get(item[1].toString())))
        except Exception:
            pass

    def showBouquet(self):
        if not self.bouquet_data:
            self['list'].setList([])
            self['station'].setText(tr('Geen DAB-bouquet gevonden'))
            self['satellite'].setText(tr('Satelliet onbekend'))
            self['frequency'].setText(tr('Frequentie onbekend'))
            self['package'].setText('')
            self['info'].setText(tr('Voer DAB+ Scan uit in OpenATV en druk BLAUW'))
            return
        name, stations = self.bouquet_data[self.bouquet_index]
        self['list'].setList([(n, r, sat) for n,r,sat in stations])
        self['header'].setText('van HUNEN DAB RADIO')
        self['package'].setText(name)
        sats = sorted(set(item[2] for item in stations))
        self['satellite'].setText(sats[0] if len(sats)==1 else (tr('Meerdere satellieten') if sats else tr('Satelliet onbekend')))
        self['station'].setText(tr('Kies een DAB-zender'))
        self.selectionSatellite()
        total = sum(len(items) for _, items in self.bouquet_data)
        self['info'].setText(tr('%d zenders in dit bouquet\n%d totaal in %d DAB-bouquets') % (len(stations), total, len(self.bouquet_data)))

    def scanDAB(self):
        self.resetIdle()
        from Screens.ChoiceBox import ChoiceBox
        from Screens.MessageBox import MessageBox
        try:
            if self.session.nav.getRecordings():
                self.session.open(MessageBox,tr("Er loopt een opname. Zoeken is nu niet mogelijk."),MessageBox.TYPE_INFO)
                return
        except Exception:
            return
        self.idle_timer.stop()
        self.session.openWithCallback(self.scanChoice, ChoiceBox, title=tr("DAB+ zenders zoeken"),
            list=[(tr("Automatisch zoeken (OpenATV scanner)"), "native"),
                  (tr("Handmatig zoeken: satelliet, frequentie en PID"), "manual"),
                  (tr("5° West – Franse en Italiaanse DAB-pakketten"), "west5"),
                  (tr("Taal / Language"), "language")])

    def scanChoice(self, choice):
        self.resetIdle()
        if not choice:
            return
        if choice[1]=="language":
            language_menu(self.session)
        elif choice[1]=="native":
            self.scanNative()
        elif choice[1] in ("manual","west5"):
            try:
                from .portable.radio import VanHunenPortableRadio
                item=self["list"].getCurrent()
                key=self.frequency_keys.get(item[1].toString()) if item else None
                self.idle_timer.stop()
                self.metadata_timer.stop()
                self.scanner_open=True
                self.session.openWithCallback(self.scanFinished, VanHunenPortableRadio, native_manual=True,
                                              start_key=key, start_west5=(choice[1]=="west5"))
            except Exception as error:
                self.scanner_open=False
                self.resetIdle()
                from Screens.MessageBox import MessageBox
                self.session.open(MessageBox,tr("Handmatige scanner kon niet starten: %s")%error,MessageBox.TYPE_ERROR)

    def scanNative(self):
        self.resetIdle()
        # Start de bestaande OpenATV satelliet-DAB-scanner.
        # Bij een actieve wisoptie weigeren we te scannen.
        try:
            from Components.config import config
            from Screens.MessageBox import MessageBox
            if getattr(getattr(config.dab, 'clearBeforeScan', None), 'value', False):
                self.session.open(MessageBox,
                    tr("DAB-scan niet gestart. Zet 'Bestaande zenders wissen' op NEE."),
                    MessageBox.TYPE_ERROR)
                return
            from Screens.DABScan import DABScan
            self.scanner_open=True
            self.idle_timer.stop()
            self.session.openWithCallback(self.scanFinished, DABScan, source="dvb")
        except Exception as error:
            self.scanner_open=False
            self.resetIdle()
            from Screens.MessageBox import MessageBox
            self.session.open(MessageBox, tr("DAB-scanner kon niet starten:\\n%s") % error,
                MessageBox.TYPE_ERROR)

    def scanFinished(self, *args):
        self.scanner_open=False
        self.refresh()
        if self.playing_name:
            self.metadata_timer.start(1500,True)

    def nextBouquet(self):
        self.resetIdle()
        if not self.bouquet_data: return
        self.bouquet_index = (self.bouquet_index + 1) % len(self.bouquet_data)
        self.showBouquet()

    def play(self):
        self.resetIdle()
        item = self['list'].getCurrent()
        if not item: return
        name, ref, sat = item
        self['satellite'].setText(sat)
        self['frequency'].setText(native_bouquets.frequency_text(self.frequency_keys.get(ref.toString())))
        self.session.nav.playService(ref)
        self.playing_name = name
        self['station'].setText(name)
        self['info'].setText(tr('Radiotekst wordt opgehaald...'))
        self.updateArtwork('', '')
        self.metadata_timer.start(1500, True)

    def updateMetadata(self):
        if not self.playing_name: return
        try:
            service = self.session.nav.getCurrentService()
            info = service and service.info()
            parts = []
            artist = ''
            title = ''
            if info:
                for field in ('sTagArtist', 'sTagTitle', 'sTagAlbum'):
                    code = getattr(iServiceInformation, field, None)
                    if code is not None:
                        value = info.getInfoString(code)
                        if value and value not in ('N/A', '-1'):
                            parts.append(value)
                            if field == 'sTagArtist': artist = value
                            if field == 'sTagTitle': title = value
            self['info'].setText('\n'.join(parts)[:180] if parts else tr('DAB+ satellietradio  |  ') + self.playing_name[:35])
            self.updateArtwork(artist, title)
        except Exception:
            self['info'].setText(tr('DAB+ satellietradio'))
        self.metadata_timer.start(4000, True)

    def stopTimer(self):
        self.metadata_timer.stop()
        self.art_timer.stop()
        self.idle_timer.stop()

    def closeRadio(self):
        if self.old_service: self.session.nav.playService(self.old_service)
        self.close()
def native_available():
    try:
        from Screens.DABScan import DABScan
        from Components.config import config
        return hasattr(config, 'dab')
    except Exception:
        return False

def main(session,**kwargs):
    from .portable.image_profile import detect_image
    image = detect_image()
    print("[RetroDAB] image: %s" % image)
    if image != "openpli" and native_available():
        session.open(RetroDABRadio)
    else:
        from .portable.radio import VanHunenPortableRadio
        session.open(VanHunenPortableRadio)
        # Activate the bouquet player only after explicitly opening the app.
        try:
            from .portable import plugin as backend
            backend.attach_zapping(session)
        except Exception as error:
            print('[van HUNEN DAB] Achtergrondspeler: %s' % error)

