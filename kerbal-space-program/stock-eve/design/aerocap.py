"""Simulate an Eve aerocapture pass (2D, point mass) using kOS-reported atmosphere data."""
import math
MU, R = 8.1717302e12, 700000.0
TAB = [(0,5,420),(5000,3.1214,366.06),(10000,1.7969,315.32),(15000,0.94438,280),(20000,0.43755,257.18),
       (25000,0.17837,236.17),(30000,0.081257,217.59),(35000,0.051277,202.07),(40000,0.034542,190.22),
       (45000,0.011104,182.66),(50000,0.0012018,180),(55000,5.1133e-4,185),(60000,2.27e-4,190),
       (65000,9.6577e-5,175),(70000,4.2875e-5,160),(75000,1.8242e-5,168.5),(80000,8.098e-6,190.3),
       (85000,2.6796e-6,219.4),(90000,0,0)]
def rho(h):
    if h >= 90000: return 0.0
    if h <= 0: return 5*101325*0.043/(8.314*420)
    for (h0,p0,t0),(h1,p1,t1) in zip(TAB,TAB[1:]):
        if h0 <= h <= h1:
            f=(h-h0)/(h1-h0)
            p = math.exp(math.log(p0)+(math.log(max(p1,1e-9))-math.log(p0))*f) if p1>0 else p0*(1-f)**4
            t = t0+(t1-t0)*f
            return p*101325*0.043/(8.314*max(t,100))
def sim(pe, sma=-1785577.5, cda=94.0, m=86700.0):
    rp = R+pe
    e = 1 - rp/sma
    vp = math.sqrt(MU*(2/rp-1/sma))
    # start at 150 km on the inbound leg
    r0 = R+150000
    h = rp*vp
    v0 = math.sqrt(MU*(2/r0-1/sma))
    vt = h/r0; vr = -math.sqrt(max(v0*v0-vt*vt,0))
    x, y, vx, vy = 0.0, r0, vt, vr
    dt=0.05; t=0; gmax=0; dvd=0
    while True:
        r=math.hypot(x,y); alt=r-R
        v=math.hypot(vx,vy)
        a_d=0.5*rho(alt)*v*v*cda/m
        ax=-MU*x/r**3 - a_d*vx/v; ay=-MU*y/r**3 - a_d*vy/v
        gmax=max(gmax,a_d/9.81); dvd+=a_d*dt
        vx+=ax*dt; vy+=ay*dt; x+=vx*dt; y+=vy*dt; t+=dt
        if alt<0: return dict(pe=pe, result='surface', gmax=gmax, dv=dvd)
        if alt>150000 and (x*vx+y*vy)>0:
            en=v*v/2-MU/r
            if en>=0: return dict(pe=pe, result='escape', gmax=gmax, dv=dvd, vinf=math.sqrt(2*en))
            a=-MU/(2*en); hh=x*vy-y*vx; ee=math.sqrt(1+2*en*hh*hh/MU/MU)
            return dict(pe=pe, result='captured', ap_km=(a*(1+ee)-R)/1000, gmax=gmax, dv=dvd)
        if t>20000: return dict(pe=pe,result='timeout',gmax=gmax,dv=dvd)
if __name__ == "__main__":
  for cda in (60, 94, 130):
    print('CdA', cda)
    for pe in range(40000, 76000, 2500):
        r=sim(pe, cda=cda)
        print('  ', {k:(round(v,2) if isinstance(v,float) else v) for k,v in r.items()})
