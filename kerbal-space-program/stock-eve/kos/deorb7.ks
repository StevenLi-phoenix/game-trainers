// deorb7.ks -- Eve Lander 7 deorbit to a target periapsis (HIADs still deflated):
//   RUNPATH("0:/llm/deorb7", tb, pe_t).   warp to the apoapsis at UT tb, burn the capture stage dry towards pe_t,
//   drop it (decoupler event, never a bare STAGE), finish to pe_t on the booster Vectors only (the core Vector
//   fires into the front HIAD), then advance the empty stages so the next STAGE is the chutes.
PARAMETER tb, pe_t.
RUNONCEPATH("1:/elib").
FUNCTION pe_node_dv {
  // prograde dv of a node at time t that sets periapsis to pe_t (bisection)
  PARAMETER nd.
  LOCAL lo IS -80. LOCAL hi IS 20.
  FROM { LOCAL i IS 0. } UNTIL i > 40 STEP { SET i TO i + 1. } DO {
    SET nd:PROGRADE TO (lo + hi) / 2.
    WAIT 0.
    IF nd:ORBIT:PERIAPSIS > pe_t { SET hi TO nd:PROGRADE. } ELSE { SET lo TO nd:PROGRADE. }
  }
}
FOR n IN ALLNODES { REMOVE n. }
IF tb - TIME:SECONDS > 700 {
  KUNIVERSE:TIMEWARP:WARPTO(tb - 600).
  WAIT 3.
  WAIT UNTIL KUNIVERSE:TIMEWARP:RATE = 1 AND KUNIVERSE:TIMEWARP:ISSETTLED.
  WAIT 2.
}
say("deorb7: at Ap-" + ROUND(tb - TIME:SECONDS) + " s, " + orbit_str()).
// 1) capture stage
LOCAL nd IS NODE(tb, 0, 0, 0).
ADD nd.
pe_node_dv(nd).
say("deorb7: node dv " + ROUND(nd:DELTAV:MAG, 2)).
LOCAL es IS LIST().
LIST ENGINES IN es.
FOR e IN es { IF e:TAG = "capengine" { e:ACTIVATE(). } }
SET LAST_SAFE_STAGE TO STAGE:NUMBER.
SET USE_SAS TO TRUE.
exec_node(TRUE).
LIST ENGINES IN es.
FOR e IN es { IF e:IGNITION { e:SHUTDOWN(). } }
FOR n IN ALLNODES { REMOVE n. }
say("deorb7: capture stage done, " + orbit_str()).
// 2) drop it
IF SHIP:PARTSTAGGED("capdec"):LENGTH > 0 {
  LOCAL m IS SHIP:PARTSTAGGED("capdec")[0]:GETMODULE("ModuleDecouple").
  m:DOEVENT(m:ALLEVENTNAMES[0]).
  WAIT 4.
}
say("deorb7: capdec " + SHIP:PARTSTAGGED("capdec"):LENGTH + " capengine " + SHIP:PARTSTAGGED("capengine"):LENGTH + " mass " + ROUND(SHIP:MASS, 2)).
// 3) finish on the booster Vectors (untagged SSMEs)
IF ABS(PERIAPSIS - pe_t) > 50 {
  LOCAL nd2 IS NODE(TIME:SECONDS + 120, 0, 0, 0).
  ADD nd2.
  pe_node_dv(nd2).
  say("deorb7: booster node dv " + ROUND(nd2:DELTAV:MAG, 2)).
  LIST ENGINES IN es.
  FOR e IN es { IF e:NAME = "SSME" AND e:TAG = "" { e:ACTIVATE(). } }
  SET LAST_SAFE_STAGE TO STAGE:NUMBER.
  exec_node(TRUE).
  LIST ENGINES IN es.
  FOR e IN es { IF e:IGNITION { e:SHUTDOWN(). } }
  FOR n IN ALLNODES { REMOVE n. }
}
// 4) empty stages 6 (core sep + capture Vector) and 5 (capture sep) -> next STAGE = chutes (4)
LOCAL busy IS 0.
FOR p IN SHIP:PARTS { IF p:STAGE >= 5 AND p:STAGE <= 6 { SET busy TO busy + 1. } }
UNTIL STAGE:NUMBER <= 5 OR busy > 0 { WAIT UNTIL STAGE:READY. STAGE. WAIT 1. }
SAS OFF.
say("deorb7 done: " + orbit_str() + " stage " + STAGE:NUMBER + " parts in 5-6 " + busy + " etaPe " + ROUND(ETA:PERIAPSIS)).
