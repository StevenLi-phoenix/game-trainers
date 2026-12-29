"""Patched conics from RSS kOS vector telemetry (state.ks -> Ships/Script/state.txt). SI units.

import trajectory as t; t.initialize(); t.tli(...) / t.correction(...); in lunar orbit: t.initialize(True); t.home(...)
"""
import os
from pathlib import Path
import numpy as np
from numpy.linalg import norm
from scipy.optimize import brentq, least_squares
from scipy.integrate import solve_ivp

def unit(x):
    return x/norm(x)

def coast(x, t, mu):
    r,v=x[:3],x[3:]
    R=norm(r)
    a=1/(2/R-v@v/mu)
    n=np.sqrt(mu/abs(a)**3)
    b=r@v/np.sqrt(mu*abs(a))
    if a>0:
        def eq(E):
            return E-(1-R/a)*np.sin(E)+b*(1-np.cos(E))-n*t
        E=brentq(eq,n*t-4,n*t+4,xtol=1e-14)
        d=a*(1-np.cos(E))
        g=t-(E-np.sin(E))/n
        s=np.sin(E)
    else:
        def eq(E):
            return (1-R/a)*np.sinh(E)-E+b*(np.cosh(E)-1)-n*t
        E=brentq(eq,-40,40,xtol=1e-14)
        d=a*(1-np.cosh(E))
        g=t-(np.sinh(E)-E)/n
        s=np.sinh(E)
    p=(1-d/R)*r+g*v
    return np.r_[p, (1-d/norm(p))*v-s*np.sqrt(mu*abs(a))/(R*norm(p))*r]

def read():
    lines=(Path(os.environ.get('KSP_DIR', r'C:\Program Files (x86)\Steam\steamapps\common\Kerbal Space Program'))/'Ships/Script/state.txt').read_text().splitlines()
    return np.array(' '.join(lines[-5:]).split(),dtype=float)

def elements(x, mu):
    r,v=x[:3],x[3:]
    h=np.cross(r,v)
    e=np.cross(v,h)/mu-unit(r)
    p=h@h/mu
    return p/(1+norm(e)),p/(1-norm(e)),unit(h),e

def burn(x,mu,acc,ve,dv,normal=0):
    # Hold local horizontal with optional out-of-plane component.
    duration=ve/acc*(-np.expm1(-dv/ve))
    def f(t,y):
        r,v=y[:3],y[3:]
        h=unit(np.cross(r,v))
        direction=unit(np.cross(h,unit(r))+normal*h)
        return np.r_[v,-mu*r/norm(r)**3+direction*acc/(1-t*acc/ve)]
    return solve_ivp(f,[0,duration],x,method='DOP853',rtol=1e-10,atol=1e-7).y[:,-1],duration

def initialize(lunar=False):
    global epoch,mass,mu,R,lmu,L,x,moon,soi
    epoch,mass,mu,R,lmu,L,*values=read()
    x,moon=np.array(values).reshape((2,6))
    soi=(lmu/mu)**.4/(2/norm(moon[:3])-moon[3:]@moon[3:]/mu)
    central,radius=(lmu,L) if lunar else (mu,R)
    print(epoch,mass,'SOI',soi,'altitudes',np.array(elements(x,central)[:2])-radius)
    print('lunar apsides',elements(moon,mu)[:2])

def aim(rel, target, pole, sign=1):
    # Boundary point giving a specified periapsis and direction of motion.
    vel=rel[3:]
    impact=target*np.sqrt(1+2*lmu*(1/target-1/soi)/(vel@vel))
    return -unit(vel)*np.sqrt(soi**2-impact**2)+sign*unit(np.cross(vel,pole))*impact

def tli(initial_mass, delay=600):
    a=sum(elements(x,mu)[:2])/2
    n=np.sqrt(mu/a**3)
    pole=elements(x,mu)[2]
    axis=unit(x[:3])
    east=np.cross(pole,axis)
    m=coast(moon,340000,mu)[:3]
    phase=np.arctan2(-m@east,-m@axis)
    t0=delay+((phase+.13-n*delay)%(2*np.pi))/n-90
    print('out of plane',np.degrees(np.arcsin(unit(m)@pole)))
    def evaluate(z, full=False):
        t,dv,arrival=z
        y,dt=burn(coast(x,t,mu),mu,1308/initial_mass,448*9.80665,dv)
        rel=coast(y,arrival-t-dt,mu)-coast(moon,arrival,mu)
        if full:
            print('UT',epoch+t,'burn',dt,'dv',dv,'SOI UT',epoch+arrival)
            print('post',elements(y,mu)[:2], 'rel',rel,'lunar pe',elements(rel,lmu)[0]-L)
        return (rel[:3]-aim(rel,L+100000,elements(moon,mu)[2]))/1e6
    dv0=np.sqrt(2*mu*(1/a-1/4.2e8))-np.sqrt(mu/a)+4
    fit=least_squares(evaluate,[t0,dv0,275000],x_scale=[100,10,50000],max_nfev=40)
    print('miss Mm',evaluate(fit.x,True))
    return fit.x

def correction(delay=300, height=100000, sign=1):
    start=coast(x,delay,mu)
    pole=elements(moon,mu)[2]
    def residual(z,show=False):
        dt=z[3]
        after=start+np.r_[np.zeros(3),z[:3]]
        rel=coast(after,dt,mu)-coast(moon,delay+dt,mu)
        if show:
            print('burn UT',epoch+delay,'inertial dv',z[:3],norm(z[:3]),'arrival UT',epoch+delay+dt)
            print('Pe',elements(rel,lmu)[0]-L,'entry',rel)
            r=unit(start[:3])
            h=unit(np.cross(r,start[3:]))
            print('radial transverse normal',np.array([r,np.cross(h,r),h])@z[:3])
        return np.r_[(rel[:3]-aim(rel,L+height,pole,sign))/1e4,z[:3]*.0001]
    ts=np.arange(1000,450000,3000)
    distances=[norm(coast(start,t,mu)[:3]-coast(moon,t+delay,mu)[:3]) for t in ts]
    guess=ts[np.argmin(distances)]-65000
    fit=least_squares(residual,[0.,0.,0.,max(1000,guess)],x_scale=[1,1,1,5000],max_nfev=150)
    print('error km',norm(residual(fit.x,True)[:3])*10)
    return fit.x

def outbound(x0, moon0, mu, lmu, soi):
    """Lunar escape propagated to the Earth-centered conic."""
    pe,ap,_,_=elements(x0,lmu)
    if ap>0 and ap<soi:
        raise ValueError('no escape')
    t=brentq(lambda s:norm(coast(x0,s,lmu)[:3])-soi,0,500000)
    return t,coast(moon0,t,mu)+coast(x0,t,lmu)

def home(delay=350, height=55000, speed=46.71):
    # Finite burn from a nearly circular parking orbit, held inertially.
    n=np.sqrt(lmu/(sum(elements(x,lmu)[:2])/2)**3)
    pole=elements(x,lmu)[2]
    def shoot(z,full=False):
        lead,dv,tilt=z
        a=coast(x,lead,lmu)
        vdir=unit(unit(a[3:])+tilt*pole)
        ve=305*9.80665
        duration=mass*ve/speed*(-np.expm1(-dv/ve))
        def f(t,y):
            r=y[:3]
            return np.r_[y[3:],-lmu*r/norm(r)**3+vdir*speed/(mass-t*speed/ve)]
        b=solve_ivp(f,[0,duration],a,method='DOP853',rtol=1e-10,atol=1e-7).y[:,-1]
        t,y=outbound(b,coast(moon,lead+duration,mu),mu,lmu,soi)
        pe,ap,h,_=elements(y,mu)
        if full:
            print('TEI UT',epoch+lead,'dv',dv,'s',duration,'tilt',tilt,'direction',vdir)
            print('exit',epoch+lead+duration+t,'earth',pe-R,ap-R,'rv',unit(y[:3])@y[3:])
            print('moon',elements(b,lmu)[:2])
            print('energy',b[3:]@b[3:]/2-lmu/norm(b[:3]))
        return [unit(y[:3])@y[3:]+155,(pe-R-height)/50000,tilt*10]
    initial=unit(x[:3])
    east=np.cross(pole,initial)
    target=-unit(moon[3:])
    phase=np.arctan2(east@target,initial@target)-np.pi/2-0.89
    lead=delay+((phase-n*delay)%(2*np.pi))/n
    fit=least_squares(shoot,[lead,838,0.],bounds=([max(delay,lead-1700),755,-.65],[lead+1700,1200,.65]),x_scale=[300,60,.1])
    print(shoot(fit.x,True))
    return fit.x
