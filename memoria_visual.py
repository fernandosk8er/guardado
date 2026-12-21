"""Caché de regiones confirmadas; nunca autoriza un clic sin nueva lectura."""
import json
from pathlib import Path
from datetime import datetime

class VisualMemory:
    def __init__(self,path,width,height,dpi):
        self.path=Path(path)
        self.width=width;self.height=height
        self.key=f'041:v1:{width}x{height}:dpi{dpi}'
        try:self.data=json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError,ValueError):self.data={'version':1,'perfiles':{}}
        if not isinstance(self.data,dict) or not isinstance(self.data.get('perfiles'),dict):self.data={'version':1,'perfiles':{}}
    def get(self,name):
        item=self.data['perfiles'].get(self.key,{}).get(name)
        if not isinstance(item,dict):return None
        rect=item.get('rect',[])
        if len(rect)!=4 or not all(isinstance(v,(int,float)) for v in rect):return None
        a,b,c,d=rect
        if not(0<=a<c<=self.width and 0<=b<d<=self.height):return None
        return item
    def remember(self,name,rect,**metadata):
        a,b,c,d=map(int,rect)
        if not(0<=a<c<=self.width and 0<=b<d<=self.height):raise ValueError('No memorizar una región fuera de la ventana.')
        profile=self.data['perfiles'].setdefault(self.key,{})
        old=profile.get(name,{})
        profile[name]=dict(rect=[a,b,c,d],relativo=[a/self.width,b/self.height,c/self.width,d/self.height],
                           confirmaciones=int(old.get('confirmaciones',0))+1,
                           ultima_confirmacion=datetime.now().isoformat(timespec='seconds'),**metadata)
    def save(self):
        self.path.parent.mkdir(parents=True,exist_ok=True)
        tmp=self.path.with_suffix(self.path.suffix+'.tmp')
        tmp.write_text(json.dumps(self.data,ensure_ascii=False,indent=2),encoding='utf-8')
        tmp.replace(self.path)
