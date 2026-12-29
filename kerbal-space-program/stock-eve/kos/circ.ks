// circ.ks -- circularise at the next apoapsis with SAS maneuver hold (big stacks), no staging below lss
PARAMETER lss IS 99.
RUNONCEPATH("1:/elib").
FOR n IN ALLNODES { REMOVE n. }
add_circ_node().
SET LAST_SAFE_STAGE TO lss.
SET USE_SAS TO TRUE.
SET ALIGN_TOL TO 10.
exec_node(TRUE).
LIST ENGINES IN es.
FOR e IN es { IF e:IGNITION { e:SHUTDOWN(). } }
say("circ done: " + orbit_str()).
