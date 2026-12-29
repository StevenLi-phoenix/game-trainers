// petrim.ks -- in the target body's SOI on a hyperbola: one-axis node (radial, else normal) at now+600 s
// that puts periapsis at tgt_pe, found by bisection.
PARAMETER tgt_pe IS 55000.
FOR n IN ALLNODES { REMOVE n. }
LOCAL nd IS NODE(TIME:SECONDS + 600, 0, 0, 0).
ADD nd.
FUNCTION pe_of { PARAMETER ax, x. IF ax = 0 { SET nd:RADIALOUT TO x. } ELSE { SET nd:NORMAL TO x. } WAIT 0. RETURN nd:ORBIT:PERIAPSIS. }
LOCAL done IS FALSE.
FOR ax IN LIST(0, 1) {
  IF NOT done {
    SET nd:RADIALOUT TO 0. SET nd:NORMAL TO 0.
    LOCAL p0 IS pe_of(ax, 0).
    FOR span IN LIST(2, 5, 15) {
      IF NOT done {
        FOR sg IN LIST(1, -1) {
          IF NOT done {
            LOCAL p1 IS pe_of(ax, sg * span).
            IF (p0 - tgt_pe) * (p1 - tgt_pe) < 0 {
              LOCAL lo IS 0. LOCAL hi IS sg * span.
              FROM { LOCAL k IS 0. } UNTIL k > 30 STEP { SET k TO k + 1. } DO {
                LOCAL mid IS (lo + hi) / 2.
                IF (pe_of(ax, mid) - tgt_pe) * (p0 - tgt_pe) > 0 { SET lo TO mid. } ELSE { SET hi TO mid. }
              }
              pe_of(ax, (lo + hi) / 2).
              SET done TO TRUE.
            }
          }
        }
      }
    }
    IF NOT done { pe_of(ax, 0). }
  }
}
PRINT "petrim: radial " + ROUND(nd:RADIALOUT, 3) + " normal " + ROUND(nd:NORMAL, 3) + " -> pe " + ROUND(nd:ORBIT:PERIAPSIS / 1000, 2) + " km, done " + done.
