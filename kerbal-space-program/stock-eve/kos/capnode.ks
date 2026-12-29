// capnode.ks -- retrograde node of x m/s at the next periapsis (executed separately, e.g. by corr.ks)
PARAMETER x.
FOR n IN ALLNODES { REMOVE n. }
ADD NODE(TIME:SECONDS + ETA:PERIAPSIS, 0, 0, -x).
PRINT "capnode " + x + " at pe in " + ROUND(ETA:PERIAPSIS) + " s".
