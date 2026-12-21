"""Formulario 041: geometría de ventana y OCR por campo; sin UI Automation."""
from __future__ import annotations
import ctypes
from ctypes import wintypes as W
from pathlib import Path
import re
from controles_global import prepare_dpi,norm,invoice_number
from prueba_inicio import Windows,read_crop,json_write
from apoio_passo3 import Screen,run_tesseract,valid_date

BASE_WIDTH=1262
BASE_HEIGHT=738

def layout(client_width,client_height,dpi):
    scale=dpi/96
    if client_width<850*scale or client_height<500*scale:
        raise RuntimeError('Formulario demasiado pequeño para el perfil visual. No hacer clic.')
    def box(a,b,c,d):return tuple(round(v*scale) for v in (a,b,c,d))
    boxes={'numero':box(146,29,228,51),'serie':box(238,29,298,51),
           'emissao':box(146,88,225,108),'entrada':box(282,88,361,108),
           'tipo':box(146,122,635,143)}
    points={'numero':(186,40),'serie':(267,40),'emissao':(185,98),
            'entrada':(320,98),'tipo':(640,132)}
    points={k:tuple(round(v*scale) for v in pair) for k,pair in points.items()}
    points['salvar']=(round(client_width-151*scale),round(client_height-25*scale))
    if any(not(0<=a<c<=client_width and 0<=b<d<=client_height) for a,b,c,d in boxes.values()):
        raise RuntimeError('Los recortes del formulario no caben en su ventana.')
    return boxes,points


def client_geometry(hwnd):
    u=ctypes.WinDLL('user32',use_last_error=True)
    u.GetClientRect.argtypes=[W.HWND,ctypes.POINTER(W.RECT)]
    u.ClientToScreen.argtypes=[W.HWND,ctypes.POINTER(W.POINT)]
    r=W.RECT();p=W.POINT(0,0)
    if not u.GetClientRect(hwnd,ctypes.byref(r)) or not u.ClientToScreen(hwnd,ctypes.byref(p)):
        raise RuntimeError('No se pudo leer el área cliente del formulario.')
    return p.x,p.y,r.right-r.left,r.bottom-r.top


def find_form(pid):
    windows=Windows();hits=[]
    cbtype=ctypes.WINFUNCTYPE(ctypes.c_bool,W.HWND,W.LPARAM)
    @cbtype
    def visit(h,unused):
        if windows.u.IsWindowVisible(h):
            info=windows.info(h)
            if info['pid']==pid and re.match(r'^041\s*-',info['titulo']):hits.append(info)
        return True
    windows.u.EnumWindows(visit,0)
    if len(hits)!=1:raise RuntimeError(f'Formulario 041 visible: {len(hits)} ventanas. No usar controles UIA ni elegir a ciegas.')
    return hits[0]


def snapshot(pid,evidence,name):
    from PIL import ImageGrab
    win=Windows();target=find_form(pid)
    active=win.info(win.u.GetForegroundWindow())
    if active['pid']!=pid:raise RuntimeError('Otra aplicación está activa. No capturar ni escribir.')
    x,y,w,h=client_geometry(target['hwnd'])
    image=ImageGrab.grab(bbox=(x,y,x+w,y+h),all_screens=True).convert('RGB')
    path=Path(evidence)/(name+'.png');image.save(path)
    return target,image,(x,y,w,h)


def normalized_field(text,field):
    text=text.strip()
    if field=='numero':return str(invoice_number(text))
    if field in ('emissao','entrada'):
        value=re.sub(r'\s','',text)
        return valid_date(value)
    if field=='serie':
        value=text.upper().strip()
        if not re.fullmatch(r'[A-Z0-9]{1,5}',value):raise ValueError('Serie ilegible')
        return value
    value=norm(text)
    compact=value.replace(' ','')
    if 'FROTAS' not in compact or 'DESPESASREEMBOLSAVEIS' not in compact:raise ValueError('Tipo de entrada distinto o ilegible: '+text)
    return 'FROTAS DESPESAS REEMBOLSAVEIS'


def read_field(image,rect,field,expected,evidence,memory=None,learned=None):
    from PIL import Image,ImageOps
    def clipped(r):
        a,b,c,d=map(int,r)
        return (max(0,a),max(0,b),min(image.width,c),min(image.height,d))
    original=clipped(rect)
    expanded=clipped((rect[0]-6,rect[1]-2,rect[2]+4,rect[3]+2))
    image.crop(original).save(Path(evidence)/(field+'_recorte.png'))
    variants=[]
    cached=memory.get('campo_'+field) if memory else None
    if cached and max(abs(x-y) for x,y in zip(cached['rect'],original))<=12:
        variants.append((tuple(cached['rect']),int(cached.get('escala',5)),int(cached.get('psm',7)),cached.get('preparacion','normal'),'memoria'))
    variants.append((original,4,7,'normal','perfil'))
    if field=='tipo':
        variants.extend([(original,4,7,'interior4','sin_borde_foco'),(original,4,7,'interior2','sin_borde_foco'),
                         (original,5,7,'interior4','sin_borde_foco'),(original,3,7,'interior2','sin_borde_foco')])
    if field=='serie':
        variants.extend([(original,5,10,'ajustado','caracter'),(original,6,10,'normal','caracter'),
                         (expanded,5,10,'ajustado','ampliado'),(expanded,6,10,'binario','ampliado')])
    variants.extend([(original,5,7,'normal','perfil'),(expanded,4,7,'normal','ampliado'),
                     (expanded,6,7,'ajustado','ampliado')])
    reads=[];values=[];winner=None;seen=set()
    for area,scale,psm,mode,source in variants:
        signature=(area,scale,psm,mode)
        if signature in seen:continue
        seen.add(signature)
        if not(2<=scale<=8 and psm in (7,10) and mode in ('normal','ajustado','binario','interior2','interior4')):continue
        prepared=ImageOps.autocontrast(image.crop(area).convert('L'))
        if mode in ('interior2','interior4'):
            cut=2 if mode=='interior2' else 4
            if prepared.height>cut*2+3:prepared=prepared.crop((0,cut,prepared.width,prepared.height-cut))
        if mode in ('ajustado','binario'):
            # Eliminar líneas del borde; conservar el carácter y centrarlo en blanco.
            prepared=prepared.copy()
            for y in range(prepared.height):
                if sum(prepared.getpixel((x,y))<150 for x in range(prepared.width))>prepared.width*.75:
                    for x in range(prepared.width):prepared.putpixel((x,y),255)
            for x in range(prepared.width):
                if sum(prepared.getpixel((x,y))<150 for y in range(prepared.height))>prepared.height*.8:
                    for y in range(prepared.height):prepared.putpixel((x,y),255)
            bbox=prepared.point(lambda v:255 if v<175 else 0).getbbox()
            if bbox:
                ink=prepared.crop(bbox)
                canvas=Image.new('L',(max(ink.width+24,ink.height*3),ink.height+20),255)
                canvas.paste(ink,((canvas.width-ink.width)//2,10));prepared=canvas
            if mode=='binario':prepared=prepared.point(lambda v:0 if v<175 else 255)
        prepared=ImageOps.expand(prepared,border=8,fill='white')
        raw=run_tesseract(prepared.resize((prepared.width*scale,prepared.height*scale)),psm=psm,
                         digits_only=(field in ('numero','emissao','entrada') or (field=='serie' and str(ct=lcted).isdigit())))
        info={'escala':scale,'psm':psm,'preparacion':mode,'zona':list(area),'origen':source,'texto':raw.strip()}
        try:value=normalized_field(raw,field)
        except Exception as exc:
            reads.append(dict(info,error=str(exc)))
            json_write(Path(evidence)/(field+'_lecturas.json'),reads)
            continue
        reads.append(dict(info,valor=value));values.append(value)
        json_write(Path(evidence)/(field+'_lecturas.json'),reads)
        winner=dict(rect=list(area),escala=scale,psm=psm,preparacion=mode)
        if len(set(values))>1:break
        if len(values)>=2:break
    if len(values)<2 or len(set(values))!=1:raise RuntimeError('OCR sin dos lecturas coincidentes del campo '+field+'. Revise sus recortes.')
    if learned is not None:learned[field]=winner
    return values[0]


def calibrated_layout(image,dpi):
    boxes,points=layout(image.width,image.height,dpi)
    scale=dpi/96
    screen=Screen.__new__(Screen)
    screen.words=read_crop(image,(0,0,min(image.width,800*scale),min(image.height,220*scale)),psm=11,scale=2)
    try:screen.find('Datas')
    except Exception:
        screen.words=read_crop(image,(0,65*scale,min(image.width,140*scale),min(image.height,125*scale)),psm=6,scale=4)
        screen.find('Datas')
        screen.words=read_crop(image,(0,0,min(image.width,800*scale),min(image.height,220*scale)),psm=11,scale=2)
    try:label=screen.find('Tipo de entrada')
    except Exception:
        screen.words=read_crop(image,(0,100*scale,min(image.width,145*scale),min(image.height,180*scale)),psm=6,scale=4)
        label=screen.find('Tipo de entrada')
    # Absorber márgenes de título/borde y diferencias de área cliente Windows.
    dx=round(label.x-24*scale);dy=round(label.cy-132*scale)
    if abs(dx)>18*scale or abs(dy)>18*scale:
        raise RuntimeError('La disposición visual difiere del perfil. No hacer clic sin confirmar.')
    boxes={k:(a+dx,b+dy,c+dx,d+dy) for k,(a,b,c,d) in boxes.items()}
    points={k:((x+dx,y+dy) if k!='salvar' else (x,y)) for k,(x,y) in points.items()}
    return boxes,points


def fields(pid,evidence):
    target,image,geometry=snapshot(pid,evidence,'07_formulario_visual')
    boxes,points=calibrated_layout(image,target['dpi'])
    x,y,_,_=geometry
    return {'ventana_real':target,'campos':{k:{'x':x+v[0]-target['rect'][0],
                  'y':y+v[1]-target['rect'][1],'handle':0,'origem':'PERFIL_VISUAL_CLIENTE'}
                  for k,v in points.items() if k!='salvar'}}


def verify(pid,state,evidence):
    target,image,geometry=snapshot(pid,evidence,'08_formulario_visual_completo')
    boxes,points=calibrated_layout(image,target['dpi'])
    pdf=state['pdf'];expected={'numero':str(int(pdf['numero'])),'serie':pdf['serie'].upper(),
               'emissao':pdf['emissao'],'entrada':pdf['emissao'],'tipo':'FROTAS DESPESAS REEMBOLSAVEIS'}
    from memoria_visual import VisualMemory
    memory=VisualMemory(Path(__file__).parent/'memoria_visual.json',image.width,image.height,target['dpi'])
    actual={};learned={}
    for field in expected:
        actual[field]=read_field(image,boxes[field],field,expected[field],evidence,memory,learned)
    mismatch={k:{'esperado':expected[k],'leido':actual[k]} for k in expected if expected[k]!=actual[k]}
    result=dict(conferido=int(not mismatch),actual=actual,divergencias=mismatch,origem='OCR_POR_CAMPO')
    if mismatch:result['motivo']=str(mismatch)
    else:
        for field,item in learned.items():
            metadata={k:v for k,v in item.items() if k!='rect'}
            memory.remember('campo_'+field,item['rect'],**metadata)
        memory.save()
    return result


def search_zones(image,phrase,regions,evidence,name,memory=None,key=None):
    attempts=[];seen=set()
    if memory and key:
        cached=memory.get(key)
        if cached:regions=[('memoria',cached['rect'])]+regions
    for source,area in regions:
        a,b,c,d=map(int,area)
        rect=(max(0,a),max(0,b),min(image.width,c),min(image.height,d))
        if rect in seen or rect[2]<=rect[0] or rect[3]<=rect[1]:continue
        seen.add(rect)
        modes=[(4,7),(3,6),(4,11)] if rect[3]-rect[1]<80 else [(3,6),(4,11)]
        for scale,psm in modes:
            screen=Screen.__new__(Screen)
            screen.words=read_crop(image,rect,psm=psm,scale=scale)
            hits=screen.find_all(phrase)
            attempts.append(dict(origen=source,zona=rect,escala=scale,psm=psm,coincidencias=len(hits)))
            json_write(Path(evidence)/(name+'_busqueda.json'),attempts)
            if len(hits)>1:raise RuntimeError('Más de una coincidencia de '+phrase+' en la zona; no hacer clic.')
            if len(hits)==1:
                hit=hits[0]
                if memory and key:
                    pad_x,pad_y=(8,3) if key=='boton_salvar' else (14,7)
                    memory.remember(key,(max(0,int(hit.x)-pad_x),max(0,int(hit.y)-pad_y),
                                         min(image.width,int(hit.x+hit.w)+pad_x),min(image.height,int(hit.y+hit.h)+pad_y)),
                                    texto=phrase,escala=scale,psm=psm)
                    memory.save()
                return hit
    raise RuntimeError('No se encontró '+phrase+' tras buscar por zonas. Revise '+name+'_busqueda.json.')


def save_point(pid,state,evidence):
    # Guardado directo solicitado: no invocar verify ni leer campos/botón por OCR.
    target,image,geometry=snapshot(pid,evidence,'09_antes_salvar_directo')
    if target['hwnd']!=state['ventana_formulario']['hwnd']:
        raise RuntimeError('La ventana fiscal ya no es la que se llenó.')
    _,points=layout(geometry[2],geometry[3],target['dpi'])
    px,py=points['salvar']
    x,y,_,_=geometry
    result={'x':round(x+px-target['rect'][0]),'y':round(y+py-target['rect'][1]),'origem':'SALVAR_DIRECTO'}
    json_write(Path(evidence)/'salvar_directo.json',dict(modo='sin_comprobacion_previa_de_campos',ventana=target,punto=result))
    return result


def option(pid,evidence):
    target,image,geometry=snapshot(pid,evidence,'07b_opciones_tipo')
    scale=target['dpi']/96
    from memoria_visual import VisualMemory
    memory=VisualMemory(Path(__file__).parent/'memoria_visual.json',image.width,image.height,target['dpi'])
    areas=[('desplegable',(140*scale,147*scale,min(image.width,1000*scale),min(image.height,400*scale))),
           ('mitad_superior',(0,147*scale,image.width,image.height*.60))]
    hit=search_zones(image,'Gestão de frotas Despesas reembolsáveis',areas,evidence,'tipo_opcion',memory,'opcion_tipo')
    x,y,_,_=geometry
    return {'x':round(x+hit.cx),'y':round(y+hit.cy),'hwnd':target['hwnd']}
