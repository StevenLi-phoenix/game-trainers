// easc5.ks -- Eve ascent to a low prograde orbit, same pitch programme as design/eavsim_q.py:
// full throttle, vertical until turn_start above the site, pitch = 90*(1 - f^0.6) up to turn_end,
// held within 5 deg of surface prograde, cut at tgt_ap, coast, circularise at apoapsis.
//   RUNPATH("1:/easc5", 100000, 4500, 65000, 90).
PARAMETER tgt_ap IS 100000, turn_start IS 4500, turn_end IS 65000, hdg IS 90, qmax IS 0.35, qsep IS 0.02.
// qsep (atm): the last stage (T-1 "Dart" aerospike, no gimbal) only separates once q is below it - lit at 0.36 atm
// it tumbled at once; until then the stack coasts on the spent core
// qmax (atm): throttle back when the dynamic pressure exceeds it (Lander 9 went from 290 to 55 m/s at 9 km at
// full throttle in Eve's dense air)
RUNONCEPATH("1:/elib").
SET LAST_SAFE_STAGE TO 1.
LOCAL h0 IS ALTITUDE.
SAS OFF.
LOCAL pitch IS 90.
LOCK STEERING TO HEADING(hdg, pitch).
LOCAL th IS 1.
LOCK THROTTLE TO th.
LIST ENGINES IN es.
FOR e IN es { IF e:NAME = "SSME" { e:ACTIVATE(). } }
// legs up (they were left extended after the landing)
FOR p IN SHIP:PARTSNAMED("landingLeg1-2") {
  LOCAL m IS p:GETMODULE("ModuleWheelDeployment").
  FOR n IN m:ALLEVENTNAMES { IF n = "收回" OR n = "Retract" { m:DOEVENT(n). } }
}
say("easc5: liftoff heading " + hdg + " mass " + ROUND(SHIP:MASS, 1) + " t from " + ROUND(h0) + " m").
LOCAL tl IS 0.
UNTIL APOAPSIS > tgt_ap {
  IF STAGE:NUMBER <= 1 AND SHIP:Q < qsep AND LAST_SAFE_STAGE > -1 { SET LAST_SAFE_STAGE TO -1. say("easc5: q " + ROUND(SHIP:Q, 3) + " - Dart stage allowed"). }
  // stage with the throttle cut: separating the boosters under thrust at q ~0.75 atm took the core with them
  IF STAGE:READY AND STAGE:NUMBER > LAST_SAFE_STAGE {
    LOCAL need IS SHIP:MAXTHRUST < 0.01.
    LIST ENGINES IN es.
    FOR e IN es { IF e:IGNITION AND e:FLAMEOUT { SET need TO TRUE. } }
    IF need {
      SET th TO 0.
      WAIT 0.3.
      STAGE.
      say("Staged (throttle cut), now stage " + STAGE:NUMBER + " parts " + SHIP:PARTS:LENGTH).
      WAIT 1.
      say("after staging: parts " + SHIP:PARTS:LENGTH + " m " + ROUND(SHIP:MASS, 1)).
    }
  }
  IF SHIP:Q > qmax { SET th TO MAX(0.3, 1 - 2 * (SHIP:Q - qmax) / qmax). } ELSE { SET th TO 1. }
  LOCAL h IS ALTITUDE - h0.
  IF h > turn_start {
    LOCAL f IS MIN(1, (ALTITUDE - h0 - turn_start) / (turn_end - h0 - turn_start)).
    LOCAL prog IS 90 * (1 - f ^ 0.6).
    IF SHIP:VELOCITY:SURFACE:MAG > 100 {
      LOCAL srfp IS 90 - VANG(UP:VECTOR, SHIP:SRFPROGRADE:VECTOR).
      SET prog TO MAX(srfp - 5, MIN(srfp + 5, prog)).
    }
    SET pitch TO MAX(0, prog).
  }
  IF TIME:SECONDS - tl > 2 {
    SET tl TO TIME:SECONDS.
    say("asc alt " + ROUND(ALTITUDE / 1000, 1) + "km vs " + ROUND(SHIP:VELOCITY:SURFACE:MAG) + " q " + ROUND(SHIP:Q, 2) + " th " + ROUND(th, 2)
        + " tilt " + ROUND(VANG(SHIP:FACING:VECTOR, HEADING(hdg, pitch):VECTOR), 1) + " parts " + SHIP:PARTS:LENGTH + " p " + ROUND(pitch, 1)
        + " Ap " + ROUND(APOAPSIS / 1000, 1) + " Pe " + ROUND(PERIAPSIS / 1000, 1) + " stg " + STAGE:NUMBER + " m " + ROUND(SHIP:MASS, 1)).
  }
  WAIT 0.
}
SET th TO 0.
say("easc5 MECO " + orbit_str() + " stage " + STAGE:NUMBER).
LOCK STEERING TO PROGRADE.
UNTIL ALTITUDE > 90000 {
  IF APOAPSIS < tgt_ap - 300 { SET th TO 0.15. } ELSE { SET th TO 0. }
  autostage().
  WAIT 0.1.
}
SET th TO 0.
UNLOCK STEERING.
UNLOCK THROTTLE.
add_circ_node().
exec_node(FALSE).
LIST ENGINES IN es.
FOR e IN es { IF e:IGNITION { e:SHUTDOWN(). } }
SAS ON.
LOCAL left IS 0.
FOR r IN SHIP:RESOURCES { IF r:NAME = "LiquidFuel" { SET left TO r:AMOUNT. } }
say("easc5 done: " + orbit_str() + " LF left " + ROUND(left)).
