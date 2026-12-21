"""Leituras do passo 3. Não envia teclas nem movimenta o mouse."""
from __future__ import annotations
import argparse
import configparser
import csv
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent

class LeituraError(Exception):
    pass

def norm(s):
    s = unicodedata.normalize('NFKD', str(s).replace('¥','V'))
    s = re.sub(r'[^A-Z0-9]+', ' ', ''.join(c for c in s if not unicodedata.combining(c)).upper()).strip()
    aliases = {'SERVIGOS':'SERVICOS','SERVICAS':'SERVICOS','SERVIGAS':'SERVICOS',
               'LANGAMENTO':'LANCAMENTO','PEGAS':'PECAS','ORGAMENTO':'ORCAMENTO','ORCGAMENTO':'ORCAMENTO','YALORES':'VALORES','0S':'OS'}
    return ' '.join(aliases.get(w,w) for w in s.split())

def number(s):
    s = str(s).strip().replace('R$', '').replace(' ', '')
    if not re.fullmatch(r'\d[\d.,]*,\d{2}', s):
        raise LeituraError(f'Valor monetário ilegível: {s!r}')
    return Decimal(re.sub(r'[.,]', '', s[:-3]) + '.' + s[-2:])

def tesseract_path():
    configured = os.environ.get('TESSERACT_CMD', '')
    cfg = configparser.ConfigParser()
    cfg.read(ROOT / 'config.ini', encoding='utf-8-sig')
    configured = configured or cfg.get('Python', 'tesseract', fallback='').strip()
    choices = [configured, shutil.which('tesseract'),
               r'C:\Program Files\Tesseract-OCR\tesseract.exe',
               r'C:\Program Files (x86)\Tesseract-OCR\tesseract.exe']
    for p in choices:
        if p and Path(p).is_file():
            return str(p)
    raise LeituraError('Tesseract não encontrado. Instale e configure tesseract em config.ini.')

def run_tesseract(image, psm=11, tsv=False, preserve_spaces=False, digits_only=False):
    exe = tesseract_path()
    flags = {'creationflags': 0x08000000} if sys.platform == 'win32' else {}
    langs = subprocess.run([exe, '--list-langs'], capture_output=True, text=True, **flags)
    language = 'por+eng' if re.search(r'^por$', langs.stdout, re.M) else 'eng'
    from PIL import Image
    with tempfile.TemporaryDirectory(prefix='gg_ocr_') as d:
        p = Path(d) / 'ocr.png'
        image.save(p)
        cmd = [exe, str(p), 'stdout', '-l', language, '--psm', str(psm)]
        if preserve_spaces:cmd.extend(['-c','preserve_interword_spaces=1'])
        if digits_only:cmd.extend(['-c','tessedit_char_whitelist=0123456789'])
        if tsv: cmd.append('tsv')
        r = subprocess.run(cmd, capture_output=True, encoding='utf-8', errors='replace', timeout=80, **flags)
        if r.returncode: raise LeituraError(r.stderr.strip())
        return r.stdout

@dataclass
class Word:
    text: str
    x: float
    y: float
    w: float
    h: float
    conf: float = 100
    @property
    def cx(self): return self.x + self.w / 2
    @property
    def cy(self): return self.y + self.h / 2

class Screen:
    def __init__(self, path):
        from PIL import Image, ImageOps
        self.path = Path(path)
        self.image = Image.open(path).convert('RGB')
        self.width, self.height = self.image.size
        # OCR em resolução duplicada; devolver sempre coordenadas da captura original.
        # Reconstruir texto branco das linhas selecionadas como preto sobre branco.
        processed=self.image.copy()
        blue=[]
        for y in range(self.height):
            xs=[x for x in range(0,self.width,4) if (lambda c:c[2]>150 and c[0]<80 and c[1]<185)(self.image.getpixel((x,y)))]
            if len(xs)>self.width*.05:blue.append((y,min(xs),max(xs)))
        ranges=[]
        for y,a,b in blue:
            if not ranges or y>ranges[-1][-1][0]+1:ranges.append([(y,a,b)])
            else:ranges[-1].append((y,a,b))
        for group in ranges:
            if len(group)<8:continue
            x1=min(a for _,a,_ in group);x2=max(b for _,_,b in group)+4
            y1=group[0][0];y2=group[-1][0]+1
            crop=self.image.crop((x1,y1,x2,y2)).convert('L')
            crop=crop.point(lambda v:0 if v>165 else 255).convert('RGB')
            processed.paste(crop,(x1,y1))
        enlarged = ImageOps.autocontrast(processed.resize((self.width*2, self.height*2)))
        result = run_tesseract(enlarged, tsv=True)
        self.words = []
        for r in csv.DictReader(io.StringIO(result), delimiter='\t', quoting=csv.QUOTE_NONE):
            if r.get('text', '').strip() and float(r['conf']) >= 25:
                self.words.append(Word(r['text'], int(r['left'])/2, int(r['top'])/2,
                                       int(r['width'])/2, int(r['height'])/2, float(r['conf'])))

    def add_crop(self, rect, psm=6, invert=False, scale=3):
        from PIL import ImageOps
        x1,y1,x2,y2 = map(int,rect)
        crop=self.image.crop((x1,y1,x2,y2)).resize(((x2-x1)*scale,(y2-y1)*scale))
        if invert:crop=ImageOps.invert(crop.convert('L')).point(lambda v: 255 if v>90 else 0)
        result=run_tesseract(crop,psm=psm,tsv=True)
        extra=[]
        for r in csv.DictReader(io.StringIO(result),delimiter='\t',quoting=csv.QUOTE_NONE):
            if r.get('text','').strip() and float(r['conf'])>=20:
                extra.append(Word(r['text'],x1+int(r['left'])/scale,y1+int(r['top'])/scale,
                                  int(r['width'])/scale,int(r['height'])/scale,float(r['conf'])))
        self.words=[w for w in self.words if not(x1<=w.cx<=x2 and y1<=w.cy<=y2)]+extra

    def find_alias(self, phrases, region=None):
        for phrase in phrases:
            found=self.find_all(phrase,region)
            if len(found)==1:return found[0]
        raise LeituraError(f'Rótulo não identificado: {phrases}')

    def toolbar(self):
        menu=self.find('Compras',(0,0,self.width,self.height*.18))
        self.add_crop((0,menu.cy+14,self.width,min(self.height,menu.cy+70)))

    def rows(self, words=None):
        groups = []
        for w in sorted(self.words if words is None else words, key=lambda a: (a.cy, a.x)):
            row = next((r for r in reversed(groups) if abs(sum(z.cy for z in r)/len(r)-w.cy) <= max(4, w.h*.45)), None)
            if row is None: groups.append([w])
            else: row.append(w)
        return [sorted(r, key=lambda w: w.x) for r in groups]

    def find_all(self, phrase, region=None):
        target = norm(phrase).split()
        words = self.words
        if region:
            x1,y1,x2,y2 = region
            words = [w for w in words if x1 <= w.cx <= x2 and y1 <= w.cy <= y2]
        found = []
        for row in self.rows(words):
            tokens = []
            for w in row:
                tokens.extend((n,w) for n in norm(w.text).split())
            for i in range(len(tokens)-len(target)+1):
                if [n for n,_ in tokens[i:i+len(target)]] == target:
                    match = [w for _,w in tokens[i:i+len(target)]]
                    left, top = min(w.x for w in match), min(w.y for w in match)
                    right, bottom = max(w.x+w.w for w in match), max(w.y+w.h for w in match)
                    found.append(Word(phrase,left,top,right-left,bottom-top,min(w.conf for w in match)))
        return found

    def find(self, phrase, region=None):
        found = self.find_all(phrase, region)
        if len(found) != 1:
            raise LeituraError(f'OCR {phrase!r}: {len(found)} correspondências. Confira a captura.')
        return found[0]

    def text(self):
        return '\n'.join(' '.join(w.text for w in r) for r in self.rows())

    def form_open(self):
        # Confirmar o formulário fiscal real sem exigir um cabeçalho decorativo
        # da grade que o OCR pode omitir. Restringir as âncoras à parte superior.
        titles=['041 Lançamento de nota fiscal de entrada','Lançamento de nota fiscal de entrada']
        region=(0,0,self.width,self.height*.15)
        try:self.find_alias(titles,region)
        except LeituraError:
            # Letras pequeñas de la barra de título: repetir sólo esa franja.
            if not hasattr(self,'image'):raise
            self.add_crop((0,0,self.width,min(30,self.height)),psm=7,scale=4)
            self.find_alias(titles,region)
        self.find('Série',(0,0,self.width*.6,self.height*.3))
        self.find('Datas',(0,0,self.width*.6,self.height*.35))
        self.find('Tipo de entrada',(0,0,self.width*.8,self.height*.4))
        return {'aberto':1}

    def verify_expense_type(self):
        label=self.find('Tipo de entrada',(0,0,self.width,self.height*.4))
        # O retângulo pontilhado de foco faz o OCR da janela inteira omitir
        # o valor selecionado. Ler só o miolo do campo, sem suas bordas.
        x1=int(label.x+label.w+10)
        x2=min(self.width,int(x1+max(360,label.w*5.5)))
        for half in [max(5,int(label.h*.5)),max(6,int(label.h*.6)),max(8,int(label.h*.75))]:
            crop=self.image.crop((x1,max(0,int(label.cy-half)),x2,min(self.height,int(label.cy+half))))
            text=run_tesseract(crop.resize((crop.width*4,crop.height*4)),psm=7)
            compact=norm(text).replace(' ','')
            if 'FROTAS' in compact and 'DESPESASREEMBOLSAVEIS' in compact:return
        raise LeituraError('Tipo de entrada não confirmado como Gestão de frotas - Despesas reembolsáveis. Não salvar.')

    def first_os(self):
        # Coluna estreita melhora cabeçalho e valores em grades.
        menu=self.find('Compras',(0,0,self.width,self.height*.18))
        floor=menu.cy+70
        saved=self.words[:]
        self.add_crop((0,floor,self.width*.055,self.height*.84))
        headers=[w for w in self.words if norm(w.text)=='OS' and w.x<self.width*.055 and w.cy>floor]
        self.words=saved
        if not self.find_all('OS',(0,floor,self.width*.15,self.height*.6)):
            self.words.extend(headers[:1])
        candidates = self.find_all('OS', (0, floor, self.width*.15, self.height*.6))
        if len(candidates) != 1: raise LeituraError('Cabeçalho OS da lista não identificado de forma única.')
        col = candidates[0]
        numbers = [w for w in self.words if re.fullmatch(r'\d+',w.text)
                   and abs(w.cx-col.cx) < max(20,self.width*.014)
                   and col.cy+18 < w.cy < self.height*.84]
        if not numbers:
            # Zero números no OCR só encerra se o corpo da coluna está vazio.
            x1=max(0,int(col.cx-7));x2=min(self.width,int(col.cx+7))
            y1=int(col.cy+24);y2=int(self.height*.84)
            ink=sum(1 for y in range(y1,y2) for x in range(x1,x2)
                    if max(self.image.getpixel((x,y)))<160)
            blue=sum(1 for y in range(y1,y2) for x in range(x1,x2)
                     if (lambda c:c[2]>150 and c[0]<80 and c[1]<185)(self.image.getpixel((x,y))))
            if ink>3 or blue>3:
                raise LeituraError('Coluna OS contém conteúdo, mas nenhum número foi lido. Não tratar como lista vazia.')
            return {'vazia':1}

        first = min(numbers,key=lambda w:w.cy)
        # A seleção azul precisa conservar o antialias das letras. O limiar
        # binário usado no OCR geral pode transformar 84 em 34.
        from PIL import ImageOps
        half=max(11,int(first.h*.9))
        radius=max(24,int(self.width*.014))
        rect=(max(0,int(col.cx-radius)),max(0,int(first.cy-half)),
              min(self.width,int(col.cx+radius)),min(self.height,int(first.cy+half)))
        cell=self.image.crop(rect)
        r,g,b=cell.getpixel((2,cell.height//2))
        if b>150 and r<80 and g<185:
            readings=[]
            for channel in (0,1):
                prepared=ImageOps.invert(ImageOps.autocontrast(cell.getchannel(channel)))
                text=run_tesseract(prepared.resize((cell.width*4,cell.height*4)),psm=7).strip()
                if not re.fullmatch(r'[0-9]+',text):
                    raise LeituraError('Número da OS selecionada não confirmado na leitura isolada.')
                readings.append(int(text))
            if len(set(readings))!=1:
                raise LeituraError('Leituras da OS selecionada divergentes. Não abrir a linha.')
            replacement=Word(str(readings[0]),first.x,first.y,first.w,first.h,first.conf)
            self.words=[replacement if w is first else w for w in self.words]
            first=replacement
        return {'x':round(first.cx),'y':round(first.cy),'os':int(first.text),'vazia':0}

    def os_title(self):
        matches = []
        for row in self.rows():
            t = ' '.join(w.text for w in row)
            m = re.search(r'\bOS\s+(\d+)\s+ORCAMENTO\b', norm(t))
            if m: matches.append(int(m.group(1)))
        if len(matches) != 1: raise LeituraError('Título OS ... Orçamento não identificado de forma única.')
        return matches[0]

    def os_context(self, allow_existing=False):
        os_num = self.os_title()
        left = self.find_alias(['Valores das OS', 'Valores da OS'])
        # Ler somente a tabela esquerda. O título "Valores das Notas" não é
        # necessário para reconhecer os tipos e pode perder palavras no OCR.
        pecas = self.find('Peças',(0,left.cy+15,left.cx,left.cy+120))
        serv = self.find('Serviços',(0,left.cy+15,left.cx,left.cy+120))
        total = self.find('Total',(0,left.cy+15,left.cx,left.cy+120))
        gross = self.find_alias(['Valor Bruto','Bruto'],(pecas.x,left.cy+10,left.cx+20,pecas.cy))
        x1=max(0,gross.x-8)
        x2=min(self.width,gross.x+gross.w+12)
        values = {}
        for kind, label in [('PECAS',pecas),('SERVICOS',serv),('TOTAL',total)]:
            row = [w for w in self.words if abs(w.cy-label.cy)<max(4,label.h*.6) and x1<w.cx<x2]
            amounts = [w for w in row if re.fullmatch(r'\d[\d.,]*,\d{2}',w.text)]
            if len(amounts)==1:
                values[kind]=number(amounts[0].text)
            elif not amounts:
                # Vazio só significa zero quando NÃO há texto escuro no corpo
                # da célula. Uma leitura perdida sobre dígitos causa parada.
                cy1=max(0,int(label.cy-max(4,label.h*.7)))
                cy2=min(self.height,int(label.cy+max(4,label.h*.7))+1)
                ink=sum(1 for y in range(cy1,cy2) for x in range(int(x1)+3,int(x2)-3)
                        if max(self.image.getpixel((x,y)))<150)
                if kind=='TOTAL' or ink>2:
                    raise LeituraError(f'Valor bruto de {kind} ilegível na tabela Valores das OS. A célula contém texto, não é um zero vazio.')
                values[kind]=Decimal('0.00')
            else:
                raise LeituraError(f'Mais de um valor bruto de {kind} na mesma célula.')
        if values['PECAS']+values['SERVICOS']!=values['TOTAL']:
            raise LeituraError('Soma de peças e serviços não confere com o total bruto da OS.')
        if not any(values[k]>0 for k in ['PECAS','SERVICOS']):
            raise LeituraError('OS sem valor positivo em peças ou serviços.')
        notes = self.find('Notas Fiscais')
        pend = self.pendencies_anchor(notes)
        dates = [w for w in self.words if notes.cy+25<w.cy<pend.cy-10 and re.fullmatch(r'\d{2}/\d{2}/\d{4}',w.text)]
        if dates and not allow_existing: raise LeituraError('Esta OS já possui nota(s) na lista. Use --retomar-anexo somente para anexar notas existentes, sem novo lançamento.')
        return {'os':os_num,'pecas':int(values['PECAS']>0),'servicos':int(values['SERVICOS']>0),
                'valor_pecas':str(values['PECAS']),'valor_servicos':str(values['SERVICOS'])}

    def pendencies_anchor(self, head):
        region=(0,head.cy+40,self.width,self.height)
        aliases=['Pendências','Pendência','Pendenci']
        hits=[h for phrase in aliases for h in self.find_all(phrase,region)]
        if not hits:
            self.add_crop((0,head.cy+70,self.width,self.height),psm=6,scale=3)
            hits=[h for phrase in aliases for h in self.find_all(phrase,region)]
        unique=[]
        for hit in hits:
            if not any(abs(hit.cy-other.cy)<8 and abs(hit.cx-other.cx)<30 for other in unique):unique.append(hit)
        if len(unique)!=1:raise LeituraError('Título da área Pendências não identificado de forma única.')
        return unique[0]

    def note_row(self, nf, kind, date=None, expected_amount=None):
        head = self.find('Notas Fiscais')
        pend = self.pendencies_anchor(head)
        p = self.find_alias(['Valor Peças','Peças'],(head.x,head.cy,self.width,pend.cy))
        sv = self.find_alias(['Valor Serviços','Serviços'],(head.x,head.cy,self.width,pend.cy))
        if not self.find_all('Número',(head.x,head.cy,self.width,pend.cy)):
            date_head=self.find('Data Entrada',(head.x,head.cy,self.width,pend.cy))
            self.add_crop((date_head.x+date_head.w+35,p.cy-6,p.x-35,p.cy+7),psm=7,scale=4)
        if hasattr(self,'image'):
            blue_rows=[]
            for y in range(int(p.cy+10),int(pend.cy-10)):
                c=self.image.getpixel((int(head.x+10),y))
                if c[2]>150 and c[0]<80 and c[1]<185:blue_rows.append(y)
            bands=[]
            for y in blue_rows:
                if not bands or y>bands[-1][-1]+1:bands.append([y])
                else:bands[-1].append(y)
            for band in bands:
                if len(band)>=12:
                    self.add_crop((head.x+4,band[0]+3,self.width-25,band[-1]-1),psm=7,invert=True,scale=4)
        num = self.find('Número',(head.x,head.cy,self.width,pend.cy))
        # Valores numéricos ficam alinhados à direita, não ao centro do título.
        margin=max(12,p.h*1.4)
        p_left=p.x-margin
        s_left=sv.x-margin
        gross_headers=self.find_all('Valor Bruto',(head.x,head.cy,self.width,pend.cy))
        s_right=gross_headers[0].x-margin if len(gross_headers)==1 else sv.x+(sv.cx-p.cx)
        if not num.cx<p_left<s_left<s_right<=self.width:raise LeituraError('Limites das colunas de valores não conferem.')
        matches=[]
        for w in self.words:
            digits=re.sub(r'\D','',w.text)
            if digits and digits.lstrip('0') == str(int(nf)) and abs(w.cx-num.cx)<max(35,num.w) and p.cy+10 < w.cy < pend.cy-10:
                ps=[a for a in self.words if abs(a.cy-w.cy)<7 and p_left<a.cx<s_left and re.fullmatch(r'\d[\d.,]*,\d{2}',a.text)]
                ss=[a for a in self.words if abs(a.cy-w.cy)<7 and s_left<a.cx<s_right and re.fullmatch(r'\d[\d.,]*,\d{2}',a.text)]
                if (len(ps)!=1 or len(ss)!=1) and hasattr(self,'image'):
                    bruto=self.find('Valor Bruto',(head.x,head.cy,self.width,pend.cy))
                    margin=max(12,p.h*1.4)
                    for target,left,right,label in [(ps,p.x-margin,sv.x-margin,p),(ss,sv.x-margin,bruto.x-margin,sv)]:
                        if len(target)==1:continue
                        value=self.row_amount(left,right,w.cy,max(8,w.h*.65))
                        if value is not None:
                            target[:]=[Word(value,label.cx-1,w.cy-1,2,2)]
                if len(ps)!=1 or len(ss)!=1: continue
                if date:
                    same_row_dates=[a for a in self.words if abs(a.cy-w.cy)<7 and head.x<a.x<num.x
                                    and re.fullmatch(r'\d{2}/\d{2}/\d{4}',a.text)]
                    if len(same_row_dates)!=1 or valid_date(same_row_dates[0].text)!=date:continue
                pv,svv=number(ps[0].text),number(ss[0].text)
                if (kind=='PECAS' and pv>0 and svv==0) or (kind=='SERVICOS' and svv>0 and pv==0):
                    actual=pv if kind=='PECAS' else svv
                    if expected_amount is not None and actual!=Decimal(str(expected_amount)):continue
                    matches.append((w,actual))
        if len(matches)!=1:
            return self.note_row_cells(nf,kind,date,expected_amount)
        hit,actual=matches[0]
        return {'x':round(hit.cx),'y':round(hit.cy),'valor':str(actual),'tipo':kind,'data':date}

    def note_row_cells(self,nf,kind,date=None,expected_amount=None):
        # Respaldo por celdas: reconstruir solo la fila seleccionada.
        head=self.find('Notas Fiscais');pend=self.pendencies_anchor(head)
        area=(head.x,head.cy,self.width,pend.cy)
        num=self.find('Número',area)
        p=self.find_alias(['Valor Peças','Peças'],area)
        sv=self.find_alias(['Valor Serviços','Serviços'],area)
        gross=self.find('Valor Bruto',area)
        rows=[]
        for y in range(int(p.cy+10),int(pend.cy-10)):
            colors=[self.image.getpixel((x,y)) for x in range(int(head.x+10),self.width-30,12)]
            if colors and sum(b>150 and r<100 and g<190 for r,g,b in colors)>len(colors)*.4:
                rows.append(y)
        groups=[]
        for y in rows:
            if not groups or y>groups[-1][-1]+1:groups.append([y])
            else:groups[-1].append(y)
        matches=[]
        for group in groups:
            if len(group)<12:continue
            y1,y2=group[0]+2,group[-1]-1
            borders=[]
            for x in range(int(head.x),self.width-20):
                c=self.image.getpixel((x,y1))
                if min(c)>140 and max(c)-min(c)<60:borders.append(x)
            def cell(cx):
                left=max([x for x in borders if x<cx],default=int(head.x))
                right=min([x for x in borders if x>cx],default=self.width-25)
                return left+4,right-4
            def reads(left,right):
                crop=self.image.crop((int(max(0,left)),y1,int(min(self.width,right)),y2)).convert('L')
                crop=crop.point(lambda v:0 if v>165 else 255)
                for psm,scale in [(7,4),(6,5),(8,4)]:
                    yield run_tesseract(crop.resize((crop.width*scale,crop.height*scale)),psm=psm).strip()
            numbers=[re.sub(r'[^0-9]','',t) for t in reads(*cell(num.cx))]
            if str(int(nf)) not in [n.lstrip('0') for n in numbers if n]:continue
            if date:
                dates=[]
                for text in reads(*cell((head.x+num.x)/2)):
                    text=text.translate(str.maketrans({'O':'0','o':'0','I':'1','i':'1','l':'1'}))
                    for value in re.findall(r'\d{2}[/.-]\d{2}[/.-]\d{4}',text):
                        try:dates.append(valid_date(value.replace('.','/').replace('-','/')))
                        except Exception:pass
                if date not in dates:continue
            margin=max(12,p.h*1.4)
            def amounts(left,right):
                values=[]
                for text in reads(left,right):
                    for v in re.findall(r'(?<![0-9.,])\d[\d.]*,\d{2}(?![0-9.,])',text):
                        try:values.append(number(v))
                        except Exception:pass
                return set(values)
            ps=amounts(*cell(p.cx))
            ss=amounts(*cell(sv.cx))
            active=ps if kind=='PECAS' else ss;other=ss if kind=='PECAS' else ps
            if Decimal('0') not in other:continue
            eligible={v for v in active if v>0 and (expected_amount is None or v==Decimal(str(expected_amount)))}
            if len(eligible)!=1:continue
            matches.append((group,next(iter(eligible))))
        if len(matches)!=1:raise LeituraError(f'Nota {nf} de {kind}: não confirmada nem na leitura por células. Conferir captura.')
        group,actual=matches[0]
        return {'x':round(num.cx),'y':round((group[0]+group[-1])/2),'valor':str(actual),'tipo':kind,'data':date,'metodo':'OCR_CELULAS'}

    def row_amount(self,left,right,cy,half):
        from PIL import ImageOps
        crop=self.image.crop((max(0,int(left)),max(0,int(cy-half)),min(self.width,int(right)),min(self.height,int(cy+half))))
        if crop.width<10 or crop.height<5:return None
        sample=crop.getpixel((crop.width//2,crop.height//2))
        if sample[2]>150 and sample[0]<80 and sample[1]<185:
            crop=ImageOps.invert(ImageOps.grayscale(crop))
        text=run_tesseract(crop.resize((crop.width*4,crop.height*4)),psm=7)
        values=re.findall(r'(?<![0-9.,])\d[\d.]*,\d{2}(?![0-9.,])',text)
        return values[0] if len(values)==1 else None

    def find_search(self):
        # Campo vazio não possui texto para OCR: usar a faixa da barra identificada pelo OCR.
        self.toolbar()
        anchor=self.find('Atribuir Faturada')
        y=round(anchor.cy-8)
        # Procurar retângulo branco longo na metade direita da mesma barra.
        runs=[];start=None
        for x in range(self.width//2,self.width-3):
            rgb=self.image.getpixel((x,y))
            white=min(rgb)>235 and max(rgb)-min(rgb)<15
            if white and start is None:start=x
            if start is not None and (not white or x==self.width-4):
                if x-start>=120:runs.append((start,x))
                start=None
        if len(runs)!=1: raise LeituraError('Barra de busca superior não encontrada. Confira a captura.')
        a,b=runs[0]
        return {'x':round((a+b)/2),'y':y}

    def exact_os_row(self, os_num):
        self.first_os()
        menu=self.find('Compras',(0,0,self.width,self.height*.18))
        col=self.find('OS',(0,menu.cy+70,self.width*.15,self.height*.6))
        rows=[w for w in self.words if w.text==str(os_num) and abs(w.cx-col.cx)<max(20,self.width*.014)
              and col.cy+18<w.cy<self.height*.84]
        if len(rows)!=1: raise LeituraError(f'OS {os_num}: não há uma única linha visível com esse número exato.')
        return {'x':round(rows[0].cx),'y':round(rows[0].cy)}

    def serie_link(self):
        label=self.find('Série',(0,0,self.width,self.height*.25))
        x1=int(label.x+label.w+110)
        y1=max(0,int(label.cy-12));y2=min(self.height,int(label.cy+12))
        x2=int(self.width*.85)
        from PIL import Image
        mask=Image.new('RGB',(x2-x1,y2-y1),'white')
        count=0
        for y in range(y1,y2):
            pixels=[]
            for x in range(x1,x2):
                r,g,b=self.image.getpixel((x,y))
                if b>130 and b>r+60 and b>g+40:pixels.append(x)
            # Ignorar bordas e sublinhados horizontais, não são letras.
            run=0;previous=-2;longest=0
            for x in pixels:
                run=run+1 if x==previous+1 else 1
                longest=max(longest,run);previous=x
            if longest>=20:continue
            for x in pixels:
                mask.putpixel((x-x1,y-y1),(0,0,0));count+=1
        if count<15:return {'tab_adicional':0}
        text=norm(run_tesseract(mask.resize((mask.width*4,mask.height*4)),psm=7))
        if all(word in text.split() for word in ['NOTAS','EMITENTE','SEMELHANTES']):
            return {'tab_adicional':1}
        raise LeituraError('Texto azul ao lado da série não identificado. Não avançar os campos.')

    def pix(self):
        label=self.find('Forma de cobrança')
        # Ler apenas o início do combo; o OCR geral omite texto focado.
        start=int(label.x+label.w+8)
        cy=int(label.cy)
        x1=start
        x2=min(self.width,int(start+max(90,label.h*11)))
        is_pix=False
        for half in [max(5,int(label.h*.5)),max(6,int(label.h*.65)),max(8,int(label.h*.8))]:
            crop=self.image.crop((x1,max(0,cy-half),x2,min(self.height,cy+half)))
            text=run_tesseract(crop.resize((crop.width*4,crop.height*4)),psm=7)
            if norm(text)=='PIX':
                is_pix=True
                break
        return {'selecionado':int(is_pix),'x':round((x1+x2)/2),'y':round(label.cy)}


def valid_date(value):
    value=str(value).strip()
    for fmt in ('%d/%m/%Y','%d-%m-%Y','%Y-%m-%d','%d%m%Y'):
        try:return datetime.strptime(value,fmt).strftime('%d%m%Y')
        except ValueError:pass
    raise LeituraError(f'Data inválida: {value}')

def validate_key(key):
    if not re.fullmatch(r'\d{44}',key): return False
    total=sum(int(n)*w for n,w in zip(reversed(key[:-1]),(list(range(2,10))*6)))
    dv=11-total%11
    return int(key[-1])==(0 if dv>=10 else dv)

def labelled_cells(text):
    """Conservar columnas de get_text(sort=True), no concatenar fechas vecinas."""
    lines=text.splitlines()
    for i,line in enumerate(lines):
        cells=re.split(r'\s{2,}|\t+',line.strip())
        following=''
        for other in lines[i+1:i+3]:
            if other.strip():
                following=other.strip()
                break
        below=re.split(r'\s{2,}|\t+',following)
        for j,cell in enumerate(cells):
            if len(cells)>1:
                # Una fila con menos valores que rótulos no permite asignar columnas.
                value=below[j] if len(below)>=len(cells) and j<len(below) else ''
            else:
                value=following
            # Rótulo e valor podem ocupar células adjacentes na MESMA linha.
            # Só aceitar uma célula de dados numéricos, nunca o próximo rótulo.
            if j+1<len(cells) and re.fullmatch(r'[0-9][0-9./: \-]*',cells[j+1]):
                value=cells[j+1]
            yield cell,value

def emission_dates(text):
    candidates=set()
    date_pattern=r'\b(?:\d{2}[/-]\d{2}[/-]\d{4}|\d{4}-\d{2}-\d{2})\b'
    emission_pattern=r'(?:DATA (?:DA |DE )?EMISSAO|EMISSAO (?:DA |DE )?NFS E|DATA (?:E )?HORA (?:DA |DE )?EMISSAO|EMITIDA EM)'
    # Rótulo abreviado com data na mesma linha, inclusive em coluna separada.
    for line in text.splitlines():
        canonical=unicodedata.normalize('NFKD',line)
        canonical=''.join(c for c in canonical if not unicodedata.combining(c))
        m=re.search(r'(?i)\b(?:DT\s*EMISSAO|DAT[AE]\s*(?:(?:DA|DE)\s*)?EMISSAO)\s*:?\s*('+date_pattern+r')',canonical)
        if m:
            try:candidates.add(valid_date(m.group(1)))
            except LeituraError:pass
    for label,value in labelled_cells(text):
        title=norm(label)
        # Competência e DPS são campos diferentes, mesmo na mesma data/linha.
        if 'COMPETENCIA' in title or re.search(r'\bDPS\b',title):continue
        compact=title.replace(' ','')
        compact_emission=bool(re.fullmatch(r'(?:DAT[AE](?:DA|DE)?EMISSAO(?:DANFSE|DANFE)?|DTEMISSAO)(?:[0-9].*)?',compact))
        if not re.search(emission_pattern,title) and not compact_emission:continue
        inline=re.findall(date_pattern,label)
        dates=inline if inline else re.findall(date_pattern,value)
        # Se mais de uma data cai no mesmo campo, manter a ambiguidade e parar.
        for date in dates:
            try:candidates.add(valid_date(date))
            except LeituraError:pass
    return candidates

def parse_invoice(text, kind):
    # Chave NF-e válida é a fonte preferida para número e série, modelo 55 ou 65.
    keys=set()
    for raw in re.findall(r'(?<!\d)(?:\d[ .\t]*){44}(?!\d)',text):
        key=re.sub(r'\D','',raw)
        if validate_key(key) and key[20:22] in ('55','65'):keys.add(key)
    numbers=set();series=set();method='texto'
    if kind=='PECAS' and keys:
        for key in keys:
            numbers.add(str(int(key[25:34])));series.add(str(int(key[22:25])))
        method='chave NF-e com dígito verificador'
    else:
        for line,below in labelled_cells(text):
            label=norm(line)
            if kind=='SERVICOS':
                is_label=bool(re.search(r'(?:(?:NUMERO|NO|N) (?:DA |DE )?(?:NFS E|NOTA(?: FISCAL)?)|NFS E (?:N|NUMERO))',label) or re.fullmatch(r'NUMERO(?:DA|DE)?NOTAFISCALDESERVICOELETRONICA(?:NFSE)?',label.replace(' ','')))
            else:
                is_label=bool(re.fullmatch(r'(?:N|NO|NUMERO)\s*[0-9 ]*',label) or re.search(r'NUMERO (?:DA )?NF E',label))
            if is_label:
                # Números do próprio rótulo; se vazio, próxima linha numérica.
                stripped=re.sub(r'(?i)^(?:n[º°o.]?\s+(?:da|de)\s+nota(?:\s+fiscal)?|n[úu]mero\s+(?:da\s+|de\s+)?(?:nfs[ -]?e|nota(?: fiscal)?)|nfs[ -]?e\s*(?:n[º°o.]?|n[úu]mero)|n[úu]mero(?:\s+da\s+nf[ -]?e)?|n[º°o.]?)\s*[:.\-]?\s*','',line.strip())
                val=re.fullmatch(r'\s*(\d[\d.]{0,14})\s*',stripped)
                if not val:val=re.fullmatch(r'\s*(\d[\d.]{0,14})\s*',below)
                if val:numbers.add(str(int(val.group(1).replace('.',''))))
            if kind=='PECAS' and 'SERIE' in label:
                m=re.search(r'(?i)s[ée]rie\s*[:.\-]?\s*(\d{1,3})\b',line)
                if not m:m=re.fullmatch(r'\s*(\d{1,3})\s*',below)
                if m:series.add(str(int(m.group(1))))
        if kind=='SERVICOS':
            # Sem série na NFS-e: E. Série explícita única é preservada.
            for m in re.finditer(r'(?im)^\s*S[ÉE]RIE\s*[:\-]?\s*([A-Z0-9]{1,5})\s*$',text):series.add(m.group(1))
            if not series:series.add('E')
    # Série ausente não impede o lançamento. Zero é uma série válida.
    if not series:series.add('E')
    dates=emission_dates(text)
    if len(numbers)!=1 or len(series)!=1 or len(dates)!=1:
        err=LeituraError(f'{kind}: leitura ambígua/incompleta. Números={sorted(numbers)}, séries={sorted(series)}, emissão={sorted(dates)}. Confira o PDF ou use dados_manuais.ini.')
        err.candidatos={'numero':numbers,'serie':series,'emissao':dates}
        raise err
    if int(next(iter(numbers)))<=0:raise LeituraError('Número da nota deve ser positivo.')
    if kind=='PECAS' and not ('DANFE' in norm(text) or 'NOTA FISCAL' in norm(text)):
        raise LeituraError('PDF de peças sem identificação de nota fiscal.')
    if kind=='SERVICOS' and not any(x in norm(text) for x in ['NFS E','NOTA FISCAL','DANFSE']):
        raise LeituraError('PDF de serviços sem identificação de nota fiscal.')
    return {'numero':next(iter(numbers)),'serie':next(iter(series)),'emissao':next(iter(dates)),'metodo':method}

def locate_pdf(folder, os_num, kind):
    suffix='(?:PC|PECAS)' if kind=='PECAS' else '(?:SERVI|SERVICOS|SERVICO)'
    pattern=re.compile(rf'^OS\s+0*{int(os_num)}\s+{suffix}$')
    matches=[p for p in Path(folder).rglob('*') if p.is_file() and p.suffix.lower()=='.pdf' and pattern.fullmatch(norm(p.stem))]
    if len(matches)!=1:raise LeituraError(f'OS {os_num} {kind}: {len(matches)} PDFs com nome exato encontrados em {folder}. Não escolher automaticamente entre duplicados.')
    return matches[0].resolve()

def pdf_data(folder, os_num, kind, diagnostics):
    import fitz
    from PIL import Image
    path=locate_pdf(folder,os_num,kind)
    manual=configparser.ConfigParser(interpolation=None)
    manual.read(ROOT/'dados_manuais.ini',encoding='utf-8-sig')
    section=f'OS_{os_num}_{kind}'
    if manual.has_section(section):
        result={k:manual.get(section,k).strip() for k in ('numero','serie','emissao')}
        if not re.fullmatch(r'\d+',result['numero']) or int(result['numero'])<=0 or not re.fullmatch(r'[A-Za-z0-9]{1,5}',result['serie']):
            raise LeituraError(f'Dados manuais inválidos em [{section}].')
        result['emissao']=valid_date(result['emissao']);result['metodo']='dados manuais'
        return dict(result,arquivo=str(path),os=os_num,tipo=kind)
    with fitz.open(path) as doc:
        if doc.is_encrypted:raise LeituraError(f'PDF protegido: {path.name}')
        # Examinar todas as páginas de texto; OCR limitado a 3 páginas para não misturar documentos.
        text='\n'.join(p.get_text(sort=True) for p in doc)
        dump=diagnostics/f'OS_{os_num}_{kind}_texto.txt';dump.write_text(text,encoding='utf-8')
        try:result=parse_invoice(text,kind)
        except LeituraError as e:
            known=getattr(e,'candidatos',{})
            if any(len(v)>1 for v in known.values()):raise
            ocr=[]
            for page in list(doc)[:3]:
                pix=page.get_pixmap(matrix=fitz.Matrix(2.5,2.5),alpha=False)
                im=Image.frombytes('RGB',(pix.width,pix.height),pix.samples)
                ocr.append(run_tesseract(im,psm=6,preserve_spaces=True))
            ocrtext='\n'.join(ocr)
            (diagnostics/f'OS_{os_num}_{kind}_ocr.txt').write_text(ocrtext,encoding='utf-8')
            # Não substituir dados textuais conflitantes por OCR potencialmente incorreto.
            result=parse_invoice(ocrtext,kind)
            for field,values in known.items():
                if values and result[field] not in values:raise LeituraError(f'OCR diverge do texto do PDF no campo {field}. Revisar manualmente.')
            result['metodo']='OCR do PDF'
    return dict(result,arquivo=str(path),os=os_num,tipo=kind)

def write_ini(path, result):
    cfg=configparser.ConfigParser(interpolation=None)
    cfg.optionxform=str
    cfg['Resultado']={k:str(v).replace('\n',' ') for k,v in result.items()}
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix('.tmp')
    with tmp.open('w',encoding='utf-16') as f:cfg.write(f)
    tmp.replace(path)

def duplicate_notice(text):
    return any(norm(line)=='A NOTA JA CONSTA NO SISTEMA' for line in text.splitlines())

def main():
    from controles_global import prepare_dpi
    prepare_dpi()
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('comando',choices=['saude','achar','primeira_os','contexto','titulo','menu','linha_nota','busca','os_exata','pix','pdf','formulario','form_aberto','serie_link','aviso_duplicada'])
    p.add_argument('--imagem',type=Path)
    p.add_argument('--hwnd',type=int,default=0)
    p.add_argument('--pid',type=int,default=0)
    p.add_argument('--permitir-notas',action='store_true')
    p.add_argument('--texto',default='')
    p.add_argument('--os',type=int)
    p.add_argument('--numero',default='')
    p.add_argument('--serie',default='')
    p.add_argument('--data',default='')
    p.add_argument('--tipo',choices=['PECAS','SERVICOS'])
    p.add_argument('--pasta',type=Path)
    p.add_argument('--saida',type=Path,required=True)
    p.add_argument('--diagnosticos',type=Path,default=ROOT/'diagnosticos')
    args=p.parse_args()
    args.diagnosticos.mkdir(parents=True,exist_ok=True)
    try:
        result={}
        if args.comando=='saude':
            import fitz
            from PIL import Image
            result={'python':sys.executable,'tesseract':tesseract_path()}
        elif args.comando=='pdf':
            result=pdf_data(args.pasta,args.os,args.tipo,args.diagnosticos)
        else:
            from controles_global import try_native
            native=try_native(args)
            if native is not None:
                native.update(status='OK',comando=args.comando,origem='CONTROLE_WINDOWS')
                write_ini(args.saida,native)
                print(json.dumps(native,ensure_ascii=False))
                return 0
            screen=Screen(args.imagem)
            args.imagem.with_suffix('.ocr.txt').write_text(screen.text(),encoding='utf-8')
            if args.comando=='aviso_duplicada':
                result={'duplicada':int(duplicate_notice(screen.text()))}
            elif args.comando=='achar':
                # Incluir/Anexar da OS: só na linha de Notas Fiscais, nunca Mercadorias.
                region=None
                if norm(args.texto) in ['INCLUIR','ANEXAR']:
                    head=screen.find('Notas Fiscais')
                    region=(head.x,head.cy-12,screen.width,head.cy+12)
                elif norm(args.texto)=='COMPRAS':region=(0,0,screen.width,screen.height*.18)
                elif norm(args.texto)=='ATRIBUIR FATURADA':screen.toolbar()
                elif norm(args.texto)=='SALVAR':
                    cancel=screen.find('Cancelar')
                    screen.add_crop((screen.width*.5,max(0,cancel.cy-20),screen.width,min(screen.height,cancel.cy+20)))
                    if not screen.find_all('Salvar'):
                        # Recorte do botão vizinho evita perda de texto pelo OCR
                        # da faixa inferior, sobretudo com o campo SEM XML focado.
                        screen.add_crop((max(0,cancel.x-cancel.h*12.3),
                                         max(0,cancel.cy-cancel.h),
                                         max(1,cancel.x-cancel.h*2),
                                         min(screen.height,cancel.cy+cancel.h)),psm=7,scale=4)

                if norm(args.texto)=='ANEXAR':
                    compound=screen.find_all('Anexar da OS',region)
                    hits=[h for h in screen.find_all('Anexar',region)
                          if not any(abs(h.x-c.x)<3 for c in compound)]
                    if len(hits)!=1:raise LeituraError('Anexar da nota não identificado de forma única (ignorar Anexar da OS).')
                    hit=hits[0]
                else:hit=screen.find(args.texto,region)
                result={'x':round(hit.cx),'y':round(hit.cy)}
            elif args.comando=='primeira_os':result=screen.first_os()
            elif args.comando=='contexto':result=screen.os_context(args.permitir_notas)
            elif args.comando=='titulo':result={'os':screen.os_title()}
            elif args.comando=='linha_nota':result=screen.note_row(args.numero,args.tipo,args.data or None)
            elif args.comando=='busca':result=screen.find_search()
            elif args.comando=='os_exata':result=screen.exact_os_row(args.os)
            elif args.comando=='pix':result=screen.pix()
            elif args.comando=='serie_link':result=screen.serie_link()
            elif args.comando=='form_aberto':
                result=screen.form_open()
            elif args.comando=='formulario':
                screen.verify_expense_type()
                label=screen.find('Datas')
                top=[w for w in screen.words if w.cy<screen.height*.35]
                nums=[w for w in top if re.sub(r'\D','',w.text).lstrip('0')==str(int(args.numero))]
                series=[w for w in top if norm(w.text)==norm(args.serie)]
                hits=[]
                for w in screen.words:
                    if abs(w.cy-label.cy)<12 and re.fullmatch(r'\d{2}/\d{2}/\d{4}|\d{8}',w.text):
                        if valid_date(w.text)==args.data:hits.append(w.cx)
                # Campo Entrada tem o rótulo imediatamente acima. Ler seu
                # retângulo isolado evita confundir bordas e botões de calendário.
                from PIL import Image
                for phrase in ['Emissão','Entrada']:
                    anchors=screen.find_all(phrase,(0,label.cy-40,screen.width,label.cy-5))
                    for anchor in anchors:
                        rect=(max(0,int(anchor.x-3)),max(0,int(label.cy-14)),
                              min(screen.width,int(anchor.x+max(90,anchor.h*10))),min(screen.height,int(label.cy+14)))
                        crop=screen.image.crop(rect)
                        text=run_tesseract(crop.resize((crop.width*4,crop.height*4)),psm=7)
                        for value in re.findall(r'\b\d{2}/\d{2}/\d{4}\b',text):
                            if valid_date(value)==args.data:hits.append(anchor.x+40)
                # Uma leitura da linha completa pode recuperar Emissão sem rótulo.
                rect=(int(label.x+label.w+5),int(max(0,label.cy-14)),int(screen.width*.72),int(min(screen.height,label.cy+14)))
                old=screen.words[:]
                screen.add_crop(rect,psm=7,scale=4)
                for w in screen.words:
                    if abs(w.cy-label.cy)<12 and re.fullmatch(r'\d{2}/\d{2}/\d{4}|\d{8}',w.text):
                        if valid_date(w.text)==args.data:hits.append(w.cx)
                screen.words=old
                entrada=screen.find_all('Entrada',(0,label.cy-40,screen.width,label.cy-5))
                if len(entrada)!=1:raise LeituraError('Rótulo Entrada não identificado de forma única.')
                entrada_x=entrada[0].x
                entrada_ok=any(abs(x-(entrada_x+40))<50 for x in hits)
                emissao_ok=any(label.x+label.w+10<x<entrada_x-15 for x in hits)
                distinct=[]
                for x in sorted(hits):
                    if not distinct or x-distinct[-1]>50:distinct.append(x)
                if not nums or len(distinct)<2 or not entrada_ok or not emissao_ok or not series:raise LeituraError('Número, série ou datas não conferem no formulário. Não salvar.')
                result={'conferido':1}
            elif args.comando=='menu':
                # Verificar entradas individuais; a entrada final "Peças e serviços" é ignorada.
                result={'pecas':0,'servicos':0}
                # A lista fica abaixo da linha Notas Fiscais; não exigir reler
                # Incluir, que pode ficar coberto pelo próprio ponteiro/menu.
                head=screen.find('Notas Fiscais')
                words=[w for w in screen.words if head.cy+5<w.cy<head.cy+95 and w.x>head.x+100 and w.x<screen.width*.8]
                for row in screen.rows(words):
                    t=norm(' '.join(w.text for w in row))
                    if 'PECAS' in t and 'SERVICOS' not in t:result['pecas']=1
                    if 'SERVICOS' in t and 'PECAS' not in t:result['servicos']=1
                if not any(result.values()):raise LeituraError('Menu Incluir não está visível ou atalhos ilegíveis.')
        result.update(status='OK',comando=args.comando)
        write_ini(args.saida,result)
        print(json.dumps(result,ensure_ascii=False))
        return 0
    except Exception as e:
        write_ini(args.saida,{'status':'ERRO','mensagem':str(e),'comando':args.comando})
        print(str(e),file=sys.stderr)
        return 2

if __name__=='__main__':raise SystemExit(main())
