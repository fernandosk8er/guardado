"""Prueba 3: consultas previas y posteriores a UN guardado ejecutado por AutoIt."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import time
from decimal import Decimal
from types import SimpleNamespace
from controles_global import Controls, ControlError, ControlUnavailable, prepare_dpi, norm, amount
from prueba_inicio import bounded, json_write
from prueba_formulario import FormProbe, args_for, write_ini, worker as form_worker

ROOT=Path(__file__).resolve().parent


def journal_key(state):
    pdf=state['pdf']
    # Identidad del documento; el PID de Global cambia al reiniciar y no es una clave.
    digest=hashlib.sha256(Path(pdf['arquivo']).read_bytes()).hexdigest()
    identity=f"{state['os']}|{state['tipo']}|{pdf['numero']}|{pdf['serie']}|{digest}"
    return hashlib.sha256(identity.encode()).hexdigest()


def reserve(path,state):
    entry=dict(estado='GUARDADO_POR_CONFIRMAR',os=state['os'],tipo=state['tipo'],pdf=state['pdf'],
               sesion=state['diag'],hora=time.strftime('%Y-%m-%dT%H:%M:%S'))
    # No sobrescribir una reserva anterior, incluso si la ejecución se interrumpe.
    try:
        with Path(path).open('x',encoding='utf-8') as f:json.dump(entry,f,ensure_ascii=False,indent=2)
    except FileExistsError:
        raise RuntimeError('Este documento ya tiene un intento de guardado registrado. Revise el Global y el diario; no se repetirá el clic.')
    return entry


def native_row(controls,state):
    pdf=state['pdf'];a=args_for('linha_nota',state);a.tipo=state['tipo']
    title=controls.read(args_for('titulo',state))
    if int(title['os'])!=int(state['os']):raise ControlError('La OS activa cambió después del guardado.')
    point=controls.read(a)
    target=[]
    for n in controls.nodes:
        if n.get('table')=='gridNotas' and re.fullmatch(r'Número Linha \d+',n.get('name','')) and controls.xy(n)==point:
            target.append(n)
    if len(target)!=1:raise ControlUnavailable('No se pudo aislar la fila de la nota confirmada.')
    index=target[0]['name'].rsplit(' ',1)[1]
    row={}
    for n in controls.nodes:
        m=re.fullmatch(r'(.*?)\s+Linha '+re.escape(index),n.get('name',''))
        if n.get('table')=='gridNotas' and m:
            row.setdefault(norm(m[1]),[]).append(str(n.get('value') or '').strip())
    key='VALOR PECAS' if state['tipo']=='PECAS' else 'VALOR SERVICOS'
    values=row.get(key,[])
    if len(values)!=1:raise ControlUnavailable('El valor de la fila no está disponible.')
    actual=amount(values[0])
    expected=Decimal(state['contexto']['valor_pecas' if state['tipo']=='PECAS' else 'valor_servicos'])
    if actual!=expected:raise ControlError(f'Valor de nota distinto: {actual}; esperado {expected}.')
    series=row.get('SERIE',[])
    if series and (len(series)!=1 or norm(series[0])!=norm(pdf['serie'])):
        raise ControlError('La serie mostrada en la lista no coincide con la enviada.')
    return dict(point,conferido=1,os=state['os'],numero=pdf['numero'],tipo=state['tipo'],
                data=pdf['emissao'],valor=str(actual),serie_lista=series[0] if series else 'no expuesta')


def worker(args):
    if args.operation not in ('campos','verificar','opcion','salvar','linha'):
        form_worker(args);return
    try:
        prepare_dpi()
        state=json.loads(Path(args.estado).read_text(encoding='utf-8'))
        if args.operation in ('campos','verificar','opcion','salvar'):
            from formulario_visual import fields,verify,option,save_point
            functions={'campos':lambda:fields(args.pid,state['diag']),
                       'verificar':lambda:verify(args.pid,state,state['diag']),
                       'opcion':lambda:option(args.pid,state['diag']),
                       'salvar':lambda:save_point(args.pid,state,state['diag'])}
            result=functions[args.operation]()
        elif args.method=='native':
            controls=Controls.connect(args.hwnd,args.pid)
            result=native_row(controls,state)
        else:
            if args.operation!='linha':raise RuntimeError('Salvar requiere el control Windows confirmado.')
            from apoio_passo3 import Screen
            screen=Screen(args.image)
            if int(screen.os_title())!=int(state['os']):raise RuntimeError('La OS activa no es la esperada.')
            expected=state['contexto']['valor_pecas' if state['tipo']=='PECAS' else 'valor_servicos']
            result=screen.note_row(state['pdf']['numero'],state['tipo'],state['pdf']['emissao'],expected_amount=expected)
            result.update(conferido=1,os=state['os'],numero=state['pdf']['numero'],metodo='OCR_NOTAS')
        json_write(args.result,{'ok':True,'resultado':result})
    except Exception as exc:
        json_write(args.result,{'ok':False,'error':f'{type(exc).__name__}: {exc}',
                               'semantico':isinstance(exc,ControlError) and not isinstance(exc,ControlUnavailable)})


class SaveProbe(FormProbe):
    def __init__(self,args):
        # FormProbe maneja preparar/campos/verificar sin cambios en el flujo probado.
        super().__init__(args)

    def query_form(self,target,image,operation,method='native'):
        output=self.folder/f'{time.time_ns()}_{operation}_{method}.json'
        label='visual' if operation in ('campos','verificar','opcion','salvar') else method
        self.log('INICIO',paso=operation,metodo=label)
        start=time.monotonic()
        cmd=[sys.executable,str(Path(__file__).resolve()),'--worker','--operation',operation,
             '--method',method,'--estado',self.args.estado,'--result',str(output),
             '--hwnd',str(target['hwnd']),'--pid',str(target['pid']),'--image',str(image)]
        run=bounded(cmd,120 if operation=='pdf' else 180 if operation in ('campos','verificar','opcion','salvar') else 15 if method=='native' else 45)
        try:r=json.loads(output.read_text(encoding='utf-8'))
        except (OSError,ValueError):r={'ok':False,'error':run.get('error',run.get('stderr','Sin resultado'))}
        self.log('FIN',paso=operation,metodo=label,segundos=round(time.monotonic()-start,2),**r)
        return r

    def opcion(self):
        target=self.active()
        result=self.query_form(target,'','opcion')
        if not result.get('ok'):raise RuntimeError(result.get('error','No se localizó la opción del selector.'))
        return result['resultado']

    def armar(self):
        target=self.active()
        expected=self.state['ventana_formulario']
        if target['hwnd']!=expected['hwnd']:
            raise RuntimeError('El formulario cambió de ventana o posición. No se guardará.')
        target,image=self.capture(target,'09_antes_salvar')
        point=self.required(target,image,'salvar',fallback=False) # Solo posición del botón; sin releer campos.
        if point.get('origem')!='SALVAR_DIRECTO':
            raise RuntimeError('No se obtuvo la posición de guardado directo.')
        self.log('GUARDADO_DIRECTO_SIN_RELECTURA',os=self.state['os'],tipo=self.state['tipo'])
        journal=ROOT/'diario_guardado';journal.mkdir(exist_ok=True)
        path=journal/(journal_key(self.state)+'.json')
        if self.state.pop('rearmar_duplicado',False):
            path=Path(self.state['diario'])
            entry=json.loads(path.read_text(encoding='utf-8'))
            if entry['estado']!='GUARDADO_POR_CONFIRMAR':raise RuntimeError('La nota ya fue confirmada; no repetir.')
            entry.setdefault('rechazos',[]).append(self.state.pop('rechazo_serie'))
            entry['serie_enviada']=self.state['pdf']['serie']
            json_write(path,entry)
            self.log('REINTENTO_DUPLICADO_SERVICIOS',serie=self.state['pdf']['serie'])
        else:
            reserve(path,self.state)
        self.state['diario']=str(path)
        self.state['estado_guardado']='GUARDADO_POR_CONFIRMAR'
        json_write(self.args.estado,self.state)
        self.log('GUARDADO_ARMADO',os=self.state['os'],tipo=self.state['tipo'],numero=self.state['pdf']['numero'])
        l,t,r,b=target['rect']
        return dict(hwnd=target['hwnd'],pid=target['pid'],x=l+int(point['x']),y=t+int(point['y']),
                    left=l,top=t,width=r-l,height=b-t,salvar_hwnd=point.get('handle',0))

    def revisar_serie(self):
        if self.state['tipo']!='SERVICOS':raise RuntimeError('No se cambia la serie de piezas.')
        target=self.active()
        if target['hwnd']==self.state['ventana_os']['hwnd']:
            return {'accion':'LISTA'}
        if target['hwnd']==self.state['ventana_formulario']['hwnd']:
            raise RuntimeError('El formulario sigue abierto sin un aviso de duplicado confirmado.')
        target,image=self.capture(target,'rechazo_serie_servicios_'+str(time.time_ns()))
        from PIL import Image
        from apoio_passo3 import run_tesseract
        from series_servicios import duplicated,next_series
        im=Image.open(image).convert('RGB')
        text=run_tesseract(im.resize((im.width*3,im.height*3)),psm=6)
        self.log('AVISO_TRAS_SALVAR',texto=text,serie=self.state['pdf']['serie'])
        if not duplicated(text):raise RuntimeError('El aviso no confirmó una nota duplicada. No se cambia la serie.')
        letter=next_series(self.state['pdf']['serie'],self.state.get('series_rechazadas',[]))
        self.state['rechazo_serie']={'hwnd':target['hwnd'],'serie':self.state['pdf']['serie'],'siguiente':letter,'texto':text}
        json_write(self.args.estado,self.state)
        return {'accion':'DUPLICADA','hwnd':target['hwnd'],'serie':letter}

    def rearmar(self):
        if self.state['tipo']!='SERVICOS' or not self.state.get('rechazo_serie'):
            raise RuntimeError('No existe rechazo explícito que permita otro guardado.')
        target=self.active()
        if target['hwnd']!=self.state['ventana_formulario']['hwnd']:
            raise RuntimeError('No volvió al mismo formulario tras cerrar el aviso.')
        rejection=self.state['rechazo_serie']
        self.state.setdefault('series_rechazadas',[]).append(rejection['serie'])
        self.state['pdf']['serie']=rejection['siguiente']
        self.state['rearmar_duplicado']=True
        json_write(self.args.estado,self.state)
        return self.armar()

    def confirmar(self):
        if self.state.get('estado_guardado')!='GUARDADO_POR_CONFIRMAR':
            raise RuntimeError('No hay un guardado armado en esta sesión.')
        # Solo consultas: ningún reintento pulsa Salvar otra vez.
        result=None;last='La nota no se confirmó.'
        for attempt in range(1,4):
            target=self.active()
            if target['hwnd']==self.state['ventana_formulario']['hwnd']:
                self.capture(target,f'10_formulario_sigue_abierto_{attempt}')
                raise RuntimeError('El formulario sigue abierto tras Salvar. Revise el mensaje o validación. No se volverá a pulsar Salvar.')
            if target['hwnd']!=self.state['ventana_os']['hwnd']:
                self.capture(target,f'10_ventana_inesperada_{attempt}')
                raise RuntimeError('Global muestra otra ventana, posiblemente un aviso. No se responderá automáticamente. Revise la captura.')
            target,image=self.capture(target,f'10_despues_salvar_{attempt}')
            try:
                result=self.required(target,image,'linha',fallback=True)
                break
            except Exception as exc:
                last=str(exc);self.log('REINTENTO_SOLO_LECTURA',intento=attempt,error=last)
                if attempt<3:time.sleep(3)
        if not result:raise RuntimeError(last+' El guardado queda pendiente de revisión; no repetir la nota.')
        entry=json.loads(Path(self.state['diario']).read_text(encoding='utf-8'))
        entry.update(estado='NOTA_CONFIRMADA',confirmacion=result)
        json_write(self.state['diario'],entry)
        self.state['estado_guardado']='NOTA_CONFIRMADA'
        json_write(self.args.estado,self.state)
        json_write(self.folder/'confirmacion_nota.json',dict(esperado=self.state['pdf'],lista=result))
        self.log('NOTA_GUARDADA_Y_CONFIRMADA',**result)
        return dict(conferido=1,os=self.state['os'],tipo=self.state['tipo'],numero=self.state['pdf']['numero'])


def main():
    p=argparse.ArgumentParser()
    p.add_argument('action',nargs='?',choices=['preparar','campos','verificar','opcion','armar','revisar_serie','rearmar','confirmar'])
    p.add_argument('--os',type=int)
    p.add_argument('--pasta');p.add_argument('--tipo',choices=['PECAS','SERVICOS'])
    p.add_argument('--estado',required=True);p.add_argument('--saida')
    p.add_argument('--worker',action='store_true');p.add_argument('--operation');p.add_argument('--method')
    p.add_argument('--hwnd',type=int);p.add_argument('--pid',type=int);p.add_argument('--image');p.add_argument('--result')
    args=p.parse_args()
    if args.worker:worker(args);return
    if sys.platform!='win32':raise SystemExit('Ejecute esta prueba en Windows.')
    prepare_dpi();probe=None
    try:
        probe=SaveProbe(args)
        result=getattr(probe,args.action)()
        write_ini(args.saida,dict(status='OK',diag=probe.folder,**result))
    except Exception as exc:
        if probe:probe.log('DETENIDO',error=f'{type(exc).__name__}: {exc}')
        write_ini(args.saida,dict(status='ERRO',mensagem=str(exc),diag=str(probe.folder) if probe else ''))


if __name__=='__main__':main()
