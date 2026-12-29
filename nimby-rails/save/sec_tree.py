"""把 sec_emu 事件流变成树；打印顶层段边界 / 类型 schema"""
import pickle,sys,re
def short(n):
    m=re.search(r'\?visit@(.*?)@serde',n)
    if n.startswith('??$visit@') or n.startswith('?visit@'):
        k=re.findall(r'\?\$(vector_map|vector_set|vector|hash_map|hash_set|hash_multimap|array|fixed_vector|basic_string|optional|pair|bitset|ring_buffer|unique_ptr)@',n);e=re.findall(r'[UW]4?(\w+)@',n);
        return '<'+(k[0] if k else n[:60])+':'+(e[0] if e else re.sub(r'.*visit@','',n)[:12])+'>'
    return n
def tree(ev,end):
    root=['ROOT',0,end,[]];st=[root]
    for e in ev:
        if e[0]=='B':
            n=[short(e[2]),e[1],None,[]];st[-1][3].append(n);st.append(n)
        elif e[0]=='E': st.pop()[2]=e[1]
        else: st[-1][3].append(e)
    return root
def show(n,d,maxd,maxc,b=None):
    print('  '*d+f'{n[1]:x}-{n[2]:x} {n[0]} ({len(n[3])})')
    if d>=maxd:return
    for i,c in enumerate(n[3][:maxc]):
        if isinstance(c,list): show(c,d+1,maxd,maxc)
        else: print('  '*(d+1)+f'{c[1]:x} {c[3]}{c[2]*8}={c[4]} @{c[5]:x}')
    if len(n[3])>maxc:print('  '*(d+1)+'...')
if __name__=='__main__':
    ev=pickle.load(open(sys.argv[1],'rb'));t=tree(ev,0);
    show(t,0,int(sys.argv[2]),int(sys.argv[3]))
