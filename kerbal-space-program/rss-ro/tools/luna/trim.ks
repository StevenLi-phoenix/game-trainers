// RCS correction in the local radial, transverse, orbit-normal frame.
function trimcourse {
  parameter center, radialdv, tangdv, normaldv.
  local planevec is vcrs(ship:up:vector,ship:velocity:orbit):normalized.
  local goal is radialdv*ship:up:vector + tangdv*vxcl(ship:up:vector,ship:velocity:orbit):normalized + normaldv*planevec.
  local duration is goal:mag*ship:mass/2.75.
  local firstut is center-duration/2.
  if firstut < time:seconds + 5 { print "late". return. }
  sas off.
  rcs on.
  lock steering to goal.
  until time:seconds >= firstut {
    print "align " + round(firstut-time:seconds) + " " + round(vang(ship:facing:vector,goal),2).
    wait min(4,max(0.02,firstut-time:seconds)).
  }
  if vang(ship:facing:vector,goal) > 3 { rcs off. unlock steering. return. }
  local prior is ship:velocity:orbit.
  local integrated is v(0,0,0).
  local lasttime is time:seconds.
  local rec is 0.
  set ship:control:fore to 1.
  until time:seconds > firstut+duration*2+3 {
    wait 0.
    local moment is time:seconds.
    local grav is -ship:up:vector*(ship:body:mu/(ship:body:radius+altitude)^2).
    set integrated to integrated + ship:velocity:orbit - prior - grav*(moment-lasttime).
    set lasttime to moment.
    set prior to ship:velocity:orbit.
    local achieved is vdot(integrated,goal:normalized).
    if achieved >= goal:mag-0.001 { break. }
    if moment-rec > 2 { print "trim " + achieved + " / " + goal:mag. set rec to moment. }
  }
  set ship:control:fore to 0.
  unlock steering.
  rcs off.
  print integrated.
}
