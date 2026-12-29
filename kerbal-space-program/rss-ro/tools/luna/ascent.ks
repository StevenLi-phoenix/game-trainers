function launchluna {
// Selene parking orbit, azimuth through predicted lunar position.
if stage:number <> 13 or ship:mass < 1500 { return. }
local dest is positionat(body("Moon"), time:seconds + 350000) - body("Earth"):position.
local az is mod(360 + arctan2(vdot(dest,heading(90,0):vector),vdot(dest,ship:north:vector)),180).
set az to az - 3 * cos(az).
local el is 90.
local powercmd is 1.
sas off.
lock throttle to powercmd.
lock steering to heading(az,el).
log "start " + az to "0:/flight.txt".
wait 1.
stage.
local ignition is time:seconds.
until ship:thrust > 20500 or time:seconds > ignition+10 {
  log "startup " + round(time:seconds-ignition,2) + " " + round(ship:thrust) to "0:/flight.txt".
  wait 0.25.
}
log "thrust " + ship:thrust to "0:/flight.txt".
if ship:thrust < 19000 {
  set powercmd to 0.
  wait 1.
  return.
}
stage.
local t0 is time:seconds.
local lastrec is -5.
local t is 0.
until t > 460 {
  set t to time:seconds - t0.
  local vs is ship:verticalspeed.
  local vh is vxcl(ship:up:vector,ship:velocity:orbit):mag.
  local pitchnow is 90 - vang(ship:facing:vector,ship:up:vector).
  if t > lastrec + 2 {
    log round(t,1) + " " + stage:number + " " + round(ship:mass,1) + " " + round(ship:thrust) + " " + round(altitude) + " " + round(vs) + " " + round(vh) + " " + round(el,1) + " " + round(pitchnow,1) + " " + round(apoapsis) to "0:/flight.txt".
    set lastrec to t.
  }
  if stage:number = 11 {
    if t > 10 { set el to max(83,90-(t-10)*0.5). }
    if t > 24 {
      local fp is 90-vang(ship:up:vector,ship:velocity:surface).
      local nominal is max(24,83-0.44*(t-24)).
      set el to max(fp-3,min(fp+3,nominal)).
    }
    if t > 100 and (ship:mass < 486 or ship:thrust < 18000) {
      stage.
      wait until stage:ready.
      stage.
      wait 6.
    }
  }
  if stage:number = 9 {
    local acc is 7093/ship:mass.
    local remain is max(10,(7800-vh)/acc*0.74).
    local ctrl is 9.4-vh^2/6571000+6*(200000-altitude)/remain^2-4*vs/remain.
    set el to max(el-1,min(el+1,arcsin(max(-0.55,min(0.55,ctrl/acc))))).
    if vh > 7700 { set powercmd to 0.1. }
    if vh > sqrt(ship:body:mu/(ship:body:radius+altitude))-4 or ship:thrust < 1000 { break. }
  }
  wait 0.05.
}
set powercmd to 0.
wait 3.
unlock steering.
log "cutoff " + periapsis + " " + apoapsis + " " + ship:mass to "0:/flight.txt".

}
launchluna().
