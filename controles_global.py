"""Lecturas de UI Automation. No hace clic ni modifica datos."""
import re
import unicodedata
from decimal import Decimal

class ControlError(RuntimeError): pass
class ControlUnavailable(ControlError): pass

def prepare_dpi():
    import sys
    if sys.platform!='win32':return
    import ctypes
    user32=ctypes.WinDLL('user32',use_last_error=True)
    context=ctypes.c_void_p(-4)
    try:
        user32.SetProcessDpiAwarenessContext.argtypes=[ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext(context)
    except AttributeError:pass
    try:
        user32.SetThreadDpiAwarenessContext.argtypes=[ctypes.c_void_p]
        user32.SetThreadDpiAwarenessContext.restype=ctypes.c_void_p
        user32.SetThreadDpiAwarenessContext(context)
    except AttributeError:pass

def norm(s):
    return ' '.join(re.sub(r'[^A-Z0-9 ]',' ',unicodedata.normalize('NFKD',str(s)).encode('ascii','ignore').decode().upper()).split())

def amount(s):
    if not re.fullmatch(r'\d[\d.]*,\d{2}',s.strip()):
        raise ControlError('Valor nativo inválido: '+repr(s))
    return Decimal(s.replace('.','').replace(',','.'))

def invoice_number(value):
    text=str(value).strip()
    if not re.fullmatch(r'(?:[0-9]+|[0-9]{1,3}(?:\.[0-9]{3})+)',text):
        raise ControlError('Número da nota com formato inválido: '+repr(text))
    number=int(text.replace('.',''))
    if number<=0:raise ControlError('Número da nota deve ser positivo.')
    return number

def window_text(hwnd):
    """WM_GETTEXT: UIA Name puede heredar el rótulo vecino si Text está vacío."""
    import ctypes
    from ctypes import wintypes
    send=ctypes.WinDLL('user32',use_last_error=True).SendMessageTimeoutW
    send.argtypes=[wintypes.HWND,wintypes.UINT,ctypes.c_size_t,ctypes.c_void_p,
                   wintypes.UINT,wintypes.UINT,ctypes.POINTER(ctypes.c_size_t)]
    send.restype=ctypes.c_size_t
    buf=ctypes.create_unicode_buffer(4096)
    result=ctypes.c_size_t()
    if not send(hwnd,0x000D,len(buf),ctypes.cast(buf,ctypes.c_void_p),
                0x0002,1500,ctypes.byref(result)):
        raise ControlError('Não foi possível ler o texto real do controle Windows.')
    return buf.value

class Controls:
    def __init__(self, nodes, origin):
        self.nodes=nodes
        self.origin=origin

    @classmethod
    def connect(cls, hwnd, pid):
        prepare_dpi()
        from pywinauto import Desktop
        root=Desktop(backend='uia').window(handle=hwnd).wrapper_object()
        if root.process_id()!=pid: raise ControlError('A janela ativa mudou de processo.')
        rect=root.rectangle()
        nodes=[]
        for c in [root]+root.descendants():
            info=c.element_info
            r=c.rectangle()
            value=None
            if info.control_type in ('Edit','ComboBox'):
                try: value=c.iface_value.CurrentValue
                except Exception:
                    try: value=c.selected_text() if info.control_type=='ComboBox' else c.window_text()
                    except Exception: pass
            if info.control_type=='Text' and info.handle and info.automation_id.startswith('tbValorBrutoOS'):
                value=window_text(info.handle)
            table=''
            ancestors=[]
            if info.control_type=='Edit':
                parent=c.parent()
                for _ in range(4):
                    if parent is None:break
                    ancestors.append(parent.element_info.automation_id)
                    if parent.element_info.control_type=='Table':
                        table=parent.element_info.automation_id;break
                    parent=parent.parent()
            nodes.append(dict(ancestors=ancestors,table=table,automation_id=info.automation_id,name=info.name,
                              control_type=info.control_type,value=value,handle=info.handle,
                              rect=[r.left,r.top,r.right,r.bottom],visible=c.is_visible(),
                              enabled=c.is_enabled()))
        if not nodes: raise ControlError('Windows não retornou controles.')
        return cls(nodes,(rect.left,rect.top))

    def one(self, aid):
        hits=[n for n in self.nodes if n.get('automation_id')==aid and n.get('visible',True)]
        if len(hits)!=1: raise ControlUnavailable(f'Controle {aid}: {len(hits)} correspondências nativas.')
        return hits[0]

    def value(self, aid):
        n=self.one(aid)
        return str(n['value'] if n.get('value') is not None else n.get('name','')).strip()

    def gross(self,aid,allow_empty=False):
        node=self.one(aid)
        # Somente texto real lido com sucesso pode representar zero vazio.
        if allow_empty and node.get('value') is not None and not str(node['value']).strip():
            return Decimal('0.00')
        return amount(self.value(aid))

    def xy(self,n):
        l,t,r,b=n['rect'];x,y=self.origin
        if r<=l or b<=t or not n.get('enabled',True):raise ControlError('Controle invisível ou desabilitado.')
        result={'x':round((l+r)/2-x),'y':round((t+b)/2-y),'origem':'CONTROLE_WINDOWS'}
        if n.get('handle'):result['handle']=int(n['handle'])
        return result

    def cells(self,pattern):
        return [n for n in self.nodes if re.fullmatch(pattern,n.get('name','')) and n.get('control_type')=='Edit']

    def read(self,args):
        cmd=args.comando
        if cmd=='achar':
            if norm(args.texto)=='CAMPO NOME ARQUIVO':
                hits=[n for n in self.nodes if n.get('automation_id')=='1148' and n.get('control_type')=='Edit' and n.get('visible',True)]
                if len(hits)!=1 or not hits[0].get('handle'):
                    raise ControlError('Campo inferior Nome do arquivo (1148/Edit) não identificado. Não confundir com endereço.')
                return self.xy(hits[0])
            if norm(args.texto)=='CAMPO SERIE':
                self.one('NotaFiscalDeCompraView')
                return self.xy(self.one('tbSerieDaNota'))
            date_id={'CAMPO EMISSAO':'tbDataDeEmissao','CAMPO ENTRADA':'tbDataDeEntrada'}.get(norm(args.texto))
            if date_id:
                self.one('NotaFiscalDeCompraView')
                hits=[n for n in self.nodes if date_id in n.get('ancestors',[]) and n.get('control_type')=='Edit' and n.get('visible',True)]
                if len(hits)!=1:raise ControlError('Campo de data não identificado de forma única: '+date_id)
                return self.xy(hits[0])
            if norm(args.texto)=='CAMPO TIPO DE ENTRADA':
                self.one('NotaFiscalDeCompraView')
                return self.xy(self.one('cbTipoDeEntrada'))
            aid={'INCLUIR':'lkIncluirNota','ANEXAR':'lkAnexarDocumento','SALVAR':'btSalvar','ANOTAR':'lkAnotar'}.get(norm(args.texto))
            if aid:
                target=self.one(aid)
                if norm(args.texto)=='ANEXAR' and norm(target.get('name',''))!='ANEXAR':
                    raise ControlError('O controle identificado não é o Anexar da nota. Não clicar.')
                return self.xy(target)
            expected={'COMPRAS':'COMPRAS','ATRIBUIR FATURADA':'ATRIBUIR FATURADA'}.get(norm(args.texto))
            if expected:
                hits=[n for n in self.nodes if norm(n.get('name',''))==expected and n.get('control_type') in ('Button','MenuItem') and n['rect'][2]>n['rect'][0]]
                if len(hits)!=1:raise ControlUnavailable('Botão nativo não identificado de forma única: '+args.texto)
                return self.xy(hits[0])
        if cmd=='busca':return self.xy(self.one('tbLocalizar'))
        if cmd in ('primeira_os','os_exata'):
            self.one('OrdensDeServicosFrotasView')
            grid=self.one('grid')
            cells=self.cells(r'OS Linha \d+')
            if cmd=='os_exata':cells=[n for n in cells if str(n.get('value','')).strip()==str(args.os)]
            else:cells.sort(key=lambda n:int(n['name'].rsplit(' ',1)[1]))
            if not cells:
                # Não confundir UIA incompleto com lista vazia. OCR confirma o fim.
                if cmd=='primeira_os':return None
                raise ControlUnavailable('A leitura nativa não localizou a OS solicitada; conferir a lista por OCR antes de concluir ausência.')
            if cmd=='os_exata' and len(cells)!=1:raise ControlError('OS duplicada na lista.')
            n=cells[0];v=str(n.get('value','')).strip()
            if not v.isdigit():raise ControlError('Número da OS nativo inválido.')
            l,t,r,b=grid['rect'];a,c,d,e=n['rect']
            if not (l<=a<d<=r and t<=c<e<=b):raise ControlError('Linha da OS fora da área visível. Ajuste a lista.')
            return dict(self.xy(n),os=int(v))
        if cmd in ('titulo','contexto'):
            text=self.value('tbNumeroDaOS');m=re.search(r'\bOS\s+(\d+)\b',text)
            if not m:raise ControlError('Número da OS não confirmado pelo controle.')
            result={'os':int(m[1])}
            if cmd=='titulo':return result
            self.one('gridNotas')
            # Células de notas e pendências usam nomes diferentes; detectar somente a grade de notas pelo nome da coluna.
            existing=[n for n in self.nodes if n.get('table')=='gridNotas' and str(n.get('value') or '').strip()]
            if existing and not args.permitir_notas:raise ControlError('Esta OS já possui notas. Conferir antes de repetir.')
            p=self.gross('tbValorBrutoOSPecas',True);s=self.gross('tbValorBrutoOSServicos',True);total=self.gross('tbValorBrutoOS')
            if p+s!=total or total<=0:raise ControlError('Valores brutos da OS não conferem.')
            return dict(result,pecas=int(p>0),servicos=int(s>0),valor_pecas=str(p),valor_servicos=str(s))
        if cmd=='linha_nota':
            self.one('gridNotas')
            rows={}
            for n in self.nodes:
                if n.get('table')!='gridNotas' or n.get('control_type')!='Edit':continue
                match=re.fullmatch(r'(.*?)\s+Linha (\d+)',n.get('name',''),re.S)
                if match:rows.setdefault(match[2],{}).setdefault(norm(match[1]),[]).append(n)
            matches=[]
            def cell(row,label):
                found=row.get(label,[])
                if len(found)!=1:raise ControlUnavailable('Coluna nativa de notas ausente/ambígua: '+label)
                return found[0]
            def text(node):return str(node.get('value') or '').strip()
            for row in rows.values():
                nf=cell(row,'NUMERO')
                raw=text(nf)
                if not raw:continue
                if invoice_number(raw)!=invoice_number(args.numero):continue
                date=text(cell(row,'DATA ENTRADA'))
                if not re.fullmatch(r'\d{2}/\d{2}/\d{4}',date) or re.sub(r'\D','',date)!=args.data:continue
                pv=amount(text(cell(row,'VALOR PECAS')))
                sv=amount(text(cell(row,'VALOR SERVICOS')))
                if (args.tipo=='PECAS' and pv>0 and sv==0) or (args.tipo=='SERVICOS' and sv>0 and pv==0):matches.append(nf)
            if len(matches)!=1:raise ControlUnavailable(f'Nota {args.numero} de {args.tipo}: {len(matches)} linhas nativas conferidas.')
            return self.xy(matches[0])
        if cmd=='pix':
            n=self.one('cbFormaDeCobranca');v=self.value('cbFormaDeCobranca')
            if not v:raise ControlUnavailable('Forma de cobrança sem valor nativo legível.')
            return dict(self.xy(n),selecionado=int(norm(v)=='PIX'),valor=v)
        if cmd=='formulario':
            self.one('NotaFiscalDeCompraView')
            actual_number=self.value('tbNumeroDaNota')
            actual_series=self.value('tbSerieDaNota')
            if invoice_number(actual_number)!=invoice_number(args.numero) or norm(actual_series)!=norm(args.serie):
                raise ControlError(f'Número/série não conferem: formulário={actual_number!r}/{actual_series!r}; esperado={args.numero!r}/{args.serie!r}. Não salvar.')
            tipo=norm(self.value('cbTipoDeEntrada'))
            if 'FROTAS' not in tipo or 'DESPESAS REEMBOLSAVEIS' not in tipo:
                raise ControlError('Tipo de entrada não confirmado. Não salvar.')
            for aid in ('tbDataDeEmissao','tbDataDeEntrada'):
                values=[str(n.get('value') or '').strip() for n in self.nodes if aid in n.get('ancestors',[]) and n.get('control_type')=='Edit']
                if len(values)!=1 or re.sub(r'\D','',values[0])!=args.data:
                    raise ControlError('Data nativa não confere: '+aid+'. Não salvar.')
            return {'conferido':1,'origem':'CONTROLE_WINDOWS'}
        if cmd=='form_aberto':
            self.one('NotaFiscalDeCompraView');self.one('tbNumeroDaNota');self.one('tbSerieDaNota');self.one('cbTipoDeEntrada')
            return {'aberto':1,'origem':'CONTROLE_WINDOWS'}
        return None

    @staticmethod
    def fail(message):raise ControlError(message)

SUPPORTED={'achar','busca','primeira_os','os_exata','titulo','contexto','pix','form_aberto','formulario','linha_nota'}

def read_native(args):
    if not args.hwnd or args.comando not in SUPPORTED:return None
    try:return Controls.connect(args.hwnd,args.pid).read(args)
    except ControlError:raise
    except Exception as e:raise ControlUnavailable('Leitura de controles Windows falhou: '+str(e)) from e


def try_native(args):
    """None solicita OCR; divergências reais continuam sendo erros."""
    try:return read_native(args)
    except ControlUnavailable as e:
        # Estes alvos são nomes técnicos, não texto visível para OCR.
        if args.comando=='achar' and norm(args.texto).startswith('CAMPO '):raise
        if args.imagem:
            args.imagem.with_suffix('.controles.txt').write_text(str(e)+'\nTentando OCR local.\n',encoding='utf-8')
        return None
