import xml.etree.ElementTree as ET
def dimensions():
    try:
        from enigma import getDesktop
        s=getDesktop(0).size()
        return s.width(),s.height()
    except Exception: return 1920,1080
def xy(x,y):
    w,h=dimensions()
    return int(round(x*w/1920.0)),int(round(y*h/1080.0))
def scaled(skin):
    root=ET.fromstring(skin)
    w,h=dimensions()
    for e in root.iter():
        for k in ('position','size'):
            v=e.get(k)
            if v and ',' in v:
                try: e.set(k, '%d,%d'%xy(*map(int,v.split(','))))
                except ValueError: pass
        for k in ('font','itemHeight'):
            v=e.get(k)
            if v:
                try:
                    if ';' in v:
                        face,n=v.rsplit(';',1); e.set(k,face+';'+str(max(12,int(round(int(n)*h/1080.0)))))
                    else: e.set(k,str(int(round(int(v)*h/1080.0))))
                except ValueError: pass
    return ET.tostring(root,encoding='unicode')
