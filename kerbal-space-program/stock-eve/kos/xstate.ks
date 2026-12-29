// xstate.ks -- dump ship (Kerbin-relative) and Kerbin (Sun-relative) states in a fixed basis: SPV, W = UP x SPV, UP
FOR n IN ALLNODES { REMOVE n. }
WAIT 0.
LOCAL spv IS SOLARPRIMEVECTOR.
LOCAL up IS V(0, 1, 0).
LOCAL w IS VCRS(up, spv).
FUNCTION p3 { PARAMETER v. RETURN VDOT(v, spv) + " " + VDOT(v, w) + " " + VDOT(v, up). }
LOCAL t IS TIME:SECONDS.
LOCAL rs IS SHIP:POSITION - KERBIN:POSITION.
LOCAL vs IS SHIP:VELOCITY:ORBIT.
LOCAL rk IS KERBIN:POSITION - SUN:POSITION.
LOCAL vk IS KERBIN:VELOCITY:ORBIT.
LOCAL re IS EVE:POSITION - SUN:POSITION.
LOG "t " + t + " rs " + p3(rs) + " vs " + p3(vs) + " rk " + p3(rk) + " vk " + p3(vk) + " re " + p3(re) TO "0:/llm/xstate.txt".
PRINT "xstate logged " + ROUND(t).
