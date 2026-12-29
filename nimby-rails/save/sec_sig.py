"""信号表(type 8)读写，版本 230。
read_signals(body, p) -> (slot_ids, [Signal dict], p_end)   p = 信号表起点(槽数 varint 处)
write_signals(slot_ids, sigs) -> bytes
ID 一律用解 zigzag 后的真 ID: type<<48 | index<<16 | gen。"""
import struct,sys
class Rd:
    def __init__(s,b,p=0): s.b=b;s.p=p
    def v(s):
        r=k=0
        while 1:
            c=s.b[s.p];s.p+=1;r|=(c&127)<<k;k+=7
            if c<128:return r
    def z(s): x=s.v();return (x>>1)^-(x&1)
    def u8(s): s.p+=1;return s.b[s.p-1]
    def i8(s): x=s.u8();return x-256 if x>127 else x
    def f64(s): s.p+=8;return struct.unpack_from('<d',s.b,s.p-8)[0]
    def raw(s,n): s.p+=n;return s.b[s.p-n:s.p]
    def st(s): return s.raw(s.v()).decode('utf8')
class Wr:
    def __init__(s): s.o=bytearray()
    def v(s,x):
        x&=(1<<64)-1
        while x>127: s.o.append(x&127|128);x>>=7
        s.o.append(x)
    def z(s,x): s.v((x<<1)^(x>>63))
    def u8(s,x): s.o.append(x&255)
    def f64(s,x): s.o+=struct.pack('<d',x)
    def st(s,x): e=x.encode('utf8');s.v(len(e));s.o+=e
def mkid(t,i,g): return t<<48|i<<16|g
def split(i): return i>>48,(i>>16)&0xffffffff,i&0xffff
KIND={0:'one_way',1:'platform_stop',3:'balise',4:'path',5:'no_way',6:'marker'}  # 2=旧版 simple block
ONE_WAY,BALISE,PATH=0,3,4
F=[('id','z'),('on','u8'),('name','st'),('kind','z'),('tex','v'),('track','z'),('t','f64'),('dir','i8'),('b1','u8'),('e1','z'),('e2','z'),('e3','z'),('b2','u8'),('n1800','z'),('b3','u8'),('b4','u8'),('ref','z')]
def _vec(r): return [r.z() for _ in range(r.v())]
def read_sig(r):
    s={}
    for k,t in F: s[k]=getattr(r,t)()
    s['vec']=_vec(r);n=r.v();assert n==0,'signal script instances not supported';s['scripts']=n
    return s
def write_sig(w,s):
    for k,t in F:
        x=s[k]
        (w.u8 if t in('u8','i8') else getattr(w,t))(x)
    w.v(len(s['vec']))
    for x in s['vec']:w.z(x)
    w.v(0)
def read_signals(b,p):
    r=Rd(b,p);ids=[r.z() for _ in range(r.v())];n=r.v();L=[read_sig(r) for _ in range(n)]
    return ids,L,r.p
def write_signals(ids,L):
    w=Wr();w.v(len(ids))
    for i in ids:w.z(i)
    w.v(len(L))
    for s in L:write_sig(w,s)
    return bytes(w.o)
def make_signal(sid,kind,track,t,dir):
    """与样本存档里 628 条信号的默认值完全一致；e1: one_way=0，balise/path=1"""
    return dict(id=sid,on=1,name='',kind=kind,tex=0,track=track,t=float(t),dir=dir,b1=1,e1=0 if kind==ONE_WAY else 1,e2=0,e3=0,b2=0,n1800=1800,b3=1,b4=1,ref=0,vec=[],scripts=0)
# 列车一律沿 t 递减方向(b→a)跑。喉部轨道上的三信号模板 (kind,t,dir)，顺序=ID 递增顺序
EXIT_THROAT=[(ONE_WAY,.5,-1),(BALISE,.55,0),(PATH,1.0,1)]          # 出站喉部: 其 b(next) 端接站台, 车从 t=1 进入
ENTRY_THROAT=[(ONE_WAY,.5,-1),(PATH,.45,1),(PATH,4.163336342344337e-17,-1)]  # 进站喉部: 其 a(prev) 端接站台, 车从 t=0 驶入站台
def throat_signals(track,role,next_index):
    T=EXIT_THROAT if role=='exit' else ENTRY_THROAT
    return [make_signal(mkid(8,next_index+i,1),k,track,t,d) for i,(k,t,d) in enumerate(T)]
def find_signals(b,signal_type=8):
    """在正文里定位信号表起点：槽数后跟 type=8 index=0 的首个 ID 且能完整解析"""
    import re
    for m in re.finditer(rb'\x80\x80\x80\x80\x80\x80\x08',b):
        a=m.start()-1            # 首 ID 起点(8 字节 varint: xx 80 80 80 80 80 80 08)
        if b[a]&1 or not b[a]&0x80: continue
        for l in (1,2,3):
            q=a-l;r=Rd(b,q)
            try:
                n=r.v()
                if r.p!=a or n<1: continue
                ids,L,e=read_signals(b,q)
                if len(ids)==n and 0<len(L)<=n and all(split(s['id'])[0]==signal_type for s in L): return q
            except Exception: pass
    return None
if __name__=='__main__':
    import os,collections
    from savefile import load,info
    for f in sys.argv[1:]:
        h,b=load(f);v=info(h)['save_ver'];p=find_signals(b)
        if p is None: print('--',v,os.path.basename(f),'no signals');continue
        ids,L,e=read_signals(b,p);ok=write_signals(ids,L)==b[p:e]
        print('OK' if ok else 'BAD',v,os.path.basename(f),hex(p),hex(e),len(ids),len(L),[s['id'] for s in L if s['id'] not in set(ids)][:3],dict(collections.Counter(s['kind'] for s in L)))
