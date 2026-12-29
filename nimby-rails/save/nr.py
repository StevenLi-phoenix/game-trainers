"""轨道/车站/建筑 读写"""
import struct,math,sys
from h import R,idf,ll
def ev(v):
    o=bytearray()
    while 1:
        c=v&127;v>>=7
        if v:o.append(c|128)
        else:o.append(c);return bytes(o)
f64=lambda x:struct.pack('<d',x); f32=lambda x:struct.pack('<f',x)
def mkid(typ,idx,gen=1): return typ<<49|idx<<17|gen<<1
def rd_ids(r):
    n=r.v();return [r.v() for _ in range(n)],r.v()
def wr_ids(ids,m): return ev(len(ids))+b''.join(map(ev,ids))+ev(m)
def rd_item(r): return [r.u8(),r.v(),r.raw(16),r.raw(20)]
def wr_item(i): return bytes([i[0]])+ev(i[1])+i[2]+i[3]
def rt(r):
    t={'id':r.v(),'h':[r.u8(),r.v(),r.v(),r.raw(1)],'a':r.v(),'b':r.v(),'z5':r.raw(5),'x':r.f64(),'y':r.f64(),'ang':r.raw(4),'c':r.raw(4),'st':r.v(),
       'pn':r.v(),'pu':r.st(),'p2':r.raw(2),'q':r.raw(2)}
    t['poi']=[rd_item(r) for _ in range(r.v())];t['brc']=[rd_item(r) for _ in range(r.v())];t['q2']=r.raw(2)
    t['sig']=[r.v() for _ in range(r.v())];t['bp']=r.v();t['bt']=r.raw(8);t['bd']=r.u8()
    t['br']=[r.v() for _ in range(r.v())];t['bl']=[r.v() for _ in range(r.v())];t['par']=r.v();t['off']=r.raw(4);t['q4']=r.raw(1)
    t['w']=r.raw(9);t['ch']=[r.v() for _ in range(r.v())];t['lim']=r.raw(4);return t
def wt(t):
    L=lambda l:ev(len(l))+b''.join(map(ev,l))
    pu=t['pu'].encode()
    return b''.join([ev(t['id']),bytes([t['h'][0]]),ev(t['h'][1]),ev(t['h'][2]),t['h'][3],ev(t['a']),ev(t['b']),t['z5'],f64(t['x']),f64(t['y']),t['ang'],t['c'],ev(t['st']),
      ev(t['pn']),ev(len(pu)),pu,t['p2'],t['q'],ev(len(t['poi'])),*map(wr_item,t['poi']),ev(len(t['brc'])),*map(wr_item,t['brc']),t['q2'],
      L(t['sig']),ev(t['bp']),t['bt'],bytes([t['bd']]),L(t['br']),L(t['bl']),ev(t['par']),t['off'],t['q4'],t['w'],L(t['ch']),t['lim']])
def rs(r):
    return {'id':r.v(),'day':r.v(),'k':r.u8(),'x':r.f64(),'y':r.f64(),'name':r.st(),'auto':r.u8(),'pick':r.v(),'f3':r.u8(),'tr':[r.v() for _ in range(r.v())],'walk':[r.v() for _ in range(r.v())],'z':r.raw(1),'f':r.raw(8),'e':(r.u8(),r.v(),r.raw(2))}
def ws(s):
    n=s['name'].encode()
    return b''.join([ev(s['id']),ev(s['day']),bytes([s['k']]),f64(s['x']),f64(s['y']),ev(len(n)),n,bytes([s['auto']]),ev(s['pick']),bytes([s['f3']]),ev(len(s['tr'])),*map(ev,s['tr']),ev(len(s['walk'])),*map(ev,s['walk']),s['z'],s['f'],bytes([s['e'][0]]),ev(s['e'][1]),s['e'][2]])
def load_ts(b):
    """返回 tids,tracks,sids,stations,rest_offset"""
    r=R(b);tids,n=rd_ids(r);T=[rt(r) for _ in range(n)];sids,m=rd_ids(r);S=[rs(r) for _ in range(m)];return tids,T,sids,S,r.p
def dump_ts(tids,T,sids,S): return wr_ids(tids,len(T))+b''.join(map(wt,T))+wr_ids(sids,len(S))+b''.join(map(ws,S))
if __name__=='__main__':
    from savefile import load
    for f in sys.argv[1:]:
        b=load(f)[1]
        try:
            x=load_ts(b);o=dump_ts(*x[:4]);print(f,len(x[1]),len(x[3]),'roundtrip',o==b[:x[4]],hex(x[4]))
        except Exception as e: print(f,repr(e))
