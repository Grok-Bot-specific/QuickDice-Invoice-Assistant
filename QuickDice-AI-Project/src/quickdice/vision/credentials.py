"""Windows Credential Manager only. No environment/SQLite/plaintext fallback."""
import ctypes,hashlib,os,re
from ctypes import wintypes


class _Credential(ctypes.Structure):
    _fields_=[('Flags',wintypes.DWORD),('Type',wintypes.DWORD),('TargetName',wintypes.LPWSTR),
        ('Comment',wintypes.LPWSTR),('LastWritten',wintypes.FILETIME),('CredentialBlobSize',wintypes.DWORD),
        ('CredentialBlob',ctypes.POINTER(ctypes.c_ubyte)),('Persist',wintypes.DWORD),('AttributeCount',wintypes.DWORD),
        ('Attributes',ctypes.c_void_p),('TargetAlias',wintypes.LPWSTR),('UserName',wintypes.LPWSTR)]


class WindowsVault:
    def __init__(self,workspace):
        self.namespace=hashlib.sha256(str(workspace).casefold().encode()).hexdigest()[:24]

    def target(self,company,provider):
        scope=hashlib.sha256(str(company).encode()).hexdigest()[:24]
        if not re.fullmatch(r'gemini|deepseek|profile_[a-f0-9]{16}',provider):raise ValueError('未支持的凭据 Provider')
        return 'QuickDiceAI/'+self.namespace+'/'+scope+'/'+provider

    def api(self):
        if os.name!='nt':raise RuntimeError('安全凭据存储仅支持 Windows；未启用明文备用存储')
        api=ctypes.WinDLL('Advapi32.dll',use_last_error=True)
        api.CredWriteW.argtypes=[ctypes.POINTER(_Credential),wintypes.DWORD];api.CredWriteW.restype=wintypes.BOOL
        api.CredReadW.argtypes=[wintypes.LPCWSTR,wintypes.DWORD,wintypes.DWORD,ctypes.POINTER(ctypes.POINTER(_Credential))];api.CredReadW.restype=wintypes.BOOL
        api.CredFree.argtypes=[ctypes.c_void_p];api.CredFree.restype=None
        api.CredDeleteW.argtypes=[wintypes.LPCWSTR,wintypes.DWORD,wintypes.DWORD];api.CredDeleteW.restype=wintypes.BOOL
        return api

    def put(self,company,provider,secret):
        if not secret or len(secret)>1000 or any(c.isspace() for c in secret):raise ValueError('API Key 格式无效')
        api=self.api();encoded=secret.encode('utf-16-le');blob=(ctypes.c_ubyte*len(encoded)).from_buffer_copy(encoded)
        record=_Credential(Type=1,TargetName=self.target(company,provider),CredentialBlobSize=len(encoded),CredentialBlob=blob,Persist=2,UserName='QuickDice AI')
        try:
            if not api.CredWriteW(ctypes.byref(record),0):raise RuntimeError('Windows 凭据写入失败；没有写入明文备用文件')
        finally:ctypes.memset(blob,0,len(encoded))

    def get(self,company,provider):
        api=self.api();pointer=ctypes.POINTER(_Credential)()
        if not api.CredReadW(self.target(company,provider),1,0,ctypes.byref(pointer)):
            if ctypes.get_last_error()==1168:return None
            raise RuntimeError('Windows 凭据读取失败')
        try:return ctypes.string_at(pointer.contents.CredentialBlob,pointer.contents.CredentialBlobSize).decode('utf-16-le')
        finally:api.CredFree(pointer)

    def delete(self,company,provider):
        api=self.api()
        if not api.CredDeleteW(self.target(company,provider),1,0) and ctypes.get_last_error()!=1168:raise RuntimeError('凭据移除失败')
