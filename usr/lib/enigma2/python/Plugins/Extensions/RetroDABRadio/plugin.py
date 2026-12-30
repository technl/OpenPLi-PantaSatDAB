# -*- coding: utf-8 -*-
"""Lightweight plugin entry points; no receiver startup hooks."""
from Plugins.Plugin import PluginDescriptor

def show_error(session, error):
    import traceback
    from Screens.MessageBox import MessageBox
    from .i18n import tr
    traceback.print_exc()
    # If Screen.applySkin raised, the session may not be modal anymore.
    # Queue the error instead of opening a second modal dialog.
    try:
        from Tools.Notifications import AddPopup
        AddPopup(tr("DAB-radio kan niet starten: %s") % error,
                 MessageBox.TYPE_ERROR, 10, "vhretrodab-start-error")
    except Exception:
        traceback.print_exc()

def main(session, **kwargs):
    try:
        from .radio_main import main as open_radio
        open_radio(session, **kwargs)
    except Exception as error:
        show_error(session, error)

def choose_language(session, **kwargs):
    try:
        from .i18n import language_menu
        language_menu(session, lambda: main(session))
    except Exception as error:
        show_error(session, error)

def Plugins(**kwargs):
    return [PluginDescriptor(name="van HUNEN DAB Radio", description="DAB+ satellietradio", icon="plugin.png", where=PluginDescriptor.WHERE_PLUGINMENU, fnc=main)]
