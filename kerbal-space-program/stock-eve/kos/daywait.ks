// daywait.ks -- warp in steps until the Sun is within max_ang deg of local vertical (daylight launches/landings)
PARAMETER max_ang IS 50.
UNTIL VANG(UP:VECTOR, SUN:POSITION) < max_ang {
  KUNIVERSE:TIMEWARP:WARPTO(TIME:SECONDS + 300).
  WAIT 1.
  WAIT UNTIL KUNIVERSE:TIMEWARP:RATE = 1 AND KUNIVERSE:TIMEWARP:ISSETTLED.
}
PRINT "daylight: sun " + ROUND(VANG(UP:VECTOR, SUN:POSITION)) + " deg from vertical".
