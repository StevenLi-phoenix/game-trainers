from h import *
import sys,collections
def track(r):
    t={};t['at']=r.p;t['id']=r.v();t['h']=(r.u8(),r.v(),r.u8(),struct.unpack('b',r.raw(1))[0]);t['a']=r.v();t['b']=r.v()
    t['z5']=r.raw(5).hex();t['x']=r.f64();t['y']=r.f64();t['ang']=r.f32();t['c']=r.f32()
    t['st']=r.v();t['p']=(r.v(),r.u8(),r.u8(),r.u8());t['q']=r.raw(2).hex()
    it=lambda:(r.u8(),r.v(),r.f64(),r.f64(),*[r.f32() for _ in range(5)])
    t['poi']=[it() for _ in range(r.v())];t['brc']=[it() for _ in range(r.v())]
    t['q2']=r.raw(2).hex();t['sig']=[r.v() for _ in range(r.v())]
    t['q3']=(r.v()>0,r.f64()>0,r.u8());t['br']=[r.v() for _ in range(r.v())];t['l3']=[r.v() for _ in range(r.v())];t['par']=r.v();t['off']=r.f32();t['q4']=r.raw(1).hex();t['w']=r.u8();t['sp']=r.f32();t['q5']=r.raw(4).hex()
    t['ch']=[r.v() for _ in range(r.v())];t['lim']=r.f32()
    return t
if __name__=='__main__':
    b=open(sys.argv[1],'rb').read();r=R(b);n=r.v();ids=[r.v() for _ in range(n)];r.v()
    T=[]
    for i in range(n):
        p=r.p
        try:
            t=track(r);assert t['id']==ids[i]
        except Exception as e:
            print('fail',i,hex(p),repr(e));q=T[-1]['at'] if T else 0;print(b[p:p+int(sys.argv[2])].hex(' '));break
        T.append(t)
    print(len(T),hex(r.p))
    for k in('h','z5','c','p','q','q2','q3','off','q4','w','sp','q5','lim'):
        print(k,collections.Counter(t[k] for t in T).most_common(14))
    for k in('poi','sig','ch','l3','br','brc'): print(k,collections.Counter(len(t[k]) for t in T))
    print(b[r.p:r.p+700].hex(' '))
