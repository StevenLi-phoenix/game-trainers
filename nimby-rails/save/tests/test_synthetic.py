"""不需要存档和游戏的测试：外壳、信号、线路/列车/时刻表往返，安装流程，几何生成。"""
import hashlib,math,os,struct,sys,tempfile
sys.path.insert(0,os.path.join(os.path.dirname(os.path.abspath(__file__)),'..'))
import gen,install,savefile,sec_lts as s,sec_sig
def header():
    h=bytearray(savefile.HDR);h[:4]=b'NMBY';struct.pack_into('<HH',h,4,2,1);struct.pack_into('<I',h,0x10,230);return bytes(h)
def test_shell():
    body=s.enc(3)+b'\2\4\6'+s.enc(2)+bytes(range(256))*20
    with tempfile.TemporaryDirectory() as d:
        p=os.path.join(d,'a.nimbyrails5');savefile.save(p,header(),body,company='测试',money=5);h,b=savefile.load(p);i=savefile.info(h)
        assert b==body and i['company']=='测试' and i['money']==5 and i['tracks']==2
        raw=bytearray(open(p,'rb').read());raw[-1]^=1;open(p,'wb').write(raw)
        try: savefile.load(p)
        except Exception: pass
        else: raise AssertionError('损坏的存档没有被发现')
def test_signals():
    t=sec_sig.mkid(1,7,1);L=sec_sig.throat_signals(t,'exit',0)+sec_sig.throat_signals(t,'entry',3);ids=[x['id'] for x in L]
    b=sec_sig.write_signals(ids,L);assert sec_sig.read_signals(b,0)==(ids,L,len(b))
def train():
    r={}
    for n,t in s.TRAIN[1]: r[n]=[] if isinstance(t,tuple) else '' if t=='s' else 1.0 if t in 'fd' else 1
    r.update(id=s.mkid(5,0),max_speed=25.0,length=100.0);return r
def test_lines():
    T=train();st=[dict(station_id=s.mkid(2,i),back=(s.mkid(1,i),.1,-1),front=(s.mkid(1,i),.9,1),leg_len_m=1000.) for i in range(4)]
    l=s.make_line(s.mkid(4,0),s.mkid(6,0),1,'线','L','#112233',st,32,T);k,n=s.make_schedule(s.mkid(6,0),1,'线','L','#112233',l['id'],[T],40)
    assert l['loop_s']>=l['raw_loop_s'] and 604800%l['loop_s']==0 and l['stops'][-1]['dep_s']+l['stops'][0]['leg_s']==l['loop_s']
    for rd,wr,x in((s.read_lines,s.write_lines,l),(s.read_trains,s.write_trains,T),(s.read_schedules,s.write_schedules,k)):
        b=wr([x['id']],[x]);a,R,e=rd(b,0);assert e==len(b) and R==[x] and wr(a,R)==b
def test_install():
    with tempfile.TemporaryDirectory() as d:
        a,n=os.path.join(d,'x.nimbyrails5'),os.path.join(d,'new.nimbyrails5');body=s.enc(0)+s.enc(0)
        savefile.save(a,header(),body+b'old');savefile.save(n,header(),body+b'new');old=open(a,'rb').read()
        try: install.install(a,n,'0'*64)
        except SystemExit: pass
        else: raise AssertionError('底档不符时应当拒绝')
        assert open(a,'rb').read()==old
        bak=install.install(a,n,hashlib.sha256(old).hexdigest());assert open(bak,'rb').read()==old and open(a,'rb').read()==open(n,'rb').read()
def test_geometry():
    path=[[40+.004*math.sin(i/12),116+i*.0006] for i in range(120)];st=[dict(name='站%d'%i,lat=path[j][0],lon=path[j][1],dist_m=i) for i,j in enumerate((5,40,80,114))]
    g=gen.build(dict(ref='1',name='一',name_en='1',colour='#000000',loop=False,mode='subway',directions=[dict(path=path,stops=st,path_tags=[dict(i0=0,i1=119,tunnel=True)])]))
    assert sum(q['kind']=='S1' for q in g['N'])==4 and all(q['lv']==-1 for q in g['N']) and g['dev']<40 and len(g['N'])<120
if __name__=='__main__':
    for k,f in list(globals().items()):
        if k.startswith('test_'): f();print('ok',k)
