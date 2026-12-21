"""Prueba aislada de apertura de OS. No guarda notas ni modifica facturación."""
from __future__ import annotations
import argparse
import csv
import ctypes
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from datetime import datetime
from controles_global import prepare_dpi, norm

ROOT = Path(__file__).resolve().parent


def json_write(path, data):
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


def read_crop(image, rect, psm=6, scale=3):
    from apoio_passo3 import run_tesseract, Word
    x1, y1, x2, y2 = map(int, rect)
    crop = image.crop((x1, y1, x2, y2))
    raw = run_tesseract(crop.resize((crop.width*scale, crop.height*scale)), psm=psm, tsv=True)
    words = []
    for r in csv.DictReader(io.StringIO(raw), delimiter='\t', quoting=csv.QUOTE_NONE):
        text = r.get('text', '').strip()
        if text and float(r['conf']) >= 20:
            words.append(Word(text, x1+int(r['left'])/scale, y1+int(r['top'])/scale,
                              int(r['width'])/scale, int(r['height'])/scale, float(r['conf'])))
    return words


def selected_number(cell, evidence=None):
    """Lecturas numéricas independientes, sin sustituir letras por cifras."""
    from PIL import ImageOps
    from apoio_passo3 import run_tesseract
    if cell.height > 10:
        cell = cell.crop((0, 1, cell.width, cell.height-1))
    readings=[]
    valid=[]
    def record():
        if evidence:
            json_write(Path(evidence)/'lecturas_celda_os.json',readings)
    for scale in (3,4,5):
        for channel in (0,1):
            gray=ImageOps.expand(ImageOps.invert(ImageOps.autocontrast(cell.getchannel(channel))),border=5,fill='white')
            text=run_tesseract(gray.resize((gray.width*scale,gray.height*scale)),psm=7,digits_only=True).strip()
            number=int(text) if re.fullmatch(r'[0-9]+',text) and int(text)>0 else None
            readings.append(dict(escala=scale,canal=channel,texto=text,numero=number))
            record()
            if number is None:
                continue
            valid.append((number,channel))
            if len({n for n,_ in valid})>1:
                raise RuntimeError('Las lecturas numéricas de la celda discrepan: '+repr(readings))
            # Exigir resultados coincidentes de ambos canales. Una lectura
            # ilegible no invalida de inmediato todas las otras variantes.
            if {ch for _,ch in valid}=={0,1}:
                return number
    raise RuntimeError('No se confirmó la OS tras seis lecturas de dígitos: '+repr(readings))


def ocr(image_path, step, evidence):
    from PIL import Image, ImageOps
    image = Image.open(image_path).convert('RGB')
    w, h = image.size
    if step == 'compras':
        rect = (0, 0, w, min(int(h*.18), 200))
        words = read_crop(image, rect, psm=11, scale=3)
        hits = [z for z in words if norm(z.text) == 'COMPRAS']
        if len(hits) != 1:
            raise RuntimeError('Compras: '+str(len(hits))+' coincidencias en la barra superior.')
        z = hits[0]
        return dict(x=round(z.cx), y=round(z.cy), metodo='OCR_MENU')
    if step == 'titulo':
        from apoio_passo3 import Screen
        screen = Screen.__new__(Screen)
        screen.words = read_crop(image, (0, 0, w, max(100, int(h*.6))), psm=11, scale=2)
        return dict(os=screen.os_title(), metodo='OCR_TITULO')
    # Solo la columna de OS; no proveedores, importes ni resto de la pantalla.
    menu_words = read_crop(image, (0, 0, w, min(int(h*.18), 200)), psm=11, scale=2)
    menu_hits = [z for z in menu_words if norm(z.text) == 'COMPRAS']
    if len(menu_hits) != 1:
        raise RuntimeError('No se confirmó la barra del menú para ubicar la tabla.')
    header_rect = (0, int(menu_hits[0].cy+70), max(90, int(w*.1)), int(h*.6))
    words = read_crop(image, header_rect, psm=6, scale=3)
    headers = [z for z in words if norm(z.text) == 'OS']
    if len(headers) != 1:
        raise RuntimeError('Encabezado OS: '+str(len(headers))+' coincidencias. Abra la lista 207.')
    col = headers[0]
    radius = max(24, int(w*.014))
    x1, x2 = max(0, int(col.cx-radius)), min(w, int(col.cx+radius))
    y1, y2 = int(col.y+col.h+8), int(h*.84)
    strip = image.crop((x1, y1, x2, y2))
    # Blanquear el fondo azul por banda sin destruir el antialias.
    bands = []
    for y in range(strip.height):
        r, g, b = strip.getpixel((2, y))
        if b > 150 and r < 80 and g < 185:
            if bands and y == bands[-1][1]:
                bands[-1][1] += 1
            else:
                bands.append([y, y+1])
    processed = strip.copy()
    for top, bottom in bands:
        if bottom-top < 8:
            continue
        cell = strip.crop((0, top, strip.width, bottom))
        corrected = ImageOps.invert(ImageOps.autocontrast(cell.getchannel(0))).convert('RGB')
        processed.paste(corrected, (0, top))
    path = Path(evidence)/'columna_os.png'
    processed.save(path)
    numbers = [z for z in read_crop(processed, (0, 0, processed.width, processed.height), psm=6, scale=4)
               if re.fullmatch(r'[0-9]+', z.text) and int(z.text) > 0]
    if not numbers:
        raise RuntimeError('No hay una OS legible. La prueba no interpreta esto como lista vacía.')
    first = min(numbers, key=lambda z:z.cy)
    value = int(first.text)
    band = next(((a, b) for a, b in bands if a <= first.cy < b and b-a >= 8), None)
    if band:
        a, b = band
        cell = strip.crop((0, a, strip.width, b))
        cell.save(Path(evidence)/'celda_os_original.png')
        value = selected_number(cell, evidence)
    return dict(os=value, x=round(col.cx), y=round(y1+first.cy), metodo='OCR_COLUMNA')


def native(hwnd, pid, step, evidence):
    """Búsquedas acotadas. Este proceso completo tiene límite desde el padre."""
    from pywinauto import Desktop
    root = Desktop(backend='uia').window(handle=hwnd).wrapper_object()
    if root.process_id() != pid:
        raise RuntimeError('El proceso de la ventana cambió.')
    origin = root.rectangle()
    if step == 'compras':
        items = root.descendants(control_type='MenuItem', depth=5)
        hits = [c for c in items if norm(c.window_text()) == 'COMPRAS' and c.is_visible() and c.is_enabled()]
        if len(hits) != 1:
            raise RuntimeError('Compras: '+str(len(hits))+' controles visibles.')
        c = hits[0]
    elif step == 'primera_os':
        grid = Desktop(backend='uia').window(handle=hwnd).child_window(auto_id='grid').wrapper_object()
        bounds = grid.rectangle()
        items = grid.descendants(control_type='Edit', depth=3)
        hits = []
        for c in items:
            if not re.fullmatch(r'OS Linha \d+', c.element_info.name or '') or not c.is_visible():
                continue
            r = c.rectangle()
            if not (bounds.left <= r.left < r.right <= bounds.right and bounds.top <= r.top < r.bottom <= bounds.bottom):
                continue
            try:
                value = c.iface_value.CurrentValue
            except Exception:
                value = c.window_text()
            if re.fullmatch(r'[0-9]+', str(value).strip()):
                hits.append((r.top, c, int(str(value).strip())))
        if not hits:
            raise RuntimeError('UIA no expone celdas OS visibles con valor.')
        hits.sort(key=lambda item:item[0])
        if len(hits)>1 and hits[0][0] == hits[1][0]:
            raise RuntimeError('Más de una celda OS en la primera fila.')
        _, c, value = hits[0]
        r = c.rectangle()
        return dict(os=value, x=round((r.left+r.right)/2-origin.left),
                    y=round((r.top+r.bottom)/2-origin.top), metodo='UIA_CELDA', controles=len(items))
    else:
        c = Desktop(backend='uia').window(handle=hwnd).child_window(auto_id='tbNumeroDaOS').wrapper_object()
        try:
            value = c.iface_value.CurrentValue
        except Exception:
            value = c.window_text()
        m = re.search(r'\bOS\s+(\d+)\b', str(value), re.I)
        if not m:
            raise RuntimeError('El campo tbNumeroDaOS no contiene un número de OS.')
        return dict(os=int(m[1]), metodo='UIA_TITULO')
    r = c.rectangle()
    return dict(x=round((r.left+r.right)/2-origin.left), y=round((r.top+r.bottom)/2-origin.top), metodo='UIA_MENU')


def worker(args):
    try:
        prepare_dpi()
        value = native(args.hwnd, args.pid, args.step, args.evidence) if args.method=='native' else ocr(args.image, args.step, args.evidence)
        result = dict(ok=True, resultado=value)
    except Exception as exc:
        result = dict(ok=False, error=f'{type(exc).__name__}: {exc}')
    json_write(args.result, result)


def bounded(command, timeout):
    """Aísla UIA/Tesseract bloqueados e interrumpe también sus subprocesos."""
    flags = {'creationflags':0x08000000} if sys.platform=='win32' else {}
    proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **flags)
    try:
        out, err = proc.communicate(timeout=timeout)
        return dict(timeout=False, code=proc.returncode, stderr=err.decode('utf-8', errors='replace')[-2000:])
    except subprocess.TimeoutExpired:
        if sys.platform=='win32':
            subprocess.run(['taskkill','/PID',str(proc.pid),'/T','/F'], capture_output=True, timeout=8, **flags)
        else:
            proc.kill()
        try:
            proc.communicate(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
        return dict(timeout=True, error=f'Tiempo límite de {timeout}s. Método interrumpido; se probará el respaldo.')


def agree(native_result, ocr_result):
    n = native_result.get('resultado') if native_result.get('ok') else None
    o = ocr_result.get('resultado') if ocr_result.get('ok') else None
    if n and o and int(n['os']) != int(o['os']):
        raise RuntimeError(f"Lecturas distintas: Windows={n['os']}, OCR={o['os']}. No abrir otra OS.")
    if not n and not o:
        raise RuntimeError('Ningún método pudo confirmar la OS. Revise el registro.')
    return n or o


class Windows:
    def __init__(self):
        from ctypes import wintypes as W
        self.W = W
        self.u = ctypes.WinDLL('user32', use_last_error=True)
        self.u.GetForegroundWindow.restype = W.HWND
        self.u.GetWindowTextW.argtypes = [W.HWND, W.LPWSTR, ctypes.c_int]
        self.u.GetWindowRect.argtypes = [W.HWND, ctypes.POINTER(W.RECT)]
        self.u.GetWindowThreadProcessId.argtypes = [W.HWND, ctypes.POINTER(W.DWORD)]
        self.u.IsWindowVisible.argtypes = [W.HWND]
        self.u.SetForegroundWindow.argtypes = [W.HWND]
        self.u.GetDpiForWindow.argtypes = [W.HWND]
        self.u.GetDpiForWindow.restype = ctypes.c_uint
        self.u.GetWindow.argtypes = [W.HWND, ctypes.c_uint]
        self.u.GetWindow.restype = W.HWND

    def info(self, hwnd):
        buf = ctypes.create_unicode_buffer(1024)
        self.u.GetWindowTextW(hwnd, buf, len(buf))
        rect = self.W.RECT()
        if not self.u.GetWindowRect(hwnd, ctypes.byref(rect)):
            raise RuntimeError('No se pudo consultar la posición de la ventana.')
        pid = self.W.DWORD()
        self.u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return dict(hwnd=int(hwnd), pid=pid.value, titulo=buf.value,
                    rect=[rect.left,rect.top,rect.right,rect.bottom], dpi=self.u.GetDpiForWindow(hwnd))

    def locate(self):
        windows=[]
        callback_type=ctypes.WINFUNCTYPE(ctypes.c_bool, self.W.HWND, self.W.LPARAM)
        @callback_type
        def each(hwnd, unused):
            if self.u.IsWindowVisible(hwnd):
                info=self.info(hwnd)
                if info['titulo'].startswith('Gerente Global'):
                    windows.append(info)
            return True
        self.u.EnumWindows(each, 0)
        active=int(self.u.GetForegroundWindow() or 0)
        hits=[v for v in windows if v['hwnd']==active]
        if len(hits)==1:
            return hits[0]
        if len(windows)!=1:
            raise RuntimeError('Deje activa una única ventana principal de Gerente Global y pulse F8.')
        return windows[0]

    def guard(self, target):
        foreground=self.info(self.u.GetForegroundWindow())
        current=self.info(target['hwnd'])
        if foreground['hwnd']!=target['hwnd'] or current['pid']!=target['pid']:
            raise RuntimeError('La ventana activa cambió. Se detuvo antes de enviar una acción.')
        if current['rect']!=target['rect']:
            raise RuntimeError('La ventana se movió durante la lectura. Repita la prueba con F8.')

    def click(self, target, xy, double=False):
        self.guard(target)
        l,t,r,b=target['rect'];x=l+int(xy['x']);y=t+int(xy['y'])
        if not(l<x<r and t<y<b):
            raise RuntimeError('El punto está fuera de la ventana. No se hará clic.')
        self.u.SetCursorPos(x,y)
        time.sleep(.3)
        self.guard(target)
        for i in range(2 if double else 1):
            self.u.mouse_event(2,0,0,0,0)
            self.u.mouse_event(4,0,0,0,0)
            if i==0 and double:time.sleep(.10)

    def key(self, target, key):
        self.guard(target)
        self.u.keybd_event(key,0,0,0)
        self.u.keybd_event(key,0,2,0)


class Probe:
    def __init__(self):
        self.folder=Path(os.environ.get('GG_RESULTADOS',str(ROOT/'resultados')))/datetime.now().strftime('%Y%m%d_%H%M%S_%f')
        self.folder.mkdir(parents=True)
        self.index=0
        self.win=Windows()

    def log(self, event, **data):
        row=dict(hora=datetime.now().isoformat(timespec='milliseconds'), evento=event, **data)
        with (self.folder/'registro.jsonl').open('a', encoding='utf-8') as f:
            f.write(json.dumps(row, ensure_ascii=False)+'\n')
        print(event, json.dumps(data,ensure_ascii=False),flush=True)

    def capture(self, target, name):
        from PIL import ImageGrab
        info=self.win.info(target['hwnd'])
        path=self.folder/(name+'.png')
        self.win.guard(info)
        ImageGrab.grab(bbox=tuple(info['rect']), all_screens=True).save(path)
        return info,path

    def query(self, target, image, step, method):
        self.index+=1
        output=self.folder/f'{self.index:02d}_{step}_{method}.json'
        self.log('INICIO', paso=step, metodo=method)
        start=time.monotonic()
        command=[sys.executable,str(Path(__file__).resolve()),'--worker','--method',method,'--step',step,
                 '--hwnd',str(target['hwnd']),'--pid',str(target['pid']), '--image',str(image),
                 '--result',str(output),'--evidence',str(self.folder)]
        state=bounded(command, 15 if method=='native' else 45)
        if output.exists():
            result=json.loads(output.read_text(encoding='utf-8'))
        else:
            result=dict(ok=False,error=state.get('error',state.get('stderr','El proceso no produjo resultado.')))
        self.log('FIN',paso=step, metodo=method, segundos=round(time.monotonic()-start,2), **result)
        return result

    def pair(self, target, image, step):
        n=self.query(target,image,step,'native')
        o=self.query(target,image,step,'ocr')
        return n,o

    def run(self):
        target=self.win.locate()
        self.win.u.SetForegroundWindow(target['hwnd'])
        time.sleep(.7)
        self.win.guard(target)
        self.log('ENTORNO', python=sys.version, ejecutable=sys.executable, ventana=target,
                 administrador=bool(ctypes.windll.shell32.IsUserAnAdmin()))
        target,image=self.capture(target,'01_inicio')
        n,o=self.pair(target,image,'compras')
        menu=n.get('resultado') if n.get('ok') else o.get('resultado') if o.get('ok') else None
        if not menu:raise RuntimeError('No se localizó Compras por Windows ni OCR.')
        if '207' not in target['titulo']:
            self.log('ACCION', accion='Abrir Compras, abajo tres veces y Enter')
            self.win.click(target,menu)
            time.sleep(.7)
            for _ in range(3):
                self.win.key(target,0x28);time.sleep(.25)
            self.win.key(target,0x0D)
            deadline=time.monotonic()+10
            while time.monotonic()<deadline:
                time.sleep(.3)
                info=self.win.info(target['hwnd'])
                if '207' in info['titulo']:
                    target=info;break
            else:raise RuntimeError('No apareció la ventana 207. No se abrirá ninguna fila.')
        target,image=self.capture(target,'02_lista')
        n,o=self.pair(target,image,'primera_os')
        first=agree(n,o)
        time.sleep(1)
        # Confirmar número y fila con una captura nueva antes del doble clic.
        target,image=self.capture(target,'03_lista_confirmacion')
        method='native' if n.get('ok') else 'ocr'
        check=self.query(target,image,'primera_os',method)
        if not check.get('ok'):raise RuntimeError('La segunda lectura no confirmó la primera OS.')
        second=check['resultado']
        if (int(first['os'])!=int(second['os']) or abs(first['y']-second['y'])>4
                or abs(first['x']-second['x'])>8):
            raise RuntimeError('La lista cambió entre las dos lecturas. No se abrirá la fila.')
        # Si OCR discrepa o no está disponible se conserva en el registro.
        self.log('ACCION',accion='Doble clic en primera OS',os=second['os'],punto=second)
        self.win.click(target,second,double=True)
        time.sleep(3)
        current=self.win.info(self.win.u.GetForegroundWindow())
        if current['pid']!=target['pid']:raise RuntimeError('Otra aplicación tomó el foco después del doble clic.')
        current,image=self.capture(current,'04_detalle')
        n,o=self.pair(current,image,'titulo')
        opened=agree(n,o)
        if int(opened['os'])!=int(second['os']):
            raise RuntimeError(f"La lista indicó OS {second['os']}, pero se abrió OS {opened['os']}.")
        self.log('EXITO',os=opened['os'],mensaje='OS abierta y verificada. No se cargaron notas.')
        return f"Prueba correcta: OS {opened['os']} abierta y verificada.\nNo se cargaron notas."


def main():
    p=argparse.ArgumentParser()
    p.add_argument('--worker',action='store_true')
    p.add_argument('--method',choices=['native','ocr'])
    p.add_argument('--step',choices=['compras','primera_os','titulo'])
    p.add_argument('--hwnd',type=int);p.add_argument('--pid',type=int)
    p.add_argument('--image');p.add_argument('--result');p.add_argument('--evidence')
    args=p.parse_args()
    if args.worker:
        worker(args);return
    if sys.platform!='win32':raise SystemExit('Esta prueba se ejecuta en Windows.')
    prepare_dpi()
    probe=None
    try:
        probe=Probe()
        message=probe.run()
    except Exception as exc:
        message=f'Prueba detenida: {exc}'
        if probe:probe.log('DETENIDO',error=f'{type(exc).__name__}: {exc}')
    if probe:message+='\n\nResultados: '+str(probe.folder)
    ctypes.windll.user32.MessageBoxW(None,message+'\n\nF8 repite la prueba. F12 cierra.', 'Prueba de inicio Gerente Global',0)


if __name__=='__main__':main()
