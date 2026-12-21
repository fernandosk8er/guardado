"""Reintentos exclusivamente ante rechazo explícito por nota duplicada."""
import re
import unicodedata

def duplicated(text):
    text=''.join(c for c in unicodedata.normalize('NFD',text.upper()) if not unicodedata.combining(c))
    text=re.sub(r'\s+',' ',text)
    return bool(re.search(r'(?=.*(?:NOTA|NFS|NF-E|NFSE))(?=.*(?:JA (?:EXISTE|CONSTA|CADASTRAD|REGISTRAD|FOI)|DUPLICAD|YA EXISTE|YA .*REGISTRAD)).*',text))

def next_series(current,attempts):
    if str(current).upper()!='E' and not attempts:
        raise RuntimeError('El cambio automático de serie de servicios comienza únicamente desde E.')
    used={str(x).upper() for x in attempts}|{str(current).upper(),'E'}
    for letter in 'ABCDFGHIJKLMNOPQRSTUVWXYZ':
        if letter not in used:return letter
    raise RuntimeError('Se agotaron las letras de serie de servicios; revisar esta OS.')
