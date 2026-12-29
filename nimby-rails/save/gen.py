"""由线路 JSON（格式见 README）生成每条线的几何(墨卡托), 与存档无关。输出 pickle。
站台直线、折返线、道岔区之间用埃尔米特曲线重新拟合, 使节点数尽量少而偏差在容差内。"""
import json,math,pickle,sys
import numpy as np
RE=6378137.0
def merc(lat,lon): return RE*math.radians(lon), RE*math.log(math.tan(math.pi/4+math.radians(lat)/2))
def kf(y): return 1/math.cosh(y/RE)
w=lambda a:(a+math.pi)%(2*math.pi)-math.pi
PLAT={}  # 线路 ref -> 站台长度(米); 没列的用 120
DTERM=523.6; TAIL=65.0  # 墨卡托米
class Path:
    def __init__(s,P,loop):
        P=np.array(P);d=np.hypot(*np.diff(P,axis=0).T);keep=np.r_[True,d>.05];P=P[keep]
        if loop and np.hypot(*(P[0]-P[-1]))>.05: P=np.vstack([P,P[0]])
        S=np.r_[0,np.cumsum(np.hypot(*np.diff(P,axis=0).T))];s.L=S[-1];s.loop=loop
        n=int(s.L//10)+1;u=np.linspace(0,s.L,n);X=np.c_[np.interp(u,S,P[:,0]),np.interp(u,S,P[:,1])]
        g=np.exp(-.5*(np.arange(-9,10)/3.2)**2);g/=g.sum()
        if loop: Y=np.vstack([X[-10:-1],X,X[1:10]])
        else: Y=np.vstack([2*X[0]-X[9:0:-1],X,2*X[-1]-X[-2:-11:-1]])
        s.X=np.c_[np.convolve(Y[:,0],g,'valid'),np.convolve(Y[:,1],g,'valid')];s.u=u;s.S=S;s.P=P
    def at(s,q):
        if s.loop:q=q%s.L
        elif q<0 or q>s.L:
            e=0 if q<0 else s.L;t=s.tan(e);p=s.at(e);return p+t*(q-e)
        return np.array([np.interp(q,s.u,s.X[:,0]),np.interp(q,s.u,s.X[:,1])])
    def tan(s,q,h=15):
        if s.loop: a,b=s.at(q-h),s.at(q+h)
        else: a,b=s.at(max(0,q-h)),s.at(min(s.L,q+h))
        d=b-a;return d/np.hypot(*d)
def herm(p0,t0,p1,t1,n):
    L=np.hypot(*(p1-p0));u=np.linspace(0,1,n)[:,None];return (2*u**3-3*u**2+1)*p0+(u**3-2*u**2+u)*L*t0+(-2*u**3+3*u**2)*p1+(u**3-u**2)*L*t1
def dist(Q,A):
    # 点集 Q 到折线 A 的最大距离
    a=A[:-1];d=np.diff(A,axis=0);l=(d**2).sum(1)+1e-9;m=0
    for q in Q:
        u=np.clip(((q-a)*d).sum(1)/l,0,1);m=max(m,np.sqrt((((a+d*u[:,None])-q)**2).sum(1).min()))
    return m
def fit(pa,s0,p0,t0,s1,p1,t1,tol=3.0):
    """从 (p0,t0)@s0 到 (p1,t1)@s1 之间插入节点; 返回 [(s,p,t)...] 不含两端"""
    out=[];s=s0;p=p0;t=t0
    if s1-s0<120: return out
    cand=[1100,900,750,620,520,430,360,300,250,210,175,145,120,95,75]
    while True:
        rem=s1-s
        def ok(e,q,tq,tl):
            if abs(w(math.atan2(tq[1],tq[0])-math.atan2(t[1],t[0])))>.75: return False
            n=max(5,int((e-s)/25));H=herm(p,t,q,tq,n)
            A=np.array([pa.at(z) for z in np.linspace(s-20,e+20,n*2+4)]);return dist(H[1:-1],A)<tl
        if rem<1200 and (rem<130 or ok(s1,p1,t1,tol)): break
        for c in cand:
            if c>rem-70: continue
            e=s+c;q=pa.at(e);tq=pa.tan(e)
            if ok(e,q,tq,tol) or c==cand[-1]: break
        else: break
        out.append((e,q,tq));s,p,t=e,q,tq
    return out
def build(l):
    d=l['directions'][0]
    pa=Path([merc(a,b) for a,b in d['path']],l['loop'])
    raw=np.array([merc(a,b) for a,b in d['path']]);cum=np.r_[0,np.cumsum(np.hypot(*np.diff(raw,axis=0).T))]
    tags=d.get('path_tags',[])
    lay=np.zeros(len(raw),int)
    for g in tags:
        v=-1 if g.get('tunnel') else (1 if g.get('bridge') or g.get('layer',0)>0 else 0)
        lay[g['i0']:g['i1']+1]=v
    def level(s):
        s%=cum[-1] if l['loop'] else 1e12
        sm=np.linspace(s-150,s+150,13);ix=np.clip(np.searchsorted(cum,sm,side='right')-1,0,len(lay)-1);z=sorted(lay[ix]);return int(z[len(z)//2])
    st=d['stops'];H0=PLAT.get(l['ref'],120)/2
    # 站点投影到路径
    pos=[]
    prev=-1
    for q in st:
        P=np.array(merc(q['lat'],q['lon']));dd=np.hypot(*(pa.X-P).T)
        cs=np.where(pa.u>prev+80)[0] if prev>=0 else np.arange(len(pa.u))
        # 里程提示
        hint=q['dist_m']/st[-1]['dist_m']*0 if False else None
        k=cs[np.argsort(dd[cs])[:1]][0]
        # 取第一个局部最小且距离接近的
        good=cs[dd[cs]<dd[k]+30];k2=good[0]
        grp=[g for g in good if pa.u[g]-pa.u[k2]<400];k=grp[int(np.argmin(dd[grp]))]
        pos.append(pa.u[k]);prev=pa.u[k]
    N=[]  # 节点: dict(s,p,t,kind,st)
    n=len(st);info=[]
    for i,q in enumerate(st):
        y=pa.at(pos[i])[1];H=H0/kf(y);s=pos[i]
        if not l['loop']:
            if i==0: s=max(s,H*.5)
            if i==n-1: s=min(s,pa.L-H*.5)
        t=pa.at(s+H)-pa.at(s-H);t/=np.hypot(*t);c=(pa.at(s+H)+pa.at(s-H))/2*.5+pa.at(s)*.5
        info.append((s,c,t,H))
    gaps=[info[i+1][0]-info[i][0] for i in range(n-1)]
    xo=[0,0]
    if not l['loop']:
        for e in (0,1):
            s,c,t,H=info[0] if e==0 else info[-1]; sg=1 if e==0 else -1; g=gaps[0] if e==0 else gaps[-1]
            for D in (523.6,430,350,280,220,170,130):
                if g*(1 if n>2 else .5)<2*H+TAIL+D+120: continue
                q=c+sg*t*(H+TAIL+D);sf=s+sg*(H+TAIL+D);dv=np.hypot(*(pa.X-q).T).min();tq=pa.tan(sf);an=abs(w(math.atan2(tq[1],tq[0])-math.atan2(t[1],t[0])))
                if (dv<18 and an<.22) or D==130: xo[e]=float(D);break
        s,c,t,H=info[0];N.append(dict(s=s-H-TAIL,p=c-t*(H+TAIL),t=t,kind='tail',st=None))
    for i in range(n):
        s,c,t,H=info[i]
        term0=(i==0 and not l['loop']);term1=(i==n-1 and not l['loop'])
        if term1 and xo[1]:
            pass
        N.append(dict(s=s-H,p=c-t*H,t=t,kind='S1',st=i,term=term0 or term1));N.append(dict(s=s+H,p=c+t*H,t=t,kind='S2',st=i,term=term0 or term1))
        a_s,a_p,a_t=s+H,c+t*H,t
        if i==n-1 and not l['loop']: N.append(dict(s=s+H+TAIL,p=c+t*(H+TAIL),t=t,kind='tail',st=None));break
        s2,c2,tt2,H2=info[(i+1)%n]
        if i==n-1: s2+=pa.L
        b_s,b_p,b_t=s2-H2,c2-tt2*H2,tt2
        pre=[];post=[]
        if term0 and xo[0]:
            pre=[dict(s=a_s+TAIL,p=a_p+t*TAIL,t=t,kind='X0',st=None),dict(s=a_s+TAIL+xo[0],p=a_p+t*(TAIL+xo[0]),t=t,kind='far',st=None)]
            a_s,a_p=pre[-1]['s'],pre[-1]['p']
        if i==n-2 and not l['loop'] and xo[1]:
            post=[dict(s=b_s-TAIL-xo[1],p=b_p-tt2*(TAIL+xo[1]),t=tt2,kind='far',st=None),dict(s=b_s-TAIL,p=b_p-tt2*TAIL,t=tt2,kind='X1',st=None)]
            b_s,b_p=post[0]['s'],post[0]['p']
        # 直尾处偏离路径, 自路径上重新接入
        mid=[]
        if b_s-a_s>200: mid=[dict(s=x,p=p,t=t_,kind='',st=None) for x,p,t_ in fit(pa,a_s,a_p,a_t,b_s,b_p,b_t)]
        N+=pre+mid+post
    for q in N: q['lv']=level(q['s'])
    # 站台两节点同层
    for a,b in zip(N,N[1:]):
        if a['kind']=='S1': b['lv']=a['lv']=level((a['s']+b['s'])/2)
    # 端部道岔区同层
    for e in (N[:6],N[-6:]):
        if not l['loop']:
            sv=[q['lv'] for q in e if q['kind']=='S1'][0]
            for q in e:
                if q['kind'] in('tail','X0','X1','far'): q['lv']=sv
    # 切线角
    m=len(N);err=[]
    for i,q in enumerate(N):
        th=math.atan2(q['t'][1],q['t'][0]);a=N[i-1]['p'] if i or l['loop'] else None;b=N[(i+1)%m]['p'] if i<m-1 or l['loop'] else None
        h=[math.atan2(*(q['p']-a)[::-1])] if a is not None else [];h+=[math.atan2(*(b-q['p'])[::-1])] if b is not None else []
        bis=h[0]+w(h[-1]-h[0])/2 if len(h)==2 else h[0]
        q['ang']=w(th-bis);q['turn']=w(h[-1]-h[0]);err.append(abs(q['ang']))
    r=[]
    for a,b in zip(N,N[1:]): r.append(float(np.hypot(*(b['p']-a['p']))))
    # 偏差
    dev=0
    for q in N: dev=max(dev,min(np.hypot(*(pa.X-q['p']).T)) if q['kind']!='tail' else 0)
    return dict(ref=l['ref'],name=l['name'],name_en=l['name_en'],colour=l['colour'],loop=l['loop'],mode=l['mode'],stops=st,N=N,xo=xo,plat=2*H0,minseg=min(r),maxturn=max(abs(q['turn']) for q in N),maxang=max(err),dev=dev,len_km=pa.L*kf(N[0]['p'][1])/1000)
if __name__=='__main__':
    if len(sys.argv)<3: raise SystemExit('用法: python gen.py lines.json geom.pkl [要跳过的 ref ...]')
    D=json.load(open(sys.argv[1],encoding='utf8'));out=[]
    for l in D['lines']:
        if l['ref'] in sys.argv[3:]: continue
        g=build(l);out.append(g)
        print(g['ref'],'站',len(g['stops']),'节点',len(g['N']),'xo',g['xo'],'minseg %.0f maxturn %.2f maxang %.2f dev %.0f'%(g['minseg'],g['maxturn'],g['maxang'],g['dev']),'%.1fkm'%g['len_km'],'层',{v:sum(q['lv']==v for q in g['N']) for v in(-1,0,1)})
    pickle.dump(out,open(sys.argv[2],'wb'));print('total nodes',sum(len(g['N']) for g in out))
