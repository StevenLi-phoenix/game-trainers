// tei.ks -- Kerbin -> Eve transfer.
//   RUNPATH("1:/tei", "wait").          warp to just before the Hohmann phase-angle window
//   RUNPATH("1:/tei", "plan", 90000).   build and optimise the ejection node (Eve periapsis target)
//   RUNPATH("1:/tei", "fix", 90000).    re-optimise an existing node (or a correction node now+600 s)
PARAMETER mode IS "plan", tgt_pe IS 90000, dvw IS 0, inc_t IS -1, incw IS 0.
RUNONCEPATH("1:/elib").
// dvw: score penalty per m/s of node dv (trade periapsis accuracy for a cheaper burn)

// Signed angle of Eve ahead of Kerbin around the Sun at time t (deg, -180..180).
FUNCTION eve_phase {
  PARAMETER t.
  LOCAL k IS POSITIONAT(KERBIN, t) - POSITIONAT(SUN, t).
  LOCAL e IS POSITIONAT(EVE, t) - POSITIONAT(SUN, t).
  LOCAL a IS VANG(k, e).
  LOCAL n IS VCRS(k, VELOCITYAT(KERBIN, t):ORBIT).
  IF VDOT(VCRS(k, e), n) < 0 { SET a TO -a. }
  RETURN a.
}

// Score of the trajectory after node nd: |Eve periapsis - target| on an encounter, else
// 1e8 + closest approach (m) sampled along the solar patch.
FUNCTION eve_score {
  PARAMETER nd.
  WAIT 0.
  LOCAL o IS nd:ORBIT.
  LOCAL tstart IS TIME:SECONDS + nd:ETA.
  LOCAL i IS 0.
  UNTIL i > 4 {
    IF o:BODY = EVE { LOCAL ip IS 0. IF inc_t >= 0 { SET ip TO incw * ABS(o:INCLINATION - inc_t). } RETURN ABS(o:PERIAPSIS - tgt_pe) + dvw * nd:DELTAV:MAG + ip. }
    IF NOT o:HASNEXTPATCH { BREAK. }
    SET tstart TO TIME:SECONDS + o:NEXTPATCHETA.
    SET o TO o:NEXTPATCH.
    SET i TO i + 1.
  }
  IF o:BODY <> SUN { RETURN 1e12. }
  LOCAL best IS 1e13.
  LOCAL bt IS tstart.
  FROM { LOCAL k IS 0. } UNTIL k > 60 STEP { SET k TO k + 1. } DO {
    LOCAL t IS tstart + k * 1e5.
    LOCAL d IS (POSITIONAT(SHIP, t) - POSITIONAT(EVE, t)):MAG.
    IF d < best { SET best TO d. SET bt TO t. }
  }
  // refine the minimum with a ternary search
  LOCAL lo IS bt - 1e5.
  LOCAL hi IS bt + 1e5.
  FROM { LOCAL k IS 0. } UNTIL k > 18 STEP { SET k TO k + 1. } DO {
    LOCAL m1 IS lo + (hi - lo) / 3.
    LOCAL m2 IS hi - (hi - lo) / 3.
    IF (POSITIONAT(SHIP, m1) - POSITIONAT(EVE, m1)):MAG < (POSITIONAT(SHIP, m2) - POSITIONAT(EVE, m2)):MAG {
      SET hi TO m2.
    } ELSE { SET lo TO m1. }
  }
  SET best TO MIN(best, (POSITIONAT(SHIP, lo) - POSITIONAT(EVE, lo)):MAG).
  RETURN 1e8 + best + dvw * nd:DELTAV:MAG.
}

FUNCTION climb {
  PARAMETER nd, steps, tol IS 2000, maxit IS 300.
  LOCAL best IS eve_score(nd).
  LOCAL scale IS 1.
  LOCAL it IS 0.
  UNTIL scale < 0.002 OR best < tol OR it > maxit {
    SET it TO it + 1.
    LOCAL improved IS FALSE.
    FROM { LOCAL i IS 0. } UNTIL i >= 4 STEP { SET i TO i + 1. } DO {
      IF steps[i] > 0 {
        FOR sgn IN LIST(1, -1) {
          LOCAL d IS steps[i] * scale * sgn.
          node_add(nd, i, d).
          LOCAL sc IS eve_score(nd).
          IF sc < best { SET best TO sc. SET improved TO TRUE. }
          ELSE { node_add(nd, i, -d). }
        }
      }
    }
    IF NOT improved { SET scale TO scale / 2. }
  }
  say("climb: score=" + ROUND(best) + " dv=" + ROUND(nd:DELTAV:MAG, 1) + " eta=" + ROUND(nd:ETA) + " it=" + it).
  RETURN best.
}


// solar periapsis (m from the Sun's centre) of the patch after node nd, or 1e15 if it never leaves Kerbin
FUNCTION sun_pe {
  PARAMETER nd.
  WAIT 0.
  LOCAL o IS nd:ORBIT.
  LOCAL i IS 0.
  UNTIL o:BODY = SUN OR NOT o:HASNEXTPATCH OR i > 3 { SET o TO o:NEXTPATCH. SET i TO i + 1. }
  IF o:BODY <> SUN { RETURN 1e15. }
  RETURN o:PERIAPSIS + SUN:RADIUS.
}

IF mode = "hoh" {
  // pure Hohmann departure: prograde burn whose escape orbit has its solar periapsis at Eve's orbit radius,
  // timed so the ejection is against Kerbin's motion (minimum solar periapsis for the dv)
  FOR n IN ALLNODES { REMOVE n. }
  LOCAL rt IS EVE:ORBIT:SEMIMAJORAXIS.
  LOCAL nd IS NODE(TIME:SECONDS + 300, 0, 0, 1000).
  ADD nd.
  LOCAL dv IS 1000.
  FROM { LOCAL pass IS 0. } UNTIL pass >= 3 STEP { SET pass TO pass + 1. } DO {
    // scan ejection time
    LOCAL bestt IS nd:ETA.
    LOCAL bestp IS 1e16.
    LOCAL span IS ORBIT:PERIOD.
    IF pass > 0 { SET span TO ORBIT:PERIOD / 6. }
    LOCAL t0 IS nd:ETA - span / 2.
    IF pass = 0 { SET t0 TO 300. }
    FROM { LOCAL k IS 0. } UNTIL k > 36 STEP { SET k TO k + 1. } DO {
      SET nd:ETA TO MAX(120, t0 + k * span / 36).
      LOCAL sp IS sun_pe(nd).
      IF sp < bestp { SET bestp TO sp. SET bestt TO nd:ETA. }
    }
    SET nd:ETA TO bestt.
    // bisection on dv for solar periapsis = Eve's orbit radius
    LOCAL lo IS 250. LOCAL hi IS 1600.
    FROM { LOCAL k IS 0. } UNTIL k > 30 STEP { SET k TO k + 1. } DO {
      SET nd:PROGRADE TO (lo + hi) / 2.
      IF sun_pe(nd) > rt { SET lo TO nd:PROGRADE. } ELSE { SET hi TO nd:PROGRADE. }
    }
    say("hoh pass " + pass + ": dv " + ROUND(nd:PROGRADE, 1) + " eta " + ROUND(nd:ETA) + " sun pe " + ROUND((sun_pe(nd) - rt) / 1e6, 2) + " Mm off Eve orbit").
  }
}
ELSE IF mode = "midscan" {
  // try the mid-course node at several times, keep the cheapest that reaches the periapsis target
  LOCAL bestdv IS 1e9.
  LOCAL bestv IS LIST().
  FOR d IN LIST(2, 10, 25, 40, 55, 70, 85, 100) {
    FOR n IN ALLNODES { REMOVE n. }
    LOCAL nd IS NODE(TIME:SECONDS + d * 21600, 0, 0, 0).
    ADD nd.
    climb(nd, LIST(0, 20, 20, 20), 300, 400).
    climb(nd, LIST(0, 2, 2, 2), 300, 400).
    LOCAL sc IS climb(nd, LIST(0, 0.2, 0.2, 0.2), 300, 400).
    say("midscan day " + d + ": dv " + ROUND(nd:DELTAV:MAG, 1) + " score " + ROUND(sc)).
    IF sc < 1e7 AND nd:DELTAV:MAG < bestdv { SET bestdv TO nd:DELTAV:MAG. SET bestv TO LIST(nd:TIME, nd:RADIALOUT, nd:NORMAL, nd:PROGRADE). }
  }
  FOR n IN ALLNODES { REMOVE n. }
  IF bestv:LENGTH > 0 { ADD NODE(bestv[0], bestv[1], bestv[2], bestv[3]). say("midscan best dv " + ROUND(bestdv, 1)). }
}
ELSE IF mode = "mid" {
  // mid-course correction on the solar leg (tgt_pe: Eve periapsis target, dvw: weight per m/s of dv):
  // node 2 days ahead, optimised on all three axes from coarse to fine steps
  FOR n IN ALLNODES { REMOVE n. }
  LOCAL nd IS NODE(TIME:SECONDS + 2 * 21600, 0, 0, 0).
  ADD nd.
  climb(nd, LIST(0, 20, 20, 20), 300, 400).
  climb(nd, LIST(0, 2, 2, 2), 300, 400).
  climb(nd, LIST(0, 0.2, 0.2, 0.2), 300, 400).
  LOCAL o IS nd:ORBIT. LOCAL i IS 0.
  UNTIL o:BODY = EVE OR NOT o:HASNEXTPATCH OR i > 4 { SET o TO o:NEXTPATCH. SET i TO i + 1. }
  say("mid: dv " + ROUND(nd:DELTAV:MAG, 1) + " body " + o:BODY:NAME + " pe " + ROUND(o:PERIAPSIS / 1000, 1) + " inc " + ROUND(o:INCLINATION, 1)).
}

IF mode = "wait" {
  // find the next time Eve trails Kerbin by ~54 deg
  LOCAL t IS TIME:SECONDS.
  LOCAL p0 IS eve_phase(t).
  LOCAL found IS 0.
  FROM { LOCAL k IS 1. } UNTIL k > 800 OR found > 0 STEP { SET k TO k + 1. } DO {
    LOCAL p IS eve_phase(t + k * 21600).
    IF p >= -55 AND p < -40 { SET found TO t + k * 21600. }   // phase rises through the window
  }
  say("Phase now " + ROUND(p0, 1) + ", window in " + ROUND((found - t) / 21600, 1) + " days").
  IF found > 0 { warp_to(found - 21600). }
  say("Phase " + ROUND(eve_phase(TIME:SECONDS), 1)).
}
ELSE IF mode = "plan" {
  FOR n IN ALLNODES { REMOVE n. }
  // scan ejection point over one orbit with a fixed prograde burn
  LOCAL dv0 IS 1000.
  LOCAL t0 IS 300.
  IF dvw > 0 { SET t0 TO 300 + ORBIT:PERIOD / 2. }
  LOCAL nd IS NODE(TIME:SECONDS + t0, 0, 0, dv0).
  ADD nd.
  LOCAL bestt IS t0.
  LOCAL bests IS 1e14.
  FROM { LOCAL k IS 0. } UNTIL k >= 36 STEP { SET k TO k + 1. } DO {
    SET nd:ETA TO t0 + k * ORBIT:PERIOD / 36.
    LOCAL sc IS eve_score(nd).
    IF sc < bests { SET bests TO sc. SET bestt TO nd:ETA. }
  }
  SET nd:ETA TO bestt.
  say("scan: eta=" + ROUND(bestt) + " score=" + ROUND(bests)).
  climb(nd, LIST(60, 20, 0, 10)).
  climb(nd, LIST(10, 5, 2, 5)).
  climb(nd, LIST(2, 1, 0.5, 1)).
}
ELSE IF mode = "fix" {
  LOCAL nd IS 0.
  IF HASNODE { SET nd TO NEXTNODE. } ELSE { SET nd TO NODE(TIME:SECONDS + 600, 0, 0, 0). ADD nd. }
  climb(nd, LIST(0, 5, 2, 5), 300, 400).
  climb(nd, LIST(0, 0.5, 0.5, 0.5), 300, 400).
}
ELSE IF mode = "opt" {
  // optimise the existing ejection node on all axes (time, prograde, radial, normal) for an Eve encounter
  LOCAL nd IS NEXTNODE.
  climb(nd, LIST(120, 20, 20, 20), 300, 400).
  climb(nd, LIST(20, 4, 4, 4), 300, 400).
  climb(nd, LIST(4, 0.5, 0.5, 0.5), 300, 400).
  LOCAL o IS nd:ORBIT.
  LOCAL i IS 0.
  UNTIL o:BODY = EVE OR NOT o:HASNEXTPATCH OR i > 4 { SET o TO o:NEXTPATCH. SET i TO i + 1. }
  say("opt: dv " + ROUND(nd:DELTAV:MAG, 1) + " pro " + ROUND(nd:PROGRADE, 1) + " rad " + ROUND(nd:RADIALOUT, 1) + " nrm " + ROUND(nd:NORMAL, 1) + " eta " + ROUND(nd:ETA) + " body " + o:BODY:NAME + " pe " + ROUND(o:PERIAPSIS / 1000, 1) + " inc " + ROUND(o:INCLINATION, 1)).
}
ELSE IF mode = "hscan" {
  // Hohmann solve at each day offset tgt_pe..dvw (days); report the closest approach to Eve
  LOCAL rt IS EVE:ORBIT:SEMIMAJORAXIS.
  FOR n IN ALLNODES { REMOVE n. }
  LOCAL nd IS NODE(TIME:SECONDS + 300, 0, 0, 400).
  ADD nd.
  FROM { LOCAL d IS tgt_pe. } UNTIL d > dvw STEP { SET d TO d + 1. } DO {
    LOCAL base IS MAX(300, d * 21600).
    FROM { LOCAL pass IS 0. } UNTIL pass >= 3 STEP { SET pass TO pass + 1. } DO {
      LOCAL span IS ORBIT:PERIOD.
      IF pass > 0 { SET span TO ORBIT:PERIOD / 6. }
      LOCAL t0 IS nd:ETA - span / 2.
      IF pass = 0 { SET t0 TO base. }
      LOCAL bestt IS nd:ETA. LOCAL bestp IS 1e16.
      FROM { LOCAL k IS 0. } UNTIL k > 36 STEP { SET k TO k + 1. } DO {
        SET nd:ETA TO MAX(120, t0 + k * span / 36).
        LOCAL sp IS sun_pe(nd).
        IF sp < bestp { SET bestp TO sp. SET bestt TO nd:ETA. }
      }
      SET nd:ETA TO bestt.
      LOCAL lo IS 250. LOCAL hi IS 1600.
      FROM { LOCAL k IS 0. } UNTIL k > 30 STEP { SET k TO k + 1. } DO {
        SET nd:PROGRADE TO (lo + hi) / 2.
        IF sun_pe(nd) > rt { SET lo TO nd:PROGRADE. } ELSE { SET hi TO nd:PROGRADE. }
      }
    }
    LOCAL sc IS eve_score(nd).
    say("hscan d " + d + " dv " + ROUND(nd:PROGRADE, 1) + " eta " + ROUND(nd:ETA) + " score " + ROUND(sc / 1e6) + " Mm").
  }
}
ELSE IF mode = "grid" {
  // around the existing node: scan burn time (+-period/8) x prograde dv (tgt_pe .. dvw, 5 m/s) for the nearest Eve pass
  LOCAL nd IS NEXTNODE.
  LOCAL e0 IS nd:ETA.
  LOCAL bs IS 1e15. LOCAL be IS e0. LOCAL bp IS nd:PROGRADE.
  LOCAL p IS tgt_pe.
  UNTIL p > dvw {
    SET nd:PROGRADE TO p.
    FROM { LOCAL k IS -8. } UNTIL k > 8 STEP { SET k TO k + 1. } DO {
      SET nd:ETA TO e0 + k * ORBIT:PERIOD / 64.
      LOCAL sc IS eve_score(nd).
      IF sc < bs { SET bs TO sc. SET be TO nd:ETA. SET bp TO p. }
    }
    say("grid p " + p + " best " + ROUND(bs / 1e6) + " Mm at " + ROUND(be) + " / " + bp).
    SET p TO p + 5.
  }
  SET nd:ETA TO be. SET nd:PROGRADE TO bp.
  say("grid done score " + ROUND(bs / 1e6) + " Mm dv " + bp + " eta " + ROUND(be)).
}
