// rdv.ks -- chaser (this ship) rendezvous and docking with a target vessel in a coplanar circular orbit.
//   RUNPATH("0:/llm/rdv", "phase", "Eve Return").   phasing burn so we meet the target after N revs
//   RUNPATH("0:/llm/rdv", "match", "Eve Return").   at closest approach: kill relative velocity
//   RUNPATH("0:/llm/rdv", "close", "Eve Return").   approach to ~100 m
//   RUNPATH("0:/llm/rdv", "dock", "Eve Return", "lport", "mport").  RCS docking, my port -> its port
PARAMETER mode, tname, tport IS "", myport IS "", min_pe IS 110000.
RUNONCEPATH("1:/elib").
SET USE_SAS TO TRUE.
SET ALIGN_TOL TO 10.
GLOBAL CLOSE_MAX IS 4.   // node burns on SAS maneuver hold: kOS steering cannot settle 400+ t stacks
LOCAL tgt IS VESSEL(tname).

// angle (deg, 0..360) the target leads us along our orbit
FUNCTION lead_angle {
  LOCAL r1 IS SHIP:POSITION - BODY:POSITION.
  LOCAL r2 IS tgt:POSITION - BODY:POSITION.
  LOCAL a IS VANG(r1, r2).
  LOCAL h IS VCRS(r1, SHIP:VELOCITY:ORBIT).
  IF VDOT(VCRS(r1, r2), h) < 0 { SET a TO 360 - a. }
  RETURN a.
}

FUNCTION relv { RETURN SHIP:VELOCITY:ORBIT - tgt:VELOCITY:ORBIT. }

// main-engine burn toward a target relative velocity (want = desired ship-minus-target velocity);
// aborts if the error grows (wrong pointing) instead of running away
FUNCTION burn_rel {
  PARAMETER want, tol IS 0.2, maxth IS 1.
  LOCAL dv IS want - relv().
  LOCAL dv0 IS dv:MAG.
  LOCAL th IS 0.
  LOCK THROTTLE TO th.
  LOCK STEERING TO dv.
  LOCAL t0 IS TIME:SECONDS.
  UNTIL VANG(SHIP:FACING:VECTOR, dv) < ALIGN_TOL OR TIME:SECONDS - t0 > 240 { SET dv TO want - relv(). WAIT 0. }
  LOCAL tp0 IS TIME:SECONDS.
  UNTIL dv:MAG < tol {
    SET dv TO want - relv().
    IF TIME:SECONDS - tp0 > 2 { SET tp0 TO TIME:SECONDS. PRINT "  burn_rel dv " + ROUND(dv:MAG, 3) + " ang " + ROUND(VANG(SHIP:FACING:VECTOR, dv), 1) + " th " + ROUND(th, 3). }
    IF dv:MAG > dv0 + 3 + ALIGN_TOL { say("burn_rel: error growing, abort"). BREAK. }
    LOCAL a IS MAX(0.01, SHIP:AVAILABLETHRUST / SHIP:MASS).
    SET th TO MIN(maxth, MAX(0.01, dv:MAG / a / 2)).
    IF VANG(SHIP:FACING:VECTOR, dv) > ALIGN_TOL { SET th TO 0. }
    WAIT 0.
  }
  SET th TO 0.
  UNLOCK THROTTLE.
  UNLOCK STEERING.
  SET SHIP:CONTROL:PILOTMAINTHROTTLE TO 0.
}

IF mode = "raise" {
  // Hohmann to a circular orbit at the target's mean altitude
  LOCAL rt IS BODY:RADIUS + (tgt:ORBIT:APOAPSIS + tgt:ORBIT:PERIAPSIS) / 2.
  FOR n IN ALLNODES { REMOVE n. }
  LOCAL t1 IS TIME:SECONDS + ETA:PERIAPSIS.
  IF rt < BODY:RADIUS + (APOAPSIS + PERIAPSIS) / 2 { SET t1 TO TIME:SECONDS + ETA:APOAPSIS. }
  IF t1 - TIME:SECONDS < 90 { SET t1 TO t1 + ORBIT:PERIOD. }
  LOCAL r1 IS (POSITIONAT(SHIP, t1) - BODY:POSITION):MAG.
  LOCAL v1 IS VELOCITYAT(SHIP, t1):ORBIT:MAG.
  LOCAL a2 IS (r1 + rt) / 2.
  ADD NODE(t1, 0, 0, SQRT(BODY:MU * (2 / r1 - 1 / a2)) - v1).
  exec_node(TRUE).
  LOCAL t2 IS TIME:SECONDS + ETA:APOAPSIS.
  IF rt < r1 { SET t2 TO TIME:SECONDS + ETA:PERIAPSIS. }
  LOCAL r2 IS (POSITIONAT(SHIP, t2) - BODY:POSITION):MAG.
  ADD NODE(t2, 0, 0, SQRT(BODY:MU / r2) - VELOCITYAT(SHIP, t2):ORBIT:MAG).
  exec_node(TRUE).
  say("raise: " + orbit_str() + " target " + ROUND((rt - BODY:RADIUS) / 1000, 1) + "km").
}
ELSE IF mode = "phase" {
  LOCAL th IS lead_angle().
  LOCAL T IS tgt:ORBIT:PERIOD.
  LOCAL r IS (SHIP:POSITION - BODY:POSITION):MAG.
  LOCAL best IS 0.
  LOCAL n IS 1.
  UNTIL best > 0 OR n > 40 {
    // catch up (target ahead) with a shorter period, or wait for it with a longer one
    LOCAL frac IS th / 360.
    IF frac > 0.5 { SET frac TO frac - 1. }
    LOCAL Tn IS T * (1 - frac / n).
    LOCAL an IS (BODY:MU * (Tn / (2 * CONSTANT:PI)) ^ 2) ^ (1 / 3).
    LOCAL other IS 2 * an - r.
    IF other - BODY:RADIUS > min_pe { SET best TO an. }
    ELSE { SET n TO n + 1. }
  }
  LOCAL vnew IS SQRT(BODY:MU * (2 / r - 1 / best)).
  LOCAL dvp IS vnew - SHIP:VELOCITY:ORBIT:MAG.
  say("phase: lead " + ROUND(th, 1) + " revs " + n + " sma " + ROUND(best / 1000, 1) + "km dv " + ROUND(dvp, 1)).
  ADD NODE(TIME:SECONDS + 60, 0, 0, dvp).
  exec_node(FALSE).
  say("phase orbit: " + orbit_str() + " meet in ~" + ROUND(n * ORBIT:PERIOD / 60) + " min").
}
ELSE IF mode = "tune" {
  // small correction node now+90 s that minimises the closest approach within 1.5 orbits
  FUNCTION ca {
    WAIT 0.
    LOCAL t0 IS TIME:SECONDS + 100.
    LOCAL best IS 1e12.
    LOCAL bt IS t0.
    FROM { LOCAL k IS 0. } UNTIL k > 120 STEP { SET k TO k + 1. } DO {
      LOCAL t IS t0 + k * ORBIT:PERIOD * 1.5 / 120.
      LOCAL d IS (POSITIONAT(SHIP, t) - POSITIONAT(tgt, t)):MAG.
      IF d < best { SET best TO d. SET bt TO t. }
    }
    LOCAL lo IS bt - ORBIT:PERIOD / 80.
    LOCAL hi IS bt + ORBIT:PERIOD / 80.
    FROM { LOCAL k IS 0. } UNTIL k > 25 STEP { SET k TO k + 1. } DO {
      LOCAL m1 IS lo + (hi - lo) / 3.
      LOCAL m2 IS hi - (hi - lo) / 3.
      IF (POSITIONAT(SHIP, m1) - POSITIONAT(tgt, m1)):MAG < (POSITIONAT(SHIP, m2) - POSITIONAT(tgt, m2)):MAG { SET hi TO m2. } ELSE { SET lo TO m1. }
    }
    RETURN (POSITIONAT(SHIP, lo) - POSITIONAT(tgt, lo)):MAG.
  }
  FOR n IN ALLNODES { REMOVE n. }
  LOCAL nd IS NODE(TIME:SECONDS + 90, 0, 0, 0).
  ADD nd.
  // score: closest approach plus 400 m per m/s spent
  LOCAL best IS ca().
  LOCAL scale IS 1.
  UNTIL scale < 0.01 {
    LOCAL improved IS FALSE.
    FOR i IN LIST(1, 2, 3) {
      FOR sgn IN LIST(1, -1) {
        node_add(nd, i, scale * sgn).
        LOCAL c IS ca() + 60 * nd:DELTAV:MAG.
        IF c < best { SET best TO c. SET improved TO TRUE. } ELSE { node_add(nd, i, -scale * sgn). }
      }
    }
    IF NOT improved { SET scale TO scale / 2. }
  }
  say("tune: closest approach " + ROUND(ca()) + " m for dv " + ROUND(nd:DELTAV:MAG, 2)).
  IF nd:DELTAV:MAG > 0.05 AND nd:DELTAV:MAG < 30 { exec_node(FALSE). } ELSE { say("tune: not executing"). REMOVE nd. }
}
ELSE IF mode = "match" {
  // find the closest-approach time from the orbits, pre-point at the matching burn, burn centred on it
  LOCAL t0 IS TIME:SECONDS.
  LOCAL bt IS t0.
  LOCAL best IS 1e12.
  FROM { LOCAL k IS 0. } UNTIL k > 200 STEP { SET k TO k + 1. } DO {
    LOCAL t IS t0 + k * ORBIT:PERIOD / 200.
    LOCAL d IS (POSITIONAT(SHIP, t) - POSITIONAT(tgt, t)):MAG.
    IF d < best { SET best TO d. SET bt TO t. }
  }
  LOCAL lo IS bt - ORBIT:PERIOD / 200.
  LOCAL hi IS bt + ORBIT:PERIOD / 200.
  FROM { LOCAL k IS 0. } UNTIL k > 25 STEP { SET k TO k + 1. } DO {
    LOCAL m1 IS lo + (hi - lo) / 3.
    LOCAL m2 IS hi - (hi - lo) / 3.
    IF (POSITIONAT(SHIP, m1) - POSITIONAT(tgt, m1)):MAG < (POSITIONAT(SHIP, m2) - POSITIONAT(tgt, m2)):MAG { SET hi TO m2. } ELSE { SET lo TO m1. }
  }
  LOCAL tca IS lo.
  LOCAL dvca IS VELOCITYAT(tgt, tca):ORBIT - VELOCITYAT(SHIP, tca):ORBIT.
  say("match: closest " + ROUND((POSITIONAT(SHIP, tca) - POSITIONAT(tgt, tca)):MAG) + " m in " + ROUND(tca - TIME:SECONDS) + " s, dv " + ROUND(dvca:MAG, 1)).
  // node at closest approach with that burn, executed by exec_node (pre-aligns, centres the burn)
  FOR n IN ALLNODES { REMOVE n. }
  LOCAL nd IS NODE(tca, 0, 0, 0).
  ADD nd.
  WAIT 0.
  // express dvca in the node's prograde/normal/radial frame at tca
  LOCAL vs IS VELOCITYAT(SHIP, tca):ORBIT.
  LOCAL rs IS POSITIONAT(SHIP, tca) - BODY:POSITION.
  LOCAL pro IS vs:NORMALIZED.
  LOCAL nrm IS VCRS(vs, rs):NORMALIZED.
  LOCAL rad IS VCRS(nrm, pro):NORMALIZED.
  SET nd:PROGRADE TO VDOT(dvca, pro).
  SET nd:NORMAL TO VDOT(dvca, nrm).
  SET nd:RADIALOUT TO VDOT(dvca, rad).
  WAIT 0.
  IF VANG(nd:DELTAV, dvca) > 5 { SET nd:NORMAL TO -nd:NORMAL. WAIT 0. }
  IF VANG(nd:DELTAV, dvca) > 5 { SET nd:RADIALOUT TO -nd:RADIALOUT. WAIT 0. }
  IF VANG(nd:DELTAV, dvca) > 5 { SET nd:NORMAL TO -nd:NORMAL. WAIT 0. }
  say("match node err " + ROUND(VANG(nd:DELTAV, dvca), 2) + " deg").
  exec_node(TRUE).
  say("matched: dist " + ROUND(tgt:DISTANCE) + " rel v " + ROUND(relv():MAG, 2)).
}
ELSE IF mode = "close" {
  // fly toward the target at a speed that tapers with distance, nulling lateral drift
  UNTIL tgt:DISTANCE < 120 {
    LOCAL d IS tgt:DISTANCE.
    LOCAL want IS MIN(CLOSE_MAX, MAX(1, d / 60)).   // heavy chasers: slow approach so the burn vector moves slowly
    LOCAL dir IS (tgt:POSITION):NORMALIZED.
    LOCAL dv IS dir * want - relv().
    IF dv:MAG > 1.5 { burn_rel(dir * want, 0.3, 0.5). }
    WAIT 1.
  }
  burn_rel(V(0, 0, 0), 0.05, 0.3).
  say("close: dist " + ROUND(tgt:DISTANCE) + " rel v " + ROUND(relv():MAG, 2)).
}
ELSE IF mode = "hop" {
  // heavy chaser (kOS steering does not turn the 400 t tug): each burn is a maneuver node pointed by SAS MANEUVER,
  // burned to the frozen relative dv, then re-planned. Approach at <= 3 m/s, stop ~120 m out at < 0.2 m/s.
  SET SHIP:CONTROL:PILOTMAINTHROTTLE TO 0.
  LOCAL th IS 0.
  LOCK THROTTLE TO th.
  SAS ON.
  WAIT 0.5.
  UNTIL FALSE {
    LOCAL d IS tgt:DISTANCE.
    LOCAL dir IS tgt:POSITION:NORMALIZED.
    LOCAL want IS dir * MIN(3, MAX(0, (d - 120) / 100)).
    LOCAL req IS want - relv().
    IF d < 160 AND relv():MAG < 0.2 { BREAK. }
    IF req:MAG < 0.2 {
      WAIT 5.
    } ELSE {
      FOR n IN ALLNODES { REMOVE n. }
      LOCAL tn IS TIME:SECONDS + 30.
      LOCAL nd IS NODE(tn, 0, 0, 0).
      ADD nd.
      LOCAL vs IS VELOCITYAT(SHIP, tn):ORBIT.
      LOCAL rs IS POSITIONAT(SHIP, tn) - BODY:POSITION.
      LOCAL pro IS vs:NORMALIZED.
      LOCAL nrm IS VCRS(vs, rs):NORMALIZED.
      LOCAL rad IS VCRS(nrm, pro):NORMALIZED.
      SET nd:PROGRADE TO VDOT(req, pro).
      SET nd:NORMAL TO VDOT(req, nrm).
      SET nd:RADIALOUT TO VDOT(req, rad).
      WAIT 0.
      IF VANG(nd:DELTAV, req) > 5 { SET nd:NORMAL TO -nd:NORMAL. WAIT 0. }
      IF VANG(nd:DELTAV, req) > 5 { SET nd:RADIALOUT TO -nd:RADIALOUT. WAIT 0. }
      IF VANG(nd:DELTAV, req) > 5 { SET nd:NORMAL TO -nd:NORMAL. WAIT 0. }
      SET SASMODE TO "MANEUVER".
      LOCAL ta IS TIME:SECONDS.
      WAIT UNTIL VANG(SHIP:FACING:VECTOR, req) < 6 OR TIME:SECONDS - ta > 240.
      LOCAL v0 IS relv().
      LOCAL ok IS VANG(SHIP:FACING:VECTOR, req) < 10.
      IF ok {
        LOCAL a IS MAX(0.01, SHIP:AVAILABLETHRUST / SHIP:MASS).
        SET th TO MIN(0.2, MAX(0.005, req:MAG / a / 3)).
        LOCAL tb IS TIME:SECONDS.
        UNTIL VDOT(relv() - v0, req:NORMALIZED) >= req:MAG * 0.97 OR TIME:SECONDS - tb > 30 { WAIT 0. }
        SET th TO 0.
      }
      FOR n IN ALLNODES { REMOVE n. }
      SET SASMODE TO "STABILITYASSIST".
      PRINT "hop d " + ROUND(d) + " req " + ROUND(req:MAG, 2) + " relv " + ROUND(relv():MAG, 2) + " ok " + ok + " align " + ROUND(TIME:SECONDS - ta) + "s".
      WAIT 3.
    }
  }
  SET th TO 0.
  UNLOCK THROTTLE.
  SET SHIP:CONTROL:PILOTMAINTHROTTLE TO 0.
  SET SASMODE TO "STABILITYASSIST".
  say("hop: dist " + ROUND(tgt:DISTANCE) + " rel v " + ROUND(relv():MAG, 2)).
}
ELSE IF mode = "dock2" {
  // heavy chaser docking with SAS pointing only: fly waypoints in the target port's frame (axial out of the port,
  // lateral), then point my port at its port (SAS TARGET) and creep in.
  LOCAL tp IS tgt:PARTSTAGGED(tport)[0].
  LOCAL mp IS SHIP:PARTSTAGGED(myport)[0].
  SET SHIP:CONTROL:PILOTMAINTHROTTLE TO 0.
  LOCAL th IS 0.
  LOCK THROTTLE TO th.
  SAS ON. WAIT 0.5.
  LOCAL ax IS tp:PORTFACING:VECTOR.
  LOCAL lat0 IS VXCL(ax, SHIP:POSITION - tp:POSITION).
  IF lat0:MAG < 1 { SET lat0 TO VCRS(ax, V(0, 1, 0)). }
  SET lat0 TO lat0:NORMALIZED.
  FUNCTION wp { PARAMETER a, l. RETURN tp:POSITION + tp:PORTFACING:VECTOR * a + lat0 * l. }
  FUNCTION aimnode {
    PARAMETER req.
    FOR n IN ALLNODES { REMOVE n. }
    LOCAL tn IS TIME:SECONDS + 30.
    LOCAL nd IS NODE(tn, 0, 0, 0).
    ADD nd.
    LOCAL vs IS VELOCITYAT(SHIP, tn):ORBIT.
    LOCAL rs IS POSITIONAT(SHIP, tn) - BODY:POSITION.
    LOCAL pro IS vs:NORMALIZED.
    LOCAL nrm IS VCRS(vs, rs):NORMALIZED.
    LOCAL rad IS VCRS(nrm, pro):NORMALIZED.
    SET nd:PROGRADE TO VDOT(req, pro). SET nd:NORMAL TO VDOT(req, nrm). SET nd:RADIALOUT TO VDOT(req, rad).
    WAIT 0.
    IF VANG(nd:DELTAV, req) > 5 { SET nd:NORMAL TO -nd:NORMAL. WAIT 0. }
    IF VANG(nd:DELTAV, req) > 5 { SET nd:RADIALOUT TO -nd:RADIALOUT. WAIT 0. }
    IF VANG(nd:DELTAV, req) > 5 { SET nd:NORMAL TO -nd:NORMAL. WAIT 0. }
    SET SASMODE TO "MANEUVER".
  }
  FUNCTION burnto {
    PARAMETER req.
    FOR n IN ALLNODES { REMOVE n. }
    LOCAL tn IS TIME:SECONDS + 30.
    LOCAL nd IS NODE(tn, 0, 0, 0).
    ADD nd.
    LOCAL vs IS VELOCITYAT(SHIP, tn):ORBIT.
    LOCAL rs IS POSITIONAT(SHIP, tn) - BODY:POSITION.
    LOCAL pro IS vs:NORMALIZED.
    LOCAL nrm IS VCRS(vs, rs):NORMALIZED.
    LOCAL rad IS VCRS(nrm, pro):NORMALIZED.
    SET nd:PROGRADE TO VDOT(req, pro). SET nd:NORMAL TO VDOT(req, nrm). SET nd:RADIALOUT TO VDOT(req, rad).
    WAIT 0.
    IF VANG(nd:DELTAV, req) > 5 { SET nd:NORMAL TO -nd:NORMAL. WAIT 0. }
    IF VANG(nd:DELTAV, req) > 5 { SET nd:RADIALOUT TO -nd:RADIALOUT. WAIT 0. }
    IF VANG(nd:DELTAV, req) > 5 { SET nd:NORMAL TO -nd:NORMAL. WAIT 0. }
    SET SASMODE TO "MANEUVER".
    LOCAL ta IS TIME:SECONDS.
    WAIT UNTIL VANG(SHIP:FACING:VECTOR, req) < 6 OR TIME:SECONDS - ta > 240.
    LOCAL v0 IS relv().
    IF VANG(SHIP:FACING:VECTOR, req) < 10 {
      LOCAL a IS MAX(0.01, SHIP:AVAILABLETHRUST / SHIP:MASS).
      SET th TO MIN(0.1, MAX(0.005, req:MAG / a / 3)).
      LOCAL tb IS TIME:SECONDS.
      UNTIL VDOT(relv() - v0, req:NORMALIZED) >= req:MAG * 0.97 OR TIME:SECONDS - tb > 30 { WAIT 0. }
      SET th TO 0.
    }
    FOR n IN ALLNODES { REMOVE n. }
    SET SASMODE TO "STABILITYASSIST".
  }
  // each leg: one burn to arrive in ~T s, coast with SAS on target-relative retrograde (already aligned to brake),
  // brake to rest; repeat until within 8 m. Speeds stay well under what a 100 s SAS turn can follow.
  SET TARGET TO tgt.
  FUNCTION killrel {
    aimnode(-relv()).
    LOCAL ta IS TIME:SECONDS.
    LOCAL tr IS TIME:SECONDS.
    UNTIL relv():MAG < 0.05 OR TIME:SECONDS - ta > 300 {
      IF TIME:SECONDS - tr > 10 AND relv():MAG > 0.1 { SET tr TO TIME:SECONDS. aimnode(-relv()). }
      IF VANG(SHIP:FACING:VECTOR, -relv()) < 6 {
        LOCAL a IS MAX(0.01, SHIP:AVAILABLETHRUST / SHIP:MASS).
        SET th TO MIN(0.05, MAX(0.005, relv():MAG / a / 2)).
      } ELSE { SET th TO 0. }
      WAIT 0.
    }
    SET th TO 0.
    FOR n IN ALLNODES { REMOVE n. }
    SET SASMODE TO "STABILITYASSIST".
  }
  FOR w IN LIST(LIST(-60, 60), LIST(40, 60), LIST(40, 0)) {
    LOCAL leg IS 0.
    UNTIL wp(w[0], w[1]):MAG < 8 OR leg > 6 {
      SET leg TO leg + 1.
      LOCAL pt IS wp(w[0], w[1]).
      LOCAL T IS MAX(150, pt:MAG / 0.5).
      burnto(pt / T - relv()).
      LOCAL tb IS TIME:SECONDS.
      aimnode(-relv()).
      LOCAL tr IS TIME:SECONDS.
      UNTIL TIME:SECONDS - tb > T * 0.95 OR VDOT(wp(w[0], w[1]), relv()) < 0 {
        IF TIME:SECONDS - tr > 20 { SET tr TO TIME:SECONDS. aimnode(-relv()). }
        WAIT 1.
      }
      killrel().
      PRINT "wp " + w[0] + "/" + w[1] + " leg " + leg + " d " + ROUND(wp(w[0], w[1]):MAG, 1) + " relv " + ROUND(relv():MAG, 3).
    }
    say("dock2: at waypoint " + w[0] + "/" + w[1] + " d " + ROUND(wp(w[0], w[1]):MAG, 1)).
  }
  // final: point my port at its port, creep in at ~0.15 m/s
  mp:CONTROLFROM().
  SET TARGET TO tp.
  WAIT 0.5.
  SET SASMODE TO "TARGET".
  LOCAL ta IS TIME:SECONDS.
  WAIT UNTIL VANG(SHIP:FACING:VECTOR, tp:POSITION - mp:POSITION) < 3 OR TIME:SECONDS - ta > 240.
  LOCAL tl IS 0.
  LOCAL t0 IS TIME:SECONDS.
  UNTIL mp:STATE:CONTAINS("Docked") OR TIME:SECONDS - t0 > 1200 {
    LOCAL los IS tp:POSITION - mp:POSITION.
    LOCAL closing IS VDOT(-relv(), los:NORMALIZED).
    LOCAL want IS MIN(0.25, MAX(0.08, los:MAG / 60)).
    IF closing < want - 0.04 AND VANG(SHIP:FACING:VECTOR, los) < 4 { SET th TO 0.005. } ELSE { SET th TO 0. }
    IF TIME:SECONDS - tl > 5 {
      SET tl TO TIME:SECONDS.
      PRINT "dk d " + ROUND(los:MAG, 2) + " cl " + ROUND(closing, 3) + " lat " + ROUND(VXCL(tp:PORTFACING:VECTOR, mp:POSITION - tp:POSITION):MAG, 2) + " " + mp:STATE.
    }
    WAIT 0.
  }
  SET th TO 0.
  UNLOCK THROTTLE.
  SET SHIP:CONTROL:PILOTMAINTHROTTLE TO 0.
  SET SASMODE TO "STABILITYASSIST".
  say("dock2: " + mp:STATE).
}
ELSE IF mode = "final" {
  // closed-loop engine-only final approach along the target port axis
  LOCAL tp IS tgt:PARTSTAGGED(tport)[0].
  LOCAL mp IS SHIP:PARTSTAGGED(myport)[0].
  mp:CONTROLFROM().
  RCS OFF. SAS OFF.
  LOCAL th IS 0.
  LOCK THROTTLE TO th.
  LOCAL sv IS -tp:PORTFACING:VECTOR.
  LOCK STEERING TO sv.
  LOCAL ta IS TIME:SECONDS.
  WAIT UNTIL (VANG(SHIP:FACING:VECTOR, sv) < 2 AND SHIP:ANGULARVEL:MAG < 0.01) OR TIME:SECONDS - ta > 60.
  // control the centre of mass: it must end at the target port + L along the port axis
  LOCAL L IS VDOT(mp:POSITION, SHIP:FACING:VECTOR).
  say("final: CoM-to-port " + ROUND(L, 2) + " m").
  LOCAL t0 IS TIME:SECONDS.
  LOCAL tl IS 0.
  UNTIL mp:STATE:CONTAINS("Docked") OR TIME:SECONDS - t0 > 1500 {
    LOCAL rel IS tp:POSITION + tp:PORTFACING:VECTOR * L.
    LOCAL axial IS -VDOT(rel, tp:PORTFACING:VECTOR).
    LOCAL latv IS VXCL(tp:PORTFACING:VECTOR, rel).
    LOCAL lc IS latv * 0.08.
    IF lc:MAG > 0.12 { SET lc TO lc:NORMALIZED * 0.12. }
    LOCAL closing IS MIN(0.3, MAX(0.06, axial / 40)).
    IF latv:MAG > 1.5 OR axial < 0.5 { SET closing TO 0. }
    LOCAL vdes IS -tp:PORTFACING:VECTOR * closing + lc.
    LOCAL dv IS vdes - relv().
    SET th TO 0.
    IF axial < 2.5 AND latv:MAG < 0.4 {
      SET sv TO -tp:PORTFACING:VECTOR.
    } ELSE IF dv:MAG > 0.04 {
      SET sv TO dv.
      IF VANG(SHIP:FACING:VECTOR, dv) < 6 {
        LOCAL a IS MAX(0.01, SHIP:AVAILABLETHRUST / SHIP:MASS).
        SET th TO MIN(0.03, MAX(0.006, dv:MAG / a)).
      }
    } ELSE {
      SET sv TO -tp:PORTFACING:VECTOR.
    }
    IF TIME:SECONDS - tl > 5 {
      SET tl TO TIME:SECONDS.
      PRINT "fin ax " + ROUND(axial, 2) + " lat " + ROUND(latv:MAG, 2) + " rv " + ROUND(relv():MAG, 3) + " dv " + ROUND(dv:MAG, 3) + " " + mp:STATE.
    }
    WAIT 0.
  }
  SET th TO 0.
  UNLOCK THROTTLE. UNLOCK STEERING.
  SET SHIP:CONTROL:PILOTMAINTHROTTLE TO 0.
  say("final: " + mp:STATE).
}
ELSE IF mode = "backoff" {
  // undock and drift away along my port axis
  LOCAL mp IS SHIP:PARTSTAGGED(myport)[0].
  mp:UNDOCK().
  WAIT 2.
  LIST ENGINES IN es.
  FOR e IN es { e:ACTIVATE(). }
  mp:CONTROLFROM().
  LOCK STEERING TO -SHIP:FACING:VECTOR.
  WAIT 15.
  LOCAL th IS 0.01.
  LOCK THROTTLE TO th.
  WAIT 1.
  SET th TO 0.
  UNLOCK THROTTLE.
  SET SHIP:CONTROL:PILOTMAINTHROTTLE TO 0.
  WAIT 30.
  UNLOCK STEERING.
  say("backoff: dist " + ROUND(VESSEL(tname):DISTANCE, 1)).
}
ELSE IF mode = "kill" {
  burn_rel(V(0, 0, 0), 0.02, 0.05).
  PRINT "kill done rv " + ROUND(relv():MAG, 3).
}
ELSE IF mode = "edock" {
  // docking with the main engine only (no RCS): hop to a point on the target port axis in cycles
  // (stop, point at goal, push along the nose, coast to closest point), then push in along the axis
  LOCAL tp IS tgt:PARTSTAGGED(tport)[0].
  LOCAL mp IS SHIP:PARTSTAGGED(myport)[0].
  mp:CONTROLFROM().
  RCS OFF.
  SAS OFF.
  LOCAL standoff IS 12.
  FUNCTION goal { RETURN tp:POSITION + tp:PORTFACING:VECTOR * standoff - mp:POSITION. }
  LOCAL cyc IS 0.
  UNTIL goal():MAG < 1 OR cyc > 12 {
    SET cyc TO cyc + 1.
    burn_rel(V(0, 0, 0), 0.02, 0.05).
    LOCAL g IS goal().
    LOCK STEERING TO g.
    LOCAL ta IS TIME:SECONDS.
    WAIT UNTIL (VANG(SHIP:FACING:VECTOR, g) < 3 AND SHIP:ANGULARVEL:MAG < 0.02) OR TIME:SECONDS - ta > 60.
    SET g TO goal().
    LOCAL spd IS MIN(0.5, MAX(0.08, g:MAG / 25)).
    burn_rel(g:NORMALIZED * spd, 0.01, 0.03).
    LOCAL dprev IS goal():MAG + 1.
    UNTIL goal():MAG > dprev OR goal():MAG < 0.3 { SET dprev TO goal():MAG. WAIT 0.5. }
    PRINT "cycle " + cyc + " goal err " + ROUND(goal():MAG, 2) + " rv " + ROUND(relv():MAG, 3).
  }
  burn_rel(V(0, 0, 0), 0.01, 0.03).
  LOCK STEERING TO LOOKDIRUP(-tp:PORTFACING:VECTOR, SHIP:FACING:TOPVECTOR).
  LOCAL tb IS TIME:SECONDS.
  WAIT UNTIL (VANG(SHIP:FACING:VECTOR, -tp:PORTFACING:VECTOR) < 2 AND SHIP:ANGULARVEL:MAG < 0.01) OR TIME:SECONDS - tb > 90.
  LOCAL lat IS VXCL(tp:PORTFACING:VECTOR, mp:POSITION - tp:POSITION):MAG.
  say("edock: on axis, lateral " + ROUND(lat, 2) + " m, pushing in").
  LOCAL th IS 0.
  LOCK THROTTLE TO th.
  LOCAL v0 IS relv().
  // push straight along the nose (which faces the port)
  UNTIL VDOT(relv() - v0, SHIP:FACING:VECTOR) > 0.2 { SET th TO 0.01. WAIT 0. }
  SET th TO 0.
  UNLOCK THROTTLE.
  SET SHIP:CONTROL:PILOTMAINTHROTTLE TO 0.
  LOCAL t0 IS TIME:SECONDS.
  UNTIL mp:STATE:CONTAINS("Docked") OR TIME:SECONDS - t0 > 200 { WAIT 1. }
  UNLOCK STEERING.
  say("edock: " + mp:STATE).
}
ELSE IF mode = "dock" {
  LOCAL tp IS tgt:PARTSTAGGED(tport)[0].
  LOCAL mp IS SHIP:PARTSTAGGED(myport)[0].
  mp:CONTROLFROM().
  RCS ON.
  SAS OFF.
  LOCK STEERING TO LOOKDIRUP(-tp:PORTFACING:VECTOR, tp:PORTFACING:TOPVECTOR).
  WAIT UNTIL VANG(SHIP:FACING:VECTOR, -tp:PORTFACING:VECTOR) < 2.
  LOCAL standoff IS 20.
  LOCAL t0 IS TIME:SECONDS.
  UNTIL mp:STATE:CONTAINS("Docked") OR TIME:SECONDS - t0 > 1800 {
    // target point: standoff metres out along the target port axis
    LOCAL goal IS tp:POSITION + tp:PORTFACING:VECTOR * standoff.
    LOCAL err IS goal - mp:POSITION.
    LOCAL axial IS VDOT(tp:PORTFACING:VECTOR, mp:POSITION - tp:POSITION).
    LOCAL lateral IS VXCL(tp:PORTFACING:VECTOR, mp:POSITION - tp:POSITION):MAG.
    IF lateral < 0.3 AND standoff > 0 AND VANG(SHIP:FACING:VECTOR, -tp:PORTFACING:VECTOR) < 2 {
      SET standoff TO MAX(0, standoff - 0.02 * MAX(1, standoff / 2)).
    }
    LOCAL want IS err:NORMALIZED * MIN(1.0, err:MAG / 8).
    LOCAL dv IS want - relv().
    // translation in ship frame (fore, top, star)
    SET SHIP:CONTROL:TRANSLATION TO V(VDOT(dv, SHIP:FACING:STARVECTOR), VDOT(dv, SHIP:FACING:TOPVECTOR), VDOT(dv, SHIP:FACING:FOREVECTOR)) * 4.
    IF MOD(ROUND(TIME:SECONDS), 10) = 0 { PRINT "axial " + ROUND(axial, 1) + " lat " + ROUND(lateral, 2) + " so " + ROUND(standoff, 1) + " rv " + ROUND(relv():MAG, 2) + " " + mp:STATE. }
    WAIT 0.1.
  }
  SET SHIP:CONTROL:TRANSLATION TO V(0, 0, 0).
  UNLOCK STEERING.
  RCS OFF.
  say("dock: " + mp:STATE).
}
