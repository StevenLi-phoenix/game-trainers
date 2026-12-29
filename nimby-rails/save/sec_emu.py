"""用 unicorn 执行游戏自己的反序列化函数(0x4b6700, Game)，截获 serde 原语，得到带类型名的完整字段流。
trace(body, ver) -> (events, consumed)；event = ('B',off,name) / ('E',off) / ('P',off,size,kind,value,ret_rva)"""
import struct,sys,pickle,os
from unicorn import *
from unicorn.x86_const import *
import pefile
P=os.environ.get('NIMBY_EXE',r'C:\Program Files (x86)\Steam\steamapps\common\NIMBY Rails\NimbyRails.exe')
import math
def _round(x): return math.copysign(math.floor(abs(x)+0.5),x)
MATH={}
for _n,_f,_a in [(k,getattr(math,k),1) for k in('exp','acos','asin','sin','cos','tan','atan','log','log2','log10','sqrt','floor','ceil','sinh','cosh','tanh','trunc','cbrt')]+[('atan2',math.atan2,2),('pow',math.pow,2),('fmod',math.fmod,2),('hypot',math.hypot,2),('round',_round,1)]:
    MATH[_n]=(False,(lambda f:lambda *a:float(f(*a)))(_f),_a);MATH[_n+'f']=(True,(lambda f:lambda *a:float(f(*a)))(_f),_a)
class Emu:
    def __init__(s):
        pe=pefile.PE(P);s.B=B=pe.OPTIONAL_HEADER.ImageBase
        img=bytes(pe.get_memory_mapped_image());s.img=img
        u=s.u=Uc(UC_ARCH_X86,UC_MODE_64);n=(len(img)+0xfff)&~0xfff;u.mem_map(B,n+0x100000);u.mem_write(B,img)
        s.STK=0x20000000;u.mem_map(s.STK,0x4000000)
        s.H0=s.hp=0x100000000000;s.hend=s.hp+0x100000000;u.mem_map(s.hp,0x100000000>>1);s.hend=s.hp+(0x100000000>>1)
        s.TEB=0x30000000;u.mem_map(s.TEB,0x100000);u.reg_write(UC_X86_REG_GS_BASE,s.TEB)
        u.mem_write(s.TEB+0x58,struct.pack('<Q',s.TEB+0x1000));
        for i in range(16):u.mem_write(s.TEB+0x1000+8*i,struct.pack('<Q',s.TEB+0x2000))
        s.stub=0x40000000;u.mem_map(s.stub,0x100000);u.mem_write(s.stub,b'\xc3'*0x100000)
        s.names={};a=s.stub+0x1000
        for d in pe.DIRECTORY_ENTRY_IMPORT:
            for i in d.imports:
                s.names[a]=(i.name or b'?').decode();u.mem_write(i.address,struct.pack('<Q',a));a+=16
        s.vt=s.stub+0x80000
        for k in range(8):
            u.mem_write(s.vt+8*k,struct.pack('<Q',s.stub+0x10*k))
        u.hook_add(UC_HOOK_CODE,s.on,begin=s.stub,end=s.stub+0x7ffff)
        s.sizes={};s.unk={}
    def r(s,x):return s.u.reg_read(x)
    def alloc(s,n):
        n=max(n,1);p=(s.hp+31)&~31;s.hp=p+n;assert s.hp<s.hend,'heap';s.sizes[p]=n;return p
    def cstr(s,p):
        o=b''
        while b'\0' not in o:o+=bytes(s.u.mem_read(p+len(o),64))
        return o.split(b'\0')[0].decode('latin1')
    def on(s,u,addr,size,_):
        k=(addr-s.stub)>>4
        if k<8:
            ra=struct.unpack('<Q',u.mem_read(s.r(UC_X86_REG_RSP),8))[0]-s.B
            if k==3:
                dst=s.r(UC_X86_REG_RDX);n=s.r(UC_X86_REG_R8)&0xffffffff;f=s.r(UC_X86_REG_R9)&0xff;p=s.p;b=s.b
                if p>=len(b):raise EOFError(hex(p))
                if n<=2: v=int.from_bytes(b[p:p+n],'little');u.mem_write(dst,b[p:p+n]);s.p+=n
                else:
                    v=sh=0;q=p
                    while 1:
                        c=b[q];q+=1;v|=(c&127)<<sh;sh+=7
                        if c<128:break
                    v&=(1<<64)-1
                    if not f:v=(v>>1)^-(v&1)
                    s.p=q;u.mem_write(dst,(v&((1<<8*n)-1)).to_bytes(n,'little'))
                s.ev.append(('P',p,n,'u' if f else 's',v,ra))
            elif k==1: s.ev.append(('B',s.p,s.nm(s.r(UC_X86_REG_RDX))))
            elif k==2: s.ev.append(('E',s.p))
            elif k in(4,5):
                n=4 if k==4 else 8;d=s.b[s.p:s.p+n];u.mem_write(s.r(UC_X86_REG_RDX),d);s.ev.append(('P',s.p,n,'f',struct.unpack('<f' if n==4 else '<d',d)[0],ra));s.p+=n
            else: raise Exception(('vt',k,hex(ra)))
            return
        nm=s.names.get(addr,'?')
        m=MATH.get(nm)
        if m:
            f32,fn,na=m;X=[u.reg_read(q) for q in(UC_X86_REG_XMM0,UC_X86_REG_XMM1)[:na]]
            A=[struct.unpack('<f' if f32 else '<d',(x&(0xffffffff if f32 else (1<<64)-1)).to_bytes(4 if f32 else 8,'little'))[0] for x in X]
            try:v=fn(*A)
            except (ValueError,OverflowError):v=float('nan')
            u.reg_write(UC_X86_REG_XMM0,int.from_bytes(struct.pack('<f' if f32 else '<d',v),'little'));return
        a=s.r(UC_X86_REG_RCX);b_=s.r(UC_X86_REG_RDX);c=s.r(UC_X86_REG_R8);ret=0
        if nm in('malloc','_malloc_base'):ret=s.alloc(a)
        elif nm=='calloc':ret=s.alloc(a*b_)
        elif nm=='_aligned_malloc':ret=(s.alloc(a+b_)+b_-1)//b_*b_
        elif nm in('free','_aligned_free'):pass
        elif nm=='realloc':
            ret=s.alloc(b_)
            if a:u.mem_write(ret,bytes(u.mem_read(a,min(b_,s.sizes.get(a,0)))))
        elif nm in('memcpy','memmove'):
            if c:u.mem_write(a,bytes(u.mem_read(b_,c)))
            ret=a
        elif nm=='memset':
            if c:u.mem_write(a,bytes([b_&255])*c)
            ret=a
        elif nm=='memcmp':
            x=bytes(u.mem_read(a,c)) if c else b'';y=bytes(u.mem_read(b_,c)) if c else b'';ret=0 if x==y else (1 if x>y else (1<<64)-1)
        else:
            s.unk[nm]=s.unk.get(nm,0)+1
            if s.unk[nm]==1:print('import',nm,hex(struct.unpack('<Q',u.mem_read(s.r(UC_X86_REG_RSP),8))[0]-s.B),file=sys.stderr)
            if 'terminate' in nm or 'Xlength' in nm or 'invoke_watson' in nm or 'CxxThrow' in nm: raise Exception(nm)
        u.reg_write(UC_X86_REG_RAX,ret)
    _nm={}
    def nm(s,p):
        if p not in s._nm:s._nm[p]=s.cstr(p)
        return s._nm[p]
    def call(s,rva,*a):
        u=s.u;sp=s.STK+0x3f00000;end=s.stub+0x90000
        u.mem_write(sp,struct.pack('<Q',end));u.reg_write(UC_X86_REG_RSP,sp)
        for r,v in zip((UC_X86_REG_RCX,UC_X86_REG_RDX,UC_X86_REG_R8,UC_X86_REG_R9),a):u.reg_write(r,v)
        u.emu_start(s.B+rva,end);return s.r(UC_X86_REG_RAX)
    def trace(s,body,ver,ctor=0x4a9ca0,fn=0x4b6700,off=0):
        s.b=body;s.p=off;s.ev=[]
        g=s.alloc(0x4000);s.u.mem_write(g,b'\0'*0x4000)
        if ctor:s.call(ctor,g)
        d=s.alloc(0x40);s.u.mem_write(d,struct.pack('<QQQ',s.vt,ver,0));s.game=g
        try:s.call(fn,g,d)
        except Exception as e:
            print('STOP',repr(e),'rip',hex(s.r(UC_X86_REG_RIP)-s.B),'p',hex(s.p),'nev',len(s.ev),file=sys.stderr)
            if not s.ev:raise
        return s.ev,s.p
if __name__=='__main__':
    b=open(sys.argv[1],'rb').read();e=Emu();ev,p=e.trace(b,int(sys.argv[3]) if len(sys.argv)>3 else 230)
    print(len(ev),hex(p),hex(len(b)));pickle.dump(ev,open(sys.argv[2],'wb'))
