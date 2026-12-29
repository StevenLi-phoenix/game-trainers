"""备份原档并写入新档。只有当原档仍与构建时的底档一致才写。
用法: python install.py <游戏存档目录里的原档> <新档> <底档 sha256>   （先退出游戏或回主菜单）"""
import sys,os,shutil,hashlib,time,savefile
def sha(p):
    with open(p,'rb') as f:return hashlib.sha256(f.read()).hexdigest()
def install(src,new,base_sha):
    if sha(src)!=base_sha: raise SystemExit('原档在构建后又变了, 需重新合并')
    savefile.load(new)  # 魔数/头版本/sha256/长度不对就在这里停下
    D,name=os.path.split(os.path.abspath(src));stem=os.path.splitext(name)[0]
    auto=[f for f in os.listdir(D) if f.startswith(stem+' Autosave') and os.path.getmtime(os.path.join(D,f))>os.path.getmtime(src)]
    if auto: print('注意, 这些自动存档比原档新:',auto)
    bak=os.path.join(D,'.'+name+'.bak.'+time.strftime('%Y%m%d%H%M%S'));shutil.copy2(src,bak)
    if sha(bak)!=base_sha: raise SystemExit('备份校验失败, 未写入')
    print('备份',bak);tmp=src+'.tmp';shutil.copyfile(new,tmp)
    if sha(tmp)!=sha(new): raise SystemExit('临时文件校验失败, 未写入')
    os.replace(tmp,src);h,_=savefile.load(src);print('已写入',src,savefile.info(h));return bak
if __name__=='__main__':
    if len(sys.argv)!=4: raise SystemExit(__doc__)
    install(*sys.argv[1:])
