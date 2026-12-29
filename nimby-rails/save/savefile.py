"""NIMBY Rails 5.0 存档(.nimbyrails5) 读写外壳：头 0x564 字节 + 单个 zstd 帧。
load(path) -> (header_bytes, body_bytes)
save(path, header_bytes, body_bytes, counts=None, timestamp=None, money=None, company=None, bounds=None)
  counts: dict，键 tracks/buildings/stations/lines/trains 任意子集；只影响存档列表预览，不影响加载。
         tracks 缺省时自动取 body 里的轨道实际记录数。
重算: 0x53c sha256(压缩帧)、0x55c 解压长度、计数；其余头字段原样保留。
"""
import struct,hashlib,os,sys,zstandard
HDR=0x564
CNT={'tracks':0x24,'buildings':0x28,'stations':0x2c,'trains':0x30,'lines':0x34}
def _varint(b,p=0):
    r=s=0
    while 1:
        c=b[p];p+=1;r|=(c&127)<<s;s+=7
        if c<128:return r,p
def live_count(b,p=0):  # slotmap: 槽数, ID*, 实际记录数
    n,p=_varint(b,p)
    for _ in range(n): _,p=_varint(b,p)
    return _varint(b,p)[0]
def info(h):
    g=lambda f,o:struct.unpack_from(f,h,o)
    return {'magic':h[:4],'hdr_ver':g('<H',4)[0],'game':g('<3HI',6),'save_ver':g('<I',0x10)[0],'time':g('<q',0x14)[0],
      'money':g('<q',0x1c)[0],**{k:g('<I',o)[0] for k,o in CNT.items()},'extent':g('<4i',0x38),'view':g('<4i',0x48),
      'company':h[0x58:0xd8].split(b'\0')[0].decode('utf8','replace'),'game_id':h[0x4d8:0x4f8].hex(),'prev_id':h[0x4f8:0x518].hex(),
      'tlsh':h[0x518:0x53b].hex(),'sha256':h[0x53c:0x55c].hex(),'raw_len':g('<Q',0x55c)[0]}
def load(path,check=True):
    d=open(path,'rb').read();h=d[:HDR];c=d[HDR:]
    assert h[:4]==b'NMBY' and struct.unpack_from('<H',h,4)[0]==2,'bad magic/header version'
    o=zstandard.ZstdDecompressor().decompressobj();b=o.decompress(c)
    if check:
        assert not o.unused_data,'trailing data';assert hashlib.sha256(c).digest()==h[0x53c:0x55c],'sha256'
        assert len(b)==struct.unpack_from('<Q',h,0x55c)[0],'raw len'
    return h,b
def build(header,body,counts=None,timestamp=None,money=None,company=None,bounds=None,level=3):
    h=bytearray(header);assert len(h)==HDR
    c=zstandard.ZstdCompressor(level=level,write_content_size=True,write_checksum=False,write_dict_id=False).compress(body)
    p=zstandard.get_frame_parameters(c);assert p.content_size==len(body)  # 游戏靠帧头内容长度分配缓冲，必须有
    cn={'tracks':live_count(body)};cn.update(counts or {})
    for k,v in cn.items(): struct.pack_into('<I',h,CNT[k],v)
    if timestamp is not None: struct.pack_into('<q',h,0x14,timestamp)
    if money is not None: struct.pack_into('<q',h,0x1c,money)
    if company is not None:
        e=company.encode('utf8')[:127];h[0x58:0xd8]=e.ljust(128,b'\0')
    if bounds is not None: struct.pack_into('<4i',h,0x38,*bounds)
    h[0x53c:0x55c]=hashlib.sha256(c).digest();struct.pack_into('<Q',h,0x55c,len(body))
    return bytes(h)+c
def save(path,header,body,**kw):
    d=build(header,body,**kw);t=str(path)+'.tmp'
    with open(t,'wb') as f:f.write(d)
    h2,b2=load(t);assert b2==bytes(body)
    os.replace(t,path);return len(d)
if __name__=='__main__':
    import tempfile
    for f in sys.argv[1:]:  # 只读原档, 往返写到临时目录
        h,b=load(f);t=os.path.join(tempfile.mkdtemp(),'_rt.nimbyrails5')
        n=save(t,h,b);h2,b2=load(t);df=[i for i in range(HDR) if h[i]!=h2[i]];os.remove(t)
        ok=b==b2 and all(0x53c<=i<0x55c for i in df)
        i=info(h);print('OK ' if ok else 'BAD',os.path.basename(f),n,os.path.getsize(f),i['save_ver'],i['game'],i['company'],{k:i[k] for k in CNT})
