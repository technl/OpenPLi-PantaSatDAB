# -*- coding: utf-8 -*-
"""van HUNEN DAB Radio portable screen.
DVB/EDI/ETI reception and scanning engine: PantaSat, used under its open source notice.
"""
from ..i18n import tr
import os
import time
import tempfile
import threading
import queue
import shutil
from Components.ActionMap import ActionMap
from Components.Pixmap import Pixmap
from Components.Label import Label
from Screens.ChoiceBox import ChoiceBox
from Screens.MessageBox import MessageBox
from enigma import loadPNG, eTimer, eServiceReference, ePicLoad
from ..layout import scaled, xy
from .. import bouquet_tree
from ..satellites import configured_positions, sat_label, sat_position
from . import plugin as backend
from . import vista
from . import canali_dab, manual_tuning, west5, astra28, artwork

BOUQUET_DISABLED=os.path.join(backend.online_lists.DIRECTORY,"bouquet-disabled")

IMAGE=os.path.join(os.path.dirname(os.path.dirname(__file__)), 'radio_bg_photo.png')
# Coordinates authored for 1920x1080; shared scaler covers HD and WQHD skins.
def lbl(name,x,y,w,h,fs=30,fg="#f6d495"):
    return ('<widget name="%s" position="%d,%d" size="%d,%d" font="Regular;%d" '
            'foregroundColor="%s" backgroundColor="#14262d" transparent="1" zPosition="2" />') % (name,x,y,w,h,fs,fg)
def skin():
    parts=['<screen name="VanHunenPortableRadio" position="0,0" size="1920,1080" flags="wfNoBorder" backgroundColor="#090909" title="van HUNEN DAB Radio">',
           '<widget name="background" position="0,0" size="1920,1080" zPosition="-1" />',
           lbl('key_red',60,28,400,68,34,'#ff7777'),lbl('key_green',450,28,400,68,34,'#65ec76'),
           lbl('key_yellow',850,28,400,68,34,'#ffe45c'),lbl('key_blue',1260,28,600,68,34,'#71bfff'),
           lbl('titolo',1220,165,580,46,36),lbl('satellite',1220,230,570,48,32),
           lbl('frequency',1220,280,570,44,30),lbl('sottotitolo',1220,326,570,44,30,'#e4f8e7'),lbl('name',1220,372,570,76,38,'#e4f8e7'),
           lbl('where',1410,450,390,60,28),lbl('info',1410,512,390,72,26,'#e4f8e7'),
           '<widget name="slide" position="1220,450" size="140,140" zPosition="3" alphatest="on" />',
           '<widget name="list" position="1220,596" size="580,360" font="Regular;30" itemHeight="50" scrollbarMode="showOnDemand" backgroundColor="#14262d" foregroundColor="#f7e7c3" backgroundColorSelected="#52452f" foregroundColorSelected="#ffffff" zPosition="2" />',
           '<widget name="album" position="95,550" size="240,240" zPosition="3" alphatest="on" />',
           lbl('text',95,805,1040,88,30,'#e4f8e7'),lbl('status',95,920,1040,64,28,'#f6d495')]
    # Real PCM levels only; do not generate simulated levels.
    for i in range(vista.NBAR):
        parts.append('<widget name="vu%d" position="%d,905" size="10,2" backgroundColor="#d2aa57" zPosition="1" />'%(i,100+i*18))
    parts.append('</screen>')
    return scaled(''.join(parts))

class VanHunenPortableRadio(backend.PantaSatDAB):
    def __init__(self,session,native_manual=False,start_key=None,start_west5=False):
        self.native_manual=native_manual
        self.start_key=start_key
        self.start_west5=start_west5
        self.skin = skin()
        # PantaSat's meter helper uses 1280x720 virtual coordinates.
        vista.MAIN_VU=dict(x=67,step=12,w=7,base=604,h=22)
        backend.SLIDE_W,backend.SLIDE_H=xy(140,140)
        self.available_sats=configured_positions()
        self.pending_scan=None
        self.pending_pid=None
        self.tune_deadline=0
        self.batch_active=False
        self.batch_queue=[]
        self.batch_current=None
        self.batch_total=0
        self.batch_done=0
        self.batch_success=0
        super().__init__(session)
        self['background']=Pixmap()
        self['album']=Pixmap()
        self._album_dir=tempfile.mkdtemp(prefix="vhretrodab-art-")
        self._album_query=None
        self._album_started=None
        self._album_worker=None
        self._album_results=queue.Queue()
        self._album_generation=0
        self._album_decode=None
        self._album_pic=ePicLoad()
        self._album_pic.PictureData.get().append(self.album_decoded)
        self._album_timer=eTimer()
        self._album_timer.callback.append(self.album_tick)
        self.onClose.append(self.album_close)
        self.onLayoutFinish.append(self.album_start)
        self['satellite']=Label(tr('Kies een satelliet'))
        self['frequency']=Label('')
        if hasattr(self['list'],'onSelectionChanged'):
            self['list'].onSelectionChanged.append(self.selected_frequency)
        self['titolo'].setText('van HUNEN DAB RADIO')
        self['sottotitolo'].setText(tr('Kies een pakket'))
        self['key_red'].setText(tr('● Scherm zwart'))
        self['key_green'].setText(tr('● Zoeken'))
        self['key_yellow'].setText(tr('● Pakketten'))
        self['key_blue'].setText(tr('● Herladen') if native_manual else tr('● Zenderlijst'))
        self.barre.dati=lambda *args: None
        self['actions']=ActionMap(['OkCancelActions','ColorActions'],{
            'ok': self.ok, 'cancel': self.esci, 'red': self.blackScreen,
            'green': self.scan_selected, 'yellow': self.packages, 'blue': self.bouquet_menu},-1)
        self.idle=eTimer()
        self.idle.callback.append(self.blackScreen)
        self.onClose.append(self.idle.stop)
        self.batch_timer=eTimer()
        self.batch_timer.callback.append(self.batch_next)
        self.onClose.append(self.batch_timer.stop)
        self.onLayoutFinish.insert(0,self.setup_background)
        # Bouquet publishing stays explicit or follows a completed scan.
        if native_manual:
            self.manual_timer=eTimer()
            self.manual_timer.callback.append(self.west5_menu if start_west5 else self.native_manual_form)
            self.onLayoutFinish.append(self.manual_start)
            self.onClose.append(self.manual_timer.stop)
        self.onShown.append(self.reset_idle)

    def album_start(self):
        # Older Enigma2 versions only accept bound methods or source code
        # in onLayoutFinish. A lambda causes exec() to fail.
        self._album_timer.start(1000, False)

    def manual_start(self):
        self.manual_timer.start(400, True)

    def album_reset(self):
        self._album_generation+=1
        self._album_query=None
        self._album_started=None
        self._album_decode=None
        self['album'].hide()

    def ferma(self):
        super().ferma()
        if hasattr(self, "_album_generation"):
            self.album_reset()

    def track_art(self, event):
        if not self.in_ascolto:
            return
        track=artwork.track_from_event(event)
        if track is None or track == self._album_query:
            return
        self._album_generation+=1
        self._album_query=track
        self._album_started=None
        self['album'].hide()

    def album_tick(self):
        try:
            while True:
                generation, data=self._album_results.get_nowait()
                if generation != self._album_generation or not data:
                    continue
                path=os.path.join(self._album_dir,"album.jpg")
                with open(path,"wb") as stream:
                    stream.write(data)
                size=xy(240,240)
                self._album_decode=generation
                self._album_pic.setPara((size[0],size[1],1,1,False,1,"#00000000"))
                self._album_pic.startDecode(path)
        except queue.Empty:
            pass
        except Exception as error:
            print("[RetroDAB] album display:",error)
        if (self._album_query and all(self._album_query)
                and self._album_started != self._album_generation
                and (self._album_worker is None or not self._album_worker.is_alive())):
            generation=self._album_generation
            artist,title=self._album_query
            self._album_started=generation
            results=self._album_results
            def load():
                results.put((generation,artwork.fetch(artist,title)))
            self._album_worker=threading.Thread(target=load,daemon=True)
            self._album_worker.start()

    def album_decoded(self,*args):
        if self._album_decode != self._album_generation:
            return
        ptr=self._album_pic.getData()
        if ptr is not None and self['album'].instance is not None:
            self['album'].instance.setPixmap(ptr)
            self['album'].show()

    def album_close(self):
        self._album_timer.stop()
        self._album_generation+=1
        shutil.rmtree(self._album_dir,ignore_errors=True)

    def setup_background(self):
        try: self['background'].instance.setScale(1)
        except Exception: pass
        self['background'].instance.setPixmap(loadPNG(IMAGE))

    def reset_idle(self):
        self.idle.stop()
        if not self.batch_active:
            self.idle.start(300000,True)

    def blackScreen(self):
        if self.batch_active: return
        from ..radio_main import RadioBlackScreen
        self.idle.stop()
        self.session.openWithCallback(lambda *_:self.reset_idle(),RadioBlackScreen)

    def reload_lists(self):
        if self.batch_active: return
        self.reset_idle()
        if self.ps is not None or self.pending_scan or self.recording(): return
        try: backend.prepara_frequenze()
        except Exception as error: self["status"].setText(str(error)); return
        self.carica()

    def online_start(self):
        if not self.native_manual:
            super().online_start()

    def ensure_bouquet(self):
        if self.native_manual:
            return
        # Migrate the flat bouquet on first open, never while a recording is running.
        if not os.path.exists(BOUQUET_DISABLED) and not bouquet_tree.is_tree() and not self.recording() and not self.pending_scan:
            self.export_bouquet()

    def online_finished(self,ok,changed,status):
        if self.batch_active:
            backend.log("Online update saved; reopening app applies it")
            return
        super().online_finished(ok,changed,status)

    def bouquet_menu(self):
        if self.batch_active: return
        if self.native_manual:
            self.reload_lists()
            return
        self.reset_idle()
        if self.ps is not None or self.pending_scan:
            return
        self.session.openWithCallback(self.bouquet_choice,ChoiceBox,
            title=tr('VanHUNENdab radiobouquet'),
            list=[(tr('Zenderlijst opbouwen / bijwerken'),'export'),
                  (tr('DAB-pakketten vernieuwen'),'reload'),
                  (tr('DAB-radiobouquet verwijderen'),'remove'),
                  (tr('Taal / Language'),'language')])

    def bouquet_choice(self, choice):
        if not choice:
            return
        if choice[1] == 'language':
            from ..i18n import language_menu
            language_menu(self.session)
        elif choice[1] == 'export':
            self.export_bouquet()
        elif choice[1] == 'remove':
            self.session.openWithCallback(self.remove_bouquet,MessageBox,
                tr('Alleen VanHUNENdab en de eigen subbouquets verwijderen? De scans blijven bewaard.'),
                MessageBox.TYPE_YESNO,default=False)
        else:
            self.reload_lists()

    def remove_bouquet(self, answer):
        if not answer or self.recording() or self.ps is not None:
            return
        try:
            from enigma import eDVBDB
            bouquet_tree.remove('/etc/enigma2')
            backend.online_lists.atomic(BOUQUET_DISABLED,b'1')
            eDVBDB.getInstance().reloadBouquets()
            backend._zap["mtime"] = None
            self['status'].setText(tr('DAB-radiobouquet verwijderd. Scans behouden.'))
        except Exception as error:
            self['status'].setText(tr('Bouquet niet verwijderd: %s') % error)

    def export_bouquet(self):
        if self.native_manual:
            return
        if self.ps is not None or self.pending_scan or self.recording():
            self['status'].setText(tr('Tijdens zoeken of opnemen kan de zenderlijst niet worden bijgewerkt.'))
            return
        try:
            from enigma import eDVBDB
            from .bouquets import publish
            db = eDVBDB.getInstance()
            db.saveServicelist()
            count = publish(positions=self.available_sats)
            try: os.unlink(BOUQUET_DISABLED)
            except FileNotFoundError: pass
            db.reloadServicelist()
            db.reloadBouquets()
            backend._zap["mtime"] = None
            self['status'].setText(tr('%d zenders in radiobouquet VanHUNENdab') % count)
        except Exception as error:
            self['status'].setText(tr('Zenderlijst niet bijgewerkt: %s') % error)
            backend.log('Bouquet: %s' % error)

    def leggi_scan(self):
        if self.batch_active and self.recording():
            self.batch_finish(cancelled=True)
            return
        active = self.ps is not None
        super().leggi_scan()
        if self.batch_active:
            if active and self.ps is None:
                self.batch_complete(self.scan_salvati > 0)
            return
        if active and self.ps is None and not self.native_manual and not os.path.exists(BOUQUET_DISABLED) and self['status'].getText().startswith(tr('Zoeken voltooid')):
            self.export_bouquet()

    def packages(self):
        if self.batch_active: return
        self.reset_idle()
        if self.ps is not None or self.pending_scan: return
        if self.livello>0:
            self.livello-=1
            self.mostra(self.pos.get(self.livello,0))

    def frequenze_pronte(self):
        if not self.recording():
            super().frequenze_pronte()

    def carica(self):
        super().carica()

    def selected_frequency(self):
        try:
            item=self.selezione()
            text=""
            if self.livello in (1,2) and item and isinstance(item,tuple):
                if item[0]=="freq":
                    d=item[1]; text=("%g"%(d["khz"]/1000.0))+" MHz "+str(d["pol"])
                else:
                    t=self.tp.get(item[0],{}).get("transponder",{})
                    if t.get("freq"):
                        text=str(t["freq"])+" MHz "+str(t.get("pol",""))
                        if astra28.matches({"sat":t.get("sat"),"pol":t.get("pol"),"khz":float(t["freq"])*1000}):
                            text="11426.5 MHz H"
            if not text and self.livello==0 and self.in_ascolto:
                return
            self['frequency'].setText(text.replace(".",","))
        except (AttributeError,KeyError,TypeError,ValueError):
            pass

    def native_manual_form(self):
        if self.recording():
            self['status'].setText(tr("Er loopt een opname. Zoeken is nu niet mogelijk."))
            return
        from .manual_screen import ManualDABScan
        key=self.start_key
        position=key[0] if key else None
        preset={}
        if key and key[1]:
            try:
                paths=[backend.online_lists.NATIVE,backend.online_lists.PACKAGED,backend.online_lists.CACHE]
                for path in paths:
                    try:
                        _,rows=backend.online_lists.parse(backend.online_lists.read(path))
                        preset=next((d for d in rows if (d["orb"],d["khz"],d["pol_txt"],d["isi"])==key),{})
                        if preset: break
                    except Exception: pass
                if not preset:
                    local=canali_dab.leggi_righe(os.path.join(backend.QUI,"transponder_dab.txt"))
                    preset=next((d for d in local if d["orb"]==position and abs(d["khz"]-key[1])<=4000 and d["pol_txt"]==key[2] and d["isi"]==key[3]),{})
            except Exception:
                pass
        self.session.openWithCallback(self.manual_result,ManualDABScan,self.available_sats,position,preset)

    def mostra(self,indice=0):
        # Only restrict when a valid list of configured satellites is actually available.
        if self.available_sats:
            self.albero={s:v for s,v in self.albero.items() if sat_position(s) in self.available_sats}
            self.da_scansionare={s:v for s,v in self.da_scansionare.items() if sat_position(s) in self.available_sats}
        if self.livello and not (self.sel_sat in self.albero or self.sel_sat in self.da_scansionare):
            self.livello=0; self.sel_sat=None; self.sel_ens=None
        if self.livello==2 and not self.ensemble_aperto():
            self.livello=1
        super().mostra(indice)
        if self.livello==0:
            self.voci=[(sat_label(s),s) for text,s in self.voci]
            if not self.in_ascolto: self['satellite'].setText(tr('Kies een satelliet'))
            self['sottotitolo'].setText(tr('Satellieten'))
        elif self.livello==1:
            self['satellite'].setText(sat_label(self.sel_sat))
            self['sottotitolo'].setText(tr('Kies een DAB-pakket'))
             # Labels are localized by the backend; ensemble names are left untouched.
        elif self.livello==2:
            fj,e=self.ensemble_aperto()
            self['satellite'].setText(sat_label(self.sel_sat))
            self['sottotitolo'].setText(e.get('label') or str(e.get('dest')))
        self['list'].setList(self.voci)
        if self.voci:
            self['list'].moveToIndex(min(indice,len(self.voci)-1))
        self.selected_frequency()
        if not self.in_ascolto:
            self['status'].setText(tr('OK: openen / luisteren   ·   GROEN: zoeken   ·   EXIT: terug'))
            if not self.voci: self['status'].setText(tr('Geen passende satellieten/pakketten gevonden. Druk BLAUW.'))

    def ok(self):
        if self.batch_active: return
        self.reset_idle()
        if self.ps is not None or self.pending_scan or self.attesa: return
        # Avoid switching transponder while a recording is active.
        if self.livello>=1 and self.recording():
            self['status'].setText(tr('Er loopt een opname. Probeer straks opnieuw.'))
            return
        # Backend resolves a missing sref from the selected transponder's tuning cache.
        super().ok()

    def recording(self):
        try: return bool(self.session.nav.getRecordings())
        except Exception: return True

    def avvia(self,v):
        super().avvia(v)
        if self.in_ascolto:
            fj,e,s=v
            t=self.tp.get(fj,{}).get('transponder',{})
            self['titolo'].setText('van HUNEN DAB RADIO')
            self['satellite'].setText(sat_label(t.get('sat')))
            self['sottotitolo'].setText(e.get('label') or str(e.get('dest')))
            frequency='%s MHz %s' % (t.get('freq',''),t.get('pol',''))
            try:
                if astra28.matches({'sat':t.get('sat'),'pol':t.get('pol'),'khz':float(t.get('freq',0))*1000}):
                    frequency='11426.5 MHz H'
            except (TypeError, ValueError):
                pass
            self['frequency'].setText(frequency.replace('.',','))
            self['status'].setText(tr('Verbinden met %s ...') % s.get('name',''))

    def scan_selected(self):
        if self.batch_active: return
        self.reset_idle()
        if self.ps is not None or self.pending_scan:
            return
        if self.recording():
            self['status'].setText(tr('Er loopt een opname. Zoeken is nu niet mogelijk.'))
            return
        self.session.openWithCallback(self.scan_kind,ChoiceBox,title=tr("DAB+ zenders zoeken"),
            list=[(tr("Alles zoeken (alle ingestelde satellieten)"), "all"),
                  (tr("Bekende frequentie opnieuw zoeken"), "known"),
                  (tr("5° West – Franse en Italiaanse DAB-pakketten"), "west5"),
                  (tr("28,2° Oost – Britse DAB-pakketten"), "astra28"),
                  (tr("Handmatig satelliet / frequentie / PID invoeren"), "manual"),
                  (tr("Huidige transponder: PID handmatig"), "current")])

    def scan_kind(self,choice):
        if not choice or self.recording():
            return
        if choice[1]=="all":
            self.scan_all()
        elif choice[1]=="known":
            self.scan_known()
        elif choice[1]=="west5":
            self.west5_menu()
        elif choice[1]=="astra28":
            self.astra28_menu()
        elif choice[1]=="current":
            ref=self.session.nav.getCurrentlyPlayingServiceReference()
            if not ref or not ref.toString().startswith('1:0:') or not super().info_transponder():
                self['status'].setText(tr('Geen DVB-transponder afgestemd.'))
                return
            self.scansiona()
        else:
            from .manual_screen import ManualDABScan
            sat=self.sel_sat if self.livello else self.selezione()
            position=sat_position(sat) if sat else None
            preset={}
            try:
                local=backend.online_lists.merge(canali_dab.leggi_righe(os.path.join(backend.QUI,"transponder_dab.txt")))
                local=manual_tuning.merge(local,manual_tuning.load())
                item=self.selezione()
                if self.livello in (1,2) and item and isinstance(item,tuple):
                    t=item[1] if item[0]=="freq" else self.tp.get(item[0],{}).get("transponder",{})
                    khz=int(t.get("khz") or float(t.get("freq",0))*1000)
                    pol=t.get("pol","")
                    preset=next((r for r in local if r["orb"]==position and abs(r["khz"]-khz)<=4000
                                 and r["pol_txt"]+("-IS%d"%r["isi"] if r["isi"]>=0 else "")==pol),{})
                if not preset:
                    preset=next((r for r in local if r["orb"]==position),{})
            except Exception:
                pass
            self.session.openWithCallback(self.manual_result,ManualDABScan,self.available_sats,position,preset)

    def astra28_menu(self):
        if self.recording() or self.ps is not None or self.pending_scan or self.attesa:
            self['status'].setText(tr('Zoeken nu niet mogelijk (opname of actieve afstemming).'))
            return
        if self.available_sats and 282 not in self.available_sats:
            self.session.open(MessageBox, tr("Satelliet niet ingesteld in de tunerconfiguratie."), MessageBox.TYPE_INFO)
            return
        try:
            rows = backend.leggi_frequenze()
            match = next((d for d in rows if astra28.matches(d)), None)
            if not match:
                backend.prepara_frequenze(forza=True)
                match = next((d for d in backend.leggi_frequenze() if astra28.matches(d)), None)
            if not match:
                self['status'].setText(tr("Geen frequenties voor deze satelliet."))
                return
            self.confirm_scan(match)
        except Exception as error:
            self['status'].setText(tr("Zoekfout: %s") % error)

    def west5_menu(self):
        if self.recording() or self.ps is not None or self.pending_scan or self.attesa:
            self['status'].setText(tr('Zoeken nu niet mogelijk (opname of actieve afstemming).'))
            return
        if self.available_sats and 3550 not in self.available_sats:
            self.session.open(MessageBox, tr("5° West is niet ingesteld in de tunerconfiguratie."),
                              MessageBox.TYPE_INFO)
            return
        self.session.openWithCallback(self.west5_choice,ChoiceBox,
            title=tr("5° West: kies het DAB-pakket"),list=west5.presets())

    def west5_choice(self,choice):
        if not choice or self.recording() or self.ps is not None or self.pending_scan or self.attesa:
            return
        from .manual_screen import ManualDABScan
        self.session.openWithCallback(self.manual_result,ManualDABScan,self.available_sats,3550,choice[1])

    def manual_result(self,result):
        if not result or self.recording() or self.ps is not None or self.pending_scan:
            return
        row,pid=result
        if self.available_sats and row["orb"] not in self.available_sats:
            self['status'].setText(tr('Satelliet niet ingesteld in de tunerconfiguratie.'))
            return
        self.ferma()
        try:
            manual_tuning.store(row)
            backend.prepara_frequenze(forza=True)
            data=next((d for d in backend.leggi_frequenze() if d["sat"]==row["sat"] and d["khz"]==row["khz"]
                       and d["pol"]==row["pol_txt"]+("-IS%d"%row["isi"] if row["isi"]>=0 else "")),None)
            if not data:
                raise RuntimeError(tr("Handmatige afstemservice ontbreekt"))
            self.carica()
            self.begin_scan(data,pid)
        except Exception as error:
            self['status'].setText(tr('Handmatig zoeken niet gestart: %s') % error)
            backend.log("Manual DAB: %s" % error)

    def scan_all(self):
        if self.batch_active or self.pending_scan or self.ps is not None or self.recording() or self.attesa:
            return
        positions=configured_positions()
        rows=[]
        seen=set()
        for d in backend.leggi_frequenze():
            ref=d.get("sref")
            if ref and ref not in seen and sat_position(d.get("sat")) in positions:
                rows.append(d)
                seen.add(ref)
        if not rows:
            self.session.open(MessageBox, tr("Geen bekende DAB-frequenties op ingestelde satellieten."), MessageBox.TYPE_INFO)
            return
        self.session.openWithCallback(lambda ok: self.batch_start(rows) if ok else None, MessageBox,
            tr("Alle %d bekende frequenties zoeken? Dit kan enkele minuten duren. EXIT stopt het zoeken.") % len(rows),
            MessageBox.TYPE_YESNO, default=False)

    def batch_start(self, rows):
        if self.recording() or self.batch_active or self.ps is not None or self.pending_scan or self.attesa:
            return
        self.batch_queue=list(rows)
        self.batch_total=len(rows)
        self.batch_done=self.batch_success=0
        self.batch_current=None
        self.batch_active=True
        self.idle.stop()
        self.batch_timer.start(100,True)

    def batch_next(self):
        if not self.batch_active:
            return
        if self.recording():
            self.batch_finish(cancelled=True)
            return
        if not self.batch_queue:
            self.batch_finish()
            return
        d=self.batch_queue.pop(0)
        self.batch_current=d
        self.scan_salvati=0
        self.scan_corrente=None
        self.pid_coda=[]
        try:
            pid=astra28.PIDS if astra28.matches(d) else west5.known_pid(d)
            self.begin_scan(d,pid)
            self["sottotitolo"].setText(tr("Alles zoeken: %d/%d") % (self.batch_done+1,self.batch_total))
            if not self.pending_scan and self.ps is None:
                self.batch_complete(False)
        except Exception as error:
            backend.log("Batch scan: %s" % error)
            self.timer_tune.stop()
            self.pending_scan=self.pending_pid=None
            self.batch_complete(False)

    def batch_complete(self, success):
        if not self.batch_active or self.batch_current is None:
            return
        self.batch_done+=1
        self.batch_success+=int(bool(success))
        self.batch_current=None
        self.batch_timer.start(350,True)

    def batch_finish(self, cancelled=False):
        self.batch_active=False
        self.batch_queue=[]
        self.batch_current=None
        self.batch_timer.stop()
        self.timer_tune.stop()
        self.timer_scan.stop()
        self.pending_scan=self.pending_pid=None
        self.pid_coda=[]
        if self.ps is not None:
            try: self.ps.kill()
            except Exception: pass
            self.ps=None
        if cancelled:
            message=tr("Alles zoeken gestopt: %d/%d frequenties, %d met DAB.") % (self.batch_done,self.batch_total,self.batch_success)
        else:
            if self.batch_success and not self.native_manual and not self.recording() and not os.path.exists(BOUQUET_DISABLED):
                self.export_bouquet()
            message=tr("Alles zoeken voltooid: %d/%d frequenties, %d met DAB.") % (self.batch_done,self.batch_total,self.batch_success)
        self.reset_idle()
        self["status"].setText(message)
        self.session.open(MessageBox,message,MessageBox.TYPE_INFO)

    def scan_known(self):
        sat=self.sel_sat if self.livello else self.selezione()
        if not sat:
            self['status'].setText(tr('Kies eerst een satelliet.'))
            return
        freqs=[d for d in backend.leggi_frequenze() if d['sat']==sat]
        if not freqs:
            self['status'].setText(tr('Geen frequenties voor deze satelliet.'))
            return
        if self.livello==1:
            item=self.selezione()
            if item and item[0]=='freq':
                self.confirm_scan(item[1]); return
        if self.livello in (1,2):
            item=self.selezione()
            if item and isinstance(item,tuple):
                t=self.tp.get(item[0],{}).get('transponder',{})
                match=backend.tuning_for_transponder(t,freqs)
                if match:
                    self.confirm_scan(match); return
        self.session.openWithCallback(self.pick_scan,ChoiceBox,title=tr('DAB+ zoeken op %s') % sat_label(sat),
            list=[(d['nome'],d) for d in sorted(freqs,key=lambda x:x['khz'])])

    def pick_scan(self,choice):
        if choice: self.confirm_scan(choice[1])

    def confirm_scan(self,d):
        choices=[(tr('Automatisch PID zoeken'),'auto'),(tr('PID handmatig invoeren'),'manual')]
        if astra28.matches(d):
            choices=[(tr('Alle vier Britse DAB-pakketten zoeken'), 'all28')] + [(label, ('pid28', pid)) for label, pid in astra28.choices()] + choices
        pid=west5.known_pid(d)
        if pid is not None:
            choices.insert(0,(tr('Bekend DAB-PID %d') % pid,'preset'))
        self.session.openWithCallback(lambda choice: self.scan_mode(d,choice), ChoiceBox,
            title=tr('DAB+ zoeken op %s') % ('Astra 2 · 11426.5 MHz H' if astra28.matches(d) else d['nome']),list=choices)

    def scan_mode(self,d,choice):
        if not choice or self.recording() or self.pending_scan or self.ps is not None:
            return
        if choice[1]=='manual':
            from Screens.InputBox import InputBox
            from Components.Input import Input
            self.session.openWithCallback(lambda text: self.pid_entered(d,text), InputBox,
                title=tr('DAB PID (decimaal; 1–8190)'), text='', maxSize=False, type=Input.NUMBER)
        elif choice[1]=='all28' and astra28.matches(d):
            self.confirm_scan_start(d,astra28.PIDS)
        elif isinstance(choice[1],tuple) and choice[1][0]=='pid28' and astra28.matches(d) and choice[1][1] in astra28.PIDS:
            self.confirm_scan_start(d,choice[1][1])
        elif choice[1]=='auto':
            self.confirm_scan_start(d)
        elif choice[1]=='preset':
            pid=west5.known_pid(d)
            if pid is not None:
                self.confirm_scan_start(d,pid)

    def pid_entered(self,d,text):
        if text is None:
            return
        try:
            pid=int(text.strip())
        except (ValueError,TypeError,AttributeError):
            pid=-1
        if 0<pid<0x1FFF:
            self.confirm_scan_start(d,pid)
        else:
            self['status'].setText(tr('Ongeldige PID: kies 1 t/m 8190.'))

    def confirm_scan_start(self,d,pid=None):
        label=('PID '+', '.join(map(str,pid))) if isinstance(pid,tuple) else ('PID %d' % pid if pid is not None else tr('PID automatisch'))
        self.session.openWithCallback(lambda ok: self.begin_scan(d,pid) if ok else None, MessageBox,
            tr('Zoek DAB-zenders op %s (%s)?\nBestaande gewone zenderlijsten blijven behouden.') % (d['nome'],label),
            MessageBox.TYPE_YESNO, default=False)

    def begin_scan(self,d,pid=None):
        if self.recording() or self.pending_scan or self.ps is not None:
            return
        self.ferma()
        self.pending_scan=d
        self.pending_pid=pid
        self.tune_deadline=time.monotonic()+18
        self['satellite'].setText(sat_label(d['sat']))
        self['frequency'].setText(('%g MHz %s'%(d['khz']/1000.0,d['pol'])).replace('.',','))
        self['sottotitolo'].setText(tr('DAB+ zoeken'))
        self['status'].setText(tr('Afstemmen op %s ...') % d['nome'])
        self['text'].setText('')
        try:
            self.timer_zap.stop()
            self.attesa=None
            self.session.nav.playService(eServiceReference(str(d["sref"])))
            self.zappato=True
            self.timer_tune.start(3000,True)
        except Exception as error:
            self.pending_scan=None
            self.pending_pid=None
            self['status'].setText(tr('Afstemmen mislukt: %s') % error)

    def sintonizza_e_scansiona(self,d):
        self.begin_scan(d)

    def dopo_sintonia(self):
        if not self.pending_scan:
            return
        if self.recording():
            if self.batch_active:
                self.batch_finish(cancelled=True)
                return
            self.pending_scan=None; self.pending_pid=None
            self['status'].setText(tr('Zoeken gestopt: opname actief.'))
            return
        locked=backend.frontend_locked(self.session)
        if self.info_transponder() and locked is not False:
            pid=self.pending_pid
            self.pending_pid=None
            self.avvia_ricerca(pid)
            return
        if time.monotonic()<self.tune_deadline:
            self.timer_tune.start(1000,True)
            return
        self.pending_scan=None; self.pending_pid=None
        self['status'].setText(tr('Geen tunerlock. Controleer frequentie, symbolrate, FEC en MIS.'))
        if self.batch_active:
            self.batch_complete(False)

    def esci(self):
        if self.batch_active:
            self.batch_finish(cancelled=True)
            return
        if self.attesa:
            self.timer_zap.stop()
            self.attesa=None
            self['status'].setText(tr('Afstemmen geannuleerd.'))
            return
        if self.pending_scan:
            self.timer_tune.stop()
            self.pending_scan=None; self.pending_pid=None
            self['status'].setText(tr('Zoeken geannuleerd.'))
            return
        super().esci()

    def info_transponder(self):
        # A placeholder DVB service can lack PMT/frontend metadata. The user
        # explicitly selected this satellite/frequency, so use its known parameters.
        d=self.pending_scan
        if d:
            ref=self.session.nav.getCurrentlyPlayingServiceReference()
            if ref and backend.sref_corto(ref.toString())==backend.sref_corto(d['sref']):
                return d['sat'],int(round(d['khz']/1000.0)),d['pol'],d['sref']
            return None
        return super().info_transponder()

    def avvia_ricerca(self,pid_manuale=None):
        try:
            super().avvia_ricerca(pid_manuale)
        finally:
            self.pending_scan=None
            if self.batch_active and self.ps is None:
                self.batch_complete(False)
