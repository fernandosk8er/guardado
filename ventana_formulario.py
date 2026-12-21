"""Resolver la ventana real desde HWND de controles, no desde una captura previa."""
from __future__ import annotations
import ctypes
from ctypes import wintypes as W


def check_rect(owner,rect,label):
    l,t,r,b=owner
    a,c,d,e=rect
    if not(l<=a<d<=r and t<=c<e<=b):
        raise RuntimeError(f'El control {label} no pertenece al rectángulo del formulario: {rect}; ventana={owner}.')
    return {'x':round((a+d)/2-l),'y':round((c+e)/2-t)}


class NativeWindows:
    def __init__(self):
        self.u=ctypes.WinDLL('user32',use_last_error=True)
        self.u.GetAncestor.argtypes=[W.HWND,W.UINT];self.u.GetAncestor.restype=W.HWND
        self.u.GetWindowRect.argtypes=[W.HWND,ctypes.POINTER(W.RECT)]
        self.u.GetWindowThreadProcessId.argtypes=[W.HWND,ctypes.POINTER(W.DWORD)]
        self.u.IsWindowVisible.argtypes=[W.HWND]
        self.u.IsWindowEnabled.argtypes=[W.HWND]
    def root(self,handle):
        value=self.u.GetAncestor(handle,2) # GA_ROOT, no GA_ROOTOWNER (la OS propietaria).
        if not value:raise RuntimeError('No se identificó GA_ROOT del control fiscal.')
        return int(value)
    def rect(self,handle):
        r=W.RECT()
        if not self.u.GetWindowRect(handle,ctypes.byref(r)):raise RuntimeError('No se pudo leer el rectángulo nativo.')
        return [r.left,r.top,r.right,r.bottom]
    def pid(self,handle):
        p=W.DWORD();self.u.GetWindowThreadProcessId(handle,ctypes.byref(p));return p.value
    def usable(self,handle):
        return bool(self.u.IsWindowVisible(handle) and self.u.IsWindowEnabled(handle))


def resolve_form(targets,pid,windows=None):
    windows=windows or NativeWindows()
    handles={name:int(point.get('handle',0)) for name,point in targets.items()}
    if not all(handles.values()):raise RuntimeError('Falta HWND nativo de un campo. No escribir por posición.')
    roots={windows.root(h) for h in handles.values()}
    if len(roots)!=1:raise RuntimeError('Los campos pertenecen a ventanas diferentes. No escribir.')
    root=roots.pop()
    if windows.pid(root)!=pid or not windows.usable(root):raise RuntimeError('El formulario fiscal no está disponible en el proceso esperado.')
    bounds=windows.rect(root)
    resolved={}
    for name,h in handles.items():
        if windows.pid(h)!=pid or not windows.usable(h):raise RuntimeError('Campo no disponible: '+name)
        resolved[name]=dict(check_rect(bounds,windows.rect(h),name),handle=h,origem='HWND_WIN32')
    return {'hwnd':root,'pid':pid,'rect':bounds},resolved
