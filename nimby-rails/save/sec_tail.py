"""正文分段/拼接，以及信号表之后"必须与新增对象同步"的三张表的读写。版本 230。
split_body(body) -> OrderedDict{段名: bytes}；join(d) -> bytes （恒等 round-trip）
段顺序: tracks stations buildings lines trains schedules scripts signals | motion station_pax train_pax active_tiles accounting simscript tags shell idseq clock company bank rules versioning ui
recs = split_records(段bytes) -> [record bytes]；pack_records(recs)
blank_station_pax(new_id, template_rec) / blank_train_pax(new_id) / blank_motion(new_id, template_rec)
add_stations(d, [id..]) / add_trains(d, {new_id: 模板train_id}) 直接往 d 里追加 1:1 记录
set_money(d, x)"""
import struct,collections
from sec_sig import Rd,Wr
TOP=['tracks','stations','buildings','lines','trains','schedules','scripts','signals']
REST=['motion','station_pax','train_pax','active_tiles','accounting','simscript','tags','shell','idseq','clock','company','bank','rules','versioning','ui']
_ev={}
def _tree(body):
    from sec_emu import Emu
    from sec_tree import tree
    k=hash(bytes(body))
    if k not in _ev:
        ev,p=Emu().trace(bytes(body),230);assert p==len(body),'正文格式不对，停在 %x/%x'%(p,len(body));_ev.clear();_ev[k]=tree(ev,p)
    return _ev[k]
def split_body(body):
    t=_tree(body);M=t[3][0][3];d=collections.OrderedDict()
    for i,n in enumerate(TOP): d[n]=bytes(body[M[2*i][1]:M[2*i+1][2]])
    for n,c in zip(REST,t[3][1:]): d[n]=bytes(body[c[1]:c[2]])
    return d
def join(d): return b''.join(d[k] for k in TOP+REST)
def records(body,name):
    """name in motion/station_pax/train_pax -> {id: bytes} (有序)"""
    t=_tree(body);c=t[3][1+REST.index(name)];o=collections.OrderedDict()
    for x in c[3]:
        if isinstance(x,list): o[Rd(body,x[1]).z()]=bytes(body[x[1]:x[2]])
    return o
def pack(recs):
    w=Wr();w.v(len(recs));return bytes(w.o)+b''.join(recs)
def _z(x): w=Wr();w.z(x);return bytes(w.o)
def _v(x): w=Wr();w.v(x);return bytes(w.o)
def blank_station_pax(sid,now):
    """now=游戏 Unix 时间(头 0x14)。空候车厅、零乘客"""
    # id | Hall: vec=0,s32=0 | PaxList: 0,u64=0 | fixed_vector=0 | s32 0,s64 0,f32 0,s32 0 | s64 时间,s32 0,s32 0,s64 时间//60
    return _z(sid)+b'\0\0'+b'\0\0'+b'\0'+b'\0\0'+bytes(4)+b'\0'+_z(now)+b'\0\0'+_z(now//60)
def blank_train_pax(tid): return _z(tid)+b'\0\0'
def blank_motion(tid,body,tpl_id):
    """以 body 中列车 tpl_id(同型号同编组)的 Motion 为模板：保留 Dynamics 与散列、CarSetup 换成新车 ID，15 个 optional 状态和 Task 全清空(=未上线)。"""
    c=_tree(body)[3][1];n=next(x for x in c[3] if isinstance(x,list) and Rd(body,x[1]).z()==tpl_id)
    dyn=n[3][1];o=bytearray(_z(tid));p=dyn[1]
    for car in [x for x in dyn[3][0][3] if isinstance(x,list)]:
        f=car[3][1];assert f[4]==tpl_id;o+=body[p:f[1]]+_z(tid);p=car[3][2][1]
    h=n[3][3];hit=n[3][4];h2=n[3][5];op=n[3][6]     # s32, hitcher vec, u64, Fatal...
    assert len(n[3])==22
    o+=body[p:h[1]]+b'\0'+b'\0'+body[h2[1]:op[1]]+bytes(16)
    return bytes(o)
def add_stations(body,d,sids,now):
    r=list(records(body,'station_pax').values());d['station_pax']=pack(r+[blank_station_pax(i,now) for i in sids])
def add_trains(body,d,m):
    """m={新车ID: 模板车ID}"""
    d['motion']=pack(list(records(body,'motion').values())+[blank_motion(k,body,v) for k,v in m.items()])
    d['train_pax']=pack(list(records(body,'train_pax').values())+[blank_train_pax(k) for k in m])
def set_money(d,x): d['bank']=struct.pack('<d',x)+d['bank'][8:]
if __name__=='__main__':
    import sys
    from savefile import load,info
    for f in sys.argv[1:]:
        h,b=load(f);d=split_body(b);ok=join(d)==b
        for n in('motion','station_pax','train_pax'): ok&=pack(list(records(b,n).values()))==d[n]
        now=info(h)['time'];sp=records(b,'station_pax');mo=records(b,'motion')
        bl=sum(blank_station_pax(k,Rd(v).z() and now) [:20]==v[:20] for k,v in sp.items())
        line=['OK' if ok else 'BAD',f,'空车站记录同形 %d/%d'%(bl,len(sp))]
        if mo:   # 追加一辆假想车/站的 1:1 记录, 只验证流格式可被游戏反序列化
            t=next(reversed(mo));add_trains(b,d,{t+0x10000:t});s=next(reversed(sp));add_stations(b,d,[s+0x10000],now);b2=join(d);split_body(b2);line.append('追加后反序列化 OK')
        print(*line,flush=True)
