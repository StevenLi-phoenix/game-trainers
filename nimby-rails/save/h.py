import struct,math,sys
class R:
    def __init__(s,b,p=0): s.b=b;s.p=p
    def v(s):
        r=0;sh=0
        while 1:
            c=s.b[s.p];s.p+=1;r|=(c&127)<<sh;sh+=7
            if c<128:return r
    def u8(s): s.p+=1;return s.b[s.p-1]
    def f64(s): s.p+=8;return struct.unpack_from('<d',s.b,s.p-8)[0]
    def f32(s): s.p+=4;return struct.unpack_from('<f',s.b,s.p-4)[0]
    def raw(s,n): s.p+=n;return s.b[s.p-n:s.p]
    def st(s): n=s.v();return s.raw(n).decode('utf8','replace')
def idf(v): return (v>>49, (v&((1<<49)-1))>>17,(v&0x1ffff)>>1) if v else (0,0,0)
def ll(x,y):
    return x/20037508.342789244*180, math.degrees(2*math.atan(math.exp(y/6378137))-math.pi/2)
