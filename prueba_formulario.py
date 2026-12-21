"""Lectura y diagnóstico de formulario. Este archivo no envía acciones de escritura."""
from __future__ import annotations
import argparse
import configparser
import ctypes
import json
from pathlib import Path
import re
import sys
import time
from types import SimpleNamespace
from controles_global import Controls, ControlError, ControlUnavailable, prepare_dpi
from prueba_inicio import Probe, bounded, json_write

ROOT=Path(__file__).resolve().parent


def write_ini(path, data):
    cfg=configparser.ConfigParser(interpolation=None)
    cfg['Resultado']={k:str(v) for k,v in data.items()}
    with Path(path).open('w',encoding='utf-16') as f:cfg.write(f)


def args_for(command, state, text=''):
    pdf=state.get('pdf',{})
    return SimpleNamespace(comando=command,texto=text,permitir_notas=True,
                           numero=pdf.get('numero',''),serie=pdf.get('serie',''),data=pdf.get('emissao',''))


def read_controls(hwnd,pid,operation,state):
    controls=Controls.connect(hwnd,pid)
    if operation=='contexto':return controls.read(args_for('contexto',state))
    if operation=='incluir':return controls.read(args_for('achar',state,'Incluir'))
    controls.read(args_for('form_aberto',state))
    if operation=='verificar':
        # Registrar los valores leídos, además del resultado de su comparación.
        actual={'numero':controls.value('tbNumeroDaNota'),'serie':controls.value('tbSerieDaNota'),
                'tipo_entrada':controls.value('cbTipoDeEntrada')}
        for label,aid in [('emissao','tbDataDeEmissao'),('entrada','tbDataDeEntrada')]:
            actual[label]=[n.get('value') for n in controls.nodes
                           if aid in n.get('ancestors',[]) and n.get('control_type')=='Edit']
        try:
            result=controls.read(args_for('formulario',state))
        except Exception as exc:
            return {'conferido':0,'actual':actual,'motivo':str(exc)}
        return dict(result,actual=actual)
    targets={'numero':controls.xy(controls.one('tbNumeroDaNota')),
             'serie':controls.xy(controls.one('tbSerieDaNota')),
             'emissao':controls.read(args_for('achar',state,'Campo emissão')),
             'entrada':controls.read(args_for('achar',state,'Campo entrada')),
             'tipo':controls.read(args_for('achar',state,'Campo tipo de entrada'))}
    from ventana_formulario import resolve_form
    owner,targets=resolve_form(targets,pid)
    return {'aberto':1,'campos':targets,'ventana_real':owner}


def worker(args):
    try:
        prepare_dpi()
        state=json.loads(Path(args.estado).read_text(encoding='utf-8')) if Path(args.estado).exists() else {}
        if args.operation=='pdf':
            from apoio_passo3 import pdf_data
            result=pdf_data(state['pasta'],state['os'],state['tipo'],Path(state['diag']))
        elif args.method=='native':
            result=read_controls(args.hwnd,args.pid,args.operation,state)
        else:
            from apoio_passo3 import Screen
            screen=Screen(args.image)
            if args.operation=='contexto':result=screen.os_context(True)
            elif args.operation=='incluir':
                head=screen.find('Notas Fiscais')
                hit=screen.find('Incluir',(head.x,head.cy-18,screen.width,head.cy+18))
                result={'x':round(hit.cx),'y':round(hit.cy),'origem':'OCR_INCLUIR'}
            else:raise RuntimeError('No hay respaldo OCR para localizar los campos técnicos; revisar captura y controles.')
        json_write(args.result,{'ok':True,'resultado':result})
    except Exception as exc:
        json_write(args.result,{'ok':False,'error':f'{type(exc).__name__}: {exc}',
                               'semantico':isinstance(exc,ControlError) and not isinstance(exc,ControlUnavailable)})


class FormProbe(Probe):
    def __init__(self,args):
        super().__init__()
        self.args=args
        if args.action!='preparar':
            self.state=json.loads(Path(args.estado).read_text(encoding='utf-8'))
            # Todas las fases comparten el mismo registro y capturas.
            self.folder=Path(self.state['diag'])
        else:self.state={}

    def query_form(self,target,image,operation,method='native'):
        output=self.folder/f'{time.time_ns()}_{operation}_{method}.json'
        self.log('INICIO',paso=operation,metodo=method)
        start=time.monotonic()
        cmd=[sys.executable,str(Path(__file__).resolve()),'--worker','--operation',operation,
             '--method',method,'--estado',self.args.estado,'--result',str(output),
             '--hwnd',str(target['hwnd']),'--pid',str(target['pid']),'--image',str(image)]
        run=bounded(cmd,120 if operation=='pdf' else 15 if method=='native' else 45)
        try:r=json.loads(output.read_text(encoding='utf-8'))
        except (OSError,ValueError):r={'ok':False,'error':run.get('error',run.get('stderr','Sin resultado'))}
        self.log('FIN',paso=operation,metodo=method,segundos=round(time.monotonic()-start,2),**r)
        return r

    def required(self,target,image,operation,fallback=True):
        r=self.query_form(target,image,operation)
        if r.get('ok'):return r['resultado']
        if r.get('semantico'):
            raise RuntimeError(r.get('error','Los controles contienen información incompatible.'))
        if fallback:
            r=self.query_form(target,image,operation,'ocr')
            if r.get('ok'):return r['resultado']
        raise RuntimeError(r.get('error','No se pudo confirmar '+operation))

    def active(self):
        target=self.win.info(self.win.u.GetForegroundWindow())
        if target['pid']!=int(self.state['pid']):
            raise RuntimeError('Otra aplicación está activa. No se enviarán campos.')
        return target

    def preparar(self):
        # Integración: el coordinador ya abrió la OS exacta.
        target=self.win.info(self.win.u.GetForegroundWindow())
        target,image=self.capture(target,'05_contexto')
        # Guardar identidad antes de consultar los procesos aislados.
        self.state=dict(pasta=str(Path(self.args.pasta).resolve()),tipo=self.args.tipo,
                        pid=target['pid'],diag=str(self.folder))
        json_write(self.args.estado,self.state)
        context=self.required(target,image,'contexto')
        key='pecas' if self.args.tipo=='PECAS' else 'servicos'
        if not int(context.get(key,0)):
            raise RuntimeError('La OS no tiene valor positivo para '+self.args.tipo+'. Elija el otro tipo.')
        if int(context['os'])!=int(self.args.os):raise RuntimeError('La OS activa no coincide con la solicitada.')
        self.state.update(os=int(context['os']),contexto=context)
        json_write(self.args.estado,self.state)
        result=self.query_form(target,image,'pdf')
        if not result.get('ok'):raise RuntimeError(result.get('error','No se pudo leer el PDF.'))
        self.state['pdf']=result['resultado']
        json_write(self.args.estado,self.state)
        self.log('PDF_LEIDO',**self.state['pdf'])
        # No hacer clic con coordenadas capturadas antes de una lectura larga.
        target,image=self.capture(target,'06_antes_incluir')
        titulo=self.query(target,image,'titulo','native')
        if not titulo.get('ok'):titulo=self.query(target,image,'titulo','ocr')
        if not titulo.get('ok') or int(titulo['resultado']['os'])!=self.state['os']:
            raise RuntimeError('La OS activa cambió durante la lectura del PDF.')
        hit=self.required(target,image,'incluir')
        self.state['ventana_os']=target
        json_write(self.args.estado,self.state)
        l,t,_,_=target['rect']
        pdf=self.state['pdf']
        return dict(os=self.state['os'],numero=pdf['numero'],serie=pdf['serie'],data=pdf['emissao'],
                    tipo=self.state['tipo'],archivo=pdf['arquivo'],metodo_pdf=pdf['metodo'],
                    hwnd=target['hwnd'],pid=target['pid'],x=l+int(hit['x']),y=t+int(hit['y']))

    def campos(self):
        target=self.active()
        target,image=self.capture(target,'07_formulario_vacio')
        values=self.required(target,image,'campos',fallback=False)
        previous=target
        owner=values['ventana_real']
        target=self.win.info(owner['hwnd'])
        if target['pid']!=self.state['pid'] or target['rect']!=owner['rect']:
            raise RuntimeError('La ventana fiscal cambió mientras se resolvían sus controles.')
        self.state['ventana_formulario']=target
        self.state['campos_hwnd']={name:point['handle'] for name,point in values['campos'].items()}
        json_write(self.args.estado,self.state)
        self.log('FORMULARIO_RESUELTO_POR_CONTROLES',ventana_anterior=previous,ventana_real=target,campos=self.state['campos_hwnd'])
        l,t,_,_=target['rect']
        output={'hwnd':target['hwnd'],'pid':target['pid']}
        for name,point in values['campos'].items():
            output[name+'_x']=l+int(point['x']);output[name+'_y']=t+int(point['y'])
            output[name+'_hwnd']=point['handle']
        return output

    def verificar(self):
        target=self.active()
        if target['hwnd']!=self.state['ventana_formulario']['hwnd']:
            raise RuntimeError('El formulario original ya no está activo. No continuar.')
        target,image=self.capture(target,'08_formulario_completo')
        result=self.required(target,image,'verificar',fallback=False)
        json_write(self.folder/'comparacion_formulario.json',dict(esperado=self.state['pdf'],leido=result))
        if not result.get('conferido'):
            raise RuntimeError('Los campos no coinciden con el PDF: '+str(result.get('motivo','Revise comparación')))
        self.log('FORMULARIO_CONFERIDO_SIN_GUARDAR',os=self.state['os'],tipo=self.state['tipo'],**result)
        return {'conferido':1,'os':self.state['os'],'tipo':self.state['tipo']}


def main():
    p=argparse.ArgumentParser()
    p.add_argument('action',nargs='?',choices=['preparar','campos','verificar'])
    p.add_argument('--pasta');p.add_argument('--tipo',choices=['PECAS','SERVICOS'])
    p.add_argument('--estado',required=True);p.add_argument('--saida')
    p.add_argument('--worker',action='store_true');p.add_argument('--operation');p.add_argument('--method')
    p.add_argument('--hwnd',type=int);p.add_argument('--pid',type=int);p.add_argument('--image');p.add_argument('--result')
    args=p.parse_args()
    if args.worker:worker(args);return
    if sys.platform!='win32':raise SystemExit('Ejecute esta prueba en Windows.')
    prepare_dpi()
    probe=None
    try:
        probe=FormProbe(args)
        result=getattr(probe,args.action)()
        write_ini(args.saida,dict(status='OK',diag=probe.folder,**result))
    except Exception as exc:
        if probe:probe.log('DETENIDO',error=f'{type(exc).__name__}: {exc}')
        write_ini(args.saida,dict(status='ERRO',mensagem=str(exc),diag=str(probe.folder) if probe else ''))


if __name__=='__main__':main()
