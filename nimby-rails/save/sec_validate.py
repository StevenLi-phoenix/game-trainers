"""离线校验：在 unicorn 里跑游戏自己的 反序列化(0x4b6700) + scrub/建库/校验(0x4a8980 前半段)。
用法: python sec_validate.py <存档.nimbyrails5 或 正文.bin> ；打印游戏内部的 "invalid track ..." 诊断，最后 PASS/FAIL。
validate(body, ver=230) -> (ok, messages)"""
import sys,struct,time
from sec_emu import *
class Val(Emu):
    def __init__(s,verbose=False):
        super().__init__();s.msg=[];s.cur='';u=s.u;s.verbose=verbose;s.passed=None
        for rva in(0x2ccc90,0x2cce70): u.mem_write(s.B+rva,b'\xc3')
        u.mem_write(s.B+0x2d82e0,b'\x48\x89\xd0\xc3')  # tr(key,default)->default
        u.mem_write(s.B+0x489ad0,b'\xc3')  # 从磁盘重载 mod 资源，校验不需要
        u.mem_write(s.B+0x491b50,b'\xc3')  # 编译脚本，跳过
        u.hook_add(UC_HOOK_CODE,s.h_str,begin=s.B+0x2ccc90,end=s.B+0x2ccc90)
        u.hook_add(UC_HOOK_CODE,s.h_pass,begin=s.B+0x4a9272,end=s.B+0x4a9272)
        for a in(0x4a923b,0x4a9c2a): u.hook_add(UC_HOOK_CODE,s.h_fail,begin=s.B+a,end=s.B+a)
        inv={}
        for a,(n) in s.names.items(): inv.setdefault(n,a)
        s.oint=struct.unpack('<Q',u.mem_read(s.B+0x9ab630,8))[0];s.ou=struct.unpack('<Q',u.mem_read(s.B+0x9ab638,8))[0];s.endl=struct.unpack('<Q',u.mem_read(s.B+0x9ab5e8,8))[0]
        u.hook_add(UC_HOOK_CODE,s.h_io,begin=s.stub+0x1000,end=s.stub+0x7ffff)
    def h_str(s,u,a,n,_):
        s.cur+=s.cstr(s.r(UC_X86_REG_RDX));u.reg_write(UC_X86_REG_RAX,s.r(UC_X86_REG_RCX))
    def h_io(s,u,a,n,_):
        if a in(s.oint,s.ou):
            v=s.r(UC_X86_REG_RDX)
            if v>>63:v-=1<<64
            t=v>>48;s.cur+=f'{v}[type{t} idx{(v>>16)&0xffffffff} gen{v&0xffff}]' if 0<t<20 else str(v)
        elif a==s.endl: s.msg.append(s.cur);s.cur='';
    def h_pass(s,u,*_):
        s.passed=True
        if not s.full: u.emu_stop()
    def h_fail(s,u,a,*_): s.passed=False;s.msg.append('FAIL at %x'%(a-s.B));u.emu_stop()
    tmo=9000
    def alive(s,off,esz):
        u=s.u;q=lambda a,f='<Q':struct.unpack(f,u.mem_read(a,struct.calcsize(f)))[0]
        v=q(s.db+0x428)+off;n=q(v+8,'<I');a,e=q(v+0x18),q(v+0x20);o=[]
        for p in range(a,e,8):
            blk=q(p)
            if not blk:continue
            for i in range(n):
                d=q(blk+i*esz)
                if d>>48 not in(0,0xffff):o.append(d)
        return o
    def links(s):
        u=s.u;q=lambda a,f='<Q':struct.unpack(f,u.mem_read(a,struct.calcsize(f)))[0]
        v=q(s.db+0x428);n=q(v+8,'<I');o={}
        for p in range(q(v+0x18),q(v+0x20),8):
            blk=q(p)
            if not blk:continue
            for i in range(n):
                m=bytes(u.mem_read(blk+i*0x4e8,0xd8));d,a,b_=struct.unpack_from('<QQQ',m)
                if d>>48==1:o[d]=(a,b_,*struct.unpack_from('<dd',m,0x30),struct.unpack_from('<Q',m,0xd0)[0])
        return o
    def diff(s,body):
        """对比输入正文与 scrub 后数据库：轨道增删、prev/next/坐标/站 被改动者"""
        from trk import track,R
        r=R(body);n=r.v();[r.v() for _ in range(n)];k=r.v();T={}
        for _ in range(k):
            t=track(r);T[t['id']>>1]=(t['a']>>1,t['b']>>1,t['x'],t['y'],t['st']>>1)
        D=s.links();g=lambda x:(x>>16)&0xffffffff
        out=['轨道被删 %d'%g(x) for x in T if x not in D]+['轨道被新增 %d'%g(x) for x in D if x not in T]
        for x in T:
            if x in D and D[x]!=T[x]: out.append('轨道 %d 被改: prev %d->%d next %d->%d st %d->%d xy %s'%(g(x),g(T[x][0]),g(D[x][0]),g(T[x][1]),g(D[x][1]),g(T[x][4]),g(D[x][4]),'同' if D[x][2:4]==T[x][2:4] else (T[x][2:4],D[x][2:4])))
        return out
    full=False
    def survivors(s): return {'track':s.alive(0,0x4e8),'station':s.alive(0x80,0x3e8),'building':s.alive(0x100,0xe8),'signal':s.alive(0x380,0xc8)}
    def bt(s): return [hex(x-s.B) for x in struct.unpack('<3000Q',s.u.mem_read(s.r(UC_X86_REG_RSP),24000)) if s.B+0x1000<x<s.B+0x9aa000 and s.img[x-s.B-5]==0xe8][:60]
    def run(s,body,ver=230):
        s.trace(body,ver);assert s.p==len(body),('反序列化未到结尾',hex(s.p),hex(len(body)))
        u=s.u;g=s.game;s.db=db=s.alloc(0x15a0);u.mem_write(db,bytes(0x15a0));s.call(0x4876c0,db)
        s.sim=sim=s.alloc(0x2520);u.mem_write(sim,bytes(0x2520));s.call(0x477800,sim)
        res=s.alloc(0x100);prog=s.alloc(0x100);u.mem_write(prog,bytes(0x100));u.mem_write(prog+0x18,struct.pack('<Q',0xf));u.mem_write(prog+0x20+0x4c,struct.pack('<I',0));w=s.alloc(0x1000);u.mem_write(w,bytes(0x1000))
        sp=s.STK+0x3f00000;end=s.stub+0x90000
        u.mem_write(sp,struct.pack('<Q',end)+bytes(0x20)+struct.pack('<QQQ',ver,g,prog))
        u.reg_write(UC_X86_REG_RSP,sp)
        for r,v in zip((UC_X86_REG_RCX,UC_X86_REG_RDX,UC_X86_REG_R8,UC_X86_REG_R9),(res,db,sim,w)):u.reg_write(r,v)
        try: u.emu_start(s.B+0x4a8980,end,timeout=s.tmo*1000000)
        except Exception as e:
            rip=s.r(UC_X86_REG_RIP)-s.B
            print('CRASH',repr(e),hex(rip),'stack',s.bt());s.passed=False
        if s.passed is None: print('STOPPED at',hex(s.r(UC_X86_REG_RIP)-s.B),s.bt())
        return s.passed,s.msg
def validate(body,ver=230): return Val().run(bytes(body),ver)
if __name__=='__main__':
    from savefile import load,info
    f=sys.argv[1];t0=time.time()
    if f.endswith('.bin'): b=open(f,'rb').read();v=230
    else: h,b=load(f);v=info(h)['save_ver']
    V=Val();ok,m=V.run(b,v)
    if ok:
        print('建库后存活:',{k:len(x) for k,x in V.survivors().items()});d=V.diff(b);print('scrub 改动 %d 处'%len(d));[print('  ',x) for x in d[:60]]
    for x in m[:80]:print(x)
    print('PASS' if ok else 'FAIL',len(m),'messages','%.1fs'%(time.time()-t0))
