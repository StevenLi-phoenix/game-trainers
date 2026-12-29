// Powered descent. Follow an altitude profile until low speed,
// then close the loop on radar height and surface velocity.
function landmoon {
  if ship:body:name <> "Moon" or stage:number <> 4 { return. }
  local aimvec is -ship:velocity:surface.
  local demand is 0.
  lock throttle to demand.
  sas off.
  rcs on.
  lock steering to aimvec.
  local lastrec is 0.
  until eta:periapsis < 100 or altitude < 14000 {
    set aimvec to -vxcl(ship:up:vector,ship:velocity:surface).
    if time:seconds-lastrec > 8 {
      print "descent " + round(altitude) + " " + round(eta:periapsis) + " " + round(vang(ship:facing:vector,aimvec),2).
      set lastrec to time:seconds.
    }
    wait 0.2.
  }
  if vang(ship:facing:vector,aimvec)>4 { rcs off. unlock steering. return. }
  kuniverse:quicksaveto("LandingBurn").
  set ship:control:fore to 1.
  wait 5.
  set demand to 1.
  wait 1.
  set ship:control:fore to 0.
  local t0 is time:seconds.
  local maxkn is 233.55.
  local bias is 0.
  local chosen is v(0,0,0).
  local trimmed is false.
  until ship:status = "LANDED" or time:seconds-t0 > 420 {
    local uvec is ship:up:vector.
    local velh is vxcl(uvec,ship:velocity:surface).
    local hs is velh:mag.
    local vs is ship:verticalspeed.
    local agl is max(0,alt:radar-4).
    if hs < 36 and not trimmed {
      list engines in motors.
      for motor in motors {
        if motor:ignition and motor:thrust > 0 {
          local offsetvec is vxcl(ship:facing:vector,motor:position-ship:position).
          if offsetvec:mag > 1 {
            if chosen:mag < 0.1 { set chosen to offsetvec. }
            if abs(vdot(chosen:normalized,offsetvec:normalized)) > 0.95 {
              motor:shutdown().
              set maxkn to maxkn-46.71.
            }
          }
        }
      }
      set trimmed to true.
      print "active kN " + maxkn.
    }
    local amax is maxkn/ship:mass.
    local g is ship:body:mu/(ship:body:radius+altitude)^2-hs^2/(ship:body:radius+altitude).
    local remain is max(6,hs/amax*(1-hs/7200)).
    local speedcmd is min(115,sqrt(3.5*agl)).
    if hs > 140 { set speedcmd to min(speedcmd,max(1,(agl-1600)/remain)). }
    if agl < 300 { set speedcmd to min(speedcmd,0.42+agl*0.16). }
    if agl < 12 { set speedcmd to 0.48+agl*0.05. }
    local tau is max(0.75,min(6,agl/400)).
    local az is max(0.12,min(amax*0.85,g+(-speedcmd-vs)/tau)).
    local ax is min(sqrt(amax^2-az^2),hs/max(2,min(11,hs/4))).
    set aimvec to az*uvec-ax*velh:normalized.
    local fraction is min(1,aimvec:mag/amax).
    if fraction < 0.6 and demand < 0.65 {
      set bias to max(-0.13,min(0.05,bias+0.08*(demand-ship:thrust/maxkn-bias))).
    } else { set bias to 0. }
    set demand to max(0.005,min(1,fraction+bias)).
    if time:seconds-lastrec > max(0.35,min(3,agl/300)) {
      print round(time:seconds-t0,1)+" "+round(altitude)+" "+round(agl,1)+" "+round(vs,2)+" "+round(hs,2)+" "+round(demand,3)+" "+round(ship:thrust,1)+" "+round(vang(ship:facing:vector,aimvec),1).
      set lastrec to time:seconds.
    }
    wait 0.02.
  }
  set demand to 0.
  wait 1.
  unlock steering.
  rcs off.
  print ship:status+" "+ship:mass+" "+ship:geoposition.
}
