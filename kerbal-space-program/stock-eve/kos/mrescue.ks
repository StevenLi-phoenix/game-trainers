// mrescue.ks -- mothership dipping into Eve's atmosphere: turn prograde, raise Ap to ap_t, then circularize there.
PARAMETER ap_t IS 250000.
RUNONCEPATH("1:/elib").
FOR n IN ALLNODES { REMOVE n. }
LOCAL e IS SHIP:PARTSTAGGED("mengine")[0].
e:ACTIVATE().
SET e:THRUSTLIMIT TO 100.
SAS OFF.
LOCK STEERING TO SHIP:VELOCITY:ORBIT.
LOCAL th IS 0.
LOCK THROTTLE TO th.
WAIT UNTIL VANG(SHIP:FACING:VECTOR, SHIP:VELOCITY:ORBIT) < 10.
SET th TO 1.
WAIT UNTIL APOAPSIS > ap_t.
SET th TO 0.
UNLOCK STEERING.
say("rescue: " + orbit_str() + " alt " + ROUND(ALTITUDE)).
add_circ_node().
SET LAST_SAFE_STAGE TO STAGE:NUMBER.
SET USE_SAS TO TRUE.
exec_node(TRUE).
e:SHUTDOWN().
say("rescued: " + orbit_str()).
