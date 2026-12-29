// hstate.ks -- dump ship Sun-relative state in basis SPV, W = UP x SPV, UP
FOR n IN ALLNODES { REMOVE n. }
WAIT 0.
LOCAL spv IS SOLARPRIMEVECTOR.
LOCAL up IS V(0, 1, 0).
LOCAL w IS VCRS(up, spv).
FUNCTION p3 { PARAMETER v. RETURN VDOT(v, spv) + " " + VDOT(v, w) + " " + VDOT(v, up). }
LOG "t " + TIME:SECONDS + " rh " + p3(SHIP:POSITION - SUN:POSITION) + " vh " + p3(SHIP:VELOCITY:ORBIT) TO "0:/llm/hstate.txt".
PRINT "hstate logged " + ROUND(TIME:SECONDS).
