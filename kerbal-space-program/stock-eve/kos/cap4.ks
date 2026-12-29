// cap4.ks -- Eve Lander 4 capture without dipping the capture stage into the atmosphere.
//   RUNPATH("0:/llm/cap4", "cap", 1750)    retrograde burn of capdv centred on a periapsis above the atmosphere
//   RUNPATH("0:/llm/cap4", "lower", 55000) at the next apoapsis: periapsis down to pe for the entry
// Engine: the capture-stage Vector only; never stages (the capture stage is dropped by eland4 prep).
PARAMETER mode, x IS 0.
RUNONCEPATH("1:/elib").
FOR n IN ALLNODES { REMOVE n. }
IF mode = "cap" {
  ADD NODE(TIME:SECONDS + ETA:PERIAPSIS, 0, 0, -x).
} ELSE IF mode = "lower" {
  LOCAL t1 IS TIME:SECONDS + ETA:APOAPSIS.
  LOCAL r1 IS (POSITIONAT(SHIP, t1) - BODY:POSITION):MAG.
  LOCAL a2 IS (r1 + BODY:RADIUS + x) / 2.
  ADD NODE(t1, 0, 0, SQRT(BODY:MU * (2 / r1 - 1 / a2)) - VELOCITYAT(SHIP, t1):ORBIT:MAG).
}
LOCAL es IS LIST().
LIST ENGINES IN es.
FOR e IN es { IF e:TAG = "capengine" { e:ACTIVATE(). } }
SET LAST_SAFE_STAGE TO 99.
SET USE_SAS TO TRUE.
exec_node(mode = "lower").
LIST ENGINES IN es.
FOR e IN es { IF e:IGNITION { e:SHUTDOWN(). } }
LOCAL left IS 0.
FOR e IN es { IF e:TAG = "capengine" { SET left TO SHIP:STAGEDELTAV(STAGE:NUMBER):VACUUM. } }
say("cap4 " + mode + ": " + orbit_str() + " stage " + STAGE:NUMBER).
