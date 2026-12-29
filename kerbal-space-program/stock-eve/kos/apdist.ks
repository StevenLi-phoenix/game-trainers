// apdist.ks -- distance to a target at each of the next n apoapsis passes
PARAMETER tname, n IS 4.
LOCAL tgt IS VESSEL(tname).
FROM { LOCAL k IS 0. } UNTIL k >= n STEP { SET k TO k + 1. } DO {
  LOCAL t IS TIME:SECONDS + ETA:APOAPSIS + k * ORBIT:PERIOD.
  PRINT "ap " + k + " in " + ROUND(t - TIME:SECONDS) + " s dist " + ROUND((POSITIONAT(SHIP, t) - POSITIONAT(tgt, t)):MAG).
}
PRINT "apdist done".
