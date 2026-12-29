// elib.ks -- shared helpers for the Eve mission (generated "Eve Return" stack).
// Staging: 12 Mammoths, 11 side cores, 10 TEI Vector, 9 Poodle, 8 lander/mothership split,
// 7 capsule sep, 6 capsule chutes, 5 HIAD drop, 4 lander chutes, 3 lander Vectors, 2 boosters, 1 aerospikes.
@LAZYGLOBAL OFF.
SET CONFIG:IPU TO 2000.
GLOBAL LOGF IS "0:/llm/eve.log".
GLOBAL USE_SAS IS FALSE.
GLOBAL ALIGN_TOL IS 5.   // exec_node: max pointing error (deg) to burn; SAS on 400+ t stacks hovers at 5-6 deg   // exec_node: hold the node with KSP SAS (heavy stacks) instead of kOS steering
GLOBAL LAST_SAFE_STAGE IS 9.   // STAGE:NUMBER is the next stage to fire; autostage never fires stage LAST_SAFE_STAGE

FUNCTION say {
  PARAMETER msg.
  LOCAL line IS "[" + ROUND(MISSIONTIME) + "s] " + msg.
  PRINT line.
  IF HOMECONNECTION:ISCONNECTED { LOG line TO LOGF. }
}

FUNCTION orbit_str {
  RETURN BODY:NAME + " Ap=" + ROUND(APOAPSIS / 1000, 2) + "km Pe=" + ROUND(PERIAPSIS / 1000, 2) + "km".
}

// Stage when an engine has flamed out or nothing is producing thrust.
FUNCTION autostage {
  IF STAGE:NUMBER <= LAST_SAFE_STAGE OR NOT STAGE:READY { RETURN FALSE. }
  LOCAL es IS LIST().
  LIST ENGINES IN es.
  LOCAL need IS SHIP:MAXTHRUST < 0.01.
  FOR e IN es { IF e:IGNITION AND e:FLAMEOUT { SET need TO TRUE. } }
  IF need {
    STAGE.
    say("Staged, now stage " + STAGE:NUMBER).
    WAIT 0.5.
    RETURN TRUE.
  }
  RETURN FALSE.
}

FUNCTION cur_isp {
  LOCAL es IS LIST().
  LIST ENGINES IN es.
  LOCAL f IS 0.
  LOCAL fl IS 0.
  FOR e IN es {
    IF e:IGNITION AND NOT e:FLAMEOUT AND e:VISP > 0 {
      SET f TO f + e:AVAILABLETHRUST.
      SET fl TO fl + e:AVAILABLETHRUST / e:VISP.
    }
  }
  IF fl = 0 { RETURN 0. }
  RETURN f / fl.
}

FUNCTION burn_time {
  PARAMETER dv.
  LOCAL isp IS cur_isp().
  LOCAL f IS SHIP:AVAILABLETHRUST.
  IF f < 0.01 OR isp = 0 { RETURN 0. }
  LOCAL ve IS isp * CONSTANT:g0.
  LOCAL m1 IS SHIP:MASS / CONSTANT:E ^ (dv / ve).
  RETURN (SHIP:MASS - m1) * ve / f.
}

FUNCTION warp_to {
  PARAMETER t.
  IF t - TIME:SECONDS < 5 { RETURN. }
  KUNIVERSE:TIMEWARP:WARPTO(t).
  WAIT UNTIL TIME:SECONDS >= t - 1 OR KUNIVERSE:TIMEWARP:RATE = 1 AND TIME:SECONDS >= t - 3.
  WAIT UNTIL KUNIVERSE:TIMEWARP:ISSETTLED.
}

// Execute the next maneuver node, staging as needed. Pre-aligns before the burn and only
// throttles while pointing within a few degrees of the burn vector; logs progress.
FUNCTION exec_node {
  PARAMETER allow_warp IS TRUE.
  LOCAL nd IS NEXTNODE.
  IF SHIP:AVAILABLETHRUST < 0.01 { autostage(). WAIT 1. autostage(). WAIT 1. }
  LOCAL dvm IS nd:DELTAV:MAG.
  LOCAL bt IS burn_time(dvm).
  LOCAL lead IS burn_time(dvm / 2).
  say("Node dv=" + ROUND(dvm, 1) + " burn=" + ROUND(bt, 1) + "s eta=" + ROUND(nd:ETA) + "s").
  RCS OFF.
  LOCAL th IS 0.
  LOCK THROTTLE TO th.
  LOCAL burnvec IS nd:DELTAV.
  IF USE_SAS {
    UNLOCK STEERING.
    SAS ON.
    WAIT 0.2.
    SET SASMODE TO "MANEUVER".
  } ELSE {
    SAS OFF.
    LOCK STEERING TO burnvec.
  }
  IF allow_warp AND nd:ETA - lead > 300 {
    // BackgroundThrust fires active engines during time warp: shut them down while warping
    LOCAL es IS LIST().
    LIST ENGINES IN es.
    LOCAL lit IS LIST().
    FOR e IN es { IF e:IGNITION { lit:ADD(e). e:SHUTDOWN(). } }
    warp_to(TIME:SECONDS + nd:ETA - lead - 240).
    FOR e IN lit { e:ACTIVATE(). }
  }
  // align (heavy stacks turn slowly): wait for pointing and low rotation
  LOCAL t0 IS TIME:SECONDS.
  UNTIL nd:ETA <= lead {
    SET burnvec TO nd:DELTAV.
    IF TIME:SECONDS - t0 > 20 {
      SET t0 TO TIME:SECONDS.
      say("align: err " + ROUND(VANG(SHIP:FACING:VECTOR, burnvec), 1) + " rot " + ROUND(SHIP:ANGULARVEL:MAG, 3) + " eta " + ROUND(nd:ETA)).
    }
    WAIT 0.
  }
  LOCAL dv0 IS nd:DELTAV.
  IF dv0:MAG > dvm * 1.3 + 5 {
    say("ABORT: node dv grew from " + ROUND(dvm, 1) + " to " + ROUND(dv0:MAG, 1)).
    UNLOCK STEERING. UNLOCK THROTTLE.
    RETURN.
  }
  LOCAL tlog IS 0.
  UNTIL FALSE {
    autostage().
    SET burnvec TO nd:DELTAV.
    LOCAL a IS SHIP:AVAILABLETHRUST / SHIP:MASS.
    LOCAL left IS nd:DELTAV:MAG.
    IF VDOT(dv0, nd:DELTAV) < 0 OR left < 0.05 { BREAK. }
    IF left > dv0:MAG * 1.5 + 5 {
      say("ABORT: node dv ran away to " + ROUND(left, 1)).
      BREAK.
    }
    IF a < 0.001 { say("No thrust left, " + ROUND(left, 1) + " m/s remaining"). BREAK. }
    LOCAL err IS VANG(SHIP:FACING:VECTOR, burnvec).
    SET th TO MIN(1, MAX(0.02, left / a)).
    IF left > 3 AND err > ALIGN_TOL { SET th TO 0. }
    ELSE IF err > ALIGN_TOL * 0.4 { SET th TO th * 0.3. }
    IF TIME:SECONDS - tlog > 5 {
      SET tlog TO TIME:SECONDS.
      say("burn: left " + ROUND(left, 1) + " err " + ROUND(err, 1) + " th " + ROUND(th, 2)).
    }
    WAIT 0.
  }
  SET th TO 0.
  UNLOCK STEERING.
  UNLOCK THROTTLE.
  SET SHIP:CONTROL:PILOTMAINTHROTTLE TO 0.
  IF USE_SAS { SET SASMODE TO "STABILITYASSIST". }
  say("Burn done, residual " + ROUND(nd:DELTAV:MAG, 2) + " m/s. " + orbit_str()).
  REMOVE nd.
  WAIT 0.5.
}

// Circularize at the next apoapsis (or periapsis if at_pe).
FUNCTION add_circ_node {
  PARAMETER at_pe IS FALSE.
  LOCAL t IS TIME:SECONDS + ETA:APOAPSIS.
  IF at_pe { SET t TO TIME:SECONDS + ETA:PERIAPSIS. }
  LOCAL rad IS (POSITIONAT(SHIP, t) - BODY:POSITION):MAG.
  LOCAL vel IS VELOCITYAT(SHIP, t):ORBIT:MAG.
  LOCAL nd IS NODE(t, 0, 0, SQRT(BODY:MU / rad) - vel).
  ADD nd.
  RETURN nd.
}

// Score: distance of the periapsis after the next SOI change from target (lower is better).
FUNCTION patch_score {
  PARAMETER nd, bod, tgt_pe.
  WAIT 0.
  LOCAL o IS nd:ORBIT.
  IF NOT o:HASNEXTPATCH { RETURN 1e9 + ABS(o:APOAPSIS). }
  LOCAL p IS o:NEXTPATCH.
  IF p:BODY <> bod { RETURN 5e8. }
  RETURN ABS(p:PERIAPSIS - tgt_pe).
}

// Coordinate-descent hill climb over node ETA/prograde/radial/normal.
FUNCTION improve_node {
  PARAMETER nd, bod, tgt_pe, steps, tol IS 500.
  LOCAL best IS patch_score(nd, bod, tgt_pe).
  LOCAL scale IS 1.
  LOCAL iter IS 0.
  UNTIL scale < 0.002 OR best < tol OR iter > 400 {
    SET iter TO iter + 1.
    LOCAL improved IS FALSE.
    FROM { LOCAL i IS 0. } UNTIL i >= 4 STEP { SET i TO i + 1. } DO {
      IF steps[i] > 0 {
        FOR sgn IN LIST(1, -1) {
          LOCAL d IS steps[i] * scale * sgn.
          node_add(nd, i, d).
          LOCAL sc IS patch_score(nd, bod, tgt_pe).
          IF sc < best { SET best TO sc. SET improved TO TRUE. }
          ELSE { node_add(nd, i, -d). }
        }
      }
    }
    IF NOT improved { SET scale TO scale / 2. }
  }
  say("Optimised node: score=" + ROUND(best) + " dv=" + ROUND(nd:DELTAV:MAG, 1) + " eta=" + ROUND(nd:ETA)).
  RETURN best.
}

FUNCTION node_add {
  PARAMETER nd, i, d.
  IF i = 0 { SET nd:ETA TO nd:ETA + d. }
  ELSE IF i = 1 { SET nd:PROGRADE TO nd:PROGRADE + d. }
  ELSE IF i = 2 { SET nd:RADIALOUT TO nd:RADIALOUT + d. }
  ELSE { SET nd:NORMAL TO nd:NORMAL + d. }
}
