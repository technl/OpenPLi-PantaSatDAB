# -*- coding: utf-8 -*-
from ..i18n import tr
from Screens.Screen import Screen
from Screens.MessageBox import MessageBox
from Components.ConfigList import ConfigListScreen
from Components.config import ConfigInteger, ConfigSelection, ConfigYesNo, getConfigListEntry
from Components.ActionMap import ActionMap
from Components.Label import Label
from ..layout import scaled
from ..satellites import NAMES, orbital_label, sat_position
from .manual_tuning import definition, FEC
from . import canali_dab

class ManualDABScan(Screen, ConfigListScreen):
    skin = """<screen name="ManualDABScan" position="center,center" size="1280,920" title="Handmatig DAB+ zoeken">
    <widget name="config" position="35,35" size="1210,734" font="Regular;34" itemHeight="49" scrollbarMode="showOnDemand" />
    <widget name="hint" position="35,790" size="1210,65" font="Regular;26" />
    <widget name="key_red" position="35,862" size="500,48" font="Regular;30" foregroundColor="#ff5555" />
    <widget name="key_green" position="670,862" size="550,48" font="Regular;30" foregroundColor="#55ff55" />
    </screen>"""
    def __init__(self,session,positions,selected=None,preset=None):
        self.skin=scaled(type(self).skin.replace("Handmatig DAB+ zoeken", tr("Handmatig DAB+ zoeken")))
        Screen.__init__(self,session)
        positions=set(positions or ())
        choices=[(str(p),orbital_label(p)) for p in sorted(positions or set(NAMES))]
        if not positions:
            choices.append(("custom",tr("Andere satelliet (positie invullen)")))
        preset=preset or {}
        self.sat=ConfigSelection(choices=choices,default=str(selected) if str(selected) in dict(choices) else choices[0][0])
        self.orbit=ConfigInteger(default=192,limits=(0,1800))
        self.direction=ConfigSelection(choices=[("E",tr("Oost")),("W",tr("West"))],default="E")
        self.freq=ConfigInteger(default=int(preset.get("khz",12168000)),limits=(3000,13500000))
        self.sr=ConfigInteger(default=int(preset.get("sr",27500000))//1000,limits=(100,70000))
        self.pol=ConfigSelection(choices=[(p,p) for p in ("H","V","L","R")],default=preset.get("pol_txt","V"))
        self.system=ConfigSelection(choices=[("S","DVB-S"),("S2","DVB-S2")],default="S2" if preset.get("s2",False) else "S")
        self.mod=ConfigSelection(choices=[("QPSK","QPSK"),("8PSK","8PSK")],default="8PSK" if preset.get("mod")==2 else "QPSK")
        self.fec=ConfigSelection(choices=[(k,tr(k)) for k in FEC],default=next((k for k,v in FEC.items() if v==preset.get("fec",0)),"Auto"))
        self.mis=ConfigSelection(choices=[("no",tr("Nee")),("yes",tr("Ja"))],default="yes" if preset.get("isi",-1)>=0 else "no")
        self.isi=ConfigInteger(default=max(0,preset.get("isi",-1)),limits=(0,255))
        self.plsmode=ConfigSelection(choices=[("gold","Gold"),("root","Root"),("combo","Combo")],default={0:"root",1:"gold",2:"combo"}.get(preset.get("pls",(0,1))[1],"gold"))
        self.plscode=ConfigInteger(default=preset.get("pls",(0,1))[0],limits=(0,262143))
        # PID is an editable default; zero still means automatic detection.
        pid=int(preset.get("pid",0) or 0)
        self.pid=ConfigInteger(default=pid if 0<=pid<8191 else 0,limits=(0,8190))
        entries=[(tr("Satelliet"),self.sat)]
        if not positions:
            entries += [(tr("Andere positie (bijv. 192 = 19,2°)"),self.orbit),(tr("Andere positie richting"),self.direction)]
        entries += [(tr("Frequentie (MHz of kHz)"),self.freq),(tr("Symbolrate (kS/s)"),self.sr),
                   (tr("Polarisatie"),self.pol),(tr("Systeem"),self.system),(tr("Modulatie"),self.mod),("FEC",self.fec),
                   (tr("Multistream gebruiken"),self.mis),(tr("Stream-ID (indien MIS)"),self.isi),
                   (tr("PLS-modus (indien MIS)"),self.plsmode),(tr("PLS-code (indien MIS)"),self.plscode),
                   (tr("DAB PID (0 = automatisch, decimaal)"),self.pid)]
        ConfigListScreen.__init__(self,[getConfigListEntry(k,v) for k,v in entries],session=session)
        self["hint"]=Label(tr("Voorbeeld: 12168 MHz = 12168000 kHz. PID 0 zoekt automatisch EDI en ETI."))
        self["key_red"]=Label(tr("Annuleren"))
        self["key_green"]=Label(tr("Afstemmen en zoeken"))
        self["actions"]=ActionMap(["OkCancelActions","ColorActions"],{"ok":self.accept,"green":self.accept,"red":self.cancel,"cancel":self.cancel},-2)
    def cancel(self):
        self.close(None)
    def accept(self):
        try:
            orbit=int(self.sat.value) if self.sat.value!="custom" else (self.orbit.value*(-1 if self.direction.value=="W" else 1))%3600
            row=definition(orbit,self.freq.value,self.sr.value,self.pol.value,self.system.value,self.mod.value,
                           self.fec.value,self.isi.value if self.mis.value=="yes" else -1,self.plsmode.value,self.plscode.value)
            self.close((row,self.pid.value or None))
        except (ValueError,TypeError) as err:
            self.session.open(MessageBox,str(err),MessageBox.TYPE_ERROR)
