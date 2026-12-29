// burn.ks -- execute the next maneuver node, allowing autostage down to stage lss+1.
PARAMETER lss IS 9, allow_warp IS TRUE, sas_hold IS FALSE.
RUNONCEPATH("1:/elib").
SET LAST_SAFE_STAGE TO lss.
SET USE_SAS TO sas_hold.
exec_node(allow_warp).
say("After burn: " + orbit_str()).
