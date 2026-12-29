"""NIMBY Rails 存档(文件版本 230) 线路 / 列车 / 时刻表 / 脚本 四段读写。"""
import struct
class Rd:
    __slots__=('b','p')
    def __init__(s,b,p=0): s.b=b;s.p=p
    def v(s):
        r=0;sh=0
        while 1:
            c=s.b[s.p];s.p+=1;r|=(c&127)<<sh;sh+=7
            if c<128:return r
    def raw(s,n): s.p+=n;return bytes(s.b[s.p-n:s.p])
def enc(v):
    o=bytearray()
    while 1:
        c=v&127;v>>=7
        if v:o.append(c|128)
        else:o.append(c);return bytes(o)
def zz(v): return (v>>1)^-(v&1)
def uz(v): return (v<<1) if v>=0 else ((-v<<1)-1)
def mkid(t,i,g=1): return t<<49|i<<17|g<<1
def idf(v): return (v>>49,(v&((1<<49)-1))>>17,(v&0x1ffff)>>1) if v else (0,0,0)
def idstr(v): a=idf(v);return '%d:%d.%d'%a if v and v>>56==0 and v>1<<40 else str(v)

# ---- 编解码: spec = [(字段名, 类型)], 类型: v/z/f/d/s/bN, ('L',T)列表, ('M',K,V)映射, ('S',spec)结构
def rd(r,t):
    if t.__class__ is str:
        if t=='v': return r.v()
        if t=='z': return zz(r.v())
        if t=='i': return struct.unpack('b',r.raw(1))[0]
        if t=='f': return struct.unpack('<f',r.raw(4))[0]
        if t=='d': return struct.unpack('<d',r.raw(8))[0]
        if t=='s': return r.raw(r.v()).decode('utf8','surrogateescape')
        return r.raw(int(t[1:]))
    k=t[0]
    if k=='L': return [rd(r,t[1]) for _ in range(r.v())]
    if k=='M': return [(rd(r,t[1]),rd(r,t[2])) for _ in range(r.v())]
    if k=='O': return rd(r,t[1]) if r.v() else None
    if k=='A': return [rd(r,t[2]) for _ in range(t[1])]
    return {n:rd(r,x) for n,x in t[1]}
def wr(o,t,x):
    if t.__class__ is str:
        if t=='v': o+=enc(x)
        elif t=='z': o+=enc(uz(x))
        elif t=='i': o+=struct.pack('b',x)
        elif t=='f': o+=struct.pack('<f',x)
        elif t=='d': o+=struct.pack('<d',x)
        elif t=='s': x=x.encode('utf8','surrogateescape');o+=enc(len(x));o+=x
        else:
            assert len(x)==int(t[1:]);o+=x
        return
    k=t[0]
    if k=='L':
        o+=enc(len(x))
        for y in x: wr(o,t[1],y)
    elif k=='M':
        o+=enc(len(x))
        for a,b in x: wr(o,t[1],a);wr(o,t[2],b)
    elif k=='O':
        o+=enc(x is not None)
        if x is not None: wr(o,t[1],x)
    elif k=='A':
        assert len(x)==t[1]
        for y in x: wr(o,t[2],y)
    else:
        for n,y in t[1]: wr(o,y,x[n])

POS=('S',[('track','v'),('t','d'),('dir','i'),('side','i')])
SPOS=('S',[('back',POS),('front',POS),('len','f'),('u1','v'),('u2','v')])
STOP=('S',[('pos',SPOS),('idx','z'),('u3','v'),('leg_s','z'),('arr_s','z'),('dep_s','z'),('pad_s','z'),('leg_m','f'),('cruise_kmh','f'),
 ('u4','v'),('u5','f'),('u6','v'),('u7','v'),('u8','v'),('dwell_s','z'),('u9','v'),('alts',('L',SPOS)),('id','z'),('station','v'),
 ('board','v'),('leave','v'),('u10','v'),('u11','v')])
LINE=('S',[('id','v'),('day','z'),('h1','v'),('h2','v'),('h3','v'),('sched','v'),('name','s'),('code','s'),('h4','v'),('colour','v'),
 ('g0','v'),('g1','v'),('g2','v'),('g3','v'),('g4','v'),('g5','v'),('g6','v'),('g7','v'),('state','z'),('g9','v'),('service','z'),('g11','v'),('g12','v'),('g13','v'),('stops',('L',STOP)),('t1','v'),('t2','v'),('raw_loop_s','z'),('raw_last_dep_s','z'),('loop_s','z'),('last_dep_s','z'),('t3','v'),
 ('dist_m','d'),('x0','d'),('y0','d'),('w','d'),('h','d'),('base_fare','d'),('km_fare','d'),
 ('f1','v'),('f2','v'),('has_timing','v'),('f4','v'),('cruise_kmh','f'),('has_acc','v'),('max_acc','f'),('has_brk','v'),('max_brk','f'),
 ('ref_train','v'),('dwell_s','z'),('period_s','z'),('t4','v'),('tz_s','z'),('t5','v'),('t6','v'),
 ('station_stops',('M','v',('L','z'))),('stop_index',('M','z','z')),('t7','v')])
def table_r(b,p,spec):
    r=Rd(b,p);slots=[r.v() for _ in range(r.v())];n=r.v()
    return slots,[rd(r,spec) for _ in range(n)],r.p
def table_w(slots,recs,spec):
    o=bytearray(enc(len(slots)))
    for s in slots:o+=enc(s)
    o+=enc(len(recs))
    for x in recs: wr(o,spec,x)
    return bytes(o)
def read_lines(b,p): return table_r(b,p,LINE)
def write_lines(s,r): return table_w(s,r,LINE)

CAR=('S',[('kind','v'),('c1','f'),('col1','v'),('col2','v'),('flip','v'),('c2','v'),('c3','v'),('c4','i')])
TRAIN=('S',[('id','v'),('day','z'),('name','s'),('code','s'),('kind','v'),('a1','v'),('comp',('L','z')),('a6','v'),
 ('tags',('L','z')),('a7','v'),('a8','v'),('cars',('L',CAR)),('a9','v'),
 ('max_speed','f'),('max_acc','f'),('max_brk','f'),('max_ebrk','f'),('tractive_n','f'),('power_w','f'),('mass_kg','f'),('length','f'),('width','f'),
 ('pax','z'),('price','z'),('cost_km','d'),('cost_2','d'),('cost_3','d'),('look','v'),('col1','v'),('col2','v'),('b1','v'),('b2','v')])
ORDER=('S',[('start_s','z'),('o1','z'),('o2','z'),('repeat','z'),('line','v'),('o3','v'),('o4','v'),('o5','v'),('o6','v'),('o7','v'),('o8','v'),('o9','v'),('o10','v')])
OLIST=('S',[('id','z'),('name','s'),('orders',('L',ORDER))])
GROUP=('S',[('mode','z'),('interval_s','z'),('duration_s','z'),('line','v')])
INST=('S',[('id','z'),('olist','z'),('zeros','b33')])
SHIFT=('S',[('id','z'),('s1','v'),('name','s'),('s2','v'),('s3','v'),('insts',('M','z',INST))])
SCHED=('S',[('id','v'),('day','z'),('name','s'),('code','s'),('colour','v'),('h1','v'),('h2','v'),('h3','v'),('line','v'),('h4','v'),('h5','v'),
 ('olists',('M','z',OLIST)),('groups',('A',10,GROUP)),('shifts',('M','z',SHIFT)),('shift_order',('L','z')),
 ('trains',('L','v')),('trains2',('L','v')),('train_shift',('M','v','z')),('shift_train',('M','z','v')),('e1','v')])
def read_trains(b,p): return table_r(b,p,TRAIN)
def write_trains(s,r): return table_w(s,r,TRAIN)
def read_schedules(b,p): return table_r(b,p,SCHED)
def write_schedules(s,r): return table_w(s,r,SCHED)
SCRIPT=('S',[('id','v'),('name','s'),('e0','v'),('source','s'),('hash','v'),('structs',('L','s')),('e1','v')])
def read_scripts(b,p): return table_r(b,p,SCRIPT)
def write_scripts(s,r): return table_w(s,r,SCRIPT)

# ---- 信号表之后按列车计数的两段: Motion(仿真状态) 与 TRAINPAX(车上乘客), 顺序与列车表一致
DYN=[(n,t) for n,t in TRAIN[1] if n in('max_speed','max_acc','max_brk','max_ebrk','tractive_n','power_w','mass_kg','length','width','pax','price','cost_km','cost_2','cost_3')]
PAXG=('S',[('from_st','v'),('to_st','v'),('epoch','z'),('n','v'),('f','f'),('next_st','v')])
TPAX=('S',[('id','v'),('at',('M','v',('L',PAXG))),('total','v')])
MCAR=('S',[('kind','v'),('train','v'),('idx','v'),('z1','v'),('z2','v'),('col1','v'),('col2','v'),('flip','v'),('c2','v'),('c3','v'),('c4','i')])
MHEAD=('S',[('id','v'),('cars',('L',MCAR)),('a9','v')]+DYN+[('look_now','v'),('look','v')])
def make_motion(t):
    """停在库里(未上线)的列车的 Motion 记录, 与游戏新购列车写出的字节一致。t=列车记录"""
    x=dict(t,look_now=t['look'],cars=[dict(kind=c['kind'],train=t['id'],idx=i,z1=0,z2=0,col1=c['col1'],col2=c['col2'],flip=c['flip'],c2=c['c2'],c3=c['c3'],c4=c['c4']) for i,c in enumerate(t['cars'])])
    o=bytearray();wr(o,MHEAD,x);return bytes(o)+b'\0'*19
def make_tpax(t): return enc(t['id'])+b'\0\0'
def make_station_state(station_id): return enc(station_id)+b'\0'*16
def find_runtime(b,after_signals,trains,stations):
    """在信号记录之后定位三段(按出现顺序): 返回 dict(motion=(计数处,记录起,记录止), station=(…), tpax=(…))
    trains/stations = 各表现存 id 列表(按表顺序)。"""
    nt,ns=enc(len(trains)),enc(len(stations))
    if trains:
        c0=trains[0];m=b.index(nt+enc(c0),after_signals)
    s=b.index(ns+enc(stations[0])+b'\0',m if trains else after_signals)
    if not trains: m=s-1;assert b[m]==0
    p=s+1;last=b.index(enc(stations[-1]),s)
    if not trains: return dict(motion=(m,m+1,s),station=(s,s+len(ns),None),tpax=None)
    q=s
    while 1:
        q=b.index(nt+enc(trains[0]),q+1);r=Rd(b,q);r.v()
        try:
            T=[rd(r,TPAX) for _ in trains]
            if [x['id'] for x in T]==list(trains): break
        except Exception: pass
    return dict(motion=(m,m+len(nt),s),station=(s,s+len(ns),q),tpax=(q,q+len(nt),r.p))
def is_free(v): return v>>49==0
def free_slot(i): return ((~i)&0xffffffff)<<17|0x1fffd
def alloc_id(slots,typ):
    """在槽表里占一个新 ID(先用空槽, 代数取 2; 没有就追加, 代数 1), 直接改 slots。"""
    for i,v in enumerate(slots):
        if is_free(v): slots[i]=mkid(typ,i,2);return slots[i]
    slots.append(mkid(typ,len(slots),1));return slots[-1]
def find_table(b,typ,end=None):
    """按 ID 形状找 slotmap 表起点"""
    import re
    for m in re.finditer(rb'[\x80-\xfe]\x80\x80\x80\x80\x80\x80'+bytes([typ]),b if end is None else b[:end]):
        for k in(1,2,3):
            if m.start()<k: continue
            r=Rd(b,m.start()-k)
            try:
                n=r.v()
                if r.p!=m.start() or n<1: continue
                ids=[r.v() for _ in range(n)]
                if not all(v==free_slot(i) or idf(v)[:2]==(typ,i) for i,v in enumerate(ids)): continue
                live=[v for v in ids if not is_free(v)]
                if r.v()==len(live) and r.v()==live[0]: return m.start()-k,ids
            except IndexError: pass
    return None,[]

# ================= 构造函数 =================
FIRST_LOCAL_ID=32
def next_local_id(lines,scheds):
    """stop / order-list / shift / shift-instance 共用一个全局序号; 新对象从最大值+1 连续取。"""
    m=[s['id'] for l in lines for s in l['stops']]
    for c in scheds:
        m+=[k for k,_ in c['olists']]+[k for k,_ in c['shifts']]+[k for _,x in c['shifts'] for k,_ in x['insts']]
    return max(m,default=FIRST_LOCAL_ID-1)+1
def abgr(rgb,a=255):
    """rgb: '#c23a30' / 0xRRGGBB / (r,g,b)"""
    if isinstance(rgb,str): rgb=int(rgb.lstrip('#'),16)
    r,g,b=rgb if isinstance(rgb,(tuple,list)) else (rgb>>16&255,rgb>>8&255,rgb&255)
    return a<<24|b<<16|g<<8|r
def _cl(t): return min(max(t,.001),.999)
def platform_pos(track_a,len_a,track_b=None,len_b=None,d=1,train_len=119.0,center=.5):
    """算停车点。站台中心 = A 的 t=1 端与 B 的 t=0 端相接处(A.next==B); 只有一段轨道时 center 是中心的 t。
    d=+1 沿 t 增大方向行驶, d=-1 反向。返回 (back,front), 元素=(track,t,dir)。"""
    h=train_len/2
    if track_b is None: lo=(track_a,_cl(center-h/len_a));hi=(track_a,_cl(center+h/len_a))
    else: lo=(track_a,_cl(1-h/len_a));hi=(track_b,_cl(h/len_b))
    return ((*lo,-1),(*hi,1)) if d>0 else ((*hi,1),(*lo,-1))
def est_leg_s(dist_m,vmax_kmh=80,a=1.0,b=1.0,extra=7):
    v=vmax_kmh/3.6
    t=dist_m/v+v/2/a+v/2/b if dist_m>=v*v/2/a+v*v/2/b else (2*dist_m*(a+b)/(a*b))**.5
    return round(t+extra) if dist_m>0 else 0
def fit_period(raw_s):
    """自动时长: 取 >=raw 的最小 604800(一周)约数"""
    c=max(raw_s,1)
    while 604800%c: c+=1
    return c
def _spos(back,front,ln):
    f=lambda p:dict(track=p[0],t=float(p[1]),dir=p[2],side=front[2])
    return dict(back=f(back),front=f(front),len=ln,u1=1,u2=1)
def make_line(id,sched_id,day,name,code,colour_rgb,stops,first_id,ref_train=None,dwell_s=30,vmax_kmh=80,a=1.0,b=1.0,
              base_fare=10.0,km_fare=2.0,tz_s=28800,rect=None,service=1):
    """stops: 按行驶顺序一整圈的停站列表(往返线=去程全站+回程中间站, 见 round_trip; 环线=每站一次, 内外环各建一条线)。
    每项 dict: station_id, back=(track,t,dir), front=(track,t,dir) (platform_pos 的返回值),
      leg_len_m = 从【上一站】到【本站】的轨道长度(第 0 项=最后一站绕回第 0 站), 可选 leg_s / dwell_s / alts=[(back,front),..]
    first_id: 第一个 stop 的全局序号, 占用 first_id..first_id+len(stops)-1。
    ref_train: 列车记录 dict(参考列车); None = 不带时间的线路(游戏自己也会写出这种状态, 需在游戏里选参考列车后才有时刻)。"""
    n=len(stops);T=ref_train;ln=T['length'] if T else 100.0
    cr=float(int(T['max_speed']*3.6*.9+1e-3)) if T else 0.0  # 自动巡航速度 = floor(列车最高速*0.9)
    S=[]
    for i,s in enumerate(stops):
        dw=s.get('dwell_s',dwell_s);d=float(s['leg_len_m'])
        S.append(dict(pos=_spos(s['back'],s['front'],ln),idx=i,u3=1,leg_s=(s.get('leg_s') or est_leg_s(d,vmax_kmh,a,b)) if T else 0,
          arr_s=0,dep_s=0,pad_s=0,leg_m=d,cruise_kmh=cr,u4=0,u5=0.0,u6=0,u7=0,u8=0,dwell_s=dw,u9=0,
          alts=[_spos(x,y,ln) for x,y in s.get('alts',[])],id=first_id+i,station=s['station_id'],board=1,leave=1,u10=0,u11=0))
    raw=loop=wrap=0
    if T:
        wrap=S[0]['leg_s'];raw=sum(s['leg_s']+s['dwell_s'] for s in S);loop=fit_period(raw);q,m=divmod(loop-raw,n);t=0
        for i,s in enumerate(S):
            if i: t+=s['leg_s']
            s['arr_s']=t;s['pad_s']=q+(i<m);t+=s['dwell_s']+s['pad_s'];s['dep_s']=t
    st={}
    for i,s in enumerate(S): st.setdefault(s['station'],[]).append(i)
    x0,y0,x1,y1=rect or (0.,0.,0.,0.)
    return dict(id=id,day=day,h1=0,h2=0,h3=0,sched=sched_id,name=name,code=code,h4=0,colour=abgr(colour_rgb),
      g0=1,g1=0,g2=1,g3=0,g4=0,g5=0,g6=0,g7=0,state=2 if T else 0,g9=2,service=service,g11=2,g12=0,g13=0,stops=S,t1=0,t2=0,
      raw_loop_s=raw,raw_last_dep_s=raw-wrap,loop_s=loop,last_dep_s=loop-wrap,t3=0,dist_m=float(sum(s['leg_m'] for s in S)),
      x0=float(x0),y0=float(y0),w=float(x1-x0),h=float(y1-y0),base_fare=float(base_fare),km_fare=float(km_fare),
      f1=1,f2=1,has_timing=1 if T else 0,f4=1,cruise_kmh=cr,has_acc=1,max_acc=T['max_acc'] if T else 1.0,has_brk=1,max_brk=T['max_brk'] if T else 1.0,
      ref_train=T['id'] if T else 0,dwell_s=dwell_s,period_s=21600,t4=0,tz_s=tz_s,t5=0,t6=0,
      station_stops=list(st.items()),stop_index=[(s['id'],s['idx']) for s in S],t7=0)
def round_trip(out,back):
    """去程全站 + 回程(含两端)列表 → 一圈: 两端各出现一次"""
    return out+back[1:-1]
def make_train(id,day,name,code,template):
    """克隆列车; 列车记录里没有线路/时刻表引用, 归属只写在时刻表的 shift 里。"""
    import copy
    x=copy.deepcopy(template);x.update(id=id,day=day,name=name,code=code);return x
def make_schedule(id,day,name,code,colour_rgb,line_id,trains,first_id,olist_id=None):
    """线路的自动时刻表: 06:00 起整天循环, 各列车由 Group 0 的“Evenly over line duration”自动均匀错开。
    trains=列车记录列表(可空)。olist_id 默认取 first_id, 之后每列车占 2 个序号(shift, instance)。返回 (记录, 下一个可用序号)"""
    k=first_id
    if olist_id is None: olist_id=k;k+=1
    orders=[dict(start_s=21600,o1=1,o2=0,repeat=100000,line=line_id,o3=0,o4=1,o5=2,o6=1,o7=1,o8=1,o9=0,o10=0)] if trains else []
    sh=[];ts=[]
    for t in trains:
        sh.append((k,dict(id=k,s1=0,name=t['name'],s2=1,s3=0,insts=[(k+1,dict(id=k+1,olist=olist_id,zeros=b'\0'*33))])));ts.append((t['id'],k));k+=2
    g=[dict(mode=0,interval_s=0,duration_s=0,line=0) for _ in range(10)]
    if trains: g[0].update(mode=2,line=line_id)
    return dict(id=id,day=day,name=name,code=code,colour=abgr(colour_rgb),h1=1,h2=0,h3=2,line=line_id,h4=12,h5=0,
      olists=[(olist_id,dict(id=olist_id,name='Default',orders=orders))],groups=g,shifts=sh,shift_order=[a for a,_ in sh],
      trains=[t for t,_ in ts],trains2=[t for t,_ in ts],train_shift=ts,shift_train=[(b,a) for a,b in ts],e1=0),k
def patch_runtime(b,rt,n_trains,n_stations,new_trains=(),new_stations=()):
    """重写信号表之后的 Motion / 车站状态 / 车上乘客 三段并补新对象。
    b=原文件; rt=find_runtime(...); n_*=原数量; 返回从 Motion 计数处到文件尾的新字节(接在新信号表后面)。"""
    m,s,q=rt['motion'],rt['station'],rt['tpax']
    if q is None: raise ValueError('原存档没有列车, 未支持')
    return b''.join([enc(n_trains+len(new_trains)),b[m[1]:m[2]],*map(make_motion,new_trains),
      enc(n_stations+len(new_stations)),b[s[1]:s[2]],*map(make_station_state,new_stations),
      enc(n_trains+len(new_trains)),b[q[1]:q[2]],*map(make_tpax,new_trains),b[q[2]:]])

# ================= 字段说明 =================
# 玩家输入: 线路 name/code/colour/base_fare/km_fare/dwell_s/service/tz_s/ref_train; 站序 station+pos.track+dir+side, dwell_s, alts, board/leave。
# 游戏缓存(换参考列车/改线时由游戏重算): pos.*.t 与 pos.len(随参考列车长度变: 同一站 100 m 车 t=.1642, 119 m 车 t=.0054)、
#   leg_s/arr_s/dep_s/pad_s/cruise_kmh、leg_m、raw_loop_s/raw_last_dep_s/loop_s/last_dep_s、dist_m、x0/y0/w/h(包围盒,左下角+宽高)、
#   state(2=时刻已算,0=未算)、has_timing、max_acc/max_brk、station_stops、stop_index。
# 时刻规则(两份存档 38 条线全部验证): arr[0]=0; dep=arr+dwell+pad; arr[i]=dep[i-1]+leg[i]; leg[0] 是末站绕回首站;
#   raw=Σ(leg+dwell); loop=>=raw 的最小 604800 约数; pad=(loop-raw) 均分, 余数从第 0 站起每站 +1; cruise=floor(列车最高速*0.9 km/h)。
# service: 1=客运 0=仅技术(车厂线)。u5: 只有个别站是 1.0, 含义不明, 写 0。
# 可留 0 的字段: 游戏在“没有参考列车”的线路里自己就写 state=0、has_timing=0、cruise=0、全部时刻=0、ref_train=0, 所以这是合法状态;
#   此时玩家在线路编辑器选一次参考列车即触发重算。rect 留 0 与 leg_m 留 0 的加载效果未经游戏验证, 建议照实填。
# TRAIN: comp=各编组单元重复次数; pax=总定员; tractive_n/power_w/mass_kg; look=涂装/配置散列; 动力学 14 项由车型得出, 克隆时原样保留。
# SCHED: 每条线一张自动时刻表(线路.sched <-> 时刻表.line); groups[0].mode=2 = Evenly over line duration, 列车均匀错开由游戏运行时计算。
